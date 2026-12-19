"""A synthetic research export in scripts/export_history.py's layout, for runner tests (no market
data in the repo, ADR-0014): the seven v1 funds, a benchmark fund and any extras."""

from __future__ import annotations

import hashlib
import json
import math
import random
from datetime import date
from pathlib import Path

from tests.bars import weekdays

FUNDS = {
    "VWRP": "GBP",
    "VUKE": "GBP",
    "EMIM": "GBX",
    "IGLT": "GBP",
    "VAGP": "GBP",
    "INXG": "GBP",
    "SGLN": "GBX",
}
DAYS = 420  # about 20 months of weekdays from 2020-01-01
LATE = "EMIM"  # starts 20 days after the others, like the real EMIM


def closes(seed: int, n: int) -> list[float]:
    rng, value, out = random.Random(seed), 100.0, []  # noqa: S311 - test data, not security
    for i in range(n):
        value *= 1 + 0.0004 * math.sin(i / 40) + rng.gauss(0, 0.008)
        out.append(round(value, 4))
    return out


def write_export(root: Path, *, extra: dict[str, str] | None = None) -> Path:
    (root / "dev").mkdir(parents=True)
    funds = {}
    for seed, (ticker, currency) in enumerate([*FUNDS.items(), ("SSAC", "GBX"), *(extra or {}).items()]):
        days = weekdays(date(2020, 1, 1), DAYS)[20 if ticker == LATE else 0 :]
        rows = "".join(
            f"{d.isoformat()},{c:.6f},{c:.6f},{currency}\n"
            for d, c in zip(days, closes(seed, len(days)), strict=True)
        )
        path = root / "dev" / f"{ticker}.csv"
        path.write_text("date,open,close,currency\n" + rows)
        funds[ticker] = {"currency": currency, "dev_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    (root / "manifest.json").write_text(json.dumps({"hold_out_start": "2023-01-01", "funds": funds}))
    return root
