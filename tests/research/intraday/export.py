"""Synthetic SPY minute exports in scripts/export_spy_minutes.py's layout (no market data in the
repo, ADR-0014)."""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from research.intraday.bars import EARLY_CLOSES, NEW_YORK

HEADER = ["t_utc", "open", "high", "low", "close", "volume", "trades", "vwap"]
# the bars the rule and its neighbours read, the volume check's afternoon, and extended hours
# the harness must drop
TIMES = [time(4, 0), time(9, 30), time(9, 59), time(10, 29), time(12, 59), time(13, 0),
         time(15, 30), time(15, 45), time(15, 59), time(16, 0), time(19, 59)]  # fmt: skip


@dataclass
class Day:
    day: date
    close: float  # the official close
    # New York bar start: open, close, volume
    bars: dict[time, tuple[float, float, float]] = field(default_factory=dict)


def utc(day: date, at: time) -> str:
    return datetime.combine(day, at, NEW_YORK).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _csv(rows: list[list[str]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(HEADER)
    writer.writerows(rows)
    return out.getvalue()


def _bar(t: str, o: float, c: float, v: float) -> list[str]:
    return [t, f"{o:.6f}", f"{max(o, c):.6f}", f"{min(o, c):.6f}", f"{c:.6f}", f"{v:.0f}", "1", f"{c:.6f}"]


def write_minute_export(folder: Path, days: Sequence[Day], *, minute_days: date | None = None) -> Path:
    """`manifest.json` and `dev/`: daily.csv, daily-raw.csv and minute-YYYY.csv.gz; minute
    bars only for days from `minute_days` (as the real export's daily bars start a month early)."""
    dev = folder / "dev"
    dev.mkdir(parents=True)
    files: dict[str, dict[str, object]] = {}

    def put(name: str, data: bytes) -> None:
        (folder / name).write_bytes(data)
        files[name] = {"rows": 0, "sha256": hashlib.sha256(data).hexdigest()}

    daily = [_bar(utc(d.day, time(0, 0)), d.close, d.close, 1e6) for d in days]
    put("dev/daily.csv", _csv(daily).encode())
    put(
        "dev/daily-raw.csv",
        _csv([[r[0], *[str(float(x) * 1.1) for x in r[1:5]], *r[5:]] for r in daily]).encode(),
    )
    years: dict[int, list[list[str]]] = {}
    for d in days:
        if minute_days is not None and d.day < minute_days:
            continue
        for at, (o, c, v) in sorted(d.bars.items()):
            years.setdefault(d.day.year, []).append(_bar(utc(d.day, at), o, c, v))
    for year, rows in years.items():
        put(f"dev/minute-{year}.csv.gz", gzip.compress(_csv(rows).encode(), mtime=0))
    files["holdout/minute-2023.csv.gz"] = {"rows": 1, "sha256": "0" * 64}  # listed, not given
    manifest = {"hold_out_start": "2023-01-01", "files": files, "problems": [], "checks": {}}
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return folder


def synthetic_days(start: date, end: date, *, seed: int = 1) -> list[Day]:
    """Weekdays with random-walk prices; early closes get a quiet afternoon."""
    rng = random.Random(seed)  # noqa: S311 - synthetic test prices, not security
    price, out, day = 200.0, [], start
    while day <= end:
        if day.weekday() < 5:
            bars = {}
            for at in TIMES:
                o = price
                price *= 1 + rng.gauss(0.0001, 0.004)
                quiet = day in EARLY_CLOSES and at >= time(13, 0)
                bars[at] = (o, price, 10.0 if quiet else 1000.0)
            price *= 1 + rng.gauss(0, 0.001)
            out.append(Day(day, price, bars))
        day += timedelta(days=1)
    return out
