"""Resumable five-year Yahoo daily-price history load (DS-05).

A scheduled run reads the watchlist (base tickers plus the capped prefs union) and
queues any symbol that has no checkpoint yet, then retrieves bounded batches from
newest to oldest until every queued ticker is complete. An explicit tickers list,
including the setup invoke, seeds only those symbols and does not scan. A completed
ticker is not requeued. EventBridge no longer starts this job on TickerAdded.

Each batch is upserted into the ticker's yearly partitions (lake.upsert_prices), so
retrying a request replaces the same rows instead of creating duplicates, and never
overwrites a daily_prices (DS-02) close for the same day.
"""

from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta

STATE_KEY = "curated/prices_daily/_backfill/state.json"
DEFAULT_YEARS = 5
DEFAULT_BATCH_DAYS = 90
DEFAULT_MAX_BATCHES = 5


def symbols_absent_from_state(state: dict, symbols: list[str]) -> list[str]:
    """Watchlist symbols with no checkpoint. In-progress and completed names stay put."""
    existing = state.get("tickers") if isinstance(state.get("tickers"), dict) else {}
    missing: list[str] = []
    for raw in symbols:
        ticker = str(raw).strip().upper()
        if ticker and ticker not in existing and ticker not in missing:
            missing.append(ticker)
    return missing


def tickers_from_event(event: dict) -> tuple[list[str], bool]:
    if event.get("detail-type") == "TickerAdded":
        ticker = str((event.get("detail") or {}).get("ticker", "")).strip().upper()
        return ([ticker] if ticker else []), False
    tickers = event.get("tickers", [])
    if not isinstance(tickers, list):
        raise ValueError("tickers must be a list")
    clean = list(dict.fromkeys(str(t).strip().upper() for t in tickers if str(t).strip()))
    return clean, bool(event.get("force"))


def years_ago(today: date, years: int = DEFAULT_YEARS) -> date:
    try:
        return today.replace(year=today.year - years)
    except ValueError:
        return today.replace(year=today.year - years, day=28)


def batch_bounds(cursor: date, earliest: date, batch_days: int = DEFAULT_BATCH_DAYS) -> tuple[date, date]:
    if batch_days < 1:
        raise ValueError("batch_days must be positive")
    end = cursor
    start = max(earliest, end - timedelta(days=batch_days))
    if start >= end:
        raise ValueError("cursor must be later than the historical start date")
    return start, end


def new_backfill_state(tickers: list[str], today: date, years: int = DEFAULT_YEARS) -> dict:
    earliest = years_ago(today, years)
    return {
        "version": 1,
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "years": years,
        "earliest_date": earliest.isoformat(),
        "next_index": 0,
        "tickers": {
            ticker: {
                "cursor": today.isoformat(),
                "earliest_date": earliest.isoformat(),
                "complete": False,
                "batches": 0,
                "rows_stored": 0,
            }
            for ticker in tickers
        },
    }


def earliest_for(state: dict, ticker: str) -> date:
    """Historical start for one ticker. Falls back to the checkpoint's original start."""
    progress = (state.get("tickers") or {}).get(ticker) or {}
    raw = progress.get("earliest_date") or state.get("earliest_date")
    if not raw:
        raise ValueError(f"{ticker} has no earliest_date")
    return date.fromisoformat(str(raw))


def _is_pending(progress: dict) -> bool:
    return not progress.get("complete") and not progress.get("invalid")


def _chart_error_message(payload: dict) -> str:
    chart = payload.get("chart") or {}
    error = chart.get("error") or {}
    return str(error.get("description") or error.get("message") or "").lower()


def _is_empty_historical_window(payload: dict) -> bool:
    chart = payload.get("chart") or {}
    result = chart.get("result") or []
    if result:
        return not (result[0].get("timestamp") or [])
    message = _chart_error_message(payload)
    return (
        "no data found" in message
        or "doesn't exist for startdate" in message
        or "does not exist for startdate" in message
    )


def chart_window_disposition(status_code: int, payload: dict) -> str:
    """Classify a Yahoo chart response as rows, no_data, invalid, or error.

    A 400 whose body says the start/end window has no data is the listing boundary
    (SPCX before it traded). A 404, including APPL's "No data found, symbol may be
    delisted", is an unknown symbol and must not stay pending.
    """
    message = _chart_error_message(payload)
    window_missing = "doesn't exist for startdate" in message or "does not exist for startdate" in message
    if window_missing:
        return "no_data"
    if status_code == 404 or "quote not found" in message or "invalid ticker" in message:
        return "invalid"
    if status_code == 200 and _is_empty_historical_window(payload):
        return "no_data"
    if status_code == 400 and "no data found" in message:
        return "no_data"
    if status_code == 200:
        return "rows"
    return "error"


def _queue_requested_tickers(state: dict, tickers: list[str], force: bool, today: date) -> None:
    if not tickers:
        return
    existing = state.setdefault("tickers", {})
    shared = state.get("earliest_date")
    for progress in existing.values():
        if isinstance(progress, dict) and shared and not progress.get("earliest_date"):
            progress["earliest_date"] = shared
    for ticker in tickers:
        if not ticker:
            continue
        if not force and ticker in existing:
            continue
        reset = new_backfill_state([ticker], today, int(state.get("years", DEFAULT_YEARS)))
        existing[ticker] = reset["tickers"][ticker]
    state["tickers"] = existing
    if "earliest_date" not in state:
        for progress in existing.values():
            if isinstance(progress, dict) and progress.get("earliest_date"):
                state["earliest_date"] = progress["earliest_date"]
                break
    state.setdefault("started_at", datetime.now(UTC).isoformat(timespec="seconds"))


def handler(event, context):  # pragma: no cover - thin AWS wrapper over collectors.yahoo
    import polars as pl
    from aws_lambda_powertools.metrics import MetricUnit

    from lake import LAKE_BUCKET, read_json, upsert_prices, write_json
    from observability import job_handler, logger, metrics, source_run

    @job_handler("BACKFILL")
    def run(event, context):
        bucket = LAKE_BUCKET
        if not bucket:
            raise RuntimeError("LAKE_BUCKET is not configured")

        today = datetime.now(UTC).date()
        years = int(os.getenv("BACKFILL_YEARS", str(DEFAULT_YEARS)))
        batch_days = int(os.getenv("BACKFILL_BATCH_DAYS", str(DEFAULT_BATCH_DAYS)))
        max_batches = int(os.getenv("BACKFILL_MAX_BATCHES", str(DEFAULT_MAX_BATCHES)))
        if years < 1 or batch_days < 1 or max_batches < 1:
            raise ValueError("BACKFILL_YEARS, BACKFILL_BATCH_DAYS and BACKFILL_MAX_BATCHES must be positive")

        state = read_json(STATE_KEY, bucket) or new_backfill_state([], today, years)
        if int(state.get("years", years)) != years and not event.get("force"):
            raise ValueError("BACKFILL_YEARS changed while a load is active; use force to start a new range")
        state["years"] = years
        tickers, force = tickers_from_event(event)
        if force:
            state = new_backfill_state([], today, years)
        elif event.get("source") == "schedule":
            from universe import watchlist_tickers

            discovered = symbols_absent_from_state(state, watchlist_tickers())
            tickers = list(dict.fromkeys([*tickers, *discovered]))
        _queue_requested_tickers(state, tickers, force, today)
        state["updated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
        write_json(state, STATE_KEY, bucket, cache_seconds=0)

        import httpx

        from collectors import yahoo
        from http_client import get_client, request_with_retry

        ticker_order = list(state.get("tickers", {}))
        if not ticker_order:
            return {"status": "idle", "batches": 0, "pending_tickers": [], "tickers_completed": 0}

        pending_before = [t for t in ticker_order if _is_pending(state["tickers"][t])]
        batches_done = 0
        stored_rows = 0
        tickers_completed = 0
        no_data_tickers: list[str] = []
        invalid_tickers: list[str] = []
        failed_tickers: list[str] = []
        rate_limited = False
        index = int(state.get("next_index", 0)) % len(ticker_order)

        with get_client() as http:
            while batches_done < max_batches and not rate_limited:
                pending = [t for t in ticker_order if _is_pending(state["tickers"][t])]
                if not pending:
                    break
                if set(pending) <= set(failed_tickers):
                    break
                ticker = ticker_order[index % len(ticker_order)]
                index = (index + 1) % len(ticker_order)
                progress = state["tickers"][ticker]
                if not _is_pending(progress) or ticker in failed_tickers:
                    continue

                earliest = earliest_for(state, ticker)
                cursor = date.fromisoformat(progress["cursor"])
                start, end = batch_bounds(cursor, earliest, batch_days)
                params = yahoo.chart_params(start=start, end=end)
                with source_run("DS-05") as record:
                    try:
                        response = request_with_retry(
                            http,
                            "GET",
                            yahoo.CHART_URL.format(ticker=ticker),
                            params=params,
                            retry_statuses=yahoo.CHART_RETRY_STATUSES,
                            return_statuses=yahoo.CHART_RETURN_STATUSES,
                        )
                    except httpx.HTTPStatusError as exc:
                        response = exc.response
                    if response.status_code == 429:
                        record["coverage"] = "rate_limited"
                        raise yahoo.YahooRateLimited("Yahoo returned HTTP 429; stopped until quota permits")
                    try:
                        payload = response.json()
                    except ValueError:
                        payload = {}
                    disposition = chart_window_disposition(response.status_code, payload)
                    # A symbol that already stored bars has a listing boundary, not an invalid name.
                    if disposition == "invalid" and int(progress.get("rows_stored") or 0) > 0:
                        disposition = "no_data"
                    if disposition == "error":
                        raise RuntimeError(f"Yahoo chart failed for {ticker} ({response.status_code})")
                    rows = [] if disposition != "rows" else yahoo.parse_chart(payload, ticker)
                    received = len((payload.get("chart", {}).get("result") or [{}])[0].get("timestamp") or [])
                    if rows:
                        frame = pl.DataFrame(rows).sort("date")
                        upsert_prices(frame, bucket)
                        record["rows"] = frame.height
                        stored_rows += frame.height

                    progress["batches"] = int(progress.get("batches", 0)) + 1
                    progress["rows_stored"] = int(progress.get("rows_stored", 0)) + len(rows)
                    progress["last_batch"] = {
                        "start": start.isoformat(),
                        "end_exclusive": end.isoformat(),
                        "rows_received": received,
                        "rows_processed": len(rows),
                        "rows_rejected": max(0, received - len(rows)),
                        "rows_stored": len(rows),
                    }
                    metrics.add_metric(name="BackfillDaysRequested", unit=MetricUnit.Count, value=(end - start).days)
                    metrics.add_metric(name="BackfillRowsReceived", unit=MetricUnit.Count, value=received)
                    metrics.add_metric(name="BackfillRowsProcessed", unit=MetricUnit.Count, value=len(rows))
                    metrics.add_metric(
                        name="BackfillRowsRejected", unit=MetricUnit.Count, value=max(0, received - len(rows))
                    )
                    logger.info(
                        "backfill_batch",
                        extra={
                            "ticker": ticker,
                            "requested_start": start.isoformat(),
                            "requested_end_exclusive": end.isoformat(),
                            "rows_received": received,
                            "rows_processed": len(rows),
                            "rows_rejected": max(0, received - len(rows)),
                            "rows_stored": len(rows),
                            "disposition": disposition,
                        },
                    )
                    if disposition == "invalid":
                        message = _chart_error_message(payload) or f"HTTP {response.status_code}"
                        progress["invalid"] = True
                        progress["invalid_reason"] = message[:300]
                        progress["complete"] = True
                        invalid_tickers.append(ticker)
                    elif disposition == "no_data":
                        progress["complete"] = True
                        progress["no_data_before"] = end.isoformat()
                        no_data_tickers.append(ticker)
                    else:
                        progress["cursor"] = start.isoformat()
                        if start <= earliest:
                            progress["complete"] = True
                            progress["cursor"] = earliest.isoformat()

                if record["outcome"] == "failure":
                    failed_tickers.append(ticker)
                    if record.get("error_type") == "YahooRateLimited":
                        rate_limited = True
                        break
                    continue

                if progress.get("complete") and not progress.get("invalid"):
                    tickers_completed += 1
                batches_done += 1
                state["next_index"] = index
                state["updated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
                write_json(state, STATE_KEY, bucket, cache_seconds=0)

        pending_after = [t for t in ticker_order if _is_pending(state["tickers"][t])]
        if rate_limited:
            state["status"] = "rate_limited"
        else:
            state["status"] = "running" if pending_after else "complete"
        state["completed_at"] = None if pending_after else datetime.now(UTC).isoformat(timespec="seconds")
        state["updated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
        write_json(state, STATE_KEY, bucket, cache_seconds=0)

        logger.info(
            "backfill_progress",
            extra={
                "status": state["status"],
                "batches_this_run": batches_done,
                "rows_stored_this_run": stored_rows,
                "tickers_pending": pending_after,
                "tickers_completed": tickers_completed,
                "no_data_tickers": no_data_tickers,
                "invalid_tickers": invalid_tickers,
                "failed_tickers": failed_tickers,
                "rate_limited": rate_limited,
                "tickers_pending_before": pending_before,
            },
        )
        return {
            "status": state["status"],
            "batches": batches_done,
            "rows_stored": stored_rows,
            "rows_written": stored_rows,
            "tickers_completed": tickers_completed,
            "pending_tickers": pending_after,
            "no_data_tickers": no_data_tickers,
            "invalid_tickers": invalid_tickers,
            "failed_tickers": failed_tickers,
            "rate_limited": rate_limited,
        }

    return run(event, context)
