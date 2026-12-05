"""Long-or-cash trend signal (ADR-0015, docs/strategies/trend-long-or-cash.md).

Pure: callers pass bars; nothing here reads data or the clock.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from tradingbot.domain.market import Bar, Instrument
from tradingbot.strategy.base import Detail, MarketView, Targets
from tradingbot.strategy.sizing import VOL_DAYS, VOL_TARGET, daily_returns, sleeve_weights, vol_scaled

SMA_DAYS = 210  # about 10 months of trading days, including the signal day


def in_trend(closes: Sequence[float], days: int = SMA_DAYS) -> bool:
    """True when the last close is above the simple average of the last `days` closes.

    `days` is SMA_DAYS in production; other values exist only for logged stability trials.
    """
    if days < 2:  # noqa: PLR2004 - an average needs two days
        raise ValueError(f"the average needs at least 2 days, got {days}")
    if len(closes) < days:
        return False
    window = closes[-days:]
    return window[-1] > sum(window) / days


def signals(
    history: Mapping[Instrument, Sequence[Bar]], as_of: date, days: int = SMA_DAYS
) -> dict[Instrument, bool]:
    """The trend signal for each instrument, using only bars on or before `as_of`."""
    return {
        instrument: in_trend([b.close for b in sorted(bars, key=lambda b: b.day) if b.day <= as_of], days)
        for instrument, bars in history.items()
    }


def month_end_days(days: Iterable[date]) -> set[date]:
    """The last trading day of each month that is complete in `days`.

    The final month is left out: without a later day we can't know it has ended.
    """
    last: dict[tuple[int, int], date] = {}
    for day in days:
        key = (day.year, day.month)
        last[key] = max(day, last.get(key, day))
    final = max(last, default=None)
    return {day for key, day in last.items() if key != final}


@dataclass(frozen=True)
class TrendParams:
    """The trend rule's parameters: the spec's values by default; others only for logged trials."""

    sma_days: int = SMA_DAYS
    vol_target: float = VOL_TARGET
    # Calendar months whose last trading day decides; None (the spec) means every month.
    # Other values exist only for logged strategy trials (trend-quarterly.md).
    signal_months: frozenset[int] | None = None

    def __post_init__(self) -> None:
        if self.signal_months is not None:
            months = frozenset(self.signal_months)  # an experiment file gives a list
            if not months or not months <= frozenset(range(1, 13)):
                raise ValueError(f"signal_months must be calendar months 1-12, got {sorted(months)}")
            object.__setattr__(self, "signal_months", months)
        if self.sma_days < 2:  # noqa: PLR2004 - an average needs two days
            raise ValueError(f"sma_days must be at least 2, got {self.sma_days}")
        if not 0 < self.vol_target < 1:  # also false for NaN
            raise ValueError(f"vol_target must be a fraction between 0 and 1, got {self.vol_target}")


@dataclass(frozen=True)
class TrendStrategy:
    """Long-or-cash trend as a strategy plug-in: each fund is a sleeve of min(1/N, 25%) held
    while its close is above its average, then all sleeves are scaled to the volatility cap."""

    params: TrendParams = TrendParams()

    @property
    def name(self) -> str:
        return "trend"

    def warmup_closes(self) -> int:
        return max(self.params.sma_days, VOL_DAYS + 1)

    def decision_days(self, sessions: Sequence[date]) -> set[date]:
        months = self.params.signal_months
        return {d for d in month_end_days(sessions) if months is None or d.month in months}

    def targets(self, view: MarketView) -> Targets:
        days = self.params.sma_days
        closes = {i: view.closes(i) for i in view.instruments}
        held = {i: in_trend(c, days) for i, c in closes.items()}
        sleeves = sleeve_weights(held)
        returns = {i: daily_returns(view.bars(i), view.as_of) for i in view.instruments}
        weights = vol_scaled(sleeves, returns, self.params.vol_target)
        details: dict[Instrument, dict[str, Detail]] = {
            i: {
                "close": c[-1] if c else None,
                "average": sum(c[-days:]) / days if len(c) >= days else None,
                "in_trend": held[i],
                "scale": weights[i] / sleeves[i] if sleeves[i] > 0 else None,
            }
            for i, c in closes.items()
        }
        return Targets(weights, details)
