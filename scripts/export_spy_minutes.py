#!/usr/bin/env python3
"""Export SPY 1-minute and daily bars from Alpaca for Spec C (docs/strategies/spy-intraday-momentum.md).

Owner-run, in Google Cloud Shell. Public market data only: no account data. The Alpaca key pair
is asked for hidden (never echoed or in shell history), or read from APCA_API_KEY_ID and
APCA_API_SECRET_KEY if both are set; it is sent only in request headers to
data.alpaca.markets, and never printed or written. Standard library only (3.11+).

    python3 scripts/export_spy_minutes.py --check    # one small request: is the key accepted?
    python3 scripts/export_spy_minutes.py            # export to ~/spy-export (must be new or empty)
    gcloud storage cp -r ~/spy-export gs://<your-private-bucket>/spy-<date>   # never the repo

The export:
- asks Alpaca's market-data API (consolidated SIP feed; the free plan serves it once it is
  15 minutes old) for SPY's 1-minute bars from 2016-01-04 and its daily bars from 2015-12-01
  (so the first session has a previous close, if Alpaca's history reaches back that far; the
  manifest's dev/daily.csv `first` shows it), up to yesterday, all adjusted for splits and
  dividends (`adjustment=all`) in the same run, plus raw daily bars to show the adjustment;
- keeps every minute bar Alpaca returns, extended hours included, with UTC timestamps; the
  research harness converts to New York time and picks the regular session;
- refuses unusable data: non-finite or non-positive prices, a low above the open or close or
  a high below them, repeated or unsorted timestamps, a daily session with no minute bars, or
  a session whose last regular minute (15:59) closes more than 1% from the daily close; it
  records sessions with fewer 09:30-15:59 minutes than usual without refusing them (gaps; not
  a list of early closes, whose post-market minutes fill the clock: the harness skips early
  closes by the XNYS calendar);
- retries rate limits, server errors and dropped connections, waiting longer each time;
- splits by New York date into dev/ (before 2023-01-01) and holdout/ (from 2023-01-01), minute
  bars one gzipped CSV per year, with a manifest of SHA-256 hashes, built in a temporary folder
  that only becomes the output folder when everything succeeded. If the process is killed
  mid-run, a hidden `.spy-export-*` folder may remain beside the output: delete it, it may hold
  hold-out data.
Only Spec C's one hold-out look is given the holdout folder.
"""

from __future__ import annotations

import argparse
import csv
import functools
import getpass
import gzip
import hashlib
import http.client
import io
import itertools
import json
import math
import os
import shutil
import statistics
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
HOST = "data.alpaca.markets"
BARS = "https://data.alpaca.markets/v2/stocks/{symbol}/bars?{query}"
SYMBOL = "SPY"
NEW_YORK = ZoneInfo("America/New_York")
MINUTES_FROM = date(2016, 1, 4)  # Spec C's development start
DAILY_FROM = date(2015, 12, 1)  # a previous close for the first session
HOLD_OUT_START = date(2023, 1, 1)  # Spec C: hold-out from 2023-01-03, the first session of 2023
PAGE_LIMIT = 10_000
PAUSE_SECONDS = 0.35  # under the free plan's 200 requests a minute
RETRIES = 5
MAX_CLOSE_GAP = 0.01  # last regular minute's close vs the daily close
REGULAR_MINUTES = 390  # 09:30 to 15:59 inclusive
SHORT_SESSION = 380  # fewer regular minutes than this is recorded (early closes, gaps)
KEY_VARS = ("APCA_API_KEY_ID", "APCA_API_SECRET_KEY")

Opener = Callable[[str, Mapping[str, str]], bytes]


class ExportError(Exception):
    pass


class TransientError(ExportError):
    """A rate limit, a server error or a dropped connection: worth asking again."""


@dataclass(frozen=True, slots=True)
class Bar:
    t: datetime  # UTC; for daily bars, midnight New York of the session
    open: float
    high: float
    low: float
    close: float
    volume: float
    trades: float
    vwap: float

    @property
    def session(self) -> date:
        return self.t.astimezone(NEW_YORK).date()


def check_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != HOST:
        raise ExportError(f"refusing to fetch {parsed.scheme}://{parsed.netloc}{parsed.path}")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]  # noqa: PLR0913, PLR0917 - urllib's signature
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_URLOPENER = urllib.request.build_opener(_SafeRedirect)


def default_opener(url: str, headers: Mapping[str, str]) -> bytes:
    check_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": "spy-minute-export", **headers})  # noqa: S310 - https, checked
    try:
        with _URLOPENER.open(request, timeout=60) as response:
            return bytes(response.read())
    except urllib.error.HTTPError as error:
        if error.code == 429 or error.code >= 500:  # too many requests, server errors
            raise TransientError(f"Alpaca answered HTTP {error.code}") from None
        if error.code in {401, 403}:  # HTTP auth failures
            raise ExportError(
                f"Alpaca refused the key (HTTP {error.code}): check the Key ID and Secret"
            ) from None
        raise ExportError(f"Alpaca request failed: HTTP {error.code}") from None
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as error:
        # the key travels in headers, which no urllib or http.client error text includes
        raise TransientError(f"fetching from {HOST} failed: {type(error).__name__}") from None


def read_key(environ: Mapping[str, str], prompt: Callable[[str], str] | None = None) -> dict[str, str]:
    """The key pair from the environment if set, else asked for hidden (never echoed)."""
    ask = prompt or getpass.getpass
    labels = {KEY_VARS[0]: "Alpaca Key ID (hidden): ", KEY_VARS[1]: "Alpaca Secret Key (hidden): "}
    values = {name: (environ.get(name) or ask(labels[name])).strip() for name in KEY_VARS}
    missing = [name for name, value in values.items() if not value or not value.isprintable() or " " in value]
    if missing:
        raise ExportError(f"{', '.join(missing)} missing or malformed; values aren't shown")
    return {"APCA-API-KEY-ID": values[KEY_VARS[0]], "APCA-API-SECRET-KEY": values[KEY_VARS[1]]}


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("not a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("not finite")
    return number


def parse_bar(raw: Mapping[str, Any]) -> Bar:
    t = datetime.fromisoformat(str(raw["t"]).replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("timestamp without a zone")
    bar = Bar(
        t.astimezone(UTC),
        _number(raw["o"]),
        _number(raw["h"]),
        _number(raw["l"]),
        _number(raw["c"]),
        _number(raw.get("v", 0)),
        _number(raw.get("n", 0)),
        _number(raw.get("vw", 0)),
    )
    if min(bar.open, bar.high, bar.low, bar.close) <= 0:
        raise ValueError("non-positive price")
    if bar.low > min(bar.open, bar.close) or bar.high < max(bar.open, bar.close):
        raise ValueError("open or close outside the low-high range")
    return bar


def fetch_bars(  # noqa: PLR0913, PLR0917 - the request's inputs
    timeframe: str,
    start: date,
    end: date,
    adjustment: str,
    headers: Mapping[str, str],
    opener: Opener,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Bar]:
    """Every bar from start (inclusive) to end (exclusive), New York midnights, page by page."""
    bars: list[Bar] = []
    token: str | None = None
    while True:
        params = {
            "timeframe": timeframe,
            "start": datetime.combine(start, datetime.min.time(), NEW_YORK).isoformat(),
            "end": datetime.combine(end, datetime.min.time(), NEW_YORK).isoformat(),
            "adjustment": adjustment,
            "feed": "sip",
            "sort": "asc",
            "limit": str(PAGE_LIMIT),
        } | ({"page_token": token} if token else {})
        url = BARS.format(symbol=SYMBOL, query=urllib.parse.urlencode(params))
        body = _with_retries(functools.partial(opener, url, headers), sleep)
        try:
            page = json.loads(body)
            rows = page.get("bars") or []
            bars += [parse_bar(r) for r in rows]
            token = page.get("next_page_token")
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError, RecursionError) as error:
            raise ExportError(
                f"unexpected Alpaca response for {timeframe} bars ({type(error).__name__}: {error})"
            ) from None
        sleep(PAUSE_SECONDS)
        if not token:
            return bars


def _with_retries(fetch: Callable[[], bytes], sleep: Callable[[float], None]) -> bytes:
    last = TransientError("no attempt")
    for attempt in range(RETRIES):
        try:
            return fetch()
        except TransientError as error:
            last = error
            sleep(15.0 * (attempt + 1))
    raise ExportError(f"Alpaca still failing after {RETRIES} attempts ({last}): try again later")


def check_series(name: str, bars: list[Bar]) -> None:
    for before, after in itertools.pairwise(bars):
        if after.t <= before.t:
            raise ExportError(f"{name}: timestamps not strictly increasing at {after.t.isoformat()}")


def _regular(bar: Bar) -> bool:
    local = bar.t.astimezone(NEW_YORK)
    minutes = local.hour * 60 + local.minute
    return 9 * 60 + 30 <= minutes < 16 * 60


@dataclass
class Tally:
    """What the session checks need from the minute bars, kept as each year streams past."""

    counts: dict[date, int]  # regular-hours minute bars per session
    last: dict[date, Bar]  # each session's last regular-hours minute bar

    def add(self, minutes: list[Bar]) -> None:
        for bar in minutes:
            if _regular(bar):
                self.counts[bar.session] = self.counts.get(bar.session, 0) + 1
                self.last[bar.session] = bar


def session_checks(tally: Tally, daily: list[Bar]) -> tuple[dict[str, Any], list[str]]:
    """Per-session regular-hours minute counts, and each session's 15:59 close against its daily close."""
    problems = []
    short = {}
    for day in (d.session for d in daily if d.session >= MINUTES_FROM):
        if day not in tally.counts:
            problems.append(f"{day}: a daily bar but no regular-hours minute bars")
            continue
        if tally.counts[day] < SHORT_SESSION:
            short[day.isoformat()] = tally.counts[day]
    daily_close = {d.session: d.close for d in daily}
    for day, last in tally.last.items():
        local = last.t.astimezone(NEW_YORK)
        if (local.hour, local.minute) != (15, 59) or day not in daily_close:
            continue  # early closes end sooner; their check is the count above
        gap = abs(last.close / daily_close[day] - 1)
        if gap > MAX_CLOSE_GAP:
            problems.append(f"{day}: the 15:59 bar closes {gap:.2%} from the daily close")
    counts = list(tally.counts.values())
    summary = {
        "sessions_with_minutes": len(tally.counts),
        "regular_minutes_median": statistics.median(counts) if counts else 0,
        "regular_minutes_full_session": REGULAR_MINUTES,
        "short_sessions": short,
    }
    return summary, problems


HEADER = ["t_utc", "open", "high", "low", "close", "volume", "trades", "vwap"]


def _row(b: Bar) -> list[str]:
    return [
        b.t.strftime("%Y-%m-%dT%H:%M:%SZ"),
        f"{b.open:.6f}",
        f"{b.high:.6f}",
        f"{b.low:.6f}",
        f"{b.close:.6f}",
        f"{b.volume:.0f}",
        f"{b.trades:.0f}",
        f"{b.vwap:.6f}",
    ]


def _write(path: Path, bars: list[Bar], *, compress: bool) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as raw:
        # streamed, a row at a time; mtime=0 so the same data always hashes the same
        packed = gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) if compress else raw
        with io.TextIOWrapper(packed, newline="") as text:
            writer = csv.writer(text, lineterminator="\n")
            writer.writerow(HEADER)
            writer.writerows(_row(b) for b in bars)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_pools(folder: Path, name: str, bars: list[Bar], *, by_year: bool) -> dict[str, Any]:
    files = {}
    pools = {
        "dev": [b for b in bars if b.session < HOLD_OUT_START],
        "holdout": [b for b in bars if b.session >= HOLD_OUT_START],
    }
    for pool, pooled in pools.items():
        groups: dict[str, list[Bar]] = {}
        for bar in pooled:
            key = f"{name}-{bar.session.year}.csv.gz" if by_year else f"{name}.csv"
            groups.setdefault(key, []).append(bar)
        for file, group in sorted(groups.items()):
            files[f"{pool}/{file}"] = {
                "rows": len(group),
                "first": group[0].t.isoformat(),
                "last": group[-1].t.isoformat(),
                "sha256": _write(folder / pool / file, group, compress=by_year),
            }
    return files


def export(  # noqa: PLR0913 - the export's inputs
    out: Path,
    headers: Mapping[str, str],
    opener: Opener,
    today: date,
    *,
    accept_problems: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ExportError(f"{out} exists and is not empty: choose a new folder")
    out.parent.mkdir(parents=True, exist_ok=True)
    building = Path(tempfile.mkdtemp(prefix=f".{out.name}-", dir=out.parent))
    try:
        daily = fetch_bars("1Day", DAILY_FROM, today, "all", headers, opener, sleep)
        raw_daily = fetch_bars("1Day", DAILY_FROM, today, "raw", headers, opener, sleep)
        files: dict[str, Any] = {}
        tally = Tally({}, {})
        previous: list[Bar] = []
        for year in range(MINUTES_FROM.year, today.year + 1):  # a year at a time: bounded memory
            start, end = max(MINUTES_FROM, date(year, 1, 1)), min(today, date(year + 1, 1, 1))
            minutes = fetch_bars("1Min", start, end, "all", headers, opener, sleep)
            check_series(f"minute {year}", previous[-1:] + minutes)
            tally.add(minutes)
            files |= _write_pools(building, "minute", minutes, by_year=True)
            previous = minutes or previous
            print(f"  {year}: {len(minutes)} minute bars", file=sys.stderr)
        for name, bars in (("daily", daily), ("daily raw", raw_daily), ("minute", previous)):
            if not bars:
                raise ExportError(f"Alpaca returned no {name} bars")
            check_series(name, bars)
        summary, problems = session_checks(tally, daily)
        if problems and not accept_problems:
            raise ExportError("data problems; nothing written:\n  " + "\n  ".join(problems[:50]))
        files |= _write_pools(building, "daily", daily, by_year=False)
        files |= _write_pools(building, "daily-raw", raw_daily, by_year=False)
        manifest: dict[str, Any] = {
            "created": datetime.now(UTC).isoformat(),
            "source": f"Alpaca market data v2, {SYMBOL}, feed=sip; minute and daily bars adjustment=all, daily also raw",
            "spec": "docs/strategies/spy-intraday-momentum.md",
            "minutes_from": MINUTES_FROM.isoformat(),
            "daily_from": DAILY_FROM.isoformat(),
            "up_to_before": today.isoformat(),
            "hold_out_start": HOLD_OUT_START.isoformat(),
            "split": "by New York session date; timestamps are UTC",
            "accept_problems": accept_problems,
            "checks": summary,
            "problems": problems,
            "files": files,
        }
        (building / "manifest.json").write_text(json.dumps(manifest, indent=2))
        if out.exists():
            out.rmdir()  # empty, checked above
        building.rename(out)
    finally:
        if building.exists():
            shutil.rmtree(building)  # only the folder this run created
    return manifest


def main(
    argv: list[str] | None = None,
    opener: Opener = default_opener,
    environ: Mapping[str, str] = os.environ,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="one small request to confirm the key; write nothing"
    )
    parser.add_argument(
        "--out", type=Path, default=Path.home() / "spy-export", help="a new or empty folder outside the repo"
    )
    parser.add_argument(
        "--accept-problems", action="store_true", help="write despite data problems (recorded)"
    )
    args = parser.parse_args(argv)
    today = datetime.now(NEW_YORK).date()
    try:
        headers = read_key(environ)
        if args.check:
            bars = fetch_bars("1Day", date(2016, 1, 4), date(2016, 1, 9), "all", headers, opener)
            print(f"key accepted: {len(bars)} SPY daily bars for 2016-01-04..08 (expect 5)")
            return 0
        if args.out.resolve().is_relative_to(ROOT):
            raise ExportError(f"--out {args.out} is inside the repository: use a folder outside it")
        manifest = export(args.out, headers, opener, today, accept_problems=args.accept_problems)
    except (ExportError, OSError, EOFError) as error:  # EOFError: no terminal for the key prompt
        print(f"export failed: {error}", file=sys.stderr)
        return 1
    print(f"wrote {len(manifest['files'])} files to {args.out}")
    print(f"upload with: gcloud storage cp -r {args.out} gs://<your-private-bucket>/spy-{today}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
