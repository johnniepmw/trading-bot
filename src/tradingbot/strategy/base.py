"""The strategy contract (ADR-0021): what every strategy plug-in implements.

A strategy is pure. It names the closes that decide the next open's orders (`decision_days`)
and, given a `MarketView` cut at one of those closes, returns target weights per instrument
plus JSON-able `details` for the ledger and reports. Weights are fractions of equity in [0, 1]
summing to at most 1; the rest is cash. Nothing here trades: weights become orders in
`portfolio.orders_for`, and orders pass `risk.review`.
"""

from __future__ import annotations

import bisect
import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol

from tradingbot.domain.market import Bar, Instrument

Detail = str | int | float | bool | None
WEIGHT_SUM_TOLERANCE = 1e-9


@dataclass(frozen=True)
class Targets:
    weights: Mapping[Instrument, float]
    details: Mapping[Instrument, Mapping[str, Detail]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for instrument, weight in self.weights.items():
            if not (math.isfinite(weight) and 0 <= weight <= 1):
                raise ValueError(f"{instrument.ticker}: target weight {weight} is not in [0, 1]")
        if sum(self.weights.values()) > 1 + WEIGHT_SUM_TOLERANCE:
            raise ValueError(f"target weights sum to {sum(self.weights.values())}, above 1")
        extra = set(self.details) - set(self.weights)
        if extra:
            raise ValueError(f"details for instruments without a weight: {sorted(i.ticker for i in extra)}")


class MarketView:
    """Adjusted daily bars and the cash rate, cut at `as_of` when the view is built.

    Only data on or before `as_of` is ever stored in the view, so a strategy can't see the
    future through it.
    """

    def __init__(
        self,
        history: Mapping[Instrument, Sequence[Bar]],
        as_of: date,
        cash_rate: Mapping[date, float] | None = None,
    ) -> None:
        self._as_of = as_of
        self._bars: dict[Instrument, tuple[Bar, ...]] = {}
        for instrument, bars in history.items():
            ordered = bars if _sorted(bars) else sorted(bars, key=lambda b: b.day)
            cut = bisect.bisect_right([b.day for b in ordered], as_of)
            self._bars[instrument] = tuple(ordered[:cut])
        self._cash_rate = {d: r for d, r in (cash_rate or {}).items() if d <= as_of}

    @property
    def as_of(self) -> date:
        return self._as_of

    @property
    def instruments(self) -> tuple[Instrument, ...]:
        return tuple(self._bars)

    def bars(self, instrument: Instrument) -> tuple[Bar, ...]:
        """The instrument's bars on or before `as_of`, oldest first (empty if none yet)."""
        return self._bars[instrument]

    def closes(self, instrument: Instrument) -> list[float]:
        return [b.close for b in self._bars[instrument]]

    def sessions(self) -> list[date]:
        """Every day on or before `as_of` on which any instrument has a bar."""
        return sorted({b.day for bars in self._bars.values() for b in bars})

    def cash_rate(self) -> dict[date, float]:
        """The cash-rate series (percent a year) on or before `as_of`; empty if none was given."""
        return dict(self._cash_rate)


def _sorted(bars: Sequence[Bar]) -> bool:
    return all(a.day < b.day for a, b in itertools.pairwise(bars))


class Strategy(Protocol):
    """A strategy plug-in. `name` is its registry key; `params` its frozen parameters."""

    @property
    def name(self) -> str: ...

    def warmup_closes(self) -> int:
        """Closes per instrument the strategy needs before its first decision."""
        ...

    def decision_days(self, sessions: Sequence[date]) -> set[date]:
        """The closes in `sessions` that decide the next open's orders.

        `sessions` is the whole run's calendar, future days included, as the live trading
        calendar knows them; use only calendar facts, never anything learned from prices.
        """
        ...

    def targets(self, view: MarketView) -> Targets:
        """Target weights at `view.as_of`, from the view alone.

        Work in floats or set a Decimal context explicitly: the backtest engine calls this
        inside its own Decimal context (28 digits, rounding down), not Python's default.
        """
        ...
