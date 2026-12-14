"""The gate's criteria library, its profiles, and the frictionless benchmarks (ADR-0021, ADR-0022).

A criterion reads an `Evaluation` (the gate-cost runs, benchmarks and checks of one
experiment) and returns a `Row`: what it tests, the figures, and pass, fail or None (not yet
decidable, such as the hold-out before its one look). A profile is an ordered list of
criteria: `trend-v1` is the original gate of trials 1 and 2 (docs/strategies/
trend-long-or-cash.md). ADR-0022's `profit-first`, with each spec's own claim as criterion 3,
follows in the next slice of the platform's step 2.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from research.validation import (
    TRADING_DAYS,
    Window,
    annual_sharpe,
    deflated_sharpe,
    drawdown_quantile,
    max_drawdown,
    returns_of,
)
from tradingbot.backtest.engine import Result
from tradingbot.domain.market import Bar, Instrument, price_money

TOLERANCE = 1e-9  # absorbs float rounding at a boundary, far below any real figure's precision


@dataclass(frozen=True)
class Run:
    """One backtest run, its statistics taken from the evaluation start."""

    name: str  # in the trial log: the experiment's prefix plus the run's name
    label: str
    costs: str
    cash: str
    params: Mapping[str, Any]
    result: Result
    days: list[date]
    equity: list[float]

    @property
    def returns(self) -> list[float]:
        return returns_of(self.equity)


def per_day_sharpe(returns: Sequence[float]) -> float:
    sd = statistics.stdev(returns) if len(returns) > 1 else 0.0
    return 0.0 if sd == 0 else statistics.fmean(returns) / sd


def summary(days: Sequence[date], equity: Sequence[float]) -> dict[str, float]:
    years = (days[-1] - days[0]).days / 365.25
    returns = returns_of(equity)
    return {
        "cagr": (equity[-1] / equity[0]) ** (1 / years) - 1 if years > 0 else 0.0,
        "volatility": statistics.stdev(returns) * math.sqrt(TRADING_DAYS) if len(returns) > 1 else 0.0,
        "sharpe": annual_sharpe(returns),
        "max_drawdown": max_drawdown(equity),
        "years": years,
    }


@dataclass(frozen=True)
class BenchmarkSeries:
    name: str
    short: str
    days: list[date]
    equity: list[float]


@dataclass(frozen=True)
class Evaluation:
    base: Run  # gate costs, base cash
    neighbours: Sequence[Run]  # gate costs, base cash
    others: Sequence[Run]  # every other run
    benchmarks: Mapping[str, BenchmarkSeries]  # by key; the first is the primary
    gate_costs: str
    samples: int
    seed: int
    block: int
    lookahead_ok: bool
    windows: Sequence[Window] = ()
    prior_gate: Sequence[float] = ()  # earlier experiments' logged per-day Sharpes, gate costs
    prior_all: Sequence[float] = ()
    holdout: Run | None = None  # the one look: statistics from the first hold-out session
    figures: dict[str, float] = field(default_factory=dict)  # filled in by the criteria

    @property
    def primary(self) -> BenchmarkSeries:
        return next(iter(self.benchmarks.values()))

    def benchmark(self, key: str | None) -> BenchmarkSeries:
        return self.primary if key is None else self.benchmarks[key]


@dataclass(frozen=True)
class Row:
    criterion: str
    figures: str
    ok: bool | None


Criterion = Callable[..., Row]


def lookahead(ev: Evaluation, *, label: str) -> Row:
    ok = ev.lookahead_ok
    return Row(label, "same decisions and fills" if ok else "decisions differ", ok)


def stability(ev: Evaluation, *, label: str, min_fraction: float) -> Row:
    """Every neighbour reaches `min_fraction` of the base Sharpe; a base at or below zero fails."""
    base = annual_sharpe(ev.base.returns)
    sharpes = {n.name: annual_sharpe(n.returns) for n in ev.neighbours}
    ratios = {n: (v / base if base > 0 else 0.0) for n, v in sharpes.items()}
    ok = base > 0 and all(v >= min_fraction * base for v in sharpes.values())
    return Row(label, ", ".join(f"{n} {r:.0%}" for n, r in ratios.items()), ok)


def sharpe_and_deflated_sharpe_above(ev: Evaluation, *, label: str, sharpe: float, dsr: float) -> Row:
    """Sharpe above `sharpe`, and the Deflated Sharpe above `dsr` counting both the gate-cost
    configurations and every run (with earlier experiments' logged ones): both must pass."""
    s = annual_sharpe(ev.base.returns)
    configs = [*ev.prior_gate, *(per_day_sharpe(t.returns) for t in (ev.base, *ev.neighbours))]
    runs = [*ev.prior_all, *(per_day_sharpe(t.returns) for t in (ev.base, *ev.neighbours, *ev.others))]
    d_configs, d_runs = deflated_sharpe(ev.base.returns, configs), deflated_sharpe(ev.base.returns, runs)
    ev.figures.update(dsr_configs=d_configs, dsr_runs=d_runs, configurations=len(configs), runs=len(runs))
    figures = (
        f"Sharpe {s:.2f}; DSR {d_configs:.3f} ({len(configs)} configurations), "
        f"{d_runs:.3f} ({len(runs)} runs)"
    )
    return Row(label, figures, s > sharpe and d_configs > dsr and d_runs > dsr)


def bootstrap_dd95_at_most(ev: Evaluation, *, label: str, limit: float) -> Row:
    p95 = drawdown_quantile(ev.base.returns, q=0.95, samples=ev.samples, seed=ev.seed, mean_block=ev.block)
    ev.figures["p95"] = p95
    years = summary(ev.base.days, ev.base.equity)["years"]
    return Row(label, f"{p95:.1%} over {years:.1f} years", p95 <= limit)


def max_dd_at_most(ev: Evaluation, *, label: str, fraction: float, benchmark: str | None = None) -> Row:
    """The base's maximum drawdown is at most `fraction` of the benchmark's (the boundary passes)."""
    b = ev.benchmark(benchmark)
    dd, bench = max_drawdown(ev.base.equity), max_drawdown(b.equity)
    limit = f" (limit {fraction * bench:.1%})" if fraction != 1 else ""
    return Row(label, f"{dd:.1%} against {b.short} {bench:.1%}{limit}", dd <= fraction * bench + TOLERANCE)


def holdout_no_worse_than_worst_window(ev: Evaluation, *, label: str) -> Row:
    """The hold-out's Sharpe is at least the worst development 5-year window's, and its maximum
    drawdown no deeper than the deepest window's; None until the one look."""
    if ev.holdout is None or not ev.windows:
        return Row(label, "needs the hold-out", None)
    s = summary(ev.holdout.days, ev.holdout.equity)
    worst_sharpe = min(w.sharpe for w in ev.windows)
    worst_dd = max(w.max_drawdown for w in ev.windows)
    ok = s["sharpe"] >= worst_sharpe and s["max_drawdown"] <= worst_dd + TOLERANCE
    figures = (
        f"Sharpe {s['sharpe']:.2f} (worst window {worst_sharpe:.2f}); max drawdown "
        f"{s['max_drawdown']:.1%} (deepest window {worst_dd:.1%})"
    )
    return Row(label, figures, ok)


CRITERIA: Mapping[str, Criterion] = {
    "lookahead": lookahead,
    "stability": stability,
    "sharpe_and_deflated_sharpe_above": sharpe_and_deflated_sharpe_above,
    "bootstrap_dd95_at_most": bootstrap_dd95_at_most,
    "max_dd_at_most": max_dd_at_most,
    "holdout_no_worse_than_worst_window": holdout_no_worse_than_worst_window,
}

CLAIM = "claim"  # a profile's placeholder for the spec's own criterion 3 rows


def profile(name: str, gate_costs: str) -> list[tuple[str, dict[str, Any]] | str]:
    """The profile's criteria in order, as (criterion, params) pairs; CLAIM marks where the
    experiment's claim rows go."""
    look = (
        "lookahead",
        {
            "label": "Lookahead: a run on data cut after a mid-window decision day decides the same "
            "(catches peeks of 2+ trading days; one-day peeks and corporate actions: "
            "tests/backtest/test_engine.py)"
        },
    )
    stable = (
        "stability",
        {
            "label": f"Stability: every neighbour at least 75% of the base Sharpe ({gate_costs} costs)",
            "min_fraction": 0.75,
        },
    )
    first = (
        "sharpe_and_deflated_sharpe_above",
        {
            "label": f"1. Net Sharpe above 0.5 and Deflated Sharpe above 0.90 ({gate_costs} costs)",
            "sharpe": 0.5,
            "dsr": 0.90,
        },
    )
    second = (
        "bootstrap_dd95_at_most",
        {"label": "2. 95th-percentile simulated maximum drawdown at most 20%", "limit": 0.20},
    )
    fourth = (
        "holdout_no_worse_than_worst_window",
        {"label": "4. Hold-out no worse than the worst development 5-year window"},
    )
    if name == "trend-v1":
        third = (
            "max_dd_at_most",
            {"label": "3. Maximum drawdown at most two-thirds of 1/N's", "fraction": 2 / 3},
        )
        return [look, stable, first, second, third, fourth]
    raise KeyError(f"unknown gate profile {name!r}; known: {sorted(PROFILES)}")


PROFILES = frozenset({"trend-v1"})  # profit-first (ADR-0022) arrives with Spec A's needs


def evaluate(ev: Evaluation, gate: str, claim: Sequence[Mapping[str, Any]] = ()) -> list[Row]:
    rows = []
    for item in profile(gate, ev.gate_costs):
        if item == CLAIM:
            for c in claim:
                params = {k: v for k, v in c.items() if k != "criterion"}
                rows.append(CRITERIA[str(c["criterion"])](ev, **params))
            continue
        assert not isinstance(item, str)  # noqa: S101 - narrowing for the type checker
        name, params = item
        rows.append(CRITERIA[name](ev, **params))
    return rows


def go(rows: Sequence[Row]) -> bool:
    return all(r.ok for r in rows if r.ok is not None)


# --- benchmarks: frictionless, so a float calculation is exact ------------------------------
def _gbp_closes(history: Mapping[Instrument, Sequence[Bar]]) -> dict[Instrument, dict[date, float]]:
    return {
        i: {b.day: float(price_money(i, b.close).to_gbp().amount) for b in bars}
        for i, bars in history.items()
    }


def equal_weight_held(
    history: Mapping[Instrument, Sequence[Bar]], initial: float
) -> tuple[list[date], list[float]]:
    """1/N bought at the closes of the first day every fund trades, never rebalanced, no costs
    (trials 1 and 2's benchmark: research.validation.buy_and_hold, with its days)."""
    closes = _gbp_closes(history)
    common = sorted(set.intersection(*(set(c) for c in closes.values())))
    shares = {i: initial / len(closes) / c[common[0]] for i, c in closes.items()}
    return common, [sum(shares[i] * c[d] for i, c in closes.items()) for d in common]
