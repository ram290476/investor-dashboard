"""Local replacement for EventBridge job chaining (issue #347).

AWS rules stay enabled until ``disable_hybrido_job_event_rules`` is set. This module
does not call EventBridge. ``--own-events`` is required before ``q2-company-ir-extract``
runs as a follower, so a local chain is not a second writer of ``curated/company_metrics/``
while the AWS ``job:Q2C?partial`` rule is still on.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

EXTRACT_JOB = "q2-company-ir-extract"
STATUS_JOB = "status-feed"
MAX_DEPTH = 8
TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
# Jobs that still have a ticker-added trigger. Order is the order ticker-added runs them.
# q1-fundamentals, short-interest, backfill, sec-filings, and fund-filings are listed so a
# later trigger would keep this order. ticker_added_names() drops any name whose trigger is gone.
TICKER_ADDED_ORDER = (
    "q1-fundamentals",
    "short-interest",
    "backfill",
    "sec-filings",
    "fund-filings",
    "q2-company-ir-collect",
    "deep-dive-collect",
)
# Handler return keys copied onto the local Job Finished detail. Keep in step with
# observability._EVENT_FIELDS. rows_stored is published as rows_written.
EVENT_FIELDS = (
    "batches",
    "rows_written",
    "mode",
    "dropped",
    "over_cap",
    "status",
    "reason",
    "collected",
    "documents",
    "skipped",
    "tickers",
    "manifests",
    "extracted",
    "mismatches",
    "served",
    "run_status",
    "filing",
    "tickers_completed",
    "summary",
)

Invoke = Callable[[str, dict], Any]


def job_map() -> dict:
    import local_collect

    return local_collect.all_jobs()


def normalize_tickers(raw: str) -> list[str]:
    """Comma-separated watchlist symbols. Invalid tokens are dropped. Nothing is hard-coded."""
    found: list[str] = []
    for part in raw.split(","):
        token = part.strip().upper()
        if not token or not TICKER_RE.fullmatch(token) or token in found:
            continue
        found.append(token)
    return found


def classify_tickers(current: Sequence[str], seen: Sequence[str] | None) -> tuple[str, list[str]]:
    """First sight of the watchlist records it and starts nothing. Later diffs start ticker-added."""
    if seen is None:
        return "initialize", []
    known = set(seen)
    return "added", [ticker for ticker in current if ticker not in known]


def ticker_added_names() -> tuple[str, ...]:
    found = {name for name, spec in job_map().items() if "ticker-added" in spec.triggers}
    ordered = tuple(name for name in TICKER_ADDED_ORDER if name in found)
    extra = tuple(sorted(found.difference(ordered)))
    return ordered + extra


def trigger_matches(trigger: str, detail: Mapping[str, Any]) -> bool:
    """Match one ``var.jobs`` trigger against a Job Finished detail.

    ``ticker-added`` is not a Job Finished trigger. ``job:*`` matches every job except
    status-feed's own id, including failures. ``?partial`` allows success or partial.
    ``field>N`` requires a successful outcome and a numeric value greater than N.
    """
    if trigger == "ticker-added":
        return False
    if trigger == "job:*":
        return str(detail.get("job") or "") != "STATUS"
    if not trigger.startswith("job:"):
        return False
    body = trigger[4:]
    partial = False
    numeric: tuple[str, float] | None = None
    job = body
    if "?" in body:
        job, filt = body.split("?", 1)
        if filt == "partial":
            partial = True
        elif ">" in filt:
            field, raw = filt.split(">", 1)
            numeric = (field, float(raw))
        else:
            return False
    if str(detail.get("job") or "") != job:
        return False
    outcome = str(detail.get("outcome") or "")
    allowed = {"success", "partial"} if partial else {"success"}
    if outcome not in allowed:
        return False
    if numeric is None:
        return True
    field, minimum = numeric
    try:
        value = float(detail.get(field) or 0)
    except (TypeError, ValueError):
        return False
    return value > minimum


def outcome_of(result: Any, *, raised: bool) -> str:
    """Outcome a Job Finished event would have carried.

    A lease skip is published as skipped. A normal return stays success unless the
    handler set ``run_status``, which is the same rule as ``chain_outcome``.
    """
    if raised:
        return "failure"
    if isinstance(result, dict) and result.get("reason") == "lease held":
        return "skipped"
    if not isinstance(result, dict):
        return "success"
    reported = result.get("run_status")
    if reported == "partial":
        return "partial"
    if reported in {"failed", "failure"}:
        return "failure"
    return "success"


def finished_detail(job_id: str, result: Any, outcome: str) -> dict[str, Any]:
    detail: dict[str, Any] = {"job": job_id, "outcome": outcome}
    if not isinstance(result, dict):
        return detail
    for key in EVENT_FIELDS:
        if result.get(key) is not None:
            detail[key] = result[key]
    if "rows_written" not in detail and result.get("rows_stored") is not None:
        detail["rows_written"] = result["rows_stored"]
    return detail


def matching_jobs(detail: Mapping[str, Any]) -> list[str]:
    names = []
    for name, spec in job_map().items():
        if any(trigger_matches(trigger, detail) for trigger in spec.triggers):
            names.append(name)
    rest = sorted(name for name in names if name != STATUS_JOB)
    if STATUS_JOB in names:
        return [STATUS_JOB, *rest]
    return rest


def chain_jobs(detail: Mapping[str, Any], *, own_events: bool) -> tuple[list[str], list[str]]:
    """Jobs to run, and jobs skipped so AWS remains the only writer."""
    matched = matching_jobs(detail)
    if own_events:
        return matched, []
    skipped = [name for name in matched if name == EXTRACT_JOB]
    return [name for name in matched if name != EXTRACT_JOB], skipped


def job_finished_event(detail: Mapping[str, Any]) -> dict[str, Any]:
    return {"source": "invdash.jobs", "detail-type": "Job Finished", "detail": dict(detail)}


def ticker_added_event(ticker: str) -> dict[str, Any]:
    symbol = ticker.strip().upper()
    if not TICKER_RE.fullmatch(symbol):
        raise ValueError("ticker is empty or not a symbol")
    return {
        "source": "invdash.prefs",
        "detail-type": "TickerAdded",
        "detail": {"ticker": symbol},
    }


def walk(
    name: str,
    event: dict,
    invoke: Invoke,
    *,
    own_events: bool,
    stack: tuple[str, ...] = (),
    depth: int = 0,
) -> list[dict[str, Any]]:
    """Run ``name``, then the jobs its Job Finished detail would have started."""
    if depth > MAX_DEPTH or name in stack:
        return [{"job": name, "outcome": "skipped", "reason": "depth"}]
    raised = False
    error = ""
    try:
        result = invoke(name, event)
    except Exception as exc:  # noqa: BLE001 - keep the chain moving; store only the exception type
        result = None
        raised = True
        error = type(exc).__name__
    spec = job_map()[name]
    outcome = outcome_of(result, raised=raised)
    detail = finished_detail(spec.job_id, result, outcome)
    followed, skipped = ([], []) if name == STATUS_JOB else chain_jobs(detail, own_events=own_events)
    step: dict[str, Any] = {"job": name, "outcome": outcome, "followed": followed, "skipped": skipped}
    if error:
        step["error_type"] = error
    steps = [step]
    if name == STATUS_JOB:
        return steps
    child_event = job_finished_event(detail)
    for child in followed:
        steps.extend(
            walk(
                child,
                child_event,
                invoke,
                own_events=own_events,
                stack=(*stack, name),
                depth=depth + 1,
            )
        )
    return steps


def select_due(
    planned: Sequence[Mapping[str, Any]],
    now: datetime,
    done: set[str],
    *,
    grace: timedelta,
) -> list[dict[str, Any]]:
    """One-off ``at()`` rows whose time has arrived and not yet been run locally.

    Times more than ``grace`` in the past are left alone so a first run does not
    replay old release mornings. The caller records names; this does not delete
    AWS schedules.
    """
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    moment = now.astimezone(UTC)
    chosen: list[dict[str, Any]] = []
    for item in planned:
        name = str(item.get("Name") or "")
        expr = str(item.get("ScheduleExpression") or "")
        if not name or name in done or not expr.startswith("at(") or not expr.endswith(")"):
            continue
        stamp = expr.removeprefix("at(").removesuffix(")")
        when = datetime.fromisoformat(stamp).replace(tzinfo=UTC)
        if moment - grace <= when <= moment:
            chosen.append(dict(item))
    return chosen
