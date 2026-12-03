"""Local Parquet writers match the S3 writers, and the Hybrido sync cannot delete."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import boto3
import polars as pl
import pytest
from moto import mock_aws

import api_keys
import company_ir
import fund_filings
import hourly_prices
import lake
import macro_daily
import news_sentiment
import observability
import short_interest
import universe

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import local_collect  # noqa: E402
import sync_parquet_to_lake as sync  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
TERRAFORM = ROOT / "infra" / "terraform"

EXPECTED_PREFIXES = (
    "curated/prices_daily",
    "curated/prices_hourly",
    "curated/news_articles",
    "curated/news_daily",
    "curated/filings",
    "curated/events",
    "curated/events_daily",
    "curated/contracts",
    "curated/contract_opportunities",
    "curated/macro_daily/source=fred",
    "curated/fundamentals_quarterly",
    "curated/company_metrics",
    "curated/short_interest",
    "curated/options_daily",
    "curated/releases",
    "curated/macro_daily/source=releases",
    "curated/sec_filings",
    "curated/fund_holdings",
    "curated/manager_holdings",
    "curated/fund_filings",
    "curated/fund_universe",
    "serving/trend_metrics",
    "curated/ingestion_runs",
)

STAY_ON_AWS = (
    "q2-company-ir-collect",
    "q2-company-ir-serve",
    "deep-dive-collect",
    "fund-profile",
    "dashboard-build",
    "status-feed",
)


class _Context:
    function_name = "test"
    memory_limit_in_mb = 128
    invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:test"
    aws_request_id = "req-1"


def _prices(ticker: str, close: float) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "ticker": ticker,
            "date": [date(2026, 1, 2)],
            "close": [close],
            "adj_close": [close],
            "volume": [10],
            "source_id": "DS-02",
        }
    )


def test_catalog_lists_the_sixteen_collectors_and_their_schedules():
    assert len(local_collect.COLLECTORS) == 16
    variables = (TERRAFORM / "variables.tf").read_text()
    for spec in local_collect.COLLECTORS.values():
        assert spec.schedule in variables if spec.schedule else spec.name in variables
        for prefix in spec.parquet_prefixes:
            bare = prefix.strip("/")
            assert any(bare == item or bare.startswith(item + "/") for item in sync.PREFIXES), prefix
    listed = {row["name"] for row in local_collect.catalog()["collectors"]}
    assert listed == set(local_collect.COLLECTORS)
    assert {row["name"] for row in local_collect.AWS_JSON_JOBS} == set(STAY_ON_AWS)
    for name in STAY_ON_AWS:
        assert f"{name} = {{" in variables


def test_handlers_are_the_lambda_handlers():
    local_collect.install_import_path()
    for name in local_collect.COLLECTORS:
        assert callable(local_collect.load_handler(name))


def test_local_prices_match_s3_schema_partitions_for_every_ticker(monkeypatch, tmp_path):
    monkeypatch.delenv("LAKE_LOCAL_DIR", raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    frame = pl.concat([_prices("AAA", 1.0), _prices("ZZZ", 2.0)])
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket="lake")
        monkeypatch.setattr(lake, "LAKE_BUCKET", "lake")
        monkeypatch.setattr(lake, "_s3", None)
        s3_keys = lake.upsert_prices(frame)
        remote = {
            key: pl.read_parquet(io.BytesIO(client.get_object(Bucket="lake", Key=key)["Body"].read()))
            for key in s3_keys
        }
    monkeypatch.setenv("LAKE_LOCAL_DIR", str(tmp_path))
    local_keys = lake.upsert_prices(frame)
    assert sorted(local_keys) == sorted(s3_keys)
    assert len(local_keys) == 2
    for key in local_keys:
        stored = pl.read_parquet(tmp_path / key)
        assert stored.schema == remote[key].schema
        assert stored.sort(["ticker", "date"]).to_dicts() == remote[key].sort(["ticker", "date"]).to_dicts()
        ticker = stored["ticker"][0]
        assert key == f"curated/prices_daily/ticker={ticker}/year=2026/prices.parquet"


def test_company_metrics_local_schema_matches_the_existing_writer(monkeypatch, tmp_path):
    monkeypatch.setenv("LAKE_LOCAL_DIR", str(tmp_path))
    frame = company_ir.metrics_frame(
        [
            {
                "ticker": "AAA",
                "metric_id": "revenue",
                "period_end": date(2026, 9, 30),
                "fiscal_period": "2026Q3",
                "value": 1.5,
                "unit": "USD",
                "source_url": "https://example.invalid/aaa",
                "source_doc_hash": "abc",
                "extracted_at": datetime(2026, 12, 1, tzinfo=UTC),
                "confidence": 0.95,
                "approved": False,
            }
        ]
    )
    key = company_ir.curated_parquet_key("aaa")
    direct = tmp_path / "direct.parquet"
    company_ir.write_metrics_parquet(frame, direct)
    lake.write_parquet(frame, key)
    assert pl.read_parquet(tmp_path / key).schema == pl.read_parquet(direct).schema
    assert key.startswith("curated/company_metrics/")


def test_partition_keys_stay_inside_the_sync_allowlist():
    samples = [
        lake.price_partition_key("AAA", 2026),
        hourly_prices.partition_key("ZZZ", 2024),
        news_sentiment.article_key("2026-10-06"),
        news_sentiment.news_daily_key("AAA", 2026),
        macro_daily.curated_key("DGS10"),
        company_ir.curated_parquet_key("ZZZ"),
        short_interest.partition_key("2026-09-15"),
        fund_filings.holdings_key("123", "AAA", "2026-09-30"),
        fund_filings.manager_holdings_key("123", "2026-09-30"),
        "curated/options_daily/date=2026-12-01/options_daily.parquet",
        "curated/fundamentals_quarterly/fundamentals_quarterly.parquet",
        "curated/filings/ticker=AAA/year=2026/filings.parquet",
        "curated/events/date=2026-12-01/run.parquet",
        "curated/events_daily/date=2026-12-01/counts.parquet",
        "curated/contracts/fiscal_year=2026/contracts.parquet",
        "curated/contract_opportunities/date=2026-12-01/run.parquet",
        "curated/releases/series=CPI/year=2026/releases.parquet",
        "curated/macro_daily/source=releases/series_id=CPI/macro.parquet",
        "curated/sec_filings/ticker=AAA/filings.parquet",
        "serving/trend_metrics/ticker=AAA/trend_metrics.parquet",
        "serving/trend_metrics/series/metrics.parquet",
        observability.ingestion_run_key("2026-12-03T00:00:00+00:00", "D4-run"),
    ]
    for key in samples:
        assert any(key.startswith(f"{prefix}/") for prefix in sync.PREFIXES), key


def test_local_run_records_ingestion_and_skips_eventbridge(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCAL_COLLECT", "1")
    monkeypatch.setenv("LAKE_LOCAL_DIR", str(tmp_path))
    calls = []
    monkeypatch.setattr(observability, "emit_job_finished", lambda *args, **kwargs: calls.append(args))

    @observability.job_handler("D4")
    def run(event, context):
        with observability.source_run("DS-02") as rec:
            rec["rows"] = 3
        return {"rows_written": 3}

    run({}, _Context())
    assert calls == []
    stored = list(tmp_path.rglob("*.parquet"))
    assert len(stored) == 1
    frame = pl.read_parquet(stored[0])
    assert frame["job"][0] == "D4"
    assert frame["rows"][0] == 3
    assert frame["source_id"][0] == "DS-02"
    assert "curated/ingestion_runs/year=20" in stored[0].as_posix()


def test_watchlist_override_includes_every_symbol_and_is_local_only(monkeypatch):
    class _Table:
        def scan(self, **kwargs):
            return {"Items": [{"user_sub": "u", "tickers": ["QQQX"]}]}

    class _Resource:
        def Table(self, name):
            return _Table()

    monkeypatch.delenv("LOCAL_COLLECT", raising=False)
    monkeypatch.setenv("WATCHLIST_TICKERS", "aaa, ZZZ, aaa, not a ticker")
    assert universe.user_ticker_union(dynamodb=_Resource()) == ["QQQX"]

    monkeypatch.setenv("LOCAL_COLLECT", "1")
    assert universe.user_ticker_union(dynamodb=_Resource()) == ["AAA", "ZZZ"]
    watch = universe.watchlist_universe(universe.user_ticker_union())
    assert watch["tickers"][-2:] == ["AAA", "ZZZ"]
    assert "AAA" in watch["tickers"] and "ZZZ" in watch["tickers"]


def test_local_api_keys_do_not_call_ssm(monkeypatch):
    monkeypatch.setenv("LOCAL_COLLECT", "1")
    monkeypatch.setenv("API_KEY_ALPACA_KEY_ID", "kid")

    def fail(*args, **kwargs):
        raise AssertionError("SSM must not be called for a local collect")

    monkeypatch.setattr(api_keys.parameters, "get_parameter", fail)
    assert api_keys.api_key("alpaca-key-id") == "kid"
    monkeypatch.delenv("API_KEY_FRED", raising=False)
    with pytest.raises(api_keys.KeyNotSetError):
        api_keys.api_key("fred")


@pytest.fixture
def lake_bucket(monkeypatch):
    monkeypatch.setenv("LAKE_BUCKET", "invdash-lake-example")
    return "invdash-lake-example"


def test_prepare_env_sets_lake_bucket(monkeypatch, tmp_path):
    for name in (
        "LAKE_BUCKET",
        "LAKE_LOCAL_DIR",
        "LOCAL_COLLECT",
        "POWERTOOLS_TRACE_DISABLED",
        "POWERTOOLS_SERVICE_NAME",
        "POWERTOOLS_METRICS_NAMESPACE",
        "AWS_DEFAULT_REGION",
        "AWS_EC2_METADATA_DISABLED",
    ):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    monkeypatch.delenv("LAKE_BUCKET", raising=False)
    local_collect.prepare_env(tmp_path)
    assert os.environ["LAKE_BUCKET"] == local_collect.DEFAULT_LAKE_BUCKET
    monkeypatch.setenv("LAKE_BUCKET", "invdash-lake-example")
    local_collect.prepare_env(tmp_path)
    assert os.environ["LAKE_BUCKET"] == "invdash-lake-example"
    assert os.environ["LAKE_LOCAL_DIR"] == str(tmp_path.resolve())


def test_local_files_are_owner_only(tmp_path):
    import local_lake

    key = "curated/demo/file.parquet"
    local_lake.LocalLake(str(tmp_path)).put_object(Bucket="local", Key=key, Body=b"parquet")
    written = tmp_path / key
    assert written.is_file()
    assert written.stat().st_mode & 0o777 == 0o600
    assert written.parent.stat().st_mode & 0o777 == 0o700


def test_sync_allowlist_is_exact_and_commands_never_delete(tmp_path, lake_bucket):
    assert sync.PREFIXES == EXPECTED_PREFIXES
    assert sync.bucket_name() == lake_bucket
    assert sync.PROFILE == "invdash-hybrido-parquet-write"
    assert sync.ROLE_NAME == "invdash-hybrido-parquet-write"
    assert "308639168050" not in Path(sync.__file__).read_text()
    assert "308639168050" not in Path(local_collect.__file__).read_text()
    assert sync.SSE == "AES256"
    assert "serving/dashboard.json" not in sync.PREFIXES
    assert "curated/release_calendar" not in sync.PREFIXES
    for prefix in EXPECTED_PREFIXES:
        argv = sync.build_sync_argv(tmp_path, prefix)
        assert "--delete" not in argv
        assert argv[argv.index("--sse") + 1] == "AES256"
        assert argv[argv.index("--content-type") + 1] == sync.PARQUET_CONTENT_TYPE
        assert sync.PROFILE in argv
        assert f"s3://{lake_bucket}/{prefix}" in argv
        listed = sync.build_list_argv(prefix)
        assert "--delete" not in listed
        assert listed[1:3] == ["s3api", "list-objects-v2"]
    with pytest.raises(SystemExit):
        sync.check_prefix("serving/dashboard.json")
    with pytest.raises(SystemExit):
        sync.check_prefix("../etc")
    with pytest.raises(SystemExit):
        sync.build_cp_argv(tmp_path / "dash.json", "serving/dashboard.json")


def test_dry_run_uses_size_and_mtime_not_etag(tmp_path, lake_bucket):
    key = "curated/prices_daily/ticker=AAA/year=2026/prices.parquet"
    path = tmp_path / key
    path.parent.mkdir(parents=True)
    pl.DataFrame({"ticker": ["AAA"], "close": [1.0]}).write_parquet(path)
    other = tmp_path / "curated/prices_daily/ticker=ZZZ/year=2026/prices.parquet"
    other.parent.mkdir(parents=True)
    pl.DataFrame({"ticker": ["ZZZ"], "close": [2.0]}).write_parquet(other)
    newer = tmp_path / "curated/prices_daily/ticker=QQQ/year=2026/prices.parquet"
    newer.parent.mkdir(parents=True)
    pl.DataFrame({"ticker": ["QQQ"], "close": [3.0]}).write_parquet(newer)
    note = tmp_path / "curated/prices_daily/ticker=AAA/year=2026/state.json"
    note.write_text("{}", encoding="utf-8")
    payload = {
        "Contents": [
            {
                "Key": key,
                "Size": path.stat().st_size,
                "ETag": '"different-kms-etag"',
                "LastModified": "2999-01-01T00:00:00+00:00",
            },
            {
                "Key": other.relative_to(tmp_path).as_posix(),
                "Size": 1,
                "LastModified": "2999-01-01T00:00:00+00:00",
            },
            {
                "Key": newer.relative_to(tmp_path).as_posix(),
                "Size": newer.stat().st_size,
                "LastModified": "2000-01-01T00:00:00+00:00",
            },
        ]
    }
    calls = []

    def runner(argv, check, capture_output, text):
        calls.append(list(argv))
        assert "--delete" not in argv
        assert "sync" not in argv
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")

    text = sync.dry_run(tmp_path, ("curated/prices_daily",), runner)
    assert f"skip s3://{lake_bucket}/{key}" in text
    assert f"update s3://{lake_bucket}/{other.relative_to(tmp_path).as_posix()}" in text
    assert f"update s3://{lake_bucket}/{newer.relative_to(tmp_path).as_posix()}" in text
    assert "summary create=0 update=2 skip=1" in text
    assert "state.json" not in text
    assert "serving/dashboard.json" not in text
    assert calls and all(item[1] == "s3api" for item in calls)


def test_serving_json_is_opt_in_and_excludes_the_dashboard(tmp_path, lake_bucket):
    filings = tmp_path / "serving/filings/AAA.json"
    filings.parent.mkdir(parents=True)
    filings.write_text("{}", encoding="utf-8")
    latest = tmp_path / "serving/trend_metrics/latest/ZZZ.json"
    latest.parent.mkdir(parents=True)
    latest.write_text("{}", encoding="utf-8")
    fundamentals = tmp_path / "serving/fundamentals_quarterly.json"
    fundamentals.write_text("{}", encoding="utf-8")
    calendar = tmp_path / "curated/release_calendar/upcoming.json"
    calendar.parent.mkdir(parents=True)
    calendar.write_text("[]", encoding="utf-8")
    dashboard = tmp_path / "serving/dashboard.json"
    dashboard.write_text("{}", encoding="utf-8")
    nested = tmp_path / "serving/filings/extra/nope.json"
    nested.parent.mkdir(parents=True)
    nested.write_text("{}", encoding="utf-8")
    assert [key for _, key in sync.local_serving_json(tmp_path)] == [
        "curated/release_calendar/upcoming.json",
        "serving/filings/AAA.json",
        "serving/fundamentals_quarterly.json",
        "serving/trend_metrics/latest/ZZZ.json",
    ]
    calls = []

    def runner(argv, check, capture_output, text):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")

    assert sync.execute_sync(tmp_path, (), runner, include_serving_json=False) == 0
    assert calls == []
    assert sync.execute_sync(tmp_path, (), runner, include_serving_json=True) == 0
    content_types = [argv[argv.index("--content-type") + 1] for argv in calls]
    assert content_types == [sync.JSON_CONTENT_TYPE] * 4
    destinations = [argv[4] for argv in calls]
    assert all(item.startswith(f"s3://{lake_bucket}/") for item in destinations)
    assert all("--delete" not in argv for argv in calls)
    assert all(argv[1:3] == ["s3", "cp"] for argv in calls)
    assert not any("dashboard.json" in " ".join(argv) for argv in calls)
    text = sync.dry_run(tmp_path, (), runner, include_serving_json=True)
    assert "serving/filings/AAA.json" in text
    assert "serving/dashboard.json" not in text


def test_lake_dir_must_not_be_the_mirror(monkeypatch, tmp_path, lake_bucket):
    del lake_bucket
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    monkeypatch.setenv(sync.MIRROR_DIR_ENV, str(mirror))
    with pytest.raises(SystemExit):
        sync.assert_not_mirror(mirror)
    other = tmp_path / "collect"
    other.mkdir()
    sync.assert_not_mirror(other)


def test_upload_uses_sync_without_delete(tmp_path, lake_bucket):
    del lake_bucket
    calls = []

    def runner(argv, check, capture_output, text):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    assert sync.execute_sync(tmp_path, ("curated/ingestion_runs",), runner) == 0
    assert calls == []
    (tmp_path / "curated/ingestion_runs").mkdir(parents=True)
    assert sync.execute_sync(tmp_path, ("curated/ingestion_runs",), runner) == 0
    argv = calls[0]
    assert argv[1:3] == ["s3", "sync"]
    assert "--delete" not in argv
    assert argv[argv.index("--sse") + 1] == "AES256"
    assert argv[argv.index("--profile") + 1] == sync.PROFILE


def test_schedule_flag_disables_in_place_and_keeps_json_jobs():
    jobs = (TERRAFORM / "modules" / "jobs" / "main.tf").read_text()
    start = jobs.index('resource "aws_scheduler_schedule" "job"')
    block = jobs[start : jobs.index('resource "aws_cloudwatch_event_rule" "trigger"', start)]
    assert "for_each" in block and "local.scheduled" in block
    expression = (
        'var.disable_collector_schedules && contains(var.collector_schedules_to_disable, each.key) '
        '? "DISABLED" : "ENABLED"'
    )
    assert expression in block
    assert 'resource "aws_scheduler_schedule" "job"' in jobs
    removed = jobs.find("removed {")
    if removed >= 0:
        assert "aws_scheduler_schedule" not in jobs[removed:]
    variables = (TERRAFORM / "variables.tf").read_text()
    flag = variables.split('variable "disable_hybrido_collector_schedules"', 1)[1].split("\nvariable ", 1)[0]
    assert "default     = false" in flag
    chosen = variables.split('variable "hybrido_collector_schedules"', 1)[1].split("validation {", 1)[0]
    for name in STAY_ON_AWS:
        assert f'"{name}"' not in chosen
    for name in local_collect.COLLECTORS:
        assert f'"{name}"' in chosen
