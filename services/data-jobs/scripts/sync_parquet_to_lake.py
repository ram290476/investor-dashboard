#!/usr/bin/env python3
"""Upload Hybrido-local Parquet to the lake bucket (issue #337).

This is the reverse of the read-only S3-to-Hybrido mirror. It never deletes.
Objects are SSE-S3 (AES256). Only the allowlist below is eligible, and only
keys ending in .parquet are copied. JSON, leases, and raw captures stay local.

    python services/data-jobs/scripts/sync_parquet_to_lake.py --lake-dir /var/lib/invdash/lake --dry-run
    python services/data-jobs/scripts/sync_parquet_to_lake.py --lake-dir /var/lib/invdash/lake

The AWS CLI profile `invdash-hybrido-parquet-write` must assume
arn:aws:iam::308639168050:role/invdash-hybrido-parquet-write
(IAM Roles Anywhere; the role already exists and is not created here).
The role needs s3:ListBucket, s3:GetObject, and s3:PutObject on these prefixes
only, and must not have s3:DeleteObject. No console access.

Dry-run lists remote keys (read-only) and prints create, update, or skip.
It does not call `aws s3 sync` and does not put objects.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

BUCKET = "invdash-lake-308639168050"
PROFILE = "invdash-hybrido-parquet-write"
ROLE_ARN = "arn:aws:iam::308639168050:role/invdash-hybrido-parquet-write"
SSE = "AES256"

# Exact prefixes. Do not add a parent that would include extra datasets.
PREFIXES: tuple[str, ...] = (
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

# PelFi's downward mirror. This script does not implement it and must not delete it.
# serving/dashboard.json and curated/release_calendar stay off the upload allowlist;
# dashboard-build still writes the dashboard object on AWS.
DOWNWARD_MIRROR: tuple[str, ...] = (
    "curated/macro_daily/",
    "curated/release_calendar/",
    "curated/releases/",
    "serving/trend_metrics/",
    "serving/dashboard.json",
)


@dataclass(frozen=True)
class RemoteObject:
    size: int
    etag: str | None = None


@dataclass(frozen=True)
class PlanItem:
    action: str
    key: str


Runner = Callable[..., subprocess.CompletedProcess]


def check_prefix(prefix: str) -> str:
    cleaned = prefix.strip().strip("/")
    if cleaned not in PREFIXES:
        raise SystemExit(f"prefix is not on the Hybrido Parquet allowlist: {prefix}")
    if ".." in Path(cleaned).parts:
        raise SystemExit(f"prefix escapes the lake dir: {prefix}")
    return cleaned


def selected_prefixes(requested: Sequence[str] | None) -> tuple[str, ...]:
    if not requested:
        return PREFIXES
    return tuple(check_prefix(prefix) for prefix in requested)


def _reject_delete(argv: Sequence[str]) -> None:
    if "--delete" in argv or any(arg.startswith("--delete") for arg in argv):
        raise RuntimeError("refusing to build an S3 command that deletes objects")


def build_sync_argv(local_root: Path, prefix: str) -> list[str]:
    """Upload argv. There is no --delete and no --dryrun flag here; dry-run never syncs."""
    cleaned = check_prefix(prefix)
    argv = [
        "aws", "s3", "sync",
        str(local_root / cleaned),
        f"s3://{BUCKET}/{cleaned}",
        "--profile", PROFILE,
        "--sse", SSE,
        "--exclude", "*",
        "--include", "*.parquet",
    ]
    _reject_delete(argv)
    return argv


def build_list_argv(prefix: str, token: str | None = None) -> list[str]:
    cleaned = check_prefix(prefix)
    argv = [
        "aws", "s3api", "list-objects-v2",
        "--bucket", BUCKET,
        "--prefix", f"{cleaned}/",
        "--profile", PROFILE,
        "--output", "json",
    ]
    if token:
        argv.extend(["--continuation-token", token])
    _reject_delete(argv)
    return argv


def local_parquet(local_root: Path, prefix: str) -> list[tuple[Path, str]]:
    cleaned = check_prefix(prefix)
    base = local_root / cleaned
    if not base.exists():
        return []
    found: list[tuple[Path, str]] = []
    for path in sorted(base.rglob("*.parquet")):
        if not path.is_file():
            continue
        key = path.relative_to(local_root).as_posix()
        if key.startswith(f"{cleaned}/"):
            found.append((path, key))
    return found


def remote_from_listing(payload: Mapping) -> dict[str, RemoteObject]:
    found: dict[str, RemoteObject] = {}
    for item in payload.get("Contents") or []:
        key = str(item.get("Key") or "")
        if not key.endswith(".parquet"):
            continue
        found[key] = RemoteObject(size=int(item.get("Size") or 0), etag=item.get("ETag"))
    return found


def classify(local_file: Path, key: str, remote: Mapping[str, RemoteObject]) -> str:
    current = remote.get(key)
    if current is None:
        return "create"
    etag = (current.etag or "").strip('"')
    # Multipart ETags contain a dash and are not an MD5 of the whole object.
    if etag and "-" not in etag:
        digest = hashlib.md5(local_file.read_bytes(), usedforsecurity=False).hexdigest()
        return "skip" if digest == etag else "update"
    return "skip" if current.size == local_file.stat().st_size else "update"


def plan_prefix(local_root: Path, prefix: str, remote: Mapping[str, RemoteObject]) -> list[PlanItem]:
    return [
        PlanItem(classify(path, key, remote), key)
        for path, key in local_parquet(local_root, prefix)
    ]


def format_plan(items: Sequence[PlanItem]) -> str:
    lines = [f"{item.action} s3://{BUCKET}/{item.key}" for item in items]
    counts = {name: sum(item.action == name for item in items) for name in ("create", "update", "skip")}
    lines.append(
        f"summary create={counts['create']} update={counts['update']} skip={counts['skip']}"
    )
    return "\n".join(lines) + "\n"


def _run_aws(argv: Sequence[str], runner: Runner) -> subprocess.CompletedProcess:
    _reject_delete(argv)
    return runner(list(argv), check=False, capture_output=True, text=True)


def list_remote(prefix: str, runner: Runner) -> dict[str, RemoteObject]:
    found: dict[str, RemoteObject] = {}
    token: str | None = None
    while True:
        completed = _run_aws(build_list_argv(prefix, token), runner)
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            raise SystemExit(f"list-objects failed for {prefix} (exit {completed.returncode}): {detail}")
        payload = json.loads(completed.stdout or "{}")
        found.update(remote_from_listing(payload))
        token = payload.get("NextContinuationToken") or payload.get("NextToken")
        if not token:
            return found


def execute_sync(local_root: Path, prefixes: Sequence[str], runner: Runner) -> int:
    for prefix in prefixes:
        if not (local_root / prefix).is_dir():
            sys.stderr.write(f"skip {prefix}: no local directory\n")
            continue
        argv = build_sync_argv(local_root, prefix)
        completed = _run_aws(argv, runner)
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            sys.stderr.write(f"sync failed for {prefix} (exit {completed.returncode}): {detail}\n")
            return completed.returncode or 1
    return 0


def dry_run(local_root: Path, prefixes: Sequence[str], runner: Runner) -> str:
    items: list[PlanItem] = []
    for prefix in prefixes:
        remote = list_remote(prefix, runner)
        items.extend(plan_prefix(local_root, prefix, remote))
    items.sort(key=lambda item: (item.key, item.action))
    return format_plan(items)


def main(argv: list[str] | None = None, runner: Runner = subprocess.run) -> int:
    parser = argparse.ArgumentParser(description="Upload local Parquet to the lake bucket without deleting.")
    parser.add_argument("--lake-dir", required=True, type=Path)
    parser.add_argument("--dry-run", action="store_true", help="List what would upload. Does not put or delete.")
    parser.add_argument(
        "--prefix",
        action="append",
        default=[],
        help="Limit to one allowlisted prefix. Repeat to select several. Default is the full allowlist.",
    )
    args = parser.parse_args(argv)
    lake_dir = args.lake_dir
    if not lake_dir.is_dir():
        raise SystemExit(f"lake dir does not exist or is not a directory: {lake_dir}")
    prefixes = selected_prefixes(args.prefix)
    if args.dry_run:
        sys.stdout.write(dry_run(lake_dir, prefixes, runner))
        return 0
    return execute_sync(lake_dir, prefixes, runner)


if __name__ == "__main__":
    raise SystemExit(main())
