"""The SPY minute export (scripts/export_spy_minutes.py), verified and turned into XNYS sessions.

The export holds UTC timestamps and every minute Alpaca returns, extended hours included; this
module converts to New York time (so daylight-saving changes in either country don't move a
bar) and keeps the regular session, 09:30 to 15:59 by bar start. Daily bars give each
session's official close, dividend-adjusted in the same export run as the minute bars. A run
reads `dev/` only: `holdout/` and any session on or after the hold-out start are refused.

Early closes (13:00) come from NYSE's published calendar, listed below: the export's
post-market minutes fill an early close's afternoon, so the clock can't tell one. The data
checks the list both ways: an unlisted session whose 13:30-15:59 volume is a small fraction of
its 09:30-12:59 volume, or a listed one whose isn't, is refused. (On the owner's 2016-2022
export: at most 12.4% on listed early closes, at least 37.2% on every other session.)
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import statistics
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")
OPEN = time(9, 30)
CLOSE = time(16, 0)
AFTERNOON = time(13, 0)  # an early close's last regular bar starts at 12:59
# the volume check's afternoon starts half an hour later: an early close's 13:00 minutes carry its
# closing prints (in the owner's export, up to a fifth of the morning's volume)
QUIET_FROM = time(13, 30)
# NYSE's 13:00 early closes, 2016-2025 (the day after Thanksgiving, 3 July and 24 December when
# they fall on a weekday session); full closures have no bars and need no list
EARLY_CLOSES = frozenset(
    date.fromisoformat(d)
    for d in (
        "2016-11-25",
        "2017-07-03",
        "2017-11-24",
        "2018-07-03",
        "2018-11-23",
        "2018-12-24",
        "2019-07-03",
        "2019-11-29",
        "2019-12-24",
        "2020-11-27",
        "2020-12-24",
        "2021-11-26",
        "2022-11-25",
        "2023-07-03",
        "2023-11-24",
        "2024-07-03",
        "2024-11-29",
        "2024-12-24",
        "2025-07-03",
        "2025-11-28",
        "2025-12-24",
    )
)
EARLY_CLOSE_VOLUME = 0.2  # 13:30-15:59 volume below this share of 09:30-12:59's: an early close


class IntradayDataError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Minute:
    open: float
    close: float
    volume: float


@dataclass(frozen=True)
class Session:
    day: date  # New York
    close: float  # the official close (the daily bar's), dividend-adjusted
    minutes: Mapping[time, Minute] = field(default_factory=dict)  # regular hours, by bar start
    early_close: bool = False


@dataclass(frozen=True)
class MinuteExport:
    manifest_sha256: str
    sessions: list[Session]  # every daily bar's session, oldest first
    problems: tuple[str, ...] = ()  # what the export recorded and the owner accepted (--accept-problems)


def new_york(t_utc: str) -> datetime:
    """An export timestamp (`2016-01-04T14:30:00Z`) in New York time."""
    moment = datetime.fromisoformat(t_utc)
    if moment.utcoffset() != timedelta(0):
        raise IntradayDataError(f"{t_utc} is not a UTC timestamp")
    return moment.astimezone(NEW_YORK)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(folder: Path, hold_out_start: date) -> tuple[str, tuple[str, ...]]:
    """The manifest's hash and its accepted problems, once `dev/` is exactly the files the
    manifest lists for it."""
    try:
        manifest: dict[str, Any] = json.loads((folder / "manifest.json").read_text())
    except (OSError, ValueError) as error:
        raise IntradayDataError(f"no readable manifest.json in {folder}") from error
    if manifest.get("hold_out_start") != hold_out_start.isoformat():
        raise IntradayDataError(
            f"minute export hold_out_start {manifest.get('hold_out_start')} is not {hold_out_start}"
        )
    if (folder / "holdout").exists():
        raise IntradayDataError(
            "the minute export holds hold-out data: remove holdout/ (it is opened once, later)"
        )
    listed = {
        name: info["sha256"] for name, info in manifest.get("files", {}).items() if name.startswith("dev/")
    }
    present = {p.relative_to(folder).as_posix() for p in (folder / "dev").rglob("*") if p.is_file()}
    if present != set(listed):
        raise IntradayDataError(
            f"minute export dev/ differs from its manifest: {sorted(present ^ set(listed))}"
        )
    for name, expected in listed.items():
        if _sha256(folder / name) != expected:
            raise IntradayDataError(f"{name} does not match its manifest hash")
    problems = tuple(str(p) for p in manifest.get("problems", []))
    if problems and manifest.get("accept_problems") is not True:
        raise IntradayDataError("the minute export lists problems it did not accept")
    return _sha256(folder / "manifest.json"), problems


def _rows(path: Path) -> Iterator[dict[str, str]]:
    raw = path.read_bytes()
    text = gzip.decompress(raw).decode() if path.suffix == ".gz" else raw.decode()
    yield from csv.DictReader(io.StringIO(text, newline=""))


def sessions_from(
    daily: Iterable[Mapping[str, str]],
    minutes: Iterable[Mapping[str, str]],
    hold_out_start: date,
    early_closes: frozenset[date] = EARLY_CLOSES,
) -> list[Session]:
    """Sessions from the export's daily and minute rows: regular-hours minutes by New York bar
    start, the daily close, and the early-close flag (checked against the volume)."""
    closes: dict[date, float] = {}
    for row in daily:
        day = new_york(row["t_utc"]).date()
        if day >= hold_out_start:
            raise IntradayDataError(f"daily.csv has a session on or after the hold-out start ({day})")
        closes[day] = float(row["close"])
    by_day: dict[date, dict[time, Minute]] = {}
    for row in minutes:
        local = new_york(row["t_utc"])
        if local.date() >= hold_out_start:
            raise IntradayDataError(f"a minute bar on or after the hold-out start ({local.date()})")
        start = local.time()
        if OPEN <= start < CLOSE:
            by_day.setdefault(local.date(), {})[start] = Minute(
                float(row["open"]), float(row["close"]), float(row["volume"])
            )
    orphans = sorted(set(by_day) - set(closes))
    if orphans:
        raise IntradayDataError(
            f"minute bars without a daily bar (a previous close would be wrong): {orphans[:5]}"
        )
    _check_early_closes(by_day, early_closes)
    return [Session(d, closes[d], by_day.get(d, {}), d in early_closes) for d in sorted(closes)]


def _check_early_closes(by_day: Mapping[date, Mapping[time, Minute]], early_closes: frozenset[date]) -> None:
    if not by_day:
        return
    first, last = min(by_day), max(by_day)
    missing = sorted(d for d in early_closes if first <= d <= last and d not in by_day)
    if missing:
        raise IntradayDataError(f"listed early closes that are not sessions in the data: {missing}")
    for day, bars in by_day.items():
        morning = sum(m.volume for t, m in bars.items() if t < AFTERNOON)
        afternoon = sum(m.volume for t, m in bars.items() if t >= QUIET_FROM)
        quiet = afternoon < EARLY_CLOSE_VOLUME * morning
        if quiet and day not in early_closes:
            raise IntradayDataError(
                f"{day}: afternoon volume {afternoon:.0f} against the morning's {morning:.0f} looks like an "
                "early close that isn't listed"
            )
        if not quiet and day in early_closes:
            raise IntradayDataError(f"{day} is listed as an early close but trades a full afternoon")


def load(folder: Path, hold_out_start: date, early_closes: frozenset[date] = EARLY_CLOSES) -> MinuteExport:
    sha, problems = verify(folder, hold_out_start)
    dev = folder / "dev"
    minute_files = sorted(dev.glob("minute-*.csv.gz"))
    if not (dev / "daily.csv").is_file() or not minute_files:
        raise IntradayDataError("the minute export needs dev/daily.csv and dev/minute-*.csv.gz")
    minutes = (row for path in minute_files for row in _rows(path))
    sessions = sessions_from(_rows(dev / "daily.csv"), minutes, hold_out_start, early_closes)
    return MinuteExport(sha, sessions, problems)


def close_gap(sessions: Iterable[Session]) -> float:
    """The median |15:59 bar's close / official close - 1| over full sessions with that bar: near
    zero if the daily close is the closing price, not an after-hours trade."""
    last = time(15, 59)
    gaps = [
        abs(s.minutes[last].close / s.close - 1) for s in sessions if not s.early_close and last in s.minutes
    ]
    return statistics.median(gaps) if gaps else float("nan")
