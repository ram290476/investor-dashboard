#!/usr/bin/env python3
"""Upload Hybrido-local Parquet to the lake bucket (issue #337).

This is the reverse of the read-only S3-to-Hybrido mirror. It never deletes.
Objects are SSE-S3 (AES256). Parquet uploads are limited to the allowlist below.
Serving JSON is off unless ``--include-serving-json`` is passed, and even then
only the JSON allowlist is copied. ``serving/dashboard.json`` is never uploaded.

    LAKE_BUCKET=<lake-bucket> \\
        python services/data-jobs/scripts/sync_parquet_to_lake.py --lake-dir /var/lib/invdash/lake --dry-run

The bucket name comes from ``LAKE_BUCKET``. The AWS CLI profile
``invdash-hybrido-parquet-write`` must assume the role Ram approved on
2 Dec 2026. The IAM Roles Anywhere trust anchor, profile, and certificate
are still pending, so the profile cannot assume the role yet. This script
does not create the role or any secret.

Dry-run lists remote keys and compares size and last-modified time, the same
rule ``aws s3 sync`` uses. It does not call ``aws s3 sync`` and does not put
objects. ``HYBRIDO_MIRROR_DIR``, when set, must not be the same path as
``--lake-dir``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

PROFILE = "invdash-hybrido-parquet-write"
ROLE_NAME = "invdash-hybrido-parquet-write"
SSE = "AES256"
PARQUET_CONTENT_TYPE = "application/vnd.apache.parquet"
JSON_CONTENT_TYPE = "application/json"
MIRROR_DIR_ENV = "HYBRIDO_MIRROR_DIR"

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

# Exact JSON keys the local collectors write that dashboard-build or the
# downward mirror reads. serving/dashboard.json is intentionally absent.
JSON_EXACT_KEYS = frozenset({
    "serving/fundamentals_quarterly.json",
    "curated/release_calendar/upcoming.json",
})
JSON_LIST_PREFIXES = (
    "serving/filings",
    "serving/trend_metrics/latest",
    "serving/fundamentals_quarterly.json",
    "curated/release_calendar/upcoming.json",
)
_TICKER_FILE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}\.json$")

# PelFi's downward mirror. This script does not implement it and must not delete it.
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
    last_modified: float | None = None


@dataclass(frozen=True)
class PlanItem:
    action: str
    key: str


Runner = Callable[..., subprocess.CompletedProcess]


def bucket_name() -> str:
    """Lake bucket from LAKE_BUCKET. The account id is not stored in this file."""
    name = os.getenv("LAKE_BUCKET", "").strip()
    if not name or name == "invdash-lake" or "/" in name or " " in name:
        raise SystemExit("Set LAKE_BUCKET to the lake bucket name before syncing")
    return name


def check_prefix(prefix: str) -> str:
    cleaned = prefix.strip().strip("/")
    if cleaned not in PREFIXES:
        raise SystemExit(f"prefix is not on the Hybrido Parquet allowlist: {prefix}")
    if ".." in Path(cleaned).parts:
        raise SystemExit(f"prefix escapes the lake dir: {prefix}")
    return cleaned


def is_serving_json_key(key: str) -> bool:
    """True only for the JSON objects local collectors write for the dashboard and PelFi."""
    if key == "serving/dashboard.json" or ".." in Path(key).parts:
        return False
    if key in JSON_EXACT_KEYS:
        return True
    if key.startswith("serving/filings/") and key.count("/") == 2 and _TICKER_FILE.fullmatch(key.rsplit("/", 1)[-1]):
        return True
    prefix = "serving/trend_metrics/latest/"
    if key.startswith(prefix) and key.count("/") == 3 and _TICKER_FILE.fullmatch(key[len(prefix):]):
        return True
    return False


def selected_prefixes(requested: Sequence[str] | None) -> tuple[str, ...]:
    if not requested:
        return PREFIXES
    return tuple(check_prefix(prefix) for prefix in requested)


def assert_not_mirror(lake_dir: Path) -> None:
    """Refuse a lake directory that is the PelFi mirror, or nested inside it."""
    raw = os.getenv(MIRROR_DIR_ENV, "").strip()
    if not raw:
        return
    mirror = Path(raw).resolve()
    local = lake_dir.resolve()
    if local == mirror or _is_within(local, mirror) or _is_within(mirror, local):
        raise SystemExit(
            f"{local} overlaps {MIRROR_DIR_ENV}={mirror}. "
            "Point --lake-dir at a different directory from the PelFi downward mirror."
        )


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return path != parent


def _reject_delete(argv: Sequence[str]) -> None:
    if "--delete" in argv or any(arg.startswith("--delete") for arg in argv):
        raise RuntimeError("refusing to build an S3 command that deletes objects")


def build_sync_argv(local_root: Path, prefix: str) -> list[str]:
    """Upload argv. There is no --delete and no --dryrun flag here; dry-run never syncs."""
    cleaned = check_prefix(prefix)
    argv = [
        "aws", "s3", "sync",
        str(local_root / cleaned),
        f"s3://{bucket_name()}/{cleaned}",
        "--profile", PROFILE,
        "--sse", SSE,
        "--content-type", PARQUET_CONTENT_TYPE,
        "--exclude", "*",
        "--include", "*.parquet",
    ]
    _reject_delete(argv)
    return argv


def build_cp_argv(local_file: Path, key: str) -> list[str]:
    if not is_serving_json_key(key):
        raise SystemExit(f"refusing to upload a JSON key outside the allowlist: {key}")
    argv = [
        "aws", "s3", "cp",
        str(local_file),
        f"s3://{bucket_name()}/{key}",
        "--profile", PROFILE,
        "--sse", SSE,
        "--content-type", JSON_CONTENT_TYPE,
    ]
    _reject_delete(argv)
    return argv


def build_list_argv(prefix: str, token: str | None = None) -> list[str]:
    cleaned = prefix.strip().strip("/")
    allowed = cleaned in PREFIXES or cleaned in JSON_LIST_PREFIXES or prefix in JSON_LIST_PREFIXES
    if not allowed or ".." in Path(cleaned).parts:
        raise SystemExit(f"refusing to list a prefix outside the allowlists: {prefix}")
    listed = cleaned if cleaned.endswith(".json") else f"{cleaned}/"
    argv = [
        "aws", "s3api", "list-objects-v2",
        "--bucket", bucket_name(),
        "--prefix", listed,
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


def local_serving_json(local_root: Path) -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []
    for exact in JSON_EXACT_KEYS:
        path = local_root / exact
        if path.is_file():
            found.append((path, exact))
    for folder, pattern_prefix in (
        (local_root / "serving/filings", "serving/filings"),
        (local_root / "serving/trend_metrics/latest", "serving/trend_metrics/latest"),
    ):
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            if not path.is_file():
                continue
            key = f"{pattern_prefix}/{path.name}"
            if is_serving_json_key(key):
                found.append((path, key))
    found.sort(key=lambda item: item[1])
    return found


def _modified(value: object) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.timestamp()


def remote_from_listing(payload: Mapping, *, suffix: str) -> dict[str, RemoteObject]:
    found: dict[str, RemoteObject] = {}
    for item in payload.get("Contents") or []:
        key = str(item.get("Key") or "")
        if suffix and not key.endswith(suffix):
            continue
        if suffix == ".json" and not is_serving_json_key(key):
            continue
        found[key] = RemoteObject(size=int(item.get("Size") or 0), last_modified=_modified(item.get("LastModified")))
    return found


def classify(local_file: Path, key: str, remote: Mapping[str, RemoteObject]) -> str:
    """Match ``aws s3 sync``: size, then whether the local file is newer.

    A missing remote timestamp with an equal size is a skip. Sync would also
    skip when it cannot see a newer local mtime. ETags are ignored, including
    KMS ETags that are not an MD5.
    """
    current = remote.get(key)
    if current is None:
        return "create"
    info = local_file.stat()
    if current.size != info.st_size:
        return "update"
    if current.last_modified is None:
        return "skip"
    if info.st_mtime > current.last_modified + 1:
        return "update"
    return "skip"


def plan_prefix(local_root: Path, prefix: str, remote: Mapping[str, RemoteObject]) -> list[PlanItem]:
    return [
        PlanItem(classify(path, key, remote), key)
        for path, key in local_parquet(local_root, prefix)
    ]


def plan_serving_json(local_root: Path, remote: Mapping[str, RemoteObject]) -> list[PlanItem]:
    return [PlanItem(classify(path, key, remote), key) for path, key in local_serving_json(local_root)]


def format_plan(items: Sequence[PlanItem]) -> str:
    bucket = bucket_name()
    lines = [f"{item.action} s3://{bucket}/{item.key}" for item in items]
    counts = {name: sum(item.action == name for item in items) for name in ("create", "update", "skip")}
    lines.append(
        f"summary create={counts['create']} update={counts['update']} skip={counts['skip']}"
    )
    return "\n".join(lines) + "\n"


def _run_aws(argv: Sequence[str], runner: Runner) -> subprocess.CompletedProcess:
    _reject_delete(argv)
    return runner(list(argv), check=False, capture_output=True, text=True)


def list_remote(prefix: str, runner: Runner, *, suffix: str = ".parquet") -> dict[str, RemoteObject]:
    found: dict[str, RemoteObject] = {}
    token: str | None = None
    while True:
        completed = _run_aws(build_list_argv(prefix, token), runner)
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            raise SystemExit(f"list-objects failed for {prefix} (exit {completed.returncode}): {detail}")
        payload = json.loads(completed.stdout or "{}")
        found.update(remote_from_listing(payload, suffix=suffix))
        token = payload.get("NextContinuationToken") or payload.get("NextToken")
        if not token:
            return found


def execute_sync(
    local_root: Path,
    prefixes: Sequence[str],
    runner: Runner,
    *,
    include_serving_json: bool = False,
) -> int:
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
    if not include_serving_json:
        return 0
    for path, key in local_serving_json(local_root):
        completed = _run_aws(build_cp_argv(path, key), runner)
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            sys.stderr.write(f"cp failed for {key} (exit {completed.returncode}): {detail}\n")
            return completed.returncode or 1
    return 0


def dry_run(
    local_root: Path,
    prefixes: Sequence[str],
    runner: Runner,
    *,
    include_serving_json: bool = False,
) -> str:
    items: list[PlanItem] = []
    for prefix in prefixes:
        remote = list_remote(prefix, runner)
        items.extend(plan_prefix(local_root, prefix, remote))
    if include_serving_json:
        remote_json: dict[str, RemoteObject] = {}
        for prefix in JSON_LIST_PREFIXES:
            remote_json.update(list_remote(prefix, runner, suffix=".json"))
        items.extend(plan_serving_json(local_root, remote_json))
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
    parser.add_argument(
        "--include-serving-json",
        action="store_true",
        help=(
            "Also upload the JSON allowlist (filings, fundamentals, trend latest, release calendar). "
            "Off by default. Never uploads serving/dashboard.json."
        ),
    )
    args = parser.parse_args(argv)
    lake_dir = args.lake_dir
    if not lake_dir.is_dir():
        raise SystemExit(f"lake dir does not exist or is not a directory: {lake_dir}")
    assert_not_mirror(lake_dir)
    prefixes = selected_prefixes(args.prefix)
    if args.dry_run:
        sys.stdout.write(dry_run(lake_dir, prefixes, runner, include_serving_json=args.include_serving_json))
        return 0
    return execute_sync(lake_dir, prefixes, runner, include_serving_json=args.include_serving_json)


if __name__ == "__main__":
    raise SystemExit(main())
