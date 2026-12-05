"""A fingerprint of a backtest `Result`, and the synthetic cases it is pinned on.

`golden_trend.json` was written by the engine before the experiment platform's step 1
(commit a5f8494, trend wired into the engine). The generic engine running `TrendStrategy`
must reproduce every fingerprint exactly: the synthetic half of acceptance criterion AC1
(docs/exec-plans/active/2026-12-04-experiment-platform.md). Regenerating the file needs a
stated reason in the PR, like `regression.json`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from tests.backtest.synthetic import UNIVERSE, market
from tradingbot.domain.market import Bar, Instrument

STEPS = dict.fromkeys(UNIVERSE, Decimal("0.0001"))
QUARTERS = frozenset({3, 6, 9, 12})


def gappy_market() -> dict[Instrument, list[Bar]]:
    """The synthetic market with sessions missing for two funds (orders must wait)."""
    history = market(days=900, seed=11)
    return {
        i: [b for n, b in enumerate(bars) if not (i.ticker in {"BD", "EM"} and n % 17 in {3, 4})]
        for i, bars in history.items()
    }


def cases() -> dict[str, tuple[dict[Instrument, list[Bar]], dict[str, Any]]]:
    """Each case: a market and the trend parameters, costs and cash of one run."""
    base = market()
    gappy = gappy_market()
    return {
        "base": (base, {}),
        "sma150": (base, {"sma_days": 150}),
        "sma270": (base, {"sma_days": 270}),
        "vol8": (base, {"vol_target": 0.08}),
        "vol12": (base, {"vol_target": 0.12}),  # the cap never binds here: pins pass-through only
        "quarterly": (base, {"signal_months": QUARTERS}),
        "cost2x": (base, {"cost_per_side": Decimal("0.003")}),
        "gappy": (gappy, {}),
        "gappy-quarterly-2x": (gappy, {"signal_months": QUARTERS, "cost_per_side": Decimal("0.003")}),
        "small-cash": (base, {"initial_cash": Decimal(250)}),
    }


def fingerprint(result: Any) -> dict[str, str]:  # Any: the engine's Result, old or new
    def order(o: Any) -> list[str]:
        return [o.instrument.ticker, o.instrument.currency.value, o.side.value, str(o.quantity)]

    body: Mapping[str, Sequence[Any]] = {
        "equity": [[d.isoformat(), str(e)] for d, e in result.equity],
        "cash": [str(c) for c in result.cash],
        "fills": [
            [
                f.day.isoformat(),
                f.signal_day.isoformat(),
                f.instrument.ticker,
                f.side.value,
                str(f.quantity),
                str(f.price_gbp),
                str(f.cost),
                str(f.holding_after),
            ]
            for f in result.fills
        ],
        "decisions": [
            [d.isoformat(), x.reason, order(x.order), order(x.approved.order) if x.approved else None]
            for d, x in result.decisions
        ],
    }
    text = json.dumps(body, sort_keys=True)
    last: date = result.equity[-1][0]
    return {
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
        "final_equity": str(result.equity[-1][1]),
        "last_day": last.isoformat(),
        "fills": str(len(result.fills)),
        "decisions": str(len(result.decisions)),
    }
