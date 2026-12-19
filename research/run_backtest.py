"""Phase 1 step 8b: the frozen strategy on the development data, validation and the gate.

    PYTHONPATH=src uv run python -m research.run_backtest --data <folder> --report <file.md>

`<folder>` holds the owner's export: `manifest.json` and `dev/*.csv`. It never enters the
repo (EODHD's terms; the repo is public, ADR-0014). The runner refuses a folder that doesn't
match its manifest or that holds any hold-out data, runs the 14 logged trials (the spec's
parameters and six stability neighbours, each at 1x and 2x costs) from one evaluation start,
and writes a report with the gate table. Only summary statistics leave this script.
Gate readings: docs/strategies/trend-long-or-cash.md ("Gate interpretations").
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import statistics
import subprocess
import sys
import tomllib
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from research.validation import (
    TRADING_DAYS,
    annual_sharpe,
    buy_and_hold,
    deflated_sharpe,
    drawdown_quantile,
    load_bars_csv,
    log_trial,
    longest_losing_run,
    longest_under_water,
    max_drawdown,
    monthly_returns,
    returns_of,
    rolling_windows,
    streak_quantiles,
    window_ending,
)
from tradingbot.backtest.engine import BacktestConfig, CostModel, Result, run
from tradingbot.domain.market import Bar, Instrument
from tradingbot.domain.money import Currency
from tradingbot.strategy.trend import TrendParams, TrendStrategy, month_end_days

ROOT = Path(__file__).resolve().parents[1]
UNIVERSE = ROOT / "research" / "universe.toml"
TRIAL_LOG = ROOT / "research" / "trial-log.md"
REPLAY_NOTE = "**Replay** of a logged trial through the current code; nothing was added to the trial log."

INITIAL_CASH = Decimal(1000)  # the real account size
STEP = Decimal("0.001")  # Trading 212's quantity step (owner's API check, 2026-11-23)
COST = Decimal("0.0015")  # per side, the spec's 1x
EVALUATION_CLOSES = 270  # the longest neighbour's average: every trial can signal from the start
BOOT_SEED = 20261129
BOOT_SAMPLES = 5000
BOOT_BLOCK = 20

BASE = ("base", 210, 0.10)
NEIGHBOURS = (
    ("sma150", 150, 0.10),
    ("sma180", 180, 0.10),
    ("sma240", 240, 0.10),
    ("sma270", 270, 0.10),
    ("vol5", 210, 0.05),
    ("vol15", 210, 0.15),
)
GATE_SHARPE = 0.5
GATE_DSR = 0.90
GATE_DRAWDOWN_P95 = 0.20
GATE_DRAWDOWN_RATIO = 2 / 3
STABILITY = 0.75
QUARTERS = frozenset({3, 6, 9, 12})


@dataclass(frozen=True)
class TrialSet:
    """One strategy trial's runs (docs/strategies). Trial 1 is the original rule; trial 2
    (trend-quarterly.md) is the same rule acted on at quarter ends, with its inputs pinned."""

    number: int
    prefix: str  # in the trial log's name column ("" for trial 1, "t2-")
    signal_months: frozenset[int] | None
    evaluation_start: date | None  # None: the first month end with EVALUATION_CLOSES closes
    manifest_sha256: str | None = None  # pinned export
    series_start: date | None = None
    return_days: int | None = None
    funds: frozenset[str] | None = None  # the traded tickers, pinned
    reference: str = ""  # an earlier trial's figures to report beside this one's

    @property
    def suffix(self) -> str:
        return "" if self.signal_months is None else "-q"


SEVEN = frozenset({"VWRP", "VUKE", "EMIM", "IGLT", "VAGP", "INXG", "SGLN"})
# Both trials ran on the owner's 2026-11 export (docs/strategies/results/2026-11-29-*.md); a later
# export gives some funds older proxies, so replays and reruns are pinned to that one.
TRIAL_1 = TrialSet(
    1,
    "",
    None,
    None,
    manifest_sha256="0ccb09ff4b59279a0e52d4886007cdc4076ce5cadb4ed6e5b47dda7a4b0e6e2f",
    series_start=date(2014, 6, 9),
    return_days=1878,
    funds=SEVEN,
)
TRIAL_2 = TrialSet(
    2,
    "t2-",
    QUARTERS,
    date(2015, 7, 31),
    manifest_sha256="0ccb09ff4b59279a0e52d4886007cdc4076ce5cadb4ed6e5b47dda7a4b0e6e2f",
    series_start=date(2014, 6, 9),
    return_days=1878,
    funds=SEVEN,
    reference="trial 1 (monthly): turnover 224% of equity a year; costs £55.60 in all",
)
TRIAL_SETS = {1: TRIAL_1, 2: TRIAL_2}


class DevFolderError(Exception):
    pass


# --- the folder ------------------------------------------------------------------------------
def read_universe(path: Path = UNIVERSE) -> tuple[date, dict[str, str]]:
    raw = tomllib.loads(path.read_text())
    return date.fromisoformat(raw["hold_out_start"]), {str(f["ticker"]): str(f["role"]) for f in raw["fund"]}


def verify(folder: Path, universe: Path = UNIVERSE) -> dict[str, Any]:
    """The manifest, once the folder is shown to be exactly the development export."""
    try:
        manifest: dict[str, Any] = json.loads((folder / "manifest.json").read_text())
    except (OSError, ValueError) as error:
        raise DevFolderError(f"no readable manifest.json in {folder}") from error
    hold_out, _ = read_universe(universe)
    if manifest.get("hold_out_start") != hold_out.isoformat():
        raise DevFolderError(
            f"manifest hold_out_start {manifest.get('hold_out_start')} is not the universe's {hold_out}"
        )
    if (folder / "holdout").exists():
        raise DevFolderError(
            "the folder holds hold-out data: remove holdout/ (the spec opens it once, later)"
        )
    funds = manifest["funds"]
    present = {p.name for p in (folder / "dev").glob("*.csv")}
    expected = {f"{ticker}.csv" for ticker in funds}
    if present != expected:
        raise DevFolderError(
            f"dev/ files differ from the manifest: extra {sorted(present - expected)}, "
            f"missing {sorted(expected - present)}"
        )
    for ticker, info in funds.items():
        path = folder / "dev" / f"{ticker}.csv"
        if hashlib.sha256(path.read_bytes()).hexdigest() != info["dev_sha256"]:
            raise DevFolderError(f"{path.name} does not match its manifest hash")
        with path.open(newline="") as file:
            late = [row["date"] for row in csv.DictReader(file) if row["date"] >= hold_out.isoformat()]
        if late:
            raise DevFolderError(f"{path.name} has dates on or after the hold-out start ({late[0]})")
    return manifest


def load_trade_history(
    folder: Path, manifest: Mapping[str, Any], universe: Path = UNIVERSE
) -> dict[Instrument, list[Bar]]:
    """The traded funds only (never a benchmark), every series trimmed to the first day all of
    them have, so every year is the same seven-fund strategy (gate interpretation 1)."""
    _, roles = read_universe(universe)
    history = {}
    for ticker, info in manifest["funds"].items():
        if roles.get(ticker) != "trade":
            continue
        instrument = Instrument(ticker, Currency(info["currency"]))
        history[instrument] = load_bars_csv(folder / "dev" / f"{ticker}.csv", instrument)
    if sorted(i.ticker for i in history) != sorted(t for t, r in roles.items() if r == "trade"):
        raise DevFolderError("the folder doesn't hold every traded fund of the universe")
    start = max(bars[0].day for bars in history.values())
    return {i: [b for b in bars if b.day >= start] for i, bars in history.items()}


def evaluation_start(history: Mapping[Instrument, Sequence[Bar]], closes: int = EVALUATION_CLOSES) -> date:
    """The first month end on which every fund has `closes` closes: the same start for every
    trial and for 1/N (gate interpretation 1)."""
    days = sorted({b.day for bars in history.values() for b in bars})
    for month_end in sorted(month_end_days(days)):
        if all(sum(1 for b in bars if b.day <= month_end) >= closes for bars in history.values()):
            return month_end
    raise DevFolderError(f"no month end with {closes} closes for every fund")


# --- trials ----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Trial:
    name: str
    sma_days: int
    vol_target: float
    costs: str  # "1x" or "2x"
    result: Result
    days: list[date]  # from the evaluation start
    equity: list[float]
    suffix: str = ""  # "-q" for quarterly signal dates

    @property
    def config(self) -> str:
        return f"sma{self.sma_days}-vol{round(self.vol_target * 100)}{self.suffix}"

    @property
    def returns(self) -> list[float]:
        return returns_of(self.equity)


def run_trial(  # noqa: PLR0913 - one trial's parameters
    history: Mapping[Instrument, Sequence[Bar]],
    start: date,
    *,
    name: str,
    sma_days: int,
    vol_target: float,
    costs: str,
    trial_set: TrialSet = TRIAL_1,
) -> Trial:
    cost = COST * (2 if costs == "2x" else 1)
    config = BacktestConfig(
        initial_cash=INITIAL_CASH, steps=dict.fromkeys(history, STEP), costs=CostModel(cost)
    )
    strategy = TrendStrategy(
        TrendParams(sma_days=sma_days, vol_target=vol_target, signal_months=trial_set.signal_months)
    )
    result = run(history, strategy, config)
    kept = [(d, float(e)) for d, e in result.equity if d >= start]
    return Trial(
        f"{trial_set.prefix}{name}",
        sma_days,
        vol_target,
        costs,
        result,
        [d for d, _ in kept],
        [e for _, e in kept],
        trial_set.suffix,
    )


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


def risk_actions(trial: Trial) -> Counter[str]:
    """Every risk decision's reason from the evaluation start on, counted ("passed", "shrunk:
    to the position cap", "rejected: ..."), so the results show whether the stops bound."""
    start = trial.days[0]
    return Counter(d.reason for day, d in trial.result.decisions if day >= start)


def turnover(trial: Trial) -> tuple[float, float]:
    """Yearly traded value as a share of average equity, and total costs in pounds."""
    start = trial.days[0]
    fills = [f for f in trial.result.fills if f.day >= start]
    traded = sum(float(f.quantity * f.price_gbp) for f in fills)
    years = max((trial.days[-1] - start).days / 365.25, 1e-9)
    return traded / statistics.fmean(trial.equity) / years, sum(float(f.cost) for f in fills)


def same_decisions_when_cut(
    history: Mapping[Instrument, Sequence[Bar]], month_end: date, signal_months: frozenset[int] | None = None
) -> bool:
    """Lookahead check on real data: a run on data ending the trading day after `month_end`
    (the first day that shows the month has ended) makes the same decisions and fills up to
    that day as the full run."""
    days = sorted({b.day for bars in history.values() for b in bars})
    cut = next(d for d in days if d > month_end)
    config = BacktestConfig(initial_cash=INITIAL_CASH, steps=dict.fromkeys(history, STEP))
    strategy = TrendStrategy(TrendParams(signal_months=signal_months))
    full = run(history, strategy, config)
    part = run({i: [b for b in bars if b.day <= cut] for i, bars in history.items()}, strategy, config)
    decided = [(d, x.reason, x.approved) for d, x in full.decisions if d <= cut]
    return (
        bool(decided)
        and decided == [(d, x.reason, x.approved) for d, x in part.decisions]
        and [f for f in full.fills if f.day <= cut] == part.fills
    )


# --- the gate --------------------------------------------------------------------------------
def stability_ok(base_sharpe: float, neighbour_sharpes: Sequence[float]) -> bool:
    """Every neighbour reaches 75% of the base Sharpe; a base at or below zero fails."""
    return base_sharpe > 0 and all(n >= STABILITY * base_sharpe for n in neighbour_sharpes)


def criterion_1_ok(sharpe: float, dsr7: float, dsr14: float) -> bool:
    """Sharpe above 0.5 and Deflated Sharpe above 0.90 on both trial counts (if the 7- and
    14-trial verdicts differ, it fails)."""
    return sharpe > GATE_SHARPE and dsr7 > GATE_DSR and dsr14 > GATE_DSR


def criterion_3_ok(drawdown: float, benchmark_drawdown: float) -> bool:
    """Maximum drawdown at most two-thirds of 1/N's; the boundary passes (a 1e-9 allowance
    absorbs float rounding, far below any real drawdown's precision)."""
    return 3 * drawdown <= 2 * benchmark_drawdown + 1e-9


@dataclass(frozen=True)
class Gate:
    rows: list[tuple[str, str, bool | None]]  # criterion, figures, pass (None: not yet)

    @property
    def go(self) -> bool:
        return all(ok for _, _, ok in self.rows if ok is not None)


def gate(  # noqa: PLR0913 - every input of the gate
    base: Trial,
    neighbours: Sequence[Trial],
    one_x: Sequence[Trial],
    benchmark: Sequence[float],
    *,
    samples: int,
    seed: int,
    prior_2x: Sequence[float] = (),
    prior_all: Sequence[float] = (),
) -> tuple[Gate, dict[str, float]]:
    """Criteria 1-3 and the stability rule on the 2x-cost runs (gate interpretations 2-4, 7).
    `prior_2x` and `prior_all` are earlier trials' logged per-day Sharpes, counted in the
    Deflated Sharpe (trial 2: trial 1's 7 at 2x costs and 14 in all)."""
    s = summary(base.days, base.equity)
    seven = [*prior_2x, *(per_day_sharpe(t.returns) for t in (base, *neighbours))]
    fourteen = [*prior_all, *(per_day_sharpe(t.returns) for t in (base, *neighbours, *one_x))]
    dsr7, dsr14 = deflated_sharpe(base.returns, seven), deflated_sharpe(base.returns, fourteen)
    p95 = drawdown_quantile(base.returns, q=0.95, samples=samples, seed=seed, mean_block=BOOT_BLOCK)
    bench_dd = max_drawdown(benchmark)
    sharpes = {t.name: annual_sharpe(t.returns) for t in neighbours}
    ratios = {n: (v / s["sharpe"] if s["sharpe"] > 0 else 0.0) for n, v in sharpes.items()}
    stable = stability_ok(s["sharpe"], list(sharpes.values()))
    rows = [
        (
            "Stability: every neighbour at least 75% of the base Sharpe (2x costs)",
            ", ".join(f"{n} {r:.0%}" for n, r in ratios.items()),
            stable,
        ),
        (
            "1. Net Sharpe above 0.5 and Deflated Sharpe above 0.90 (2x costs)",
            f"Sharpe {s['sharpe']:.2f}; DSR {dsr7:.3f} ({len(seven)} configurations), "
            f"{dsr14:.3f} ({len(fourteen)} runs)",
            criterion_1_ok(s["sharpe"], dsr7, dsr14),
        ),
        (
            "2. 95th-percentile simulated maximum drawdown at most 20%",
            f"{p95:.1%} over {s['years']:.1f} years",
            p95 <= GATE_DRAWDOWN_P95,
        ),
        (
            "3. Maximum drawdown at most two-thirds of 1/N's",
            f"{s['max_drawdown']:.1%} against 1/N {bench_dd:.1%} "
            f"(limit {GATE_DRAWDOWN_RATIO * bench_dd:.1%})",
            criterion_3_ok(s["max_drawdown"], bench_dd),
        ),
        ("4. Hold-out no worse than the worst development 5-year window", "needs the hold-out", None),
    ]
    figures = {
        "dsr7": dsr7,
        "dsr14": dsr14,
        "p95": p95,
        "benchmark_dd": bench_dd,
        "configurations": len(seven),
        "runs": len(fourteen),
    }
    return Gate(rows), figures


# --- the run ---------------------------------------------------------------------------------
def run_all(  # noqa: PLR0913 - one trial set's inputs
    history: Mapping[Instrument, Sequence[Bar]],
    *,
    samples: int = BOOT_SAMPLES,
    seed: int = BOOT_SEED,
    trial_set: TrialSet = TRIAL_1,
    prior_2x: Sequence[float] = (),
    prior_all: Sequence[float] = (),
) -> dict[str, Any]:
    start = trial_set.evaluation_start or evaluation_start(history)
    trials = {
        (name, costs): run_trial(
            history, start, name=name, sma_days=sma, vol_target=vol, costs=costs, trial_set=trial_set
        )
        for name, sma, vol in (BASE, *NEIGHBOURS)
        for costs in ("2x", "1x")
    }
    base = trials[("base", "2x")]
    neighbours = [trials[(n, "2x")] for n, _, _ in NEIGHBOURS]
    one_x = [trials[(n, "1x")] for n, _, _ in (BASE, *NEIGHBOURS)]
    from_start = {i: [b for b in bars if b.day >= start] for i, bars in history.items()}
    benchmark = buy_and_hold(from_start, 1000.0)
    benchmark_start = min(set.intersection(*({b.day for b in bars} for bars in from_start.values())))
    verdict, figures = gate(
        base, neighbours, one_x, benchmark, samples=samples, seed=seed, prior_2x=prior_2x, prior_all=prior_all
    )
    days = sorted({b.day for bars in history.values() for b in bars})
    month_ends = sorted(
        m
        for m in month_end_days(days)
        if m >= start and (trial_set.signal_months is None or m.month in trial_set.signal_months)
    )
    lookahead_ok = same_decisions_when_cut(history, month_ends[len(month_ends) // 2], trial_set.signal_months)
    verdict = Gate(
        [
            (
                "Lookahead: a run on data cut after a mid-window month end decides the same "
                "(catches peeks of 2+ trading days; one-day peeks and corporate actions: "
                "tests/backtest/test_engine.py)",
                "same decisions and fills" if lookahead_ok else "decisions differ",
                lookahead_ok,
            ),
            *verdict.rows,
        ]
    )
    windows = rolling_windows(base.days, base.equity, years=5, step_years=1)
    last = window_ending(base.days, base.equity, years=5)
    if last is not None and all(w.end != last.end for w in windows):
        windows.append(last)  # gate interpretation 6: the whole of 2022 is in a window
    return {
        "trial_set": trial_set,
        "history_start": min(b.day for bars in history.values() for b in bars),
        "benchmark_start": benchmark_start,
        "start": start,
        "trials": trials,
        "benchmark": benchmark,
        "gate": verdict,
        "figures": figures,
        "windows": windows,
        "streaks": streak_quantiles(base.returns, samples=samples, seed=seed, mean_block=BOOT_BLOCK),
        "losing_months": longest_losing_run(monthly_returns(base.days, base.equity)),
        "under_water": longest_under_water(base.equity),
        "risk": risk_actions(base),
        "turnover": turnover(base),
        "lookahead_ok": lookahead_ok,
    }


def report(  # noqa: PLR0913 - the report's inputs
    results: Mapping[str, Any], *, manifest_sha: str, commit: str, seed: int, samples: int, logged: int
) -> str:
    trials: dict[tuple[str, str], Trial] = results["trials"]
    base: Trial = trials[("base", "2x")]
    gate_: Gate = results["gate"]
    earlier = "trial 1's logged runs and " if results["trial_set"].number > 1 else ""
    lines = [
        f"# Backtest results: development data, strategy trial {results['trial_set'].number}",
        "",
        f"Series start {results['history_start']} (all seven funds); evaluation window {base.days[0]} to "
        f"{base.days[-1]} ({summary(base.days, base.equity)['years']:.1f} years); 1/N from "
        f"{results['benchmark_start']}.",
        f"Runner commit {commit}; manifest SHA-256 {manifest_sha}; bootstrap seed {seed}, {samples} samples,",
        f"mean block {BOOT_BLOCK} days. Starting capital £{INITIAL_CASH}; cash earns nothing.",
        f"Deflated Sharpe counts {earlier}"
        f"this run's "
        f"({results['figures']['configurations']:.0f} configurations "
        f"at 2x costs, {results['figures']['runs']:.0f} runs); the trial log holds {logged} rows.",
        "",
        f"## Gate: {'GO (criteria 1-3)' if gate_.go else 'NO-GO'}",
        "| Criterion | Figures | Result |",
        "|---|---|---|",
        *[
            f"| {c} | {f} | {'pass' if ok else 'fail' if ok is not None else '—'} |"
            for c, f, ok in gate_.rows
        ],
        "",
        "## Runs",
        "| Trial | Costs | CAGR | Volatility | Sharpe | Max drawdown |",
        "|---|---|---|---|---|---|",
    ]
    for (name, costs), t in trials.items():
        s = summary(t.days, t.equity)
        lines.append(
            f"| {name} ({t.config}) | {costs} | {s['cagr']:.1%} | {s['volatility']:.1%} | "
            f"{s['sharpe']:.2f} | {s['max_drawdown']:.1%} |"
        )
    b = summary(base.days, results["benchmark"])
    lines += [
        f"| 1/N buy-and-hold (no costs, never rebalanced) | — | {b['cagr']:.1%} | {b['volatility']:.1%} | "
        f"{b['sharpe']:.2f} | {b['max_drawdown']:.1%} |",
        "",
        "## Base run at 2x costs",
        "| 5-year window | Sharpe | Max drawdown |",
        "|---|---|---|",
        *[f"| {w.start} to {w.end} | {w.sharpe:.2f} | {w.max_drawdown:.1%} |" for w in results["windows"]],
    ]
    streaks, risk = results["streaks"], results["risk"]
    yearly, costs = results["turnover"]
    lines += [
        "",
        f"- Longest losing streak: {results['losing_months']} calendar months; longest under water: "
        f"{results['under_water']} trading days.",
        f"- Bootstrap (21-day months): losing months median {streaks['losing_months_median']}, 95th "
        f"percentile {streaks['losing_months_p95']}; days under water median "
        f"{streaks['under_water_median']}, 95th percentile {streaks['under_water_p95']}.",
        f"- Turnover {yearly:.0%} of equity a year; costs £{costs:.2f} in all."
        + (f" For comparison, {results['trial_set'].reference}." if results["trial_set"].reference else ""),
        "",
        "| Risk layer's reason | Orders |",
        "|---|---|",
        *[f"| {reason} | {count} |" for reason, count in sorted(risk.items())],
        "",
        "Conditions: the universe was chosen in 2026 from funds still trading (survivorship); 1/N pays",
        "no costs and never rebalances; the VAGP proxy is a once-a-day fund price (open equals close);",
        "the bootstrap's horizon is the evaluation window's length. Lookahead and corporate actions are",
        "also covered by the engine's tests (tests/backtest/test_engine.py). Each trial runs from the series",
        "start, so shorter averages may hold positions (and have paid for them) on the evaluation start,",
        "while the 270-day average starts in cash; the statistics all start there.",
    ]
    return "\n".join(lines) + "\n"


def tree_is_clean(root: Path = ROOT) -> bool:
    """No local edits to the code that decides the result (the trial log may change)."""
    out = subprocess.run(
        ["git", "status", "--porcelain", "--", "src", "research", ":!research/trial-log.md"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        cwd=root,
    )
    return out.returncode == 0 and not out.stdout.strip()


def logged_trials(log_text: str) -> list[tuple[str, str, float]]:
    """(name, costs, per-day Sharpe) of trials 1 and 2's rows in the trial log (rows a later
    experiment logged through the experiment runner name it in their eighth cell)."""
    rows = []
    for line in log_text.splitlines()[2:]:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        later = len(cells) > 7 and cells[7] not in ("", "trial-1", "trial-2")  # noqa: PLR2004 - experiment cell
        if len(cells) >= 6 and not later:  # noqa: PLR2004 - name, config, costs, params, sharpe, days
            rows.append((cells[0], cells[2], float(cells[4])))
    return rows


def prior_sharpes(log_text: str, trial_set: TrialSet) -> tuple[list[float], list[float]]:
    """Trial 1's logged per-day Sharpes for a later trial's Deflated Sharpe: exactly 7 at 2x
    costs and 14 in all (trend-quarterly.md, gate reading 4), never recomputed."""
    if trial_set.number == 1:
        return [], []
    first = [r for r in logged_trials(log_text) if not re.match(r"t\d+-", r[0])]  # trial 1 has no prefix
    two_x = [r[2] for r in first if r[1] == "2x"]
    if len(first) != 14 or len(two_x) != 7:  # noqa: PLR2004 - trial 1's runs
        raise DevFolderError(f"the trial log should hold trial 1's 14 runs (7 at 2x), found {len(first)}")
    return two_x, [r[2] for r in first]


def check_pins(trial_set: TrialSet, manifest_sha: str, history: Mapping[Instrument, Sequence[Bar]]) -> None:
    """A trial with pinned inputs runs only on exactly those (trend-quarterly.md, reading 1)."""
    if trial_set.manifest_sha256 and manifest_sha != trial_set.manifest_sha256:
        raise DevFolderError(
            f"trial {trial_set.number} is pinned to another export (manifest {manifest_sha[:12]})"
        )
    if trial_set.funds is not None and {i.ticker for i in history} != trial_set.funds:
        raise DevFolderError(f"trial {trial_set.number} expects the funds {sorted(trial_set.funds)}")
    start = min(b.day for bars in history.values() for b in bars)
    if trial_set.series_start and start != trial_set.series_start:
        raise DevFolderError(f"trial {trial_set.number} expects the series to start {trial_set.series_start}")


def main(argv: Sequence[str] | None = None) -> int:  # noqa: PLR0911 - each refusal returns
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--data", type=Path, required=True, help="the verified export folder (outside the repo)"
    )
    parser.add_argument("--report", type=Path, required=True, help="where to write the report")
    parser.add_argument("--trial-log", type=Path, default=TRIAL_LOG)
    once = parser.add_mutually_exclusive_group()
    once.add_argument("--rerun-reason", default="", help="required when this trial already has rows")
    once.add_argument(
        "--replay", action="store_true", help="rerun a logged trial to check its figures; logs nothing"
    )
    parser.add_argument(
        "--trial", type=int, choices=sorted(TRIAL_SETS), required=True, help="the strategy trial"
    )
    args = parser.parse_args(argv)
    trial_set = TRIAL_SETS[args.trial]
    if args.data.resolve().is_relative_to(ROOT):
        print("the data folder is inside the repository: keep it outside (EODHD's terms)", file=sys.stderr)
        return 2
    if not tree_is_clean():
        print(
            "src/ or research/ has local edits: commit them first, so the report names the code",
            file=sys.stderr,
        )
        return 2
    if not args.report.parent.is_dir():
        print(f"no folder for the report: {args.report.parent}", file=sys.stderr)
        return 2
    existing = args.trial_log.read_text() if args.trial_log.exists() else ""
    try:
        rows = logged_trials(existing)
    except ValueError:
        print(f"refused: {args.trial_log} has a malformed row", file=sys.stderr)
        return 1
    ran = [k for k, r in enumerate(rows) if r[0].startswith(f"{trial_set.prefix}base")]
    if args.replay and not ran:
        print(f"refused: trial {args.trial} has no logged runs to replay", file=sys.stderr)
        return 2
    if ran and not (args.rerun_reason or args.replay):
        print(
            "the trial log already has runs: a rerun needs --rerun-reason (it is a new trial)",
            file=sys.stderr,
        )
        return 2
    manifest_sha = (
        hashlib.sha256((args.data / "manifest.json").read_bytes()).hexdigest()
        if (args.data / "manifest.json").exists()
        else ""
    )
    try:
        manifest = verify(args.data)
        history = load_trade_history(args.data, manifest)
        check_pins(trial_set, manifest_sha, history)
        prior_2x, prior_all = prior_sharpes(existing, trial_set)
    except DevFolderError as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    results = run_all(
        history, samples=BOOT_SAMPLES, trial_set=trial_set, prior_2x=prior_2x, prior_all=prior_all
    )
    base = results["trials"][("base", "2x")]
    if trial_set.return_days is not None and len(base.returns) != trial_set.return_days:
        print(
            f"refused: {len(base.returns)} return days, not the pinned {trial_set.return_days}",
            file=sys.stderr,
        )
        return 1
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
    ).stdout.strip()
    logged = sum(1 for line in existing.splitlines() if line.startswith("| ") and "---" not in line) - (
        1 if existing else 0
    )
    text = report(
        results,
        manifest_sha=manifest_sha,
        commit=commit or "unknown",
        seed=BOOT_SEED,
        samples=BOOT_SAMPLES,
        # a replay counts the rows logged up to the trial's first run, as that run did
        logged=(ran[0] if args.replay else logged) + len(results["trials"]),
    )
    if args.replay:
        title, rest = text.split("\n", 1)
        args.report.write_text(f"{title}\n\n{REPLAY_NOTE}\n{rest}")
        print(f"replay ({'GO' if results['gate'].go else 'NO-GO'}): report written to {args.report}")
        return 0
    args.report.write_text(text)  # the report first: a failure here logs nothing
    for t in results["trials"].values():
        log_trial(
            args.trial_log,
            t.name,
            {"sma_days": t.sma_days, "vol_target": t.vol_target},
            sharpe=per_day_sharpe(t.returns),
            days=len(t.returns),
            config=t.config,
            costs=t.costs,
            note=args.rerun_reason,
        )
    print(f"{'GO' if results['gate'].go else 'NO-GO'}: report written to {args.report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
