"""Synthetic EUR/USD minute exports in scripts/export_oanda_minutes.py's layout (no market data in
the repo, ADR-0014): a few minutes an hour, not all 1,440 a day, which is all the harness reads."""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import random
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from research.intraday.fx import HEADER, NEW_YORK

Minute = tuple[datetime, float, float]  # UTC start, bid open, bid close (the ask is a spread above)
SPREAD = 0.0001
# New York hours with quotes by weekday: Sunday from 17:00, Monday to Thursday all day, Friday to 17:00
HOURS = {6: range(17, 24), 0: range(24), 1: range(24), 2: range(24), 3: range(24), 4: range(17)}


def utc(day: date, hour: int, minute: int = 0) -> datetime:
    """A New York time as a UTC moment."""
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=NEW_YORK).astimezone(UTC)


def row(at: datetime, bid_open: float, bid_close: float, spread: float = SPREAD) -> list[str]:
    o, c = bid_open, bid_close
    prices = [o, max(o, c), min(o, c), c, o + spread, max(o, c) + spread, min(o, c) + spread, c + spread]
    return [at.strftime("%Y-%m-%dT%H:%M:%SZ"), *(f"{p:.5f}" for p in prices), "12"]


def gz(rows: Sequence[Sequence[str]]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(HEADER)
    writer.writerows(rows)
    return gzip.compress(out.getvalue().encode(), mtime=0)


def write_fx_export(folder: Path, minutes: Sequence[Minute], *, problems: Sequence[str] = ()) -> Path:
    """`manifest.json` and `dev/eurusd-<year>.csv.gz`, split by UTC year as the script does."""
    (folder / "dev").mkdir(parents=True)
    years: dict[int, list[list[str]]] = {}
    for at, bid_open, bid_close in sorted(minutes):
        years.setdefault(at.year, []).append(row(at, bid_open, bid_close))
    files: dict[str, dict[str, object]] = {}
    for year, rows in years.items():
        name, data = f"dev/eurusd-{year}.csv.gz", gz(rows)
        (folder / name).write_bytes(data)
        files[name] = {"rows": len(rows), "sha256": hashlib.sha256(data).hexdigest()}
    files["holdout/eurusd-2023.csv.gz"] = {"rows": 1, "sha256": "0" * 64}  # listed, not given
    manifest = {
        "hold_out_start": "2023-01-01",
        "accept_problems": bool(problems),
        "problems": list(problems),
        "files": files,
    }
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return folder


def synthetic_minutes(start: date, end: date, *, seed: int = 1) -> list[Minute]:
    """Random-walk quotes on each New York hour and half hour from Sunday 17:00 to Friday 17:00,
    so every boundary the rule and its neighbours read has a minute."""
    rng = random.Random(seed)  # noqa: S311 - synthetic test prices, not security
    price, out, day = 1.1, [], start
    while day <= end:
        for hour in HOURS.get(day.weekday(), ()):
            for minute in (0, 30):
                at = utc(day, hour, minute)
                o = price
                price *= 1 + rng.gauss(0, 0.0008)
                out.append((at, round(o, 5), round(price, 5)))
        day += timedelta(days=1)
    return out
