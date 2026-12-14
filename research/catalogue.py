"""The fund catalogue's named universes and data pools (`research/universe.toml`, ADR-0021).

An experiment names a universe (a list of catalogue tickers) and the pools its data may come
from. Pools are consecutive date ranges: each runs from its start to the next pool's start;
the last, `holdout`, is open-ended and starts on the catalogue's `hold_out_start`.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

UNIVERSE = Path(__file__).resolve().parent / "universe.toml"
HOLDOUT = "holdout"


class CatalogueError(Exception):
    pass


@dataclass(frozen=True)
class Pool:
    name: str
    start: date
    end: date | None  # exclusive; None for the last pool

    def holds(self, day: date) -> bool:
        return self.start <= day and (self.end is None or day < self.end)


@dataclass(frozen=True)
class Catalogue:
    hold_out_start: date
    roles: dict[str, str]  # ticker -> role ("trade", "benchmark", "research")
    universes: dict[str, tuple[str, ...]]
    pools: dict[str, Pool]

    def universe(self, name: str) -> tuple[str, ...]:
        if name not in self.universes:
            raise CatalogueError(f"unknown universe {name!r}; known: {sorted(self.universes)}")
        return self.universes[name]

    def pool(self, name: str) -> Pool:
        if name not in self.pools:
            raise CatalogueError(f"unknown pool {name!r}; known: {list(self.pools)}")
        return self.pools[name]


def load(path: Path = UNIVERSE) -> Catalogue:
    raw = tomllib.loads(path.read_text())
    hold_out = date.fromisoformat(raw["hold_out_start"])
    roles = {str(f["ticker"]): str(f["role"]) for f in raw["fund"]}
    universes = {str(n): tuple(str(t) for t in ts) for n, ts in raw.get("universes", {}).items()}
    for name, tickers in universes.items():
        unknown = sorted(set(tickers) - set(roles))
        if unknown:
            raise CatalogueError(f"universe {name} names funds not in the catalogue: {unknown}")
        if len(set(tickers)) != len(tickers):
            raise CatalogueError(f"universe {name} names a fund twice")
    starts = sorted((date.fromisoformat(str(d)), str(n)) for n, d in raw.get("pools", {}).items())
    if HOLDOUT in {n for _, n in starts} or any(d >= hold_out for d, _ in starts):
        raise CatalogueError(
            f"pools end before hold_out_start {hold_out}; the hold-out pool comes from it alone"
        )
    starts.append((hold_out, HOLDOUT))
    pools = {
        name: Pool(name, start, starts[k + 1][0] if k + 1 < len(starts) else None)
        for k, (start, name) in enumerate(starts)
    }
    return Catalogue(hold_out, roles, universes, pools)
