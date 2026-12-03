#!/usr/bin/env python3
"""Run one Parquet collector against a local directory (Hybrido, issue #337).

The handlers are the Lambda handlers. LAKE_LOCAL_DIR makes lake.py write the same
object keys as files. Schemas do not change. This process does not bind a port;
Hybrido Tilt keeps port 8080.

From the repo root:

    python services/data-jobs/scripts/local_collect.py list
    python services/data-jobs/scripts/local_collect.py run daily-prices --lake-dir /var/lib/invdash/lake

Environment set by `run` (do not export secrets into the shell history):

    LOCAL_COLLECT=1
    LAKE_LOCAL_DIR=<absolute path>
    LAKE_BUCKET=<lake bucket name>   (default invdash-lake when unset; handlers require it non-empty)
    POWERTOOLS_TRACE_DISABLED=true
    POWERTOOLS_SERVICE_NAME=invdash
    POWERTOOLS_METRICS_NAMESPACE=InvestorDashboard
    AWS_DEFAULT_REGION=us-west-1          (only if unset)
    AWS_EC2_METADATA_DISABLED=true        (only if unset; no IMDS on the Mac mini)

Optional:

    WATCHLIST_TICKERS=AAA,BBB             comma-separated; every valid symbol is collected
    API_KEY_<NAME>                        provider keys, hyphens become underscores
    SEC_USER_AGENT                        required by the SEC collectors, same as Lambda
    OPTIONS_ENABLED                       options-daily skips when this is not "true"
    BACKFILL_YEARS, BACKFILL_BATCH_DAYS, BACKFILL_MAX_BATCHES
    MAX_USER_TICKERS
    PREFS_TABLE                           used only when WATCHLIST_TICKERS is unset

Schedules are America/New_York, copied from infra/terraform/variables.tf. An empty
schedule means the Lambda is event-only. `trend-metrics` and `q2-company-ir-extract`
have no schedule. The companion cron must run the scheduled jobs and then run
trend-metrics after daily-prices, macro-daily, release-day, price-reconcile, and a
backfill that stored batches. q2-company-ir-extract runs after Q2C, which stays on AWS.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class Collector:
    name: str
    job_id: str
    module: str
    handler: str
    schedule: str
    triggers: tuple[str, ...]
    parquet_prefixes: tuple[str, ...]
    api_keys: tuple[str, ...]
    notes: str = ""


# Schedules match var.jobs. backfill's expression is also var.backfill_resume_schedule.
COLLECTORS: dict[str, Collector] = {
    "daily-prices": Collector(
        "daily-prices", "D4", "daily_prices", "handler",
        "cron(45 16 ? * MON-FRI *)", (),
        ("curated/prices_daily/",),
        ("alpaca-key-id", "alpaca-secret-key"),
    ),
    "hourly-prices": Collector(
        "hourly-prices", "H1", "hourly_prices", "handler",
        "cron(5 10-16 ? * MON-FRI *)", (),
        ("curated/prices_hourly/",),
        ("alpaca-key-id", "alpaca-secret-key", "finnhub", "alpha-vantage"),
    ),
    "news-sentiment": Collector(
        "news-sentiment", "H2", "news_sentiment", "handler",
        "cron(15 * ? * MON-FRI *)", (),
        ("curated/news_articles/", "curated/news_daily/"),
        ("finnhub", "alpha-vantage", "massive"),
    ),
    "regulatory-feeds": Collector(
        "regulatory-feeds", "H3", "regulatory_feeds", "handler",
        "cron(25 6-22 ? * MON-FRI *)", (),
        ("curated/filings/", "curated/events/", "curated/events_daily/"),
        ("api-data-gov",),
    ),
    "gov-contracts": Collector(
        "gov-contracts", "D5", "gov_contracts", "handler",
        "cron(45 17 ? * MON-FRI *)", (),
        ("curated/contracts/", "curated/contract_opportunities/"),
        ("sam-gov",),
    ),
    "macro-daily": Collector(
        "macro-daily", "D1", "macro_daily", "handler",
        "cron(0 7 ? * MON-FRI *)", (),
        ("curated/macro_daily/source=fred/",),
        ("fred",),
    ),
    "q1-fundamentals": Collector(
        "q1-fundamentals", "Q1", "fundamentals", "handler",
        "cron(30 8 ? * MON *)", ("ticker-added",),
        ("curated/fundamentals_quarterly/",),
        (),
        "Also writes serving/fundamentals_quarterly.json locally. That JSON is not in the upward sync.",
    ),
    "q2-company-ir-extract": Collector(
        "q2-company-ir-extract", "Q2X", "company_ir", "extract_handler",
        "", ("job:Q2C?partial",),
        ("curated/company_metrics/",),
        (),
        "Event-only. Q2C stays on AWS and still invokes this Lambda until that rule is disabled later.",
    ),
    "short-interest": Collector(
        "short-interest", "SHORT", "short_interest", "handler",
        "cron(30 18 ? * MON-FRI *)", ("ticker-added",),
        ("curated/short_interest/",),
        ("finra-client-id", "finra-client-secret"),
    ),
    "options-daily": Collector(
        "options-daily", "OPTIONS", "options_daily", "handler",
        "cron(50 16 ? * MON-FRI *)", (),
        ("curated/options_daily/",),
        ("alpaca-key-id", "alpaca-secret-key"),
        "Skips unless OPTIONS_ENABLED=true or the event sets force.",
    ),
    "backfill": Collector(
        "backfill", "BACKFILL", "backfill", "handler",
        "rate(15 minutes)", ("ticker-added",),
        ("curated/prices_daily/",),
        (),
        "Terraform overrides this with var.backfill_resume_schedule, whose default is the same rate.",
    ),
    "price-reconcile": Collector(
        "price-reconcile", "RECONCILE", "price_reconcile", "handler",
        "cron(15 19 ? * MON-FRI *)", (),
        ("curated/prices_daily/",),
        (),
    ),
    "release-day": Collector(
        "release-day", "M1", "release_day", "handler",
        "cron(35 6 ? * MON-FRI *)", ("job:BACKFILL?batches>0", "job:D4", "job:RECONCILE"),
        ("curated/releases/", "curated/macro_daily/source=releases/"),
        ("bls", "bea", "census", "fred"),
        "One-off at() schedules are created only when SCHEDULER_ROLE_ARN is set. The local CLI does not set it.",
    ),
    "sec-filings": Collector(
        "sec-filings", "SEC", "sec_filings", "handler",
        "cron(0 6 ? * MON-FRI *)", ("ticker-added",),
        ("curated/sec_filings/",),
        (),
        "Needs SEC_USER_AGENT. Also writes serving/filings/<T>.json locally, which the upward sync does not upload.",
    ),
    "fund-filings": Collector(
        "fund-filings", "FUND", "fund_filings", "handler",
        "cron(0 7 ? * MON-FRI *)", ("ticker-added",),
        (
            "curated/fund_holdings/",
            "curated/manager_holdings/",
            "curated/fund_filings/",
            "curated/fund_universe/",
        ),
        (),
        "Needs SEC_USER_AGENT. Holdings Parquet is the synced output; fund map JSON stays local unless it is Parquet.",
    ),
    "trend-metrics": Collector(
        "trend-metrics", "TREND", "trend_metrics", "handler",
        "", ("job:D4", "job:M1", "job:RECONCILE", "job:D1", "job:BACKFILL?batches>0"),
        ("serving/trend_metrics/",),
        (),
        "Event-only. Uses the full watchlist (collection_universe and watchlist_universe), not a fixed ticker list.",
    ),
}

# JSON / raw jobs that stay on Lambda. The schedule flag does not disable them.
AWS_JSON_JOBS: tuple[dict[str, str], ...] = (
    {"name": "q2-company-ir-collect", "job_id": "Q2C", "schedule": "cron(15 7 ? * MON-FRI *)"},
    {"name": "q2-company-ir-serve", "job_id": "Q2S", "schedule": ""},
    {"name": "deep-dive-collect", "job_id": "DEEP", "schedule": "cron(0 8 ? * MON *)"},
    {"name": "fund-profile", "job_id": "FUNDPROFILE", "schedule": "cron(0 8 ? * MON *)"},
    {"name": "dashboard-build", "job_id": "DASHBOARD", "schedule": "cron(45 7,9,11,13,15,17,19,21 ? * MON-FRI *)"},
    {"name": "status-feed", "job_id": "STATUS", "schedule": ""},
)


def data_root() -> Path:
    return Path(__file__).resolve().parents[1]


def install_import_path() -> None:
    """Match the Lambda image: app/ and each functions/<job>/ are on sys.path."""
    src = data_root() / "src"
    paths = [src / "app", *sorted(path for path in (src / "functions").iterdir() if path.is_dir())]
    for path in paths:
        entry = str(path)
        if entry not in sys.path:
            sys.path.insert(0, entry)


def api_key_env(name: str) -> str:
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in name).upper()
    return f"API_KEY_{cleaned}"


def catalog() -> dict:
    collectors = []
    for spec in COLLECTORS.values():
        row = asdict(spec)
        row["api_key_env"] = [api_key_env(name) for name in spec.api_keys]
        row["timezone"] = "America/New_York"
        collectors.append(row)
    return {
        "collectors": collectors,
        "ingestion_runs_prefix": "curated/ingestion_runs/",
        "aws_json_jobs_stay": list(AWS_JSON_JOBS),
        "entrypoint": "python services/data-jobs/scripts/local_collect.py run <name> --lake-dir <dir>",
    }


# Non-empty placeholder. Local files ignore the bucket string. Sync reads LAKE_BUCKET itself
# and does not accept this placeholder as the production bucket name.
DEFAULT_LAKE_BUCKET = "invdash-lake"


def prepare_env(lake_dir: Path) -> None:
    if not lake_dir.is_dir():
        raise SystemExit(f"lake dir does not exist or is not a directory: {lake_dir}")
    os.environ["LOCAL_COLLECT"] = "1"
    os.environ["LAKE_LOCAL_DIR"] = str(lake_dir.resolve())
    if not os.environ.get("LAKE_BUCKET", "").strip():
        os.environ["LAKE_BUCKET"] = DEFAULT_LAKE_BUCKET
    os.environ["POWERTOOLS_TRACE_DISABLED"] = "true"
    os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "invdash")
    os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "InvestorDashboard")
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-west-1")
    os.environ.setdefault("AWS_EC2_METADATA_DISABLED", "true")


class _Context:
    def __init__(self, name: str):
        self.function_name = f"local-{name}"
        self.memory_limit_in_mb = 1024
        self.invoked_function_arn = "local"
        self.aws_request_id = "local"


def load_handler(name: str):
    spec = COLLECTORS[name]
    module = importlib.import_module(spec.module)
    handler = getattr(module, spec.handler)
    if not callable(handler):
        raise SystemExit(f"{spec.module}.{spec.handler} is not callable")
    return handler


def run_collector(name: str, lake_dir: Path, event: dict) -> object:
    if name not in COLLECTORS:
        raise SystemExit(f"unknown collector {name}; try: local_collect.py list")
    prepare_env(lake_dir)
    install_import_path()
    handler = load_handler(name)
    return handler(event, _Context(name))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a Parquet collector into a local lake directory.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="Print collector names, schedules, env vars, and Parquet prefixes")
    run = sub.add_parser("run", help="Invoke one Lambda handler with LAKE_LOCAL_DIR set")
    run.add_argument("name", choices=sorted(COLLECTORS))
    run.add_argument("--lake-dir", required=True, type=Path)
    run.add_argument("--event", default='{"source":"schedule"}', help="JSON event passed to the handler")
    args = parser.parse_args(argv)
    if args.command == "list":
        json.dump(catalog(), sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0
    try:
        event = json.loads(args.event)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"--event is not JSON: {exc}") from exc
    if not isinstance(event, dict):
        raise SystemExit("--event must be a JSON object")
    result = run_collector(args.name, args.lake_dir, event)
    json.dump({"collector": args.name, "result": result}, sys.stdout, default=str)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
