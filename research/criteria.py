"""The gate's criteria library, its profiles, and the frictionless benchmarks (ADR-0021, ADR-0022).

A criterion reads an `Evaluation` (the gate-cost runs, benchmarks and checks of one
experiment) and returns a `Row`: what it tests, the figures, and pass, fail or None (not yet
decidable, such as the hold-out before its one look). A profile is an ordered list of
criteria: `trend-v1` is the original gate of trials 1 and 2 (docs/strategies/
trend-long-or-cash.md). `profit-first` is ADR-0022's: each spec's own claim (its `[[claim]]`
rows) is criterion 3, and criterion 5 is CAGR and Sharpe above 1/N-7's. `profit-first-intraday`
is the same without the untouched-period row (ADR-0022 point 5 is for daily specs' pre-2014
history; Spec C's window starts in 2016), with the intraday harness's lookahead check.

Sharpe is measured over the rate cash earns in the base case (ADR-0022: "Sharpe is measured
over the rate used"): every Sharpe uses daily returns in excess of that day's cash return.
With no interest the cash return is 0, so the trend-v1 figures are unchanged.
"""

from __future__ import annotations

import bisect
import itertools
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
from tradingbot.domain.market import Bar, Instrument, price_money

TOLERANCE = 1e-9  # absorbs float rounding at a boundary, far below any real figure's precision
DAYS_PER_YEAR = 365  # cash accrues per calendar day, as the engine credits it


@dataclass(frozen=True)
class CashRate:
    """Cash's yearly rate as a fraction, the latest on or before each day; empty: no interest."""

    days: tuple[date, ...] = ()
    rates: tuple[float, ...] = ()

    def on(self, day: date) -> float:
        k = bisect.bisect_right(self.days, day) - 1
        return self.rates[k] if k >= 0 else 0.0

    def returns(self, days: Sequence[date]) -> list[float]:
        """Each step's return on £1 of cash, accrued as the engine does: the previous session's
        rate times the calendar days between sessions."""
        return [self.on(a) * (b - a).days / DAYS_PER_YEAR for a, b in itertools.pairwise(days)]


NO_INTEREST = CashRate()


def excess_of(returns: Sequence[float], days: Sequence[date], rate: CashRate) -> list[float]:
    if not rate.days:
        return list(returns)
    return [r - c for r, c in zip(returns, rate.returns(days), strict=True)]


def excess_equity(days: Sequence[date], equity: Sequence[float], rate: CashRate) -> list[float]:
    """An equity curve grown by the excess returns, so window Sharpes are over the cash rate."""
    out = [equity[0]]
    for r in excess_of(returns_of(equity), days, rate):
        out.append(out[-1] * (1 + r))
    return out


@dataclass(frozen=True)
class Run:
    """One backtest run, its statistics taken from the evaluation start."""

    name: str  # in the trial log: the experiment's prefix plus the run's name
    label: str
    costs: str
    cash: str
    params: Mapping[str, Any]
    days: list[date]
    equity: list[float]
    rate: CashRate = NO_INTEREST  # the rate its Sharpe is measured over (the base cash setting's)

    @property
    def returns(self) -> list[float]:
        return returns_of(self.equity)

    @property
    def excess(self) -> list[float]:
        return excess_of(self.returns, self.days, self.rate)


def per_day_sharpe(returns: Sequence[float]) -> float:
    sd = statistics.stdev(returns) if len(returns) > 1 else 0.0
    return 0.0 if sd == 0 else statistics.fmean(returns) / sd


def summary(days: Sequence[date], equity: Sequence[float], rate: CashRate = NO_INTEREST) -> dict[str, float]:
    years = (days[-1] - days[0]).days / 365.25
    returns = returns_of(equity)
    return {
        "cagr": (equity[-1] / equity[0]) ** (1 / years) - 1 if years > 0 else 0.0,
        "volatility": statistics.stdev(returns) * math.sqrt(TRADING_DAYS) if len(returns) > 1 else 0.0,
        "sharpe": annual_sharpe(excess_of(returns, days, rate)),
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
    trials: int | None = None  # a pinned N of configurations (planned ones included)
    holdout: Run | None = None  # the one look: statistics from the first hold-out session
    rate: CashRate = NO_INTEREST  # the base cash setting's: every Sharpe is over it
    pools: Mapping[str, tuple[date, date | None]] = field(default_factory=dict)  # name: [start, end)
    legs: Mapping[str, float] = field(default_factory=dict)  # a rule's legs: each one's return alone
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


def lookahead(ev: Evaluation, *, label: str, same: str = "same decisions and fills") -> Row:
    ok = ev.lookahead_ok
    return Row(label, same if ok else "decisions differ", ok)


def stability(ev: Evaluation, *, label: str, min_fraction: float) -> Row:
    """Every neighbour reaches `min_fraction` of the base Sharpe; a base at or below zero fails."""
    base = annual_sharpe(ev.base.excess)
    sharpes = {n.name: annual_sharpe(n.excess) for n in ev.neighbours}
    ratios = {n: (v / base if base > 0 else 0.0) for n, v in sharpes.items()}
    ok = base > 0 and all(v >= min_fraction * base for v in sharpes.values())
    return Row(label, ", ".join(f"{n} {r:.0%}" for n, r in ratios.items()), ok)


def sharpe_and_deflated_sharpe_above(ev: Evaluation, *, label: str, sharpe: float, dsr: float) -> Row:
    """Sharpe above `sharpe`, and the Deflated Sharpe above `dsr` counting both the gate-cost
    configurations and every run (with earlier experiments' logged ones): both must pass. A
    pinned `ev.trials` sets the configurations' N; their logged Sharpes still give the spread."""
    s = annual_sharpe(ev.base.excess)
    configs = [*ev.prior_gate, *(per_day_sharpe(t.excess) for t in (ev.base, *ev.neighbours))]
    runs = [*ev.prior_all, *(per_day_sharpe(t.excess) for t in (ev.base, *ev.neighbours, *ev.others))]
    n = len(configs) if ev.trials is None else max(ev.trials, len(configs))  # a rerun can add more
    d_configs, d_runs = deflated_sharpe(ev.base.excess, configs, n), deflated_sharpe(ev.base.excess, runs)
    ev.figures.update(
        dsr_configs=d_configs, dsr_runs=d_runs, configurations=n, logged=len(configs), runs=len(runs)
    )
    figures = f"Sharpe {s:.2f}; DSR {d_configs:.3f} ({n} configurations), {d_runs:.3f} ({len(runs)} runs)"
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
    s = summary(ev.holdout.days, ev.holdout.equity, ev.holdout.rate)
    worst_sharpe = min(w.sharpe for w in ev.windows)
    worst_dd = max(w.max_drawdown for w in ev.windows)
    ok = s["sharpe"] >= worst_sharpe and s["max_drawdown"] <= worst_dd + TOLERANCE
    figures = (
        f"Sharpe {s['sharpe']:.2f} (worst window {worst_sharpe:.2f}); max drawdown "
        f"{s['max_drawdown']:.1%} (deepest window {worst_dd:.1%})"
    )
    return Row(label, figures, ok)


def beats_benchmark(
    ev: Evaluation, *, label: str, benchmark: str, cagr: bool = True, sharpe: bool = True
) -> Row:
    """The base's CAGR and/or Sharpe strictly above the benchmark's over the same window."""
    b = ev.benchmark(benchmark)
    mine = summary(ev.base.days, ev.base.equity, ev.base.rate)
    theirs = summary(b.days, b.equity, ev.rate)
    parts, ok = [], True
    if cagr:
        parts.append(f"CAGR {mine['cagr']:.1%} against {b.short} {theirs['cagr']:.1%}")
        ok = ok and mine["cagr"] > theirs["cagr"]
    if sharpe:
        parts.append(f"Sharpe {mine['sharpe']:.2f} against {b.short} {theirs['sharpe']:.2f}")
        ok = ok and mine["sharpe"] > theirs["sharpe"]
    return Row(label, "; ".join(parts), ok and bool(parts))


def pool_sharpe_above(ev: Evaluation, *, label: str, pool: str, sharpe: float) -> Row:
    """The base's Sharpe over its days inside one pool alone, strictly above `sharpe`; a window
    with no such days fails, because the part must clear on its own."""
    start, end = ev.pools[pool]
    inside = [k for k, d in enumerate(ev.base.days) if d >= start and (end is None or d < end)]
    if len(inside) < 3:  # noqa: PLR2004 - two returns at least
        return Row(label, f"no days in the {pool} pool", False)
    days = ev.base.days[inside[0] : inside[-1] + 1]
    part = ev.base.equity[inside[0] : inside[-1] + 1]
    s = summary(days, part, ev.base.rate)
    return Row(label, f"Sharpe {s['sharpe']:.2f} from {days[0]} to {days[-1]}", s["sharpe"] > sharpe)


def legs_return_positive(ev: Evaluation, *, label: str) -> Row:
    """Every leg of the base rule earns a positive return over the window on its own (at the gate
    costs, with no interest: the effect alone); a rule without legs fails."""
    figures = ", ".join(f"{name} {r:+.1%}" for name, r in ev.legs.items())
    return Row(label, figures or "no legs", bool(ev.legs) and all(r > 0 for r in ev.legs.values()))


def period_return_positive(  # noqa: PLR0913 - the period and the run that are read
    ev: Evaluation, *, label: str, costs: str, cash: str, start: date, end: date
) -> Row:
    """The base configuration's return from `start` to `end` (both inclusive), at a cost level
    and cash setting, strictly positive; a period with no days in the run fails."""
    run = next(
        (r for r in (ev.base, *ev.others) if (r.label, r.costs, r.cash) == (ev.base.label, costs, cash)), None
    )
    if run is None:
        return Row(label, f"no base run at {costs} costs, cash {cash}", False)
    inside = [k for k, d in enumerate(run.days) if start <= d <= end]
    if not inside or inside[0] == 0:
        return Row(label, f"the run has no days from {start} to {end}", False)
    r = run.equity[inside[-1]] / run.equity[inside[0] - 1] - 1
    return Row(label, f"{r:+.1%} from {run.days[inside[0]]} to {run.days[inside[-1]]}", r > 0)


CRITERIA: Mapping[str, Criterion] = {
    "lookahead": lookahead,
    "stability": stability,
    "sharpe_and_deflated_sharpe_above": sharpe_and_deflated_sharpe_above,
    "bootstrap_dd95_at_most": bootstrap_dd95_at_most,
    "max_dd_at_most": max_dd_at_most,
    "holdout_no_worse_than_worst_window": holdout_no_worse_than_worst_window,
    "beats_benchmark": beats_benchmark,
    "pool_sharpe_above": pool_sharpe_above,
    "legs_return_positive": legs_return_positive,
    "period_return_positive": period_return_positive,
}

CLAIM = "claim"  # where a profile puts the experiment's own criterion 3 rows
# A claim must always decide: the hold-out row waits for its look (None), which go() skips
CLAIMABLE = frozenset(CRITERIA) - {"holdout_no_worse_than_worst_window", "lookahead"}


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
    if name in {"profit-first", "profit-first-intraday"}:
        no_deeper = (
            "max_dd_at_most",
            {"label": "3. Maximum drawdown no deeper than 1/N-7's", "fraction": 1.0, "benchmark": ONE_N_7},
        )
        fifth = (
            "beats_benchmark",
            {"label": f"5. CAGR and Sharpe above 1/N-7's ({gate_costs} costs)", "benchmark": ONE_N_7},
        )
        untouched = (
            "pool_sharpe_above",
            {
                "label": "Untouched period (before 2014-06-09) on its own: Sharpe above 0.5",
                "pool": "untouched",
                "sharpe": 0.5,
            },
        )
        if (
            name == "profit-first-intraday"
        ):  # ADR-0022's untouched period is for daily specs' pre-2014 history
            look = (
                "lookahead",
                {
                    "label": "Lookahead: every position is the same with the prices after its "
                    "decision scaled up or down (Spec C: the bars from the signal time on and the "
                    "close; Spec D: every price after each leg's entry minute, entry fills too)",
                    "same": "same positions",
                },
            )
            return [look, stable, first, second, CLAIM, no_deeper, fifth, fourth]
        return [look, stable, first, second, CLAIM, no_deeper, fifth, untouched, fourth]
    raise KeyError(f"unknown gate profile {name!r}; known: {sorted(PROFILES)}")


PROFILES = frozenset({"trend-v1", "profit-first", "profit-first-intraday"})
ONE_N_7 = "1n7"  # the benchmark key profit-first needs: ADR-0022's 1/N-7
NEEDS: Mapping[str, tuple[str, ...]] = {"profit-first": ("untouched",)}  # pools a profile reads


def evaluate(ev: Evaluation, gate: str, claim: Sequence[Mapping[str, Any]] = ()) -> list[Row]:
    rows = []
    for item in profile(gate, ev.gate_costs):
        if isinstance(item, str):  # CLAIM: the spec's own criterion 3, in its file's order
            rows += [
                CRITERIA[str(c["criterion"])](ev, **{k: v for k, v in c.items() if k != "criterion"})
                for c in claim
            ]
            continue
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


def static_mix(days: Sequence[date], equity: Sequence[float], exposure: float, rate: CashRate) -> list[float]:
    """`exposure` of a series and the rest in cash at `rate`, reset to those weights every
    session at no cost (Spec B's static mix), starting at the series' first value."""
    out = [equity[0]]
    for r, c in zip(returns_of(equity), rate.returns(days), strict=True):
        out.append(out[-1] * (1 + exposure * r + (1 - exposure) * c))
    return out


def equal_weight_held(
    history: Mapping[Instrument, Sequence[Bar]], initial: float
) -> tuple[list[date], list[float]]:
    """1/N bought at the closes of the first day every fund trades, never rebalanced, no costs
    (trials 1 and 2's benchmark: research.validation.buy_and_hold, with its days)."""
    closes = _gbp_closes(history)
    common = sorted(set.intersection(*(set(c) for c in closes.values())))
    shares = {i: initial / len(closes) / c[common[0]] for i, c in closes.items()}
    return common, [sum(shares[i] * c[d] for i, c in closes.items()) for d in common]


def equal_weight_yearly(
    history: Mapping[Instrument, Sequence[Bar]], initial: float, *, start: date, join_closes: int
) -> tuple[list[date], list[float]]:
    """1/N from `start`, no costs (ADR-0022's 1/N-7 and Spec A's own 1/N): equal weights in the
    funds that have joined, reset at the first session of each year and whenever a fund joins.
    A fund joins once it has `join_closes` closes (at least one); a fund with no close on a day
    is valued at its last close."""
    closes = _gbp_closes(history)
    days = sorted({d for c in closes.values() for d in c})
    count = dict.fromkeys(closes, 0)
    last: dict[Instrument, float] = {}
    units: dict[Instrument, float] = {}
    value, year = initial, None
    out_days, out = [], []
    for day in days:
        for i, c in closes.items():
            if day in c:
                count[i] += 1
                last[i] = c[day]
        if day < start:
            continue
        if units:
            value = sum(u * last[i] for i, u in units.items())
        joined = [i for i in closes if count[i] >= max(join_closes, 1)]
        if joined and (day.year != year or set(joined) != set(units)):
            units = {i: value / len(joined) / last[i] for i in joined}
        year = day.year
        out_days.append(day)
        out.append(value)
    return out_days, out
