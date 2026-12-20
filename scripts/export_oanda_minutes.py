#!/usr/bin/env python3
"""Export EUR/USD 1-minute bid and ask candles from OANDA for Spec D (docs/strategies/eurusd-time-of-day.md).

Owner-run, in Google Cloud Shell. Public market data only: no account data. The token of a free
OANDA practice (demo) account is asked for at a hidden prompt (never echoed or in shell
history), sent only in the Authorization header to api-fxpractice.oanda.com, and never printed
or written. Only the candles endpoint is called: nothing here can see or touch an account, and
the practice host can't reach a live one. Standard library only (Python 3.11+).

    python3 scripts/export_oanda_minutes.py --check   # is the token accepted? where does history start?
    python3 scripts/export_oanda_minutes.py           # export to ~/eurusd-export (must be new or empty)
    gcloud storage cp -r ~/eurusd-export gs://<your-private-bucket>/eurusd-<date>   # never the repo

The export:
- asks OANDA's v20 candles endpoint for EUR_USD, granularity M1, price BA (bid and ask), one
  UTC day a request, from 2008-01-01 to yesterday: about 6,900 requests. Each settled day's
  response is kept, gzipped, in a cache folder (default ~/oanda-cache) once it has parsed, so
  an interrupted run resumes where it stopped; a weekday without minutes and the newest two
  days are asked for again.
  Delete the cache after the export: it holds hold-out data, unsplit;
- retries rate limits, server errors and dropped connections, waiting longer each time;
- prints progress: first how many days the cache already holds (a resumed run should show the
  days it got before), then a line a month with the days done, how many came from the cache and
  how many were downloaded, the time so far and an estimate of the time left;
- refuses unusable data: a response that isn't EUR_USD M1 candles, an incomplete candle, a
  time off the minute, before its day or out of order, a price outside 0.5..2.5 or with more
  than 5 decimals, or a low above the open or close or a high below them. A candle at or after
  the next midnight is left to the next day's request;
- keeps every minute OANDA returns; OANDA leaves out minutes without a tick, so a missing
  minute means no quote. It counts minutes whose bid close is above the ask close, and
  weekdays (25 December and 1 January aside) without a single minute. More than 0.1% crossed
  minutes, or more than 2% of weekdays without minutes (as when history starts after 2008),
  refuses the export (--accept-problems overrides; the manifest records it);
- writes the minutes by UTC year to dev/ (before 2023) and holdout/ (from 2023) as gzipped CSV,
  with UTC timestamps and prices in US dollars per euro, plus a manifest of SHA-256 hashes,
  built in a temporary folder that only becomes the output folder when everything succeeded.
  If the process is killed mid-run, a hidden `.eurusd-export-*` folder may remain beside the
  output: delete it, it may hold hold-out data.
Only Spec D's one hold-out look is given the holdout folder.
"""

from __future__ import annotations

import argparse
import csv
import getpass
import gzip
import hashlib
import http.client
import io
import itertools
import json
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, DecimalException
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
HOST = "api-fxpractice.oanda.com"  # practice (demo) only: never the live api-fxtrade host
PATH = "/v3/instruments/EUR_USD/candles"  # the only endpoint: price candles, no account
CANDLES = f"https://{HOST}{PATH}?{{query}}"
FROM = date(2008, 1, 1)  # Spec D's development starts 2008-01-02
HOLD_OUT_START = date(2023, 1, 1)  # Spec D: hold-out from 2023-01-02
POINT = 100_000  # EUR/USD is quoted to 0.00001
PRICE_RANGE = (0.5, 2.5)
MAX_PRICE_CHARS = 12  # "1.23456" is 7: no long string reaches Decimal's rounding
MAX_CROSSED_SHARE = 0.001
MAX_EMPTY_WEEKDAY_SHARE = 0.02
CLOSED_DAYS = {(12, 25), (1, 1)}  # the FX market's two closed weekdays
SATURDAY = 5
MAX_BODY = 4 << 20  # a whole day of M1 bid and ask candles is about 300 KB
SETTLING_DAYS = 2  # the newest days are asked for again, never cached
PAUSE_SECONDS = 0.5  # under OANDA's 2 new connections a second (each request opens one)
RETRIES = 5
ESTIMATED_SECONDS_A_DAY = 0.8  # the pause plus a request, before the run has measured its own

Opener = Callable[[str, Mapping[str, str]], bytes]


class ExportError(Exception):
    pass


class TransientError(ExportError):
    """A rate limit, a server error or a dropped connection: worth asking again."""


Prices = tuple[int, int, int, int]  # open, high, low, close, in points


@dataclass(frozen=True, slots=True)
class Candle:
    t: datetime  # UTC, the minute's start
    bid: Prices
    ask: Prices
    volume: int


def check_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.netloc != HOST or parsed.path != PATH:
        raise ExportError(f"refusing to fetch {parsed.scheme}://{parsed.netloc}{parsed.path}")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]  # noqa: PLR0913, PLR0917 - urllib's signature
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_URLOPENER = urllib.request.build_opener(_SafeRedirect)


def default_opener(url: str, headers: Mapping[str, str]) -> bytes:
    check_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": "eurusd-minute-export", **headers})  # noqa: S310 - https, checked
    try:
        with _URLOPENER.open(request, timeout=60) as response:
            body = bytes(response.read(MAX_BODY + 1))
    except urllib.error.HTTPError as error:
        if error.code == 429 or error.code >= 500:  # too many requests, server errors
            raise TransientError(f"OANDA answered HTTP {error.code}") from None
        if error.code in {401, 403}:  # HTTP auth failures
            raise ExportError(
                f"OANDA refused the token (HTTP {error.code}): use a practice account's token"
            ) from None
        raise ExportError(f"OANDA request failed: HTTP {error.code}") from None
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as error:
        # the token travels in a header, which no urllib or http.client error text includes
        raise TransientError(f"fetching from {HOST} failed: {type(error).__name__}") from None
    if len(body) > MAX_BODY:
        raise ExportError(f"an OANDA response over {MAX_BODY} bytes")
    return body


def read_token(prompt: Callable[[str], str] | None = None) -> dict[str, str]:
    """The practice token, asked for hidden (never echoed), as request headers."""
    token = (prompt or getpass.getpass)("OANDA practice API token (hidden): ").strip()
    if not token or not token.isascii() or not token.isprintable() or " " in token:
        raise ExportError("the token is missing or malformed; it isn't shown")
    return {"Authorization": f"Bearer {token}", "Accept-Datetime-Format": "RFC3339"}


def _stamp(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def day_url(day: date) -> str:
    query = {
        "price": "BA",
        "granularity": "M1",
        "from": _stamp(_midnight(day)),
        "to": _stamp(_midnight(day + timedelta(days=1))),
    }
    return CANDLES.format(query=urllib.parse.urlencode(query))


def first_url(start: date) -> str:
    query = {"price": "BA", "granularity": "M1", "from": _stamp(_midnight(start)), "count": "1"}
    return CANDLES.format(query=urllib.parse.urlencode(query))


def closed(day: date) -> bool:
    return day.weekday() >= SATURDAY or (day.month, day.day) in CLOSED_DAYS


def _points(value: object) -> int:
    if not isinstance(value, str) or len(value) > MAX_PRICE_CHARS:
        raise TypeError("a price that isn't a short string")
    points = Decimal(value) * POINT
    if not points.is_finite() or points != points.to_integral_value():
        raise ValueError(f"a price {value!r} not in whole 0.00001s")
    return int(points)


def _time(value: object) -> datetime:
    """OANDA's RFC3339 time, e.g. 2020-01-02T00:00:00.000000000Z (nanoseconds, always UTC)."""
    text = str(value)
    if not text.endswith("Z"):
        raise ValueError(f"a time {text!r} not in UTC")
    whole, _, fraction = text[:-1].partition(".")
    t = datetime.fromisoformat(whole)
    if t.tzinfo is not None or fraction.strip("0") or t.second or t.microsecond:
        raise ValueError(f"a candle at {text}, not on a minute")
    return t.replace(tzinfo=UTC)


def _volume(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("a volume that isn't a whole number")
    return value


def _prices(raw: Mapping[str, Any]) -> Prices:
    return (_points(raw["o"]), _points(raw["h"]), _points(raw["l"]), _points(raw["c"]))


def parse_candles(body: bytes) -> list[Candle]:
    """Every candle of an OANDA EUR_USD M1 bid-and-ask response, checked one by one."""
    try:
        data = json.loads(body)
        if data["instrument"] != "EUR_USD" or data["granularity"] != "M1":
            raise ValueError("not EUR_USD M1")
        candles = []
        for raw in data["candles"]:
            t = _time(raw["time"])
            candle = Candle(t, _prices(raw["bid"]), _prices(raw["ask"]), _volume(raw["volume"]))
            if raw["complete"] is not True:
                raise ValueError(f"an incomplete candle at {_stamp(t)}")
            candles.append(candle)
    except (ValueError, KeyError, TypeError, DecimalException, OverflowError, RecursionError) as error:
        raise ExportError(f"unexpected OANDA response: {error}") from None
    low, high = (int(p * POINT) for p in PRICE_RANGE)
    for c in candles:
        if c.volume < 0:
            raise ExportError(f"unexpected OANDA response: a negative volume at {_stamp(c.t)}")
        for side in (c.bid, c.ask):
            o, h, lo, cl = side
            if not all(low <= p <= high for p in side):
                raise ExportError(f"a price outside {PRICE_RANGE} at {_stamp(c.t)}")
            if lo > min(o, cl) or h < max(o, cl):
                raise ExportError(f"open or close outside the low-high range at {_stamp(c.t)}")
    for before, after in itertools.pairwise(candles):
        if after.t <= before.t:
            raise ExportError(f"candles out of order at {_stamp(after.t)}")
    return candles


def day_candles(day: date, body: bytes) -> list[Candle]:
    """The day's candles: none before its midnight; one at or after the next midnight is the next day's."""
    start, end = _midnight(day), _midnight(day + timedelta(days=1))
    candles = parse_candles(body)
    if candles and candles[0].t < start:
        raise ExportError(f"{day}: a candle at {_stamp(candles[0].t)}, before the day asked for")
    return [c for c in candles if c.t < end]


def cache_path(cache: Path, day: date) -> Path:
    return cache / f"{day.isoformat()}.json.gz"


def fetch_day(  # noqa: PLR0913, PLR0917 - the request's inputs
    day: date,
    headers: Mapping[str, str],
    opener: Opener,
    cache: Path,
    today: date,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Candle]:
    """The day's candles, from the cache if an earlier run got them. Only a settled day that
    parsed is cached, and a weekday only if it has minutes: a weekday without any and the
    newest two days are asked for again by a resumed run."""
    path = cache_path(cache, day)
    if path.exists():
        return day_candles(day, gzip.decompress(path.read_bytes()))
    for attempt in range(RETRIES):
        try:
            body = opener(day_url(day), headers)
            break
        except TransientError:
            if attempt == RETRIES - 1:
                raise
            sleep(10.0 * (attempt + 1))
    sleep(PAUSE_SECONDS)
    candles = day_candles(day, body)  # before caching: a bad body never reaches the cache
    if (today - day).days > SETTLING_DAYS and (candles or closed(day)):
        partial = path.with_suffix(".part")
        partial.write_bytes(gzip.compress(body, mtime=0))
        partial.rename(path)  # whole files only: a killed run never leaves half a file in the cache
    return candles


HEADER = [
    "t_utc",
    "bid_open",
    "bid_high",
    "bid_low",
    "bid_close",
    "ask_open",
    "ask_high",
    "ask_low",
    "ask_close",
    "volume",
]


def _price(points: int) -> str:
    return f"{points / POINT:.5f}"


@dataclass
class Tally:
    minutes: int = 0
    crossed: int = 0  # bid close above ask close
    weekdays: int = 0
    empty_weekdays: list[str] = field(default_factory=list)  # no minute at all


def day_rows(day: date, candles: list[Candle], tally: Tally) -> list[list[str]]:
    tally.minutes += len(candles)
    tally.crossed += sum(c.bid[3] > c.ask[3] for c in candles)
    if not closed(day):
        tally.weekdays += 1
        if not candles:
            tally.empty_weekdays.append(day.isoformat())
    return [[_stamp(c.t), *map(_price, c.bid), *map(_price, c.ask), str(c.volume)] for c in candles]


def problems_of(tally: Tally) -> list[str]:
    problems = []
    if tally.minutes and tally.crossed / tally.minutes > MAX_CROSSED_SHARE:
        problems.append(f"{tally.crossed} of {tally.minutes} minutes have the bid close above the ask close")
    empty = tally.empty_weekdays
    if tally.weekdays and len(empty) / tally.weekdays > MAX_EMPTY_WEEKDAY_SHARE:
        problems.append(f"{len(empty)} of {tally.weekdays} weekdays have no minutes (first {empty[:5]})")
    if not tally.minutes:
        problems.append("no minutes at all")
    return problems


def _duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    return f"{minutes // 60}h {minutes % 60:02d}m" if minutes >= 60 else f"{minutes}m"


@dataclass
class Progress:
    """Progress lines on stderr: how much the cache already holds, then one line a month."""

    total: int
    cached: int  # days already in the cache when the run started
    clock: Callable[[], float]
    started: float = 0.0
    done: int = 0
    from_cache: int = 0  # this month
    downloaded: int = 0  # this month
    downloaded_all: int = 0
    first_download: float | None = None  # the rate is timed from here: reading the cache is quicker

    def start(self, first: date, last: date, cache: Path) -> None:
        self.started = self.clock()
        to_fetch = self.total - self.cached
        resume = f"resuming: {self.cached} already in {cache}" if self.cached else f"nothing yet in {cache}"
        _say(
            f"{self.total} days to read, {first} to {last}; {resume}; {to_fetch} to download "
            f"(about {_duration(to_fetch * ESTIMATED_SECONDS_A_DAY)})"
        )

    def day(self, *, cached: bool) -> None:
        if not cached and self.first_download is None:
            self.first_download = self.clock()
        self.done += 1
        self.from_cache += cached
        self.downloaded += not cached

    def month(self, month: date) -> None:
        self.downloaded_all += self.downloaded
        elapsed = self.clock() - self.started
        left = self.total - self.cached - self.downloaded_all  # downloads still to come
        rate = ESTIMATED_SECONDS_A_DAY
        if self.first_download is not None and self.downloaded_all:
            rate = (self.clock() - self.first_download) / self.downloaded_all
        _say(
            f"  {month:%Y-%m}: {self.done} of {self.total} days ({self.done * 100 // self.total}%); "
            f"this month {self.from_cache} from the cache, {self.downloaded} downloaded; "
            f"{_duration(elapsed)} so far, about {_duration(max(left, 0) * rate)} left"
        )
        self.from_cache = self.downloaded = 0


def _say(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def export(  # noqa: PLR0913 - the export's inputs
    out: Path,
    cache: Path,
    headers: Mapping[str, str],
    opener: Opener,
    today: date,
    *,
    accept_problems: bool = False,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ExportError(f"{out} exists and is not empty: choose a new folder")
    cache.mkdir(parents=True, exist_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    building = Path(tempfile.mkdtemp(prefix=f".{out.name}-", dir=out.parent))
    try:
        tally = Tally()
        files: dict[str, Any] = {}
        days = [FROM + timedelta(days=i) for i in range((today - FROM).days)]
        if not days:
            raise ExportError(f"nothing to export before {today}")
        progress = Progress(len(days), sum(cache_path(cache, d).exists() for d in days), clock)
        progress.start(days[0], days[-1], cache)
        for year in range(FROM.year, today.year + 1):  # one file a year, streamed: bounded memory
            pool = "dev" if date(year, 1, 1) < HOLD_OUT_START else "holdout"
            name = f"{pool}/eurusd-{year}.csv.gz"
            path = building / name
            path.parent.mkdir(parents=True, exist_ok=True)
            count, first, last = 0, "", ""
            with (  # mtime=0: the same data always hashes the same
                path.open("wb") as raw,
                gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as packed,
                io.TextIOWrapper(packed, newline="") as file,
            ):
                writer = csv.writer(file, lineterminator="\n")
                writer.writerow(HEADER)
                day = max(FROM, date(year, 1, 1))
                while day.year == year and day < today:
                    progress.day(cached=cache_path(cache, day).exists())
                    rows = day_rows(day, fetch_day(day, headers, opener, cache, today, sleep), tally)
                    writer.writerows(rows)
                    if rows:
                        count, first, last = count + len(rows), first or rows[0][0], rows[-1][0]
                    following = day + timedelta(days=1)
                    if following.month != day.month or following == today:
                        progress.month(day)
                    day = following
            if not count:
                path.unlink()
                continue
            files[name] = {"rows": count, "first": first, "last": last, "sha256": _sha256(path)}
            _say(f"  {year} written: {count} minutes")
        problems = problems_of(tally)
        if problems and not accept_problems:
            raise ExportError("data problems; nothing written:\n  " + "\n  ".join(problems))
        manifest: dict[str, Any] = {
            "created": datetime.now(UTC).isoformat(),
            "source": "OANDA v20 candles (practice host), EUR_USD M1, bid and ask",
            "spec": "docs/strategies/eurusd-time-of-day.md",
            "from": FROM.isoformat(),
            "up_to_before": today.isoformat(),
            "hold_out_start": HOLD_OUT_START.isoformat(),
            "split": "by UTC date; timestamps are UTC; prices are US dollars per euro",
            "missing_minute": "OANDA leaves out minutes without a tick: no quote in that minute",
            "volume": "OANDA's tick count for the minute",
            "accept_problems": accept_problems,
            "checks": {
                "minutes": tally.minutes,
                "crossed_minutes": tally.crossed,
                "weekdays": tally.weekdays,
                "weekdays_without_minutes": tally.empty_weekdays,
            },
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


CHECK_DAY = date(2020, 1, 2)  # a Thursday


def main(
    argv: list[str] | None = None,
    opener: Opener = default_opener,
    prompt: Callable[[str], str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="two small requests: token accepted, history start; write nothing",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path.home() / "eurusd-export",
        help="a new or empty folder outside the repo",
    )
    parser.add_argument(
        "--cache", type=Path, default=Path.home() / "oanda-cache", help="downloaded days, for resuming"
    )
    parser.add_argument(
        "--accept-problems", action="store_true", help="write despite data problems (recorded)"
    )
    args = parser.parse_args(argv)
    today = datetime.now(UTC).date()
    try:
        if not args.check:
            for folder in (args.out, args.cache):
                if folder.resolve().is_relative_to(ROOT):
                    raise ExportError(f"{folder} is inside the repository: use a folder outside it")
        headers = read_token(prompt)
        if args.check:
            day = day_candles(CHECK_DAY, opener(day_url(CHECK_DAY), headers))
            print(f"token accepted: {CHECK_DAY:%a %Y-%m-%d}: {len(day)} minutes (expect 1,200 to 1,440)")
            first = parse_candles(opener(first_url(FROM), headers))
            start = _stamp(first[0].t) if first else "none"
            print(f"first minute on or after {FROM}: {start} (Spec D needs 2008-01-02)")
            return 0
        manifest = export(args.out, args.cache, headers, opener, today, accept_problems=args.accept_problems)
    except (ExportError, OSError, EOFError) as error:  # EOFError: no terminal for the token prompt
        print(f"export failed: {error}", file=sys.stderr)
        return 1
    print(f"wrote {len(manifest['files'])} files to {args.out}; delete {args.cache} once the upload is done")
    print(f"upload with: gcloud storage cp -r {args.out} gs://<your-private-bucket>/eurusd-{today}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
