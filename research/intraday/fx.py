"""The EUR/USD minute export (scripts/export_oanda_minutes.py), verified and reduced to what
Spec D's rule reads: New York's whole-hour boundaries on weekdays.

The export holds UTC minutes, bid and ask candles; OANDA leaves out a minute without a tick, so
a missing minute is no quote. A run reads `dev/` only, under the SPY export's checks
(`bars.verify`: the manifest's hashes, no `holdout/`, problems accepted), and refuses a minute
on or after the hold-out start, out of order or off the minute. The rule trades at whole New
York hours, and New York is a whole number of hours from UTC, so for each weekday boundary H
(naive New York time, converted per timestamp so daylight saving in either country never moves
it; US changes fall on Sundays, when the rule is flat) the reduction keeps:

- `opens[H]`: the mid (bid and ask averaged) of the open of the minute starting at H, the fill
  at that boundary; absent when OANDA has no such minute;
- `before[H]`: the mid of the close of the last minute before H, the exit when a position's
  closing boundary has no minute of its own.
"""

from __future__ import annotations

import csv
import gzip
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path

from research.intraday.bars import NEW_YORK, IntradayDataError, verify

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
HOUR = timedelta(hours=1)
WEEKEND = 5  # Saturday's weekday()


@dataclass(frozen=True)
class FxExport:
    manifest_sha256: str
    opens: dict[datetime, float]  # weekday boundaries, naive New York time: the boundary minute's open mid
    before: dict[datetime, float]  # ... the last minute's close mid before the boundary
    first_day: date  # New York dates of the first and last minutes
    last_day: date
    minutes: int  # minutes read
    crossed: int  # minutes whose bid closes above their ask (the export's own check)
    problems: tuple[str, ...] = ()  # what the export recorded and the owner accepted


def _utc(stamp: str) -> datetime:
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError as error:
        raise IntradayDataError(f"{stamp!r} is not a timestamp") from error
    if moment.utcoffset() != timedelta(0):
        raise IntradayDataError(f"{stamp} is not a UTC timestamp")
    if moment.second or moment.microsecond:
        raise IntradayDataError(f"{stamp} is not on the minute")
    return moment


def _new_york(moment: datetime) -> datetime:
    return moment.astimezone(NEW_YORK).replace(tzinfo=None)


def reduce(rows: Iterable[Sequence[str]], hold_out_start: date, manifest_sha256: str = "") -> FxExport:
    """The boundaries from the export's rows (header excluded), oldest first."""
    opens: dict[datetime, float] = {}
    before: dict[datetime, float] = {}
    previous, last_hour, last_mid = "", None, 0.0
    count = crossed = 0
    first: datetime | None = None
    for row in rows:
        if len(row) != len(HEADER):
            raise IntradayDataError(f"a minute row has {len(row)} fields, not {len(HEADER)}: {row[:1]}")
        stamp = row[0]
        if stamp <= previous:
            raise IntradayDataError(f"minute {stamp} is out of order or repeated (after {previous})")
        previous = stamp
        moment = _utc(stamp)
        if moment.date() >= hold_out_start:
            raise IntradayDataError(f"a minute on or after the hold-out start ({stamp})")
        try:
            bid_open, bid_close, ask_open, ask_close = (float(row[k]) for k in (1, 4, 5, 8))
        except ValueError as error:
            raise IntradayDataError(f"minute {stamp} has a price that isn't a number") from error
        count += 1
        crossed += bid_close > ask_close
        first = first or moment
        hour = moment.replace(minute=0)
        boundary = None if last_hour is None else last_hour + HOUR
        while boundary is not None and boundary <= hour:  # each boundary passed since the last minute
            local = _new_york(boundary)
            if local.weekday() < WEEKEND:
                before[local] = last_mid
            boundary += HOUR
        if moment.minute == 0:
            local = _new_york(moment)
            if local.weekday() < WEEKEND:
                opens[local] = (bid_open + ask_open) / 2
        last_hour, last_mid = hour, (bid_close + ask_close) / 2
    if first is None or last_hour is None:
        raise IntradayDataError("the minute export holds no minutes")
    last = _utc(previous)
    return FxExport(
        manifest_sha256, opens, before, _new_york(first).date(), _new_york(last).date(), count, crossed
    )


def _rows(paths: Sequence[Path]) -> Iterator[list[str]]:
    for path in paths:
        with gzip.open(path, "rt", newline="") as file:
            reader = csv.reader(file)
            if next(reader, None) != HEADER:
                raise IntradayDataError(f"{path.name} does not start with the export's header")
            yield from reader


def load(folder: Path, hold_out_start: date) -> FxExport:
    sha, problems = verify(folder, hold_out_start)
    paths = sorted((folder / "dev").glob("eurusd-*.csv.gz"))
    if not paths:
        raise IntradayDataError("the minute export needs dev/eurusd-*.csv.gz")
    return replace(reduce(_rows(paths), hold_out_start, sha), problems=problems)
