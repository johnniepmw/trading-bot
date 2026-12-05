#!/usr/bin/env python3
"""Export EUR/USD 1-minute bid and ask bars from Dukascopy for Spec D (docs/strategies/eurusd-time-of-day.md).

Owner-run, in Google Cloud Shell. Public market data only: no account, no key. Standard library
only (Python 3.11+).

    python3 scripts/export_eurusd_minutes.py --check   # one weekday and one Saturday: is the feed readable?
    python3 scripts/export_eurusd_minutes.py           # export to ~/eurusd-export (must be new or empty)
    gcloud storage cp -r ~/eurusd-export gs://<your-private-bucket>/eurusd-<date>   # never the repo

The export:
- downloads Dukascopy's free historical feed, one file per UTC day and side (bid, ask), from
  2008-01-01 to yesterday: about 14,000 requests, roughly two hours. Each settled day file is
  kept in a cache folder (default ~/dukascopy-cache) once it has decoded, so an interrupted run
  resumes where it stopped; a weekday without data and the newest two days are asked for again.
  Delete the cache after the export: it holds hold-out data, unsplit;
- refuses a response over 1 MiB, and decodes each file within a 64 MiB memory limit to at most
  one day's records (LZMA, 24-byte records: seconds into the UTC day, then open, close, low and
  high in units of 0.00001, then volume); a file that doesn't decode, a record outside its day,
  off the minute or out of order, a price outside 0.5..2.5, or a low above the open or close or
  a high below them (which also catches a wrong field order) refuses the export;
- joins bid and ask by minute and keeps every minute, including Dukascopy's "flat" filler
  candles (volume 0, open = high = low = close = the last price) for quiet minutes, weekends and
  holidays: volume 0 means no quote, and the research harness treats it so. It counts, without
  refusing: minutes with one side only, zero-volume minutes, and minutes whose bid close is
  above the ask close among those with volume on both sides; and weekdays without a single
  quoted minute. More than 0.1% crossed quoted minutes, or more than 2% of weekdays without
  quotes, refuses the export (--accept-problems overrides; the manifest records it);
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
import gzip
import hashlib
import http.client
import io
import itertools
import json
import lzma
import shutil
import struct
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
HOST = "datafeed.dukascopy.com"
DAY_FILE = (
    "https://datafeed.dukascopy.com/datafeed/EURUSD/{year}/{month0:02d}/{day:02d}/{side}_candles_min_1.bi5"
)
SIDES = ("BID", "ASK")
FROM = date(2008, 1, 1)  # Spec D's development starts 2008-01-02
HOLD_OUT_START = date(2023, 1, 1)  # Spec D: hold-out from 2023-01-02
POINT = 100_000  # EUR/USD prices are stored in units of 0.00001
RECORD = struct.Struct(">IIIIIf")  # seconds, open, close, low, high, volume
PRICE_RANGE = (0.5, 2.5)
MAX_CROSSED_SHARE = 0.001
MAX_EMPTY_WEEKDAY_SHARE = 0.02
CLOSED_DAYS = {(12, 25), (1, 1)}  # the FX market's two closed weekdays
SATURDAY = 5
SECONDS_A_DAY = 86_400
MAX_RAW = 1_440 * RECORD.size  # a whole day's records, decompressed
MAX_BODY = 1 << 20  # a real day file is a few kilobytes
LZMA_MEMLIMIT = 64 << 20  # a hostile header can't ask for gigabytes of dictionary
SETTLING_DAYS = 2  # the newest days may not be published yet: never cached
PAUSE_SECONDS = 0.2
RETRIES = 5

Opener = Callable[[str], bytes | None]  # None: no file for that day (HTTP 404)


class ExportError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Candle:
    seconds: int
    open: int
    close: int
    low: int
    high: int
    volume: float


def check_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != HOST:
        raise ExportError(f"refusing to fetch {parsed.scheme}://{parsed.netloc}{parsed.path}")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]  # noqa: PLR0913, PLR0917 - urllib's signature
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_URLOPENER = urllib.request.build_opener(_SafeRedirect)


def default_opener(url: str) -> bytes | None:
    check_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": "eurusd-minute-export"})  # noqa: S310 - https, checked
    try:
        with _URLOPENER.open(request, timeout=60) as response:
            body = bytes(response.read(MAX_BODY + 1))
    except urllib.error.HTTPError as error:
        if error.code == 404:  # HTTP Not Found: no file for that day
            return None
        raise ExportError(f"fetching {url} failed: HTTP {error.code}") from None
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as error:
        raise ExportError(f"fetching {url} failed: {error!r}") from None
    if len(body) > MAX_BODY:
        raise ExportError(f"fetching {url} failed: a response over {MAX_BODY} bytes")
    return body


def day_url(day: date, side: str) -> str:
    return DAY_FILE.format(year=day.year, month0=day.month - 1, day=day.day, side=side)  # months count from 0


def closed(day: date) -> bool:
    return day.weekday() >= SATURDAY or (day.month, day.day) in CLOSED_DAYS


def decode(day: date, side: str, body: bytes) -> list[Candle]:
    if not body:
        return []
    try:
        decompressor = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE, memlimit=LZMA_MEMLIMIT)
        raw = decompressor.decompress(body, max_length=MAX_RAW + 1)
    except lzma.LZMAError as error:
        raise ExportError(f"{day} {side}: not a readable Dukascopy file ({error})") from None
    if len(raw) > MAX_RAW or not decompressor.eof:
        raise ExportError(
            f"{day} {side}: not a readable Dukascopy file (truncated, or more than a day's records)"
        )
    if len(raw) % RECORD.size:
        raise ExportError(f"{day} {side}: {len(raw)} bytes is not a whole number of records")
    candles = [Candle(*fields) for fields in RECORD.iter_unpack(raw)]
    low, high = (int(p * POINT) for p in PRICE_RANGE)
    for before, after in itertools.pairwise(candles):
        if after.seconds <= before.seconds:
            raise ExportError(f"{day} {side}: records out of order at second {after.seconds}")
    for c in candles:
        if c.seconds >= SECONDS_A_DAY or c.seconds % 60:
            raise ExportError(f"{day} {side}: a record {c.seconds} seconds into the day, not on a minute")
        if not all(low <= p <= high for p in (c.open, c.close, c.low, c.high)):
            raise ExportError(f"{day} {side}: a price outside {PRICE_RANGE} at second {c.seconds}")
        if c.low > min(c.open, c.close) or c.high < max(c.open, c.close):
            raise ExportError(
                f"{day} {side}: open or close outside the low-high range at second {c.seconds} (field order?)"
            )
    return candles


def fetch_day(  # noqa: PLR0913, PLR0917 - the request's inputs
    day: date,
    side: str,
    opener: Opener,
    cache: Path,
    today: date,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Candle]:
    """The day's candles, from the cache if an earlier run got them. Only a settled file that
    decoded is cached: one with data, or none on a closed day. A weekday without data and the
    newest two days are asked for again by a resumed run."""
    path = cache / f"{day.isoformat()}-{side}.bi5"
    if path.exists():
        return decode(day, side, path.read_bytes())
    for attempt in range(RETRIES):
        try:
            body = opener(day_url(day, side)) or b""
            break
        except ExportError:
            if attempt == RETRIES - 1:
                raise
            sleep(10.0 * (attempt + 1))
    sleep(PAUSE_SECONDS)
    candles = decode(day, side, body)  # before caching: a bad body never reaches the cache
    if (today - day).days > SETTLING_DAYS and (body or closed(day)):
        partial = path.with_suffix(".part")
        partial.write_bytes(body)
        partial.rename(path)  # whole files only: a killed run never leaves half a file in the cache
    return candles


def _price(points: int) -> str:
    return f"{points / POINT:.5f}"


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
    "bid_volume",
    "ask_volume",
]


@dataclass
class Tally:
    minutes: int = 0
    one_sided: int = 0
    zero_volume: int = 0  # a side with volume 0: Dukascopy's filler, not a quote
    quoted: int = 0  # volume on both sides
    crossed: int = 0  # among quoted minutes
    weekdays: int = 0
    empty_weekdays: list[str] = field(default_factory=list)  # no quoted minute at all


def day_rows(day: date, bid: list[Candle], ask: list[Candle], tally: Tally) -> list[list[str]]:
    bids, asks = {c.seconds: c for c in bid}, {c.seconds: c for c in ask}
    rows = []
    quoted_today = 0
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    for seconds in sorted(bids.keys() | asks.keys()):
        b, a = bids.get(seconds), asks.get(seconds)
        tally.minutes += 1
        tally.one_sided += b is None or a is None
        tally.zero_volume += any(c is not None and c.volume <= 0 for c in (b, a))
        if b is not None and a is not None and b.volume > 0 and a.volume > 0:
            quoted_today += 1
            tally.crossed += b.close > a.close
        stamp = (start + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
        bid_cells = [_price(b.open), _price(b.high), _price(b.low), _price(b.close)] if b else [""] * 4
        ask_cells = [_price(a.open), _price(a.high), _price(a.low), _price(a.close)] if a else [""] * 4
        volumes = [f"{b.volume:.4f}" if b else "", f"{a.volume:.4f}" if a else ""]
        rows.append([stamp, *bid_cells, *ask_cells, *volumes])
    tally.quoted += quoted_today
    if not closed(day):
        tally.weekdays += 1
        if not quoted_today:
            tally.empty_weekdays.append(day.isoformat())
    return rows


def problems_of(tally: Tally) -> list[str]:
    problems = []
    if tally.quoted and tally.crossed / tally.quoted > MAX_CROSSED_SHARE:
        problems.append(
            f"{tally.crossed} of {tally.quoted} quoted minutes have the bid close above the ask close"
        )
    empty = tally.empty_weekdays
    if tally.weekdays and len(empty) / tally.weekdays > MAX_EMPTY_WEEKDAY_SHARE:
        problems.append(f"{len(empty)} of {tally.weekdays} weekdays have no quotes (first {empty[:5]})")
    if not tally.quoted:
        problems.append("no quoted minutes at all")
    return problems


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def export(  # noqa: PLR0913 - the export's inputs
    out: Path,
    cache: Path,
    opener: Opener,
    today: date,
    *,
    accept_problems: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ExportError(f"{out} exists and is not empty: choose a new folder")
    cache.mkdir(parents=True, exist_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    building = Path(tempfile.mkdtemp(prefix=f".{out.name}-", dir=out.parent))
    try:
        tally = Tally()
        files: dict[str, Any] = {}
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
                    bid, ask = (fetch_day(day, side, opener, cache, today, sleep) for side in SIDES)
                    rows = day_rows(day, bid, ask, tally)
                    writer.writerows(rows)
                    if rows:
                        count, first, last = count + len(rows), first or rows[0][0], rows[-1][0]
                    day += timedelta(days=1)
            if not count:
                path.unlink()
                continue
            files[name] = {"rows": count, "first": first, "last": last, "sha256": _sha256(path)}
            print(f"  {year}: {count} minutes", file=sys.stderr)
        problems = problems_of(tally)
        if problems and not accept_problems:
            raise ExportError("data problems; nothing written:\n  " + "\n  ".join(problems))
        manifest: dict[str, Any] = {
            "created": datetime.now(UTC).isoformat(),
            "source": "Dukascopy historical data feed, EUR/USD 1-minute bid and ask candles",
            "spec": "docs/strategies/eurusd-time-of-day.md",
            "from": FROM.isoformat(),
            "up_to_before": today.isoformat(),
            "hold_out_start": HOLD_OUT_START.isoformat(),
            "split": "by UTC date; timestamps are UTC; prices are US dollars per euro",
            "volume_zero": "Dukascopy's flat filler candle (last price repeated): no quote in that minute",
            "accept_problems": accept_problems,
            "checks": {
                "minutes": tally.minutes,
                "quoted_minutes": tally.quoted,
                "zero_volume_minutes": tally.zero_volume,
                "one_sided_minutes": tally.one_sided,
                "crossed_quoted_minutes": tally.crossed,
                "weekdays": tally.weekdays,
                "weekdays_without_quotes": tally.empty_weekdays,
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


CHECK_DAYS = (date(2020, 1, 2), date(2020, 1, 4))  # a Thursday and a Saturday


def main(argv: list[str] | None = None, opener: Opener = default_opener) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fetch and decode two days; write nothing")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path.home() / "eurusd-export",
        help="a new or empty folder outside the repo",
    )
    parser.add_argument(
        "--cache",
        type=Path,
        default=Path.home() / "dukascopy-cache",
        help="downloaded day files, for resuming",
    )
    parser.add_argument(
        "--accept-problems", action="store_true", help="write despite data problems (recorded)"
    )
    args = parser.parse_args(argv)
    today = datetime.now(UTC).date()
    try:
        if args.check:
            for day in CHECK_DAYS:
                candles = decode(day, "BID", opener(day_url(day, "BID")) or b"")
                quoted = sum(c.volume > 0 for c in candles)
                print(f"feed readable: {day:%a %Y-%m-%d}: {len(candles)} bid minutes, {quoted} with volume")
            return 0
        for folder in (args.out, args.cache):
            if folder.resolve().is_relative_to(ROOT):
                raise ExportError(f"{folder} is inside the repository: use a folder outside it")
        manifest = export(args.out, args.cache, opener, today, accept_problems=args.accept_problems)
    except (ExportError, OSError) as error:
        print(f"export failed: {error}", file=sys.stderr)
        return 1
    print(f"wrote {len(manifest['files'])} files to {args.out}; delete {args.cache} once the upload is done")
    print(f"upload with: gcloud storage cp -r {args.out} gs://<your-private-bucket>/eurusd-{today}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
