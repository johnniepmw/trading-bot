#!/usr/bin/env python3
"""Export adjusted daily price history for the strategy's backtest (Phase 1, step 8).

Owner-run, in Google Cloud Shell. Public market data only: no account data. The EODHD key is
asked for hidden (never on a command line or in shell history) and never printed or written.
Standard library only (Python 3.11+).

    python3 scripts/export_history.py --list      # each Yahoo symbol's date range; writes nothing
    python3 scripts/export_history.py             # export to ~/history-export (must be new or empty)
    gcloud storage cp -r ~/history-export gs://<your-private-bucket>/history-<date>   # never the repo

The export:
- reads the universe and symbols from research/universe.toml (a high-risk path);
- downloads daily bars and uses the adjusted (total-return) close, with the open adjusted by
  the same factor: from EODHD (the paid plan's full history) for every series with an EODHD
  symbol, from Yahoo Finance for the rest (the Vanguard fund under VAGP); drops today's
  partial bar and duplicate rows, and refuses implausible jumps; an open far from its close
  refuses a Yahoo series, while in an EODHD series the close stands in for it, as for a missing
  open (listed as `bad_opens`; over 1% of rows, or a close that jumped too, is a problem);
- for a series marked `dividends = "eodhd"` (IWDP), rebuilds the total return from EODHD's
  dividend list in the price's currency, where EODHD's own adjustment is wrong (one more call);
- checks each series' implied dividend yield, year by year, against whether it is marked
  distributing (Yahoo misses some London dividends or records them in the wrong unit);
- splices proxies (older funds on the same index) under a fund's history, scaled by the
  price ratio on their first common day;
- cross-checks every EODHD series against Yahoo's on daily returns over their common days,
  and their price levels on the last common day (pounds read as pence): too many
  disagreeing days, any single day more than 10% apart, too little coverage, too few days,
  a level gap or EODHD history starting over a year after Yahoo's (or a month after it and
  about a year before today: a free-plan key) refuses the export (--accept-problems
  overrides; the manifest records it). The series with no EODHD symbol is Yahoo's alone, and
  the manifest says so. It needs the paid plan; one EODHD call per series (30 with the
  proxies chosen 2026-12-05: 17 funds, 13 proxies). After the paid month, don't run it. A
  free-plan key is recognised on the first series (its history starts about a year ago, over
  a month after Yahoo's) and the export stops there, before spending more of the 20 daily
  calls prod shares; run it after a completed 07:15 prod run and never on
  a month end's action day (ADR-0018);
- writes the development and hold-out periods to separate folders with a manifest (sources,
  splices, checks, SHA-256 hashes), building it in a temporary folder that only becomes the
  output folder when everything succeeded. Nothing outside it is touched. (If the process
  is killed mid-run, a hidden `.history-export-*` folder may remain beside the output:
  delete it; it may hold hold-out data.)
Only the final step-8 run is given the hold-out folder (docs/strategies/trend-long-or-cash.md).

Since the experiment platform's step 0 (docs/exec-plans/active/2026-12-04-experiment-platform.md):
- the universe is a catalogue: `research` funds (Specs A and B) are exported beside the traded
  ones, and each fund may list `candidates`, symbols `--list` shows so the owner can choose
  proxies from first dates only; the export never fetches a candidate;
- a proxy may be priced in US dollars: it is converted to the fund's currency at the Bank of
  England's daily GBP/USD spot rate (series XUDLUSS, the latest rate on or before the day),
  then spliced at the first day both have, on or up to 7 days after the fund's first day;
- two daily series go to `dev/series/` and `holdout/series/`: GBP/USD (XUDLUSS, checked against
  Yahoo's GBPUSD=X on daily returns and the last common level) and Bank Rate (IUDBEDR, the
  official source, range-checked only). One Bank of England call each, no key.
"""

from __future__ import annotations

import argparse
import bisect
import csv
import getpass
import hashlib
import itertools
import json
import math
import re
import shutil
import sys
import tempfile
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
UNIVERSE = ROOT / "research" / "universe.toml"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?period1=0&period2={end}&interval=1d&events=div%2Csplit"
EODHD = "https://eodhd.com/api/eod/{symbol}?{query}"
EODHD_DIV = "https://eodhd.com/api/div/{symbol}?{query}"
EODHD_FROM = date(1990, 1, 1)  # full history: the paid plan returns each listing's whole life
BOE = (
    "https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp?csv.x=yes"
    "&Datefrom=01/Jan/1975&Dateto=now&SeriesCodes={code}&CSVF=TN&UsingCodes=Y&VPD=Y&VFD=N"
)
ALLOWED_HOSTS = frozenset({"query1.finance.yahoo.com", "eodhd.com", "www.bankofengland.co.uk"})
LONDON = ZoneInfo("Europe/London")
CURRENCIES = {"GBp": "GBX", "GBX": "GBX", "GBP": "GBP", "USD": "USD"}
TICKER = re.compile(r"^[A-Z0-9]{1,6}$")
SYMBOL = re.compile(r"^[A-Za-z0-9^=-]{1,12}(\.[A-Za-z]{1,3})?$")

RETURN_TOLERANCE = 0.02  # a day's return may differ by this much between sources
MAX_DISAGREEING_SHARE = 0.01  # more disagreeing days than this is a problem
HARD_DAY_LIMIT = 0.10  # any single day further apart than this is a problem (a missed split, a bad print)
MIN_COVERAGE = 0.90  # the second source must cover this share of the series' days in its window
MIN_CHECKED_DAYS = 200  # fewer compared days means the second source's window shrank
MAX_LEVEL_GAP = 0.02  # last common close: a bigger gap means different units or a wrong series
MAX_START_GAP_DAYS = 31  # EODHD starting later than Yahoo by more than this, and...
FREE_PLAN_DAYS = 400  # ...within this of today: a free-plan key (it returns about a year)
MAX_LATE_START_DAYS = 366  # EODHD starting later than Yahoo by more than this loses history: a problem
MAX_DAILY_RATIO = 10.0  # a 10x close-to-close move is a data error (pounds read as pence)
MAX_OPEN_CLOSE_GAP = 0.20  # opens and closes must be adjusted alike
MAX_SKIPPED_SHARE = 0.01  # more unusable rows than this is a problem
ACCUMULATING_MAX_YIELD = 0.005
DISTRIBUTING_YIELD = (0.0005, 0.10)
IRREGULAR = "irregular"  # pays dividends in some years only: the yearly check is skipped
MAX_SPLICE_GAP_DAYS = 7  # a US proxy may have no session on the fund's first (London) day
MAX_DIVIDEND_STEP = 0.05  # one payment over 5% of the close before it: a unit error
DIVIDEND_SOURCES = frozenset({"eodhd"})

Opener = Callable[[str], bytes]


class ExportError(Exception):
    pass


@dataclass(frozen=True)
class Source:
    yahoo: str
    eodhd: str | None  # the primary source when set (Yahoo cross-checks it); else Yahoo alone
    distributing: bool | str  # True, False or IRREGULAR
    # "eodhd": rebuild the total return from EODHD's dividend list, converted to the price's
    # currency, where EODHD's own adjustment is missing (IWDP: ~1/100 of its dividends). Only
    # for such series: on one whose adjustment is right it would count dividends twice.
    dividends: str | None = None


@dataclass(frozen=True)
class Fund:
    ticker: str
    role: str  # trade, benchmark or research (a Spec A or B fund; never traded by v1)
    primary: Source
    proxies: list[Source]
    candidates: list[Source] = field(default_factory=list)  # shown by --list only, never exported


@dataclass(frozen=True)
class RateSeries:
    """A daily Bank of England series, optionally checked against a Yahoo symbol."""

    name: str
    code: str
    unit: str
    bounds: tuple[float, float]  # every value must lie within these (inclusive)
    yahoo: str | None


SERIES = (
    RateSeries(
        "GBPUSD", "XUDLUSS", "US dollars per pound, Bank of England 4pm London spot", (0.5, 3.5), "GBPUSD=X"
    ),
    RateSeries(
        "BANKRATE", "IUDBEDR", "percent a year, Bank of England official Bank Rate", (0.0, 20.0), None
    ),
)


@dataclass(frozen=True)
class Bar:
    day: date
    open: float
    close: float


@dataclass
class Series:
    symbol: str
    currency: str
    bars: list[Bar] = field(default_factory=list)
    skipped: int = 0
    yield_: float = 0.0  # implied yearly dividend yield from the adjustment factor
    yearly: dict[int, float] = field(default_factory=dict)  # the same, year end to year end
    opens_filled: int = 0  # rows with no open, where the close stands in (EODHD only)
    bad_opens: list[date] = field(default_factory=list)  # opens far from their closes, replaced likewise


def without_query(url: str) -> str:
    """The URL without its query string, which carries EODHD's key: the only form ever shown."""
    parsed = urllib.parse.urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


def check_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        raise ExportError(f"refusing to fetch {without_query(url)}")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]  # noqa: PLR0913, PLR0917 - urllib's signature
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_URLOPENER = urllib.request.build_opener(_SafeRedirect)


def default_opener(url: str) -> bytes:
    check_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (history export)"})  # noqa: S310 - https, checked
    try:
        with _URLOPENER.open(request, timeout=30) as response:
            return bytes(response.read())
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        # urllib's error text never holds the URL; the query (the key) is never shown
        raise ExportError(f"fetching {without_query(url)} failed: {error}") from None


def _source(raw: dict[str, Any]) -> Source:
    eodhd = raw.get("eodhd")
    distributing = raw["distributing"]
    if not isinstance(distributing, bool) and distributing != IRREGULAR:
        raise ExportError(f"invalid distributing value in universe: {distributing!r}")
    dividends = raw.get("dividends")
    if dividends is not None and (dividends not in DIVIDEND_SOURCES or eodhd is None):
        raise ExportError(f"invalid dividends value in universe: {dividends!r} (needs an EODHD symbol)")
    source = Source(str(raw["yahoo"]), None if eodhd is None else str(eodhd), distributing, dividends)
    if not SYMBOL.fullmatch(source.yahoo) or (
        source.eodhd is not None and not SYMBOL.fullmatch(source.eodhd)
    ):
        raise ExportError(f"invalid symbol in universe: {source}")
    return source


def load_universe(path: Path = UNIVERSE) -> tuple[list[Fund], date]:
    try:
        raw = tomllib.loads(path.read_text())
        funds = [
            Fund(
                str(f["ticker"]),
                str(f["role"]),
                _source(f),
                [_source(p) for p in f["proxies"]],
                [_source(c) for c in f.get("candidates", [])],
            )
            for f in raw["fund"]
        ]
        hold_out = date.fromisoformat(raw["hold_out_start"])
    except (KeyError, TypeError, ValueError, tomllib.TOMLDecodeError) as error:
        raise ExportError(f"invalid universe file: {error!r}") from error
    for fund in funds:
        if not TICKER.fullmatch(fund.ticker) or fund.role not in {"trade", "benchmark", "research"}:
            raise ExportError(f"invalid ticker or role in universe: {fund.ticker!r} {fund.role!r}")
    return funds, hold_out


def _finite_positive(*values: object) -> bool:
    try:
        return all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in values)
    except OverflowError:  # an integer too big for a float: untrusted JSON
        return False


def fetch_yahoo(symbol: str, opener: Opener, today: date, *, check_opens: bool = True) -> Series:
    """Yahoo's adjusted daily bars. `check_opens=False` when Yahoo only cross-checks EODHD's
    closes: its opens are never used then, so a bad Yahoo open is no fault of the export."""
    url = YAHOO.format(symbol=urllib.parse.quote(symbol), end=int(datetime.now(UTC).timestamp()))
    try:
        result = json.loads(opener(url))["chart"]["result"][0]
        currency = CURRENCIES[result["meta"]["currency"]]
        quote, adjusted = result["indicators"]["quote"][0], result["indicators"]["adjclose"][0]["adjclose"]
        rows = list(zip(result["timestamp"], quote["open"], quote["close"], adjusted, strict=True))
    except (KeyError, IndexError, TypeError, ValueError, RecursionError) as error:
        raise ExportError(f"{symbol}: unexpected Yahoo response ({type(error).__name__})") from None
    by_day: dict[date, tuple[Bar, float]] = {}
    skipped = 0
    for stamp, open_, close, adj in rows:
        try:
            day = datetime.fromtimestamp(stamp, LONDON).date()
        except (TypeError, ValueError, OverflowError, OSError) as error:
            raise ExportError(f"{symbol}: bad timestamp {stamp!r}") from error
        if not _finite_positive(open_, close, adj) or day >= today:
            skipped += day < today  # today's partial bar isn't a fault
            continue
        factor = adj / close
        by_day[day] = (Bar(day, open_ * factor, adj), factor)  # a repeated day: the last row wins
    return _series(symbol, currency, by_day, skipped, check_opens=check_opens)


def _series(
    symbol: str,
    currency: str,
    by_day: dict[date, tuple[Bar, float]],
    skipped: int,
    *,
    check_opens: bool = True,
) -> Series:
    """Bars and implied dividend yields from each day's adjusted bar and adjustment factor."""
    if not by_day:
        raise ExportError(f"{symbol}: no usable bars")
    days = sorted(by_day)
    bars = [by_day[d][0] for d in days]
    _check_bars(symbol, bars, check_opens=check_opens)
    years = (days[-1] - days[0]).days / 365.25
    change = by_day[days[-1]][1] / by_day[days[0]][1]
    try:
        yield_ = change ** (1 / years) - 1 if years > 0 else 0.0
    except OverflowError as error:
        raise ExportError(f"{symbol}: adjustment factor out of range") from error
    year_end = {d.year: by_day[d][1] for d in days}  # days are sorted: the last day of each year wins
    yearly = {y: year_end[y] / year_end[y - 1] - 1 for y in sorted(year_end) if y - 1 in year_end}
    return Series(symbol, currency, bars, skipped, yield_, yearly)


def _check_bars(symbol: str, bars: list[Bar], *, check_opens: bool = True) -> None:
    for bar in bars:
        if check_opens and abs(bar.open / bar.close - 1) > MAX_OPEN_CLOSE_GAP:
            raise ExportError(f"{symbol} {bar.day}: open {bar.open:.4f} far from close {bar.close:.4f}")
    for before, after in itertools.pairwise(bars):
        ratio = after.close / before.close
        if ratio >= MAX_DAILY_RATIO or ratio <= 1 / MAX_DAILY_RATIO:
            raise ExportError(f"{symbol} {after.day}: implausible jump of {ratio:.2f}x")


def yield_problem(source: Source, series: Series) -> str | None:
    low, high = DISTRIBUTING_YIELD
    if source.distributing == IRREGULAR:  # some years pay nothing: only the overall cap applies
        too_high = series.yield_ > high
        return (
            f"{series.symbol}: marked irregular but its adjustment implies a {series.yield_:.2%} yearly yield"
            if too_high
            else None
        )
    if not source.distributing and series.yield_ > ACCUMULATING_MAX_YIELD:
        return f"{series.symbol}: marked accumulating but its adjustment implies a {series.yield_:.2%} yearly yield"
    if source.distributing and not low <= series.yield_ <= high:
        return f"{series.symbol}: marked distributing but its adjustment implies a {series.yield_:.2%} yearly yield"
    for year, value in series.yearly.items():
        if source.distributing and value < low:
            return f"{series.symbol}: marked distributing but shows no dividends in {year}"
        if not source.distributing and value > ACCUMULATING_MAX_YIELD:
            return (
                f"{series.symbol}: marked accumulating but shows a {value:.2%} dividend adjustment in {year}"
            )
    return None


def fetch_eodhd(symbol: str, key: str, opener: Opener, today: date, currency: str) -> Series:
    """EODHD's full daily history before today, adjusted like Yahoo's: total-return closes, opens
    scaled by the same factor. EODHD gives no currency, so the caller passes Yahoo's; the level
    check against Yahoo catches a unit mismatch."""
    query = urllib.parse.urlencode(
        {
            "from": EODHD_FROM.isoformat(),
            "to": (today - timedelta(days=1)).isoformat(),
            "period": "d",
            "fmt": "json",
            "api_token": key,
        }
    )
    body = opener(EODHD.format(symbol=urllib.parse.quote(symbol, safe=""), query=query))
    try:
        rows = [
            (date.fromisoformat(r["date"]), r["open"], r["close"], r["adjusted_close"])
            for r in json.loads(body)
        ]
    except (
        KeyError,
        TypeError,
        ValueError,
        RecursionError,
    ) as error:  # the error type only, never the body or key
        raise ExportError(f"{symbol}: unexpected EODHD response ({type(error).__name__})") from None
    by_day: dict[date, tuple[Bar, float]] = {}
    skipped = opens_filled = 0
    bad_opens: list[date] = []
    for day, open_, close, adj in rows:
        if day >= today:
            continue  # today's partial bar isn't a fault
        if any(isinstance(v, bool) for v in (open_, close, adj)) or not _finite_positive(close, adj):
            skipped += 1
            continue
        has_open = _finite_positive(open_)  # older LSE rows can lack an open: the close stands in
        opens_filled += not has_open
        factor = adj / close
        if has_open and abs(open_ * factor / adj - 1) > MAX_OPEN_CLOSE_GAP:  # as _check_bars measures
            bad_opens.append(day)  # or a wrong one: likewise
            has_open = False
        by_day[day] = (Bar(day, (open_ if has_open else close) * factor, adj), factor)
    if not by_day:
        raise ExportError(f"{symbol}: no EODHD data")
    series = _series(symbol, currency, by_day, skipped)
    series.opens_filled = opens_filled
    series.bad_opens = sorted(set(bad_opens))
    return series


def fetch_eodhd_dividends(
    symbol: str, key: str, opener: Opener, today: date
) -> list[tuple[date, float, str]]:
    """EODHD's dividends before today: (ex-date, amount per share, currency)."""
    query = urllib.parse.urlencode(
        {
            "from": EODHD_FROM.isoformat(),
            "to": (today - timedelta(days=1)).isoformat(),
            "fmt": "json",
            "api_token": key,
        }
    )
    body = opener(EODHD_DIV.format(symbol=urllib.parse.quote(symbol, safe=""), query=query))
    try:
        rows = [
            (date.fromisoformat(r["date"]), float(r["value"]), str(r["currency"])) for r in json.loads(body)
        ]
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as error:  # never the body or key
        raise ExportError(f"{symbol}: unexpected EODHD dividend response ({type(error).__name__})") from None
    rows = [r for r in rows if r[0] < today and r[1] != 0]  # a zero row pays nothing
    days = [r[0] for r in rows]
    if len(set(days)) != len(days):
        raise ExportError(
            f"{symbol}: EODHD lists two dividends on {min(d for d in days if days.count(d) > 1)}"
        )
    return sorted(rows)


def _applicable(series: Series, dividends: list[tuple[date, float, str]]) -> list[tuple[date, float, str]]:
    """Dividends with a close the day before inside the series (after its first day, up to its last)."""
    first, last = series.bars[0].day, series.bars[-1].day
    return [d for d in dividends if first < d[0] <= last]


def _in_price_currency(  # noqa: PLR0913 - one payment and what converting it needs
    series: Series,
    day: date,
    value: float,
    currency: str,
    *,
    fx: dict[date, float] | None,
    fx_days: list[date],
) -> float:
    if currency == "USD" and series.currency == "USD":
        return value
    if currency == "USD":
        if fx is None:
            raise ExportError(f"{series.symbol}: a dollar dividend on {day} needs GBP/USD rates")
        gbp = value / _usd_per_gbp(fx, fx_days, day, series.symbol)
    elif currency == "GBP":
        gbp = value
    elif currency in {"GBX", "GBp"}:
        gbp = value / 100
    else:
        raise ExportError(f"{series.symbol}: a dividend on {day} in an unknown currency {currency!r}")
    if series.currency == "GBX":
        return gbp * 100
    if series.currency == "GBP":
        return gbp
    raise ExportError(f"{series.symbol}: can't apply a {currency} dividend to a {series.currency} price")


def with_dividends(
    series: Series, dividends: list[tuple[date, float, str]], fx: dict[date, float] | None
) -> Series:
    """The series' total return rebuilt from a dividend list: every bar before an ex-date is
    scaled by (1 - amount / the close the day before), amounts converted to the price's
    currency (dollars at the Bank of England rate on or before the ex-date). Splits stay as
    the series already has them."""
    days = [b.day for b in series.bars]
    fx_days = sorted(fx) if fx else []
    scale = [1.0] * len(days)
    for day, value, currency in _applicable(series, dividends):
        at = bisect.bisect_left(days, day)
        before = series.bars[at - 1].close
        step = _in_price_currency(series, day, value, currency, fx=fx, fx_days=fx_days) / before
        if not (math.isfinite(step) and 0 < step <= MAX_DIVIDEND_STEP):
            raise ExportError(
                f"{series.symbol}: the dividend on {day} is {step:.1%} of the close the day before"
                " (a unit error?)"
            )
        for i in range(at):
            scale[i] *= 1 - step
    bars = [Bar(b.day, b.open * k, b.close * k) for b, k in zip(series.bars, scale, strict=True)]
    years = (days[-1] - days[0]).days / 365.25
    growth = (1 + series.yield_) ** years / scale[0] if years > 0 else 1.0
    year_end = {d.year: k for d, k in zip(days, scale, strict=True)}  # the last day of each year wins
    yearly = {
        y: (1 + series.yearly.get(y, 0.0)) * year_end[y] / year_end[y - 1] - 1
        for y in sorted(year_end)
        if y - 1 in year_end
    }
    rebuilt = Series(
        series.symbol,
        series.currency,
        bars,
        series.skipped,
        growth ** (1 / years) - 1 if years > 0 else 0.0,
        yearly,
    )
    rebuilt.opens_filled, rebuilt.bad_opens = series.opens_filled, series.bad_opens
    return rebuilt


def _usd_per_gbp(fx: dict[date, float], days: list[date], day: date, symbol: str) -> float:
    """The latest GBP/USD rate on or before the day (the Bank of England skips UK holidays);
    `days` is `fx`'s days, sorted."""
    at = bisect.bisect_right(days, day)
    if at == 0:
        raise ExportError(f"{symbol}: no GBP/USD rate on or before {day} to convert it to pounds")
    return fx[days[at - 1]]


def _in_currency(series: Series, currency: str, fx: dict[date, float] | None = None) -> list[Bar]:
    if series.currency == currency:
        return series.bars
    if series.currency == "USD" and currency in {"GBP", "GBX"}:
        if not fx:
            raise ExportError(f"{series.symbol}: priced in USD but no GBP/USD series was fetched")
        unit = 100.0 if currency == "GBX" else 1.0
        days = sorted(fx)
        out = []
        for b in series.bars:
            to_gbp = unit / _usd_per_gbp(fx, days, b.day, series.symbol)
            out.append(Bar(b.day, b.open * to_gbp, b.close * to_gbp))
        return out
    factor = {("GBP", "GBX"): 100.0, ("GBX", "GBP"): 0.01}.get((series.currency, currency))
    if factor is None:
        raise ExportError(f"{series.symbol}: can't convert {series.currency} to {currency}")
    return [Bar(b.day, b.open * factor, b.close * factor) for b in series.bars]


def splice(
    primary: Series, proxies: list[Series], fx: dict[date, float] | None = None
) -> tuple[list[Bar], list[dict[str, str]]]:
    """Proxies (oldest first) under the primary, newest first, each converted to the primary's
    currency and scaled at the first day both have (on or up to 7 days after the primary's first)."""
    bars, splices = list(primary.bars), []
    for proxy in reversed(proxies):
        start = bars[0].day
        proxy_bars = {b.day: b for b in _in_currency(proxy, primary.currency, fx)}
        by_day = {b.day: b for b in bars}
        common = [d for d in sorted(by_day) if d in proxy_bars and (d - start).days <= MAX_SPLICE_GAP_DAYS]
        if not common:
            raise ExportError(
                f"{proxy.symbol} has no bar on {start} or the {MAX_SPLICE_GAP_DAYS} days after it"
                f" to splice under {primary.symbol}"
            )
        at = common[0]
        ratio = by_day[at].close / proxy_bars[at].close
        earlier = [Bar(b.day, b.open * ratio, b.close * ratio) for b in proxy_bars.values() if b.day < start]
        bars = sorted(earlier, key=lambda b: b.day) + bars
        splices.append(
            {
                "proxy": proxy.symbol,
                "currency": proxy.currency,
                "until": start.isoformat(),
                "scaled_on": at.isoformat(),
                "ratio": f"{ratio:.6f}",
            }
        )
    return bars, splices


def fetch_boe(series: RateSeries, opener: Opener, today: date) -> dict[date, float]:
    """A Bank of England daily series (CSV: a DATE column, then the series code), before today."""
    body = opener(BOE.format(code=urllib.parse.quote(series.code)))
    try:
        rows = list(csv.reader(body.decode("utf-8-sig").splitlines()))
        rows = [r for r in rows if any(cell.strip() for cell in r)]
        if [c.strip().upper() for c in rows[0]] != ["DATE", series.code]:
            raise ValueError("unexpected header")
        values = {datetime.strptime(r[0].strip(), "%d %b %Y").date(): float(r[1]) for r in rows[1:]}
    except (IndexError, ValueError, UnicodeDecodeError) as error:
        raise ExportError(
            f"{series.code}: unexpected Bank of England response ({type(error).__name__})"
        ) from None
    values = {d: v for d, v in values.items() if d < today}
    low, high = series.bounds
    bad = [d for d, v in values.items() if not (math.isfinite(v) and low <= v <= high)]
    if bad:
        raise ExportError(f"{series.code}: value on {min(bad)} outside {low}..{high}")
    if not values:
        raise ExportError(f"{series.code}: no values")
    return dict(sorted(values.items()))


def compare(bars: list[Bar], second: dict[date, float]) -> dict[str, float]:
    """Daily returns on common days, within the second source's window: coverage, disagreeing days, worst gap."""
    first, last = min(second), max(second)
    bars = [b for b in bars if first <= b.day <= last]
    common = [b for b in bars if b.day in second]
    disagree = total = 0
    worst = 0.0
    for before, after in itertools.pairwise(common):
        gap = abs((after.close / before.close - 1) - (second[after.day] / second[before.day] - 1))
        total += 1
        disagree += gap > RETURN_TOLERANCE
        worst = max(worst, gap)
    coverage = total / (len(bars) - 1) if len(bars) > 1 else 0.0
    return {
        "common_days": total,
        "coverage": coverage,
        "disagreeing_days": disagree,
        "share": disagree / total if total else 1.0,
        "worst": worst,
    }


def check_problems(symbol: str, check: dict[str, float], against: str = "Yahoo") -> list[str]:
    problems = []
    if check["share"] > MAX_DISAGREEING_SHARE:
        problems.append(
            f"{symbol}: {check['disagreeing_days']:.0f} of {check['common_days']:.0f} days disagree with {against}"
        )
    if check["worst"] > HARD_DAY_LIMIT:
        problems.append(f"{symbol}: a single day differs from {against} by {check['worst']:.1%}")
    if check["coverage"] < MIN_COVERAGE:
        problems.append(f"{symbol}: {against} covers only {check['coverage']:.0%} of its days in its window")
    if check["common_days"] < MIN_CHECKED_DAYS:
        problems.append(f"{symbol}: only {check['common_days']:.0f} days compared with {against}")
    return problems


def _write(path: Path, bars: list[Bar], currency: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["date", "open", "close", "currency"])
        for b in bars:
            writer.writerow([b.day.isoformat(), f"{b.open:.6f}", f"{b.close:.6f}", currency])
    return hashlib.sha256(path.read_bytes()).hexdigest()


def list_symbols(
    funds: list[Fund], opener: Opener, today: date, series: tuple[RateSeries, ...] = ()
) -> list[str]:
    """Yahoo and the Bank of England only: it is for choosing proxies, and EODHD's daily calls
    are shared with prod. Each line says whether the symbol is the fund's own, a chosen proxy or
    a candidate."""
    lines = []
    for fund in funds:
        tagged = [
            *((p, "proxy") for p in fund.proxies),
            (fund.primary, f"own/{fund.role}"),
            *((c, "candidate") for c in fund.candidates),
        ]
        for source, tag in tagged:
            try:
                s = fetch_yahoo(source.yahoo, opener, today)
                lines.append(
                    f"{fund.ticker:5} {tag:15} {source.yahoo:12} {s.currency} {s.bars[0].day} .. {s.bars[-1].day}"
                    f" ({len(s.bars)} bars, {s.skipped} skipped, implied yield {s.yield_:.2%})"
                )
            except ExportError as error:
                lines.append(f"{fund.ticker:5} {tag:15} {source.yahoo:12} FAILED: {error}")
    for rate in series:
        try:
            values = fetch_boe(rate, opener, today)
            lines.append(f"{rate.name:8} BoE {rate.code} {min(values)} .. {max(values)} ({len(values)} days)")
        except ExportError as error:
            lines.append(f"{rate.name:8} BoE {rate.code} FAILED: {error}")
    return lines


def _write_values(path: Path, values: dict[date, float]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["date", "value"])
        for d, v in values.items():
            writer.writerow([d.isoformat(), f"{v:.6f}"])
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _export_series(
    rate: RateSeries, hold_out: date, folder: Path, opener: Opener, today: date
) -> tuple[dict[date, float], dict[str, Any], list[str]]:
    values = fetch_boe(rate, opener, today)
    problems: list[str] = []
    check: dict[str, Any] = {"cross_check": "none (the official source)"}
    if rate.yahoo is not None:
        yahoo = fetch_yahoo(rate.yahoo, opener, today, check_opens=False)  # closes only
        second = {b.day: b.close for b in yahoo.bars}
        bars = [Bar(d, v, v) for d, v in values.items()]
        check = compare(bars, second) | {
            "cross_check": f"Yahoo {rate.yahoo}",
            "yahoo_from": yahoo.bars[0].day.isoformat(),
        }
        problems += check_problems(rate.code, check)
        common = [b for b in bars if b.day in second]
        if common:
            last = common[-1]
            check["level_gap"] = abs(last.close / second[last.day] - 1)
            if check["level_gap"] > MAX_LEVEL_GAP:
                problems.append(
                    f"{rate.code}: on {last.day} its value is {check['level_gap']:.1%} from Yahoo's"
                )
    dev = {d: v for d, v in values.items() if d < hold_out}
    held = {d: v for d, v in values.items() if d >= hold_out}
    info = check | {
        "source": f"Bank of England {rate.code}",
        "unit": rate.unit,
        "first": min(values).isoformat(),
        "last": max(values).isoformat(),
        "dev_rows": len(dev),
        "hold_out_rows": len(held),
        "dev_sha256": _write_values(folder / "dev" / "series" / f"{rate.name}.csv", dev),
        "hold_out_sha256": _write_values(folder / "holdout" / "series" / f"{rate.name}.csv", held),
    }
    return values, info, problems


def _late_days(used: Series, yahoo: Series) -> int:
    """How many days after Yahoo's first day EODHD's history starts (negative: before it)."""
    return (used.bars[0].day - yahoo.bars[0].day).days


def _free_plan(used: Series, yahoo: Series, today: date) -> bool:
    """EODHD's history starts well after Yahoo's and about a year before today: an expired
    paid plan. A paid series may simply start a little later (VJPN.LSE: a month, in 2013)."""
    late = _late_days(used, yahoo) > MAX_START_GAP_DAYS
    return late and (today - used.bars[0].day).days <= FREE_PLAN_DAYS


def _cross_check(used: Series, yahoo: Series, today: date) -> tuple[dict[str, Any], list[str]]:
    """EODHD's series against Yahoo's: daily returns, the last common day's level, and where
    each history starts."""
    second = {b.day: b.close for b in yahoo.bars}
    check: dict[str, Any] = compare(used.bars, second) | {
        "used": f"EODHD {used.symbol}",
        "cross_check": f"Yahoo {yahoo.symbol}",
        "eodhd_from": used.bars[0].day.isoformat(),
        "yahoo_from": yahoo.bars[0].day.isoformat(),
    }
    problems = check_problems(used.symbol, check)
    common = [b for b in used.bars if b.day in second]
    if common:
        last = common[-1]
        check["level_gap"] = abs(last.close / second[last.day] - 1)
        if check["level_gap"] > MAX_LEVEL_GAP:
            problems.append(
                f"{used.symbol}: on {last.day} its close is {check['level_gap']:.1%} from Yahoo's"
                " (different units or a different series)"
            )
    if (yahoo.bars[0].day - used.bars[0].day).days > MAX_START_GAP_DAYS:
        problems.append(
            f"{used.symbol}: EODHD's history from {used.bars[0].day} to {yahoo.bars[0].day} has no"
            " Yahoo data to check it"
        )
    late = _late_days(used, yahoo)
    if _free_plan(used, yahoo, today):
        problems.append(
            f"{used.symbol}: EODHD starts {used.bars[0].day}, Yahoo {yahoo.bars[0].day}"
            " (a free-plan key returns only a year)"
        )
    elif late > MAX_LATE_START_DAYS:
        problems.append(
            f"{used.symbol}: EODHD starts {used.bars[0].day}, {late} days after Yahoo's {yahoo.bars[0].day}"
        )
    return check, problems


def _export_fund(  # noqa: PLR0913, PLR0917 - the export's inputs
    fund: Fund,
    hold_out: date,
    folder: Path,
    opener: Opener,
    today: date,
    eodhd_key: str,
    fx: dict[date, float] | None = None,
    *,
    accept_problems: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    problems: list[str] = []
    checks = {}
    series = []
    for source in [*fund.proxies, fund.primary]:
        yahoo = fetch_yahoo(source.yahoo, opener, today, check_opens=source.eodhd is None)
        check: dict[str, Any] = {"used": f"Yahoo {source.yahoo}", "cross_check": "none (Yahoo alone)"}
        s = yahoo
        if source.eodhd is not None:
            s = fetch_eodhd(source.eodhd, eodhd_key, opener, today, yahoo.currency)
            check, found = _cross_check(s, yahoo, today)
            problems += found
            free = _free_plan(s, yahoo, today)
            if (free or _late_days(s, yahoo) > MAX_LATE_START_DAYS) and not accept_problems:  # save calls
                why = "a free-plan key returns only a year" if free else "over a year of history missing"
                raise ExportError(  # stop before spending more of prod's daily calls on a lapsed key
                    f"{s.symbol}: EODHD starts {s.bars[0].day}, Yahoo {yahoo.bars[0].day} ({why}),"
                    " so the export stopped before any further EODHD call"
                )
            if source.dividends == "eodhd":  # after the cross-check, which compares prices
                paid = fetch_eodhd_dividends(source.eodhd, eodhd_key, opener, today)
                eodhd_yield = s.yield_  # EODHD's own adjustment, kept for comparison
                used = _applicable(s, paid)
                s = with_dividends(s, paid, fx)
                check["dividends"] = {
                    "source": "EODHD",
                    "count": len(used),
                    "currencies": sorted({c for _, _, c in used}),
                    "eodhd_implied_yield": eodhd_yield,
                }
        if (problem := yield_problem(source, s)) is not None:
            problems.append(problem)
        closes = {b.day: b.close for b in s.bars}
        days = sorted(closes)
        for day in s.bad_opens:  # the close stands in: unless it jumped too, which may be the bad print
            before = days.index(day) - 1
            if before >= 0 and abs(closes[day] / closes[days[before]] - 1) > MAX_OPEN_CLOSE_GAP:
                problems.append(
                    f"{s.symbol} {day}: open far from close, and the close is"
                    f" {closes[day] / closes[days[before]] - 1:+.0%} on the day before"
                )
        if len(s.bad_opens) > MAX_SKIPPED_SHARE * len(s.bars):
            problems.append(
                f"{s.symbol}: {len(s.bad_opens)} of {len(s.bars)} opens are far from their closes"
                " (the close stands in)"
            )
        if s.skipped > MAX_SKIPPED_SHARE * (len(s.bars) + s.skipped):
            problems.append(f"{s.symbol}: {s.skipped} of {len(s.bars) + s.skipped} rows skipped as unusable")
        checks[s.symbol] = check | {
            "skipped_rows": s.skipped,
            "opens_filled": s.opens_filled,
            "bad_opens": [d.isoformat() for d in s.bad_opens],
            "implied_yield": s.yield_,
            "yearly_yield": s.yearly,
        }
        series.append(s)
    primary = series[-1]
    if primary.currency not in {"GBP", "GBX"}:
        problems.append(
            f"{primary.symbol}: priced in {primary.currency}, not pounds or pence (not a GBP line)"
        )
    bars, splices = splice(primary, series[:-1], fx)
    dev = [b for b in bars if b.day < hold_out]
    held = [b for b in bars if b.day >= hold_out]
    info = {
        "role": fund.role,
        "currency": primary.currency,
        "sources": checks,
        "splices": splices,
        "first": bars[0].day.isoformat(),
        "last": bars[-1].day.isoformat(),
        "dev_rows": len(dev),
        "hold_out_rows": len(held),
        "dev_sha256": _write(folder / "dev" / f"{fund.ticker}.csv", dev, primary.currency),
        "hold_out_sha256": _write(folder / "holdout" / f"{fund.ticker}.csv", held, primary.currency),
    }
    return info, problems


def export(  # noqa: PLR0913 - the export's inputs
    funds: list[Fund],
    hold_out: date,
    out: Path,
    opener: Opener,
    today: date,
    *,
    eodhd_key: str,
    accept_problems: bool = False,
    series: tuple[RateSeries, ...] = (),
) -> dict[str, Any]:
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ExportError(f"{out} exists and is not empty: choose a new folder")
    out.parent.mkdir(parents=True, exist_ok=True)
    building = Path(tempfile.mkdtemp(prefix=f".{out.name}-", dir=out.parent))
    try:
        manifest: dict[str, Any] = {
            "created": datetime.now(UTC).isoformat(),
            "hold_out_start": hold_out.isoformat(),
            "accept_problems": accept_problems,
            "cross_check": (
                "each series with an EODHD symbol uses EODHD's adjusted prices, checked against"
                " Yahoo's over their common days (see each source's used and cross_check); EODHD"
                " years before Yahoo's first day (eodhd_from, yahoo_from) are unchecked, and a series"
                " starting up to a year after Yahoo's drops those days (its proxy covers them, if any); a series"
                " without one (the Vanguard fund under VAGP) is Yahoo's alone, unchecked; USD"
                " proxies are converted at the Bank of England's GBP/USD rate (series/GBPUSD.csv)"
            ),
            "funds": {},
            "series": {},
            "problems": [],
        }
        fx: dict[date, float] | None = None
        for rate in series:
            values, manifest["series"][rate.name], problems = _export_series(
                rate, hold_out, building, opener, today
            )
            manifest["problems"] += problems
            if rate.name == "GBPUSD":
                fx = values
        for fund in funds:
            manifest["funds"][fund.ticker], problems = _export_fund(
                fund, hold_out, building, opener, today, eodhd_key, fx, accept_problems=accept_problems
            )
            manifest["problems"] += problems
        if manifest["problems"] and not accept_problems:
            raise ExportError("data problems; nothing written:\n  " + "\n  ".join(manifest["problems"]))
        (building / "manifest.json").write_text(json.dumps(manifest, indent=2))
        if out.exists():
            out.rmdir()  # empty, checked above
        building.rename(out)
    finally:
        if building.exists():
            shutil.rmtree(building)  # only the folder this run created
    return manifest


def main(argv: list[str] | None = None, opener: Opener = default_opener) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--list", action="store_true", help="show each symbol's date range; write nothing")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path.home() / "history-export",
        help="a new or empty folder outside the repo",
    )
    parser.add_argument(
        "--accept-problems", action="store_true", help="write despite data problems (recorded)"
    )
    args = parser.parse_args(argv)
    today = datetime.now(LONDON).date()
    try:
        funds, hold_out = load_universe()
        if args.list:
            print("\n".join(list_symbols(funds, opener, today, SERIES)))
            return 0
        if args.out.resolve().is_relative_to(ROOT):
            raise ExportError(f"--out {args.out} is inside the repository: use a folder outside it")
        key = getpass.getpass("EODHD API key (hidden): ").strip()
        if not key or not key.isprintable() or " " in key:
            raise ExportError("EODHD key missing: paste it when asked (it isn't shown)")
        manifest = export(
            funds,
            hold_out,
            args.out,
            opener,
            today,
            eodhd_key=key,
            accept_problems=args.accept_problems,
            series=SERIES,
        )
    except (ExportError, OSError, EOFError) as error:  # EOFError: no terminal for the key prompt
        print(f"export failed: {error}", file=sys.stderr)
        return 1
    print(f"wrote {len(manifest['funds'])} funds and {len(manifest['series'])} series to {args.out}")
    print(f"upload with: gcloud storage cp -r {args.out} gs://<your-private-bucket>/history-{today}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
