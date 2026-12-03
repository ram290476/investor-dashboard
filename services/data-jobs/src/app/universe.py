"""Which tickers the collectors cover.

The universe is the union of every user's watchlist (DynamoDB user_prefs),
the base tickers, and the index ETF proxies, capped so free-tier limits hold.

Free-tier budget per extra ticker (one run each):
- Alpaca bars (H1): one multi-symbol call covers up to 100 symbols, so the cap barely matters.
- Finnhub company news (H2): one call per ticker per hour; 60 calls/min allows ~50 tickers per run.
- Massive daily close check (D4): one call per ticker at 5 calls/min, so 40 tickers take ~8 minutes.
- Alpha Vantage NEWS_SENTIMENT: 25 calls/day, schedule uses 16. Its `tickers` filter returns
  articles that mention ALL listed tickers, so each call covers one ticker. Sentiment therefore
  stays on the base tickers plus a small daily rotation (sentiment_plan below), not the union.
"""

from __future__ import annotations

import os
import re
from datetime import date

import boto3

BASE_TICKERS: tuple[str, ...] = ("TSLA", "SPCX")
INDEX_PROXIES: tuple[str, ...] = ("SPY", "DIA", "QQQ", "IWM", "XLY", "ITA", "SMH")
MAX_USER_TICKERS = int(os.getenv("MAX_USER_TICKERS", "25"))  # cap on the user-ticker union beyond the base list
PREFS_TABLE = os.getenv("PREFS_TABLE", "invdash-user-prefs")

SENTIMENT_CALLS_PER_DAY = 16  # stays under Alpha Vantage's 25/day with headroom for failover (DS-03)
SENTIMENT_ROTATION_SLOTS = 4  # calls per day given to user tickers beyond the base list


def _valid(symbol: str) -> bool:
    return 1 <= len(symbol) <= 10 and symbol.replace(".", "").replace("-", "").isalnum() and symbol.isupper()


def local_watchlist() -> list[str] | None:
    """Tickers for a Hybrido run, or None when local collect should use DynamoDB.

    LOCAL_COLLECT=1 and a non-empty WATCHLIST_TICKERS list (comma-separated) is the
    whole user-ticker input. Symbols are uppercased and validated. Base tickers are
    still added by collection_universe and watchlist_universe, the same as on Lambda.
    Unset WATCHLIST_TICKERS keeps the DynamoDB scan so a local run with prefs access
    still sees every watchlist ticker. The override is ignored unless LOCAL_COLLECT=1,
    so a stray env var on Lambda cannot replace the table.
    """
    if os.getenv("LOCAL_COLLECT") != "1":
        return None
    raw = os.getenv("WATCHLIST_TICKERS", "").strip()
    if not raw:
        return None
    symbols: list[str] = []
    for part in raw.split(","):
        sym = part.strip().upper()
        if _valid(sym) and sym not in symbols:
            symbols.append(sym)
    return symbols


def user_ticker_union(table_name: str = PREFS_TABLE, dynamodb=None) -> list[str]:
    """Scan only user_sub and tickers (the collector policy allows nothing else), most popular first."""
    override = local_watchlist()
    if override is not None:
        return override
    table = (dynamodb or boto3.resource("dynamodb")).Table(table_name)
    counts: dict[str, int] = {}
    kwargs = {"ProjectionExpression": "user_sub, tickers", "Select": "SPECIFIC_ATTRIBUTES"}
    while True:
        page = table.scan(**kwargs)
        for item in page.get("Items", []):
            for t in item.get("tickers", []) or []:
                sym = str(t).upper()
                if _valid(sym):
                    counts[sym] = counts.get(sym, 0) + 1
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    ranked = sorted(counts, key=lambda s: (-counts[s], s))
    return ranked


def collection_universe(user_tickers: list[str], cap: int = MAX_USER_TICKERS) -> dict[str, list[str]]:
    """Return {'equities': base + capped user tickers, 'etfs': index proxies, 'dropped': over the cap}.

    Index proxies stay in `etfs` and are not repeated as equities. Per-ticker links use
    watchlist_universe(), which keeps an ETF a user added.
    """
    extra = [t for t in user_tickers if t not in BASE_TICKERS and t not in INDEX_PROXIES]
    return {
        "equities": list(BASE_TICKERS) + extra[:cap],
        "etfs": list(INDEX_PROXIES),
        "dropped": extra[cap:],
    }


def watchlist_universe(user_tickers: list[str], cap: int = MAX_USER_TICKERS) -> dict[str, list[str] | str | None]:
    """Defaults plus every prefs ticker, including index ETFs a user added.

    The cap is MAX_USER_TICKERS beyond the defaults. Names past the cap are returned in
    `dropped` and reported as "over the ticker cap". An ETF on this list gets per-ticker
    links; it is never its own driver.
    """
    extras: list[str] = []
    for symbol in user_tickers:
        if symbol in BASE_TICKERS or symbol in extras or not _valid(symbol):
            continue
        extras.append(symbol)
    dropped = extras[cap:]
    return {
        "tickers": list(BASE_TICKERS) + extras[:cap],
        "dropped": dropped,
        "over_cap": "over the ticker cap" if dropped else None,
    }


def sentiment_plan(equities: list[str], day: date) -> list[str]:
    """Ticker for each of the day's sentiment calls, in run order (hourly 06:15-21:15 ET).

    Base tickers alternate in the remaining slots; SENTIMENT_ROTATION_SLOTS calls rotate
    through the other tickers so each is refreshed every few days.
    """
    others = [t for t in equities if t not in BASE_TICKERS]
    rotation: list[str] = []
    if others:
        start = (day.toordinal() * SENTIMENT_ROTATION_SLOTS) % len(others)
        rotation = [others[(start + i) % len(others)] for i in range(min(SENTIMENT_ROTATION_SLOTS, len(others)))]
    base_slots = SENTIMENT_CALLS_PER_DAY - len(rotation)
    plan = [BASE_TICKERS[i % len(BASE_TICKERS)] for i in range(base_slots)]
    # Spread rotation calls through the day instead of bunching them at the end.
    step = max(1, SENTIMENT_CALLS_PER_DAY // max(1, len(rotation)))
    for i, t in enumerate(rotation):
        plan.insert(min(len(plan), i * step + step // 2), t)
    return plan[:SENTIMENT_CALLS_PER_DAY]


_CORP_SUFFIXES = frozenset(
    {
        "inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "llc",
        "lp", "sa", "nv", "ag", "se", "holdings", "holding", "group", "class", "a", "b", "c", "the", "com",
    }
)


def short_company_name(name: str | None) -> str:
    """'NVIDIA CORP' -> 'Nvidia', 'Alphabet Inc.' -> 'Alphabet', 'Amazon.com, Inc.' -> 'Amazon'."""
    words = re.sub(r"[^A-Za-z0-9&' ]+", " ", str(name or "")).split()
    while words and words[-1].lower() in _CORP_SUFFIXES:
        words.pop()
    while words and words[0].lower() == "the":
        words.pop(0)
    return " ".join(word if not word.isupper() or len(word) <= 3 else word.title() for word in words)


def watchlist_names(tickers: list[str], read_json) -> dict[str, str | None]:
    """SEC entity name per ticker from serving/filings/<T>.json, the same name the dashboard shows."""
    names: dict[str, str | None] = {}
    for symbol in tickers:
        try:
            document = read_json(f"serving/filings/{symbol}.json") or {}
        except Exception:  # noqa: BLE001 - a missing or unreadable doc falls back to the ticker
            document = {}
        value = document.get("entity_name") if isinstance(document, dict) else None
        names[symbol] = str(value) if value else None
    return names


def watchlist_tickers() -> list[str]:
    """Base tickers plus every prefs ticker, capped at MAX_USER_TICKERS (the dashboard watchlist)."""
    return list(watchlist_universe(user_ticker_union()).get("tickers") or [])
