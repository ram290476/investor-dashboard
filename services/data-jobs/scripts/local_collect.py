#!/usr/bin/env python3
"""Run a data job against a local directory (Hybrido, issues #337 and #347).

The handlers are the Lambda handlers. LAKE_LOCAL_DIR makes lake.py write the same
object keys as files. Schemas do not change. This process does not bind a port;
Hybrido Tilt keeps port 8080. ``--follow`` chains Job Finished the way EventBridge
does. It does not call EventBridge. Extract stays off that chain unless
``--own-events`` is set.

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
schedule means the job is event-only. After the event-rule flag is on, the companion
runs scheduled jobs with ``--follow --own-events``. Until then, run one job and leave
the AWS rules to start the next one. Do not pass ``--own-events`` while the AWS
``job:Q2C?partial`` rule, the Q2C schedule, or the deploy invoke can still start extract.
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
    object_prefixes: tuple[str, ...] = ()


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
        "Also writes serving/fundamentals_quarterly.json. Upload it with --include-json-jobs.",
    ),
    "q2-company-ir-extract": Collector(
        "q2-company-ir-extract", "Q2X", "company_ir", "extract_handler",
        "", ("job:Q2C?partial",),
        ("curated/company_metrics/",),
        (),
        "Event-only. --follow starts it only with --own-events, after the AWS Q2C rule is disabled.",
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

# JSON and serving jobs. Runnable here. Their AWS schedules and event rules stay
# enabled until the default-false flags in variables.tf are set.
JSON_JOBS: dict[str, Collector] = {
    "q2-company-ir-collect": Collector(
        "q2-company-ir-collect", "Q2C", "company_ir", "collect_handler",
        "cron(15 7 ? * MON-FRI *)", ("ticker-added", "job:H3"),
        (),
        (),
        "Needs SEC_USER_AGENT. Writes raw/company_ir documents and manifests, not company_metrics.",
        ("raw/company_ir/",),
    ),
    "q2-company-ir-serve": Collector(
        "q2-company-ir-serve", "Q2S", "company_ir", "serve_handler",
        "", ("job:Q2X?partial", "job:DEEP?partial"),
        (),
        (),
        "Event-only. Writes serving/stock/<T>.json and a gzip sibling.",
        ("serving/stock/",),
    ),
    "deep-dive-collect": Collector(
        "deep-dive-collect", "DEEP", "deep_dive", "handler",
        "cron(0 8 ? * MON *)", ("ticker-added",),
        (),
        (),
        "No API key. Writes curated/deep_dive observations. manual/deep_dive is read, not uploaded.",
        ("curated/deep_dive/",),
    ),
    "fund-profile": Collector(
        "fund-profile", "FUNDPROFILE", "fund_profile", "handler",
        "cron(0 8 ? * MON *)", (),
        (),
        (),
        "Yahoo fund summaries. No API key.",
        ("raw/fund_profile/", "curated/fund_profile/"),
    ),
    "dashboard-build": Collector(
        "dashboard-build", "DASHBOARD", "dashboard_build", "handler",
        "cron(45 7,9,11,13,15,17,19,21 ? * MON-FRI *)",
        (
            "job:D4", "job:TREND", "job:Q1", "job:SHORT", "job:OPTIONS",
            "job:BACKFILL?tickers_completed>0", "job:RECONCILE", "job:H1", "job:H2",
            "job:H3", "job:D5", "job:M1", "job:SEC?partial", "job:FUND", "job:FUNDPROFILE",
        ),
        (),
        (),
        "Schedule publishes when a job event left the dashboard pending. Job events mark pending.",
        ("serving/dashboard.json", "serving/chart_data/", "serving/funds/", "serving/managers/"),
    ),
    "status-feed": Collector(
        "status-feed", "STATUS", "status_feed_job", "handler",
        "", ("job:*",),
        (),
        (),
        "Event-only. Rebuilds serving/status.json. The handler ignores a STATUS detail.",
        ("serving/status.json",),
    ),
}


def all_jobs() -> dict[str, Collector]:
    return {**COLLECTORS, **JSON_JOBS}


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


def _catalog_row(spec: Collector) -> dict:
    row = asdict(spec)
    row["api_key_env"] = [api_key_env(name) for name in spec.api_keys]
    row["timezone"] = "America/New_York"
    return row


def catalog() -> dict:
    return {
        "collectors": [_catalog_row(spec) for spec in COLLECTORS.values()],
        "json_jobs": [_catalog_row(spec) for spec in JSON_JOBS.values()],
        # Empty: the six JSON jobs are runnable locally. AWS stays on until the flags flip.
        "aws_json_jobs_stay": [],
        "ingestion_runs_prefix": "curated/ingestion_runs/",
        "entrypoint": "python services/data-jobs/scripts/local_collect.py run <name> --lake-dir <dir>",
        "follow": "add --follow to chain Job Finished locally; add --own-events before extract may run",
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
    spec = all_jobs()[name]
    module = importlib.import_module(spec.module)
    handler = getattr(module, spec.handler)
    if not callable(handler):
        raise SystemExit(f"{spec.module}.{spec.handler} is not callable")
    return handler


def run_collector(name: str, lake_dir: Path, event: dict) -> object:
    if name not in all_jobs():
        raise SystemExit(f"unknown job {name}; try: local_collect.py list")
    prepare_env(lake_dir)
    install_import_path()
    handler = load_handler(name)
    return handler(event, _Context(name))


HYBRIDO_DIR = ".hybrido"


def _hybrido_path(lake_dir: Path, name: str) -> Path:
    directory = lake_dir / HYBRIDO_DIR
    directory.mkdir(mode=0o700, exist_ok=True)
    return directory / name


def _read_json_list(path: Path) -> list | None:
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise SystemExit(f"{path.name} is not a JSON list")
    return payload


def _write_private_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)


def _parse_event(text: str) -> dict:
    try:
        event = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"--event is not JSON: {exc}") from exc
    if not isinstance(event, dict):
        raise SystemExit("--event must be a JSON object")
    return event


def _print_steps(steps: list[dict]) -> None:
    warned: set[str] = set()
    for step in steps:
        for name in step.get("skipped") or []:
            if name in warned:
                continue
            warned.add(name)
            sys.stderr.write(
                f"skipped {name}: pass --own-events only after disable_hybrido_job_event_rules, "
                "disable_hybrido_json_job_schedules, and SKIP_HYBRIDO_DEPLOY_JOB_INVOKE are on\n"
            )
    json.dump({"steps": steps}, sys.stdout)
    sys.stdout.write("\n")


def _invoke(lake_dir: Path):
    def invoke(name: str, event: dict) -> object:
        return run_collector(name, lake_dir, event)

    return invoke


def _add_own_events(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--own-events",
        action="store_true",
        help="Run q2-company-ir-extract in the local chain. Leave this off while AWS can still start extract.",
    )


def main(argv: list[str] | None = None) -> int:
    import local_follow

    names = sorted(all_jobs())
    parser = argparse.ArgumentParser(description="Run a data job into a local lake directory.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="Print job names, schedules, triggers, and prefixes")
    run = sub.add_parser("run", help="Invoke one Lambda handler with LAKE_LOCAL_DIR set")
    run.add_argument("name", choices=names)
    run.add_argument("--lake-dir", required=True, type=Path)
    run.add_argument("--event", default='{"source":"schedule"}', help="JSON event passed to the handler")
    run.add_argument("--follow", action="store_true", help="Run jobs the handler's Job Finished detail would start")
    _add_own_events(run)
    added = sub.add_parser("ticker-added", help="Run the seven TickerAdded jobs for one symbol")
    added.add_argument("--ticker", required=True)
    added.add_argument("--lake-dir", required=True, type=Path)
    _add_own_events(added)
    sync_tickers = sub.add_parser("sync-tickers", help="Start ticker-added for symbols new since the last run")
    sync_tickers.add_argument("--lake-dir", required=True, type=Path)
    _add_own_events(sync_tickers)
    due = sub.add_parser("due", help="Run release-day one-offs whose at() time has arrived")
    due.add_argument("--lake-dir", required=True, type=Path)
    due.add_argument("--follow", action="store_true")
    due.add_argument("--dry-run", action="store_true", help="Print due schedule names. Does not run a job.")
    due.add_argument("--grace-minutes", type=int, default=30)
    _add_own_events(due)
    args = parser.parse_args(argv)
    if args.command == "list":
        json.dump(catalog(), sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0
    if args.command == "run":
        event = _parse_event(args.event)
        if args.follow:
            _print_steps(local_follow.walk(args.name, event, _invoke(args.lake_dir), own_events=args.own_events))
            return 0
        result = run_collector(args.name, args.lake_dir, event)
        json.dump({"collector": args.name, "result": result}, sys.stdout, default=str)
        sys.stdout.write("\n")
        return 0
    if args.command == "ticker-added":
        try:
            event = local_follow.ticker_added_event(args.ticker)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        steps: list[dict] = []
        invoke = _invoke(args.lake_dir)
        for name in local_follow.ticker_added_names():
            steps.extend(local_follow.walk(name, event, invoke, own_events=args.own_events))
        _print_steps(steps)
        return 0
    if args.command == "sync-tickers":
        raw = os.environ.get("WATCHLIST_TICKERS", "")
        if not raw.strip():
            raise SystemExit("Set WATCHLIST_TICKERS before sync-tickers")
        current = local_follow.normalize_tickers(raw)
        seen_path = _hybrido_path(args.lake_dir, "seen-tickers.json")
        action, new_names = local_follow.classify_tickers(current, _read_json_list(seen_path))
        if action == "initialize":
            _write_private_json(seen_path, current)
            json.dump({"action": "initialize", "tickers": current}, sys.stdout)
            sys.stdout.write("\n")
            return 0
        steps = []
        invoke = _invoke(args.lake_dir)
        for ticker in new_names:
            event = local_follow.ticker_added_event(ticker)
            for name in local_follow.ticker_added_names():
                steps.extend(local_follow.walk(name, event, invoke, own_events=args.own_events))
        if not any(step.get("outcome") == "failure" for step in steps):
            _write_private_json(seen_path, current)
        _print_steps(steps)
        return 0
    return _run_due(args, local_follow)


def _run_due(args, local_follow) -> int:
    from datetime import UTC, datetime, timedelta

    prepare_env(args.lake_dir)
    install_import_path()
    import release_day

    calendar = args.lake_dir / "curated/release_calendar/upcoming.json"
    upcoming: list = []
    if calendar.is_file():
        payload = json.loads(calendar.read_text(encoding="utf-8"))
        if isinstance(payload, list):
            upcoming = payload
    now = datetime.now(UTC)
    today = now.astimezone(release_day.ET).date()
    planned = list(release_day.follow_ups_for(upcoming)) + list(release_day.month_open_schedules(today))
    done_path = _hybrido_path(args.lake_dir, "release-due.json")
    done = {str(name) for name in (_read_json_list(done_path) or [])}
    grace = timedelta(minutes=args.grace_minutes)
    due = local_follow.select_due(planned, now, done, grace=grace)
    if args.dry_run:
        json.dump({"due": [item["Name"] for item in due]}, sys.stdout)
        sys.stdout.write("\n")
        return 0
    steps: list[dict] = []
    ran: list[str] = []
    invoke = _invoke(args.lake_dir)
    for item in due:
        payload = item.get("Input") if isinstance(item.get("Input"), dict) else None
        event = payload or {"source": "release", "schedule": item["Name"]}
        if args.follow:
            batch = local_follow.walk("release-day", event, invoke, own_events=args.own_events)
        else:
            result = run_collector("release-day", args.lake_dir, event)
            batch = [{"job": "release-day", "outcome": local_follow.outcome_of(result, raised=False),
                      "followed": [], "skipped": []}]
        steps.extend(batch)
        if not any(step.get("job") == "release-day" and step.get("outcome") == "failure" for step in batch):
            ran.append(str(item["Name"]))
    if ran:
        _write_private_json(done_path, sorted(done.union(ran)))
    _print_steps(steps)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
