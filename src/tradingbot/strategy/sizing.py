"""Sizing helpers shared by strategies: equal sleeves under a cap, and a volatility cap.

These are the trend rule's sleeve and volatility-cap functions (ADR-0015), placed in
`strategy` so that every strategy plug-in can use them: import contract 2b keeps `strategy`
and `portfolio` independent. `portfolio.weights` keeps identical copies for the live cycle
until the experiment platform's step 3 moves the cycle onto strategies; a test holds the two
equal until then (docs/exec-plans/tech-debt.md).
"""

from __future__ import annotations

import itertools
import math
import statistics
from collections.abc import Mapping, Sequence
from datetime import date

from tradingbot.domain.market import Bar, Instrument

SLEEVE_CAP = 0.25
VOL_TARGET = 0.10
VOL_DAYS = 60
TRADING_DAYS_PER_YEAR = 252


def daily_returns(bars: Sequence[Bar], as_of: date) -> list[float]:
    """Simple close-to-close returns from bars on or before `as_of` (the signal date)."""
    closes = [b.close for b in sorted(bars, key=lambda b: b.day) if b.day <= as_of]
    return [after / before - 1 for before, after in itertools.pairwise(closes)]


def sleeve_weights(signals: Mapping[Instrument, bool]) -> dict[Instrument, float]:
    """Each instrument is a fixed sleeve of min(1/N, 25%); a failing sleeve stays cash."""
    if not signals:
        return {}
    sleeve = min(1 / len(signals), SLEEVE_CAP)
    return {instrument: sleeve if held else 0.0 for instrument, held in signals.items()}


def vol_scaled(
    weights: Mapping[Instrument, float],
    returns: Mapping[Instrument, Sequence[float]],
    target: float = VOL_TARGET,
) -> dict[Instrument, float]:
    """Scale all weights down (never up) if estimated annual volatility exceeds `target`.

    The estimate uses the last VOL_DAYS daily returns of the weighted portfolio.
    """
    if not 0 < target < 1:  # also false for NaN
        raise ValueError(f"volatility target must be a fraction between 0 and 1, got {target}")
    held = {i: w for i, w in weights.items() if w > 0}
    if not held:
        return dict(weights)
    for instrument in held:
        if len(returns.get(instrument, ())) < VOL_DAYS:
            raise ValueError(f"{instrument.ticker}: need {VOL_DAYS} daily returns to estimate volatility")
        if not all(math.isfinite(r) for r in returns[instrument][-VOL_DAYS:]):
            raise ValueError(f"{instrument.ticker}: daily returns must be finite")
    portfolio = [sum(w * returns[i][-VOL_DAYS:][t] for i, w in held.items()) for t in range(VOL_DAYS)]
    vol = statistics.stdev(portfolio) * math.sqrt(TRADING_DAYS_PER_YEAR)
    scale = min(1.0, target / vol) if vol > 0 else 1.0
    return {i: w * scale for i, w in weights.items()}
