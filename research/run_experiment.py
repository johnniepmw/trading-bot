"""Run an experiment file: its runs, the trial log, the gate and a report (ADR-0021).

    PYTHONPATH=src uv run python -m research.run_experiment experiments/<id>.toml \\
        --data <export folder> --report <file.md> [--replay | --rerun-reason TEXT] \\
        [--minutes <SPY minute export folder>]

`<export folder>` holds the owner's export (`manifest.json`, `dev/`); it never enters the repo
(the data vendors' terms; the repo is public, ADR-0014) and must not hold `holdout/`, so a run
can't read the hold-out. The runner refuses a spec changed since the experiment froze it and a
second run of a logged experiment without a reason (a rerun is a new trial). `--replay` reruns
a logged experiment to check the code reproduces it, and logs nothing. Only summary statistics
leave this script. An `engine = "intraday"` experiment also reads a minute export (`--minutes`,
the same rules) and runs on `research/intraday/`; the research export still serves 1/N-7 and
Bank Rate. This is the only research module that drives the backtest engine (contract 7's exemption); the
old `run_backtest.py` did too until it was deleted (its trial-1 figures on a synthetic export are
in tests/research/old_runner_trial_1.json).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import statistics
import subprocess
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any

from research import catalogue, criteria
from research import experiment as exp
from research.criteria import (
    NO_INTEREST,
    BenchmarkSeries,
    CashRate,
    Evaluation,
    Row,
    Run,
    excess_equity,
    per_day_sharpe,
    summary,
)
from research.intraday import bars as minute_bars
from research.intraday import fx as fx_minutes
from research.intraday import momentum, time_of_day
from research.intraday.simulate import Simulation, same_positions_when_poisoned, simulate
from research.validation import (
    Window,
    load_bars_csv,
    longest_losing_run,
    longest_under_water,
    monthly_returns,
    rolling_windows,
    streak_quantiles,
    window_ending,
)
from tradingbot.backtest.engine import BacktestConfig, CostModel, Result, run
from tradingbot.domain.market import Bar, Instrument
from tradingbot.domain.money import Currency
from tradingbot.strategy import registry
from tradingbot.strategy.base import Strategy
from tradingbot.strategy.trend import month_end_days

ROOT = exp.ROOT
TRIAL_LOG = ROOT / "research" / "trial-log.md"
REPLAY_NOTE = "**Replay** of a logged trial through the current code; nothing was added to the trial log."
LEGACY_CELLS = 7  # rows written before experiment files: no experiment, pool, cash or hash
CASH_CELL = 9  # the cash setting is the tenth cell


class RunError(Exception):
    pass


# --- the data ------------------------------------------------------------------------------
CASH_TEXT = {
    "none": "cash earns nothing",
    "bankrate-0.25": "cash earns Bank Rate minus 0.25 points (never below 0); every Sharpe is over that rate",
}
BANK_RATE = "series/BANKRATE.csv"  # percent a year (the export's Bank of England IUDBEDR)
BANK_RATE_SPREAD = 0.25  # ADR-0022: cash earns Bank Rate minus 0.25 points


@dataclass(frozen=True)
class Data:
    manifest_sha256: str
    history: dict[Instrument, list[Bar]]  # the experiment's universe, in its pools
    others: dict[Instrument, list[Bar]] = field(default_factory=dict)  # benchmark-only funds
    bank_rate: dict[date, float] | None = None  # percent a year, when the export has it
    minutes: minute_bars.MinuteExport | None = None  # intraday experiments' instrument (SPY)
    fx: fx_minutes.FxExport | None = None  # ... or EUR/USD's hour boundaries (Spec D)

    def cash_percent(self, setting: str) -> dict[date, float] | None:
        """The engine's cash rate for a setting, percent a year; None: cash earns nothing."""
        if setting == "none":
            return None
        if self.bank_rate is None:
            raise RunError(f"cash setting {setting} needs {BANK_RATE} in the export")
        return {d: max(v - BANK_RATE_SPREAD, 0.0) for d, v in self.bank_rate.items()}

    def cash_rate(self, setting: str) -> CashRate:
        percent = self.cash_percent(setting)
        if percent is None:
            return NO_INTEREST
        days = tuple(sorted(percent))
        return CashRate(days, tuple(percent[d] / 100 for d in days))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(folder: Path, cat: catalogue.Catalogue) -> tuple[dict[str, Any], str]:
    """The manifest and its hash, once the folder is shown to be exactly the development export
    it lists, with nothing on or after the hold-out start."""
    try:
        manifest: dict[str, Any] = json.loads((folder / "manifest.json").read_text())
    except (OSError, ValueError) as error:
        raise RunError(f"no readable manifest.json in {folder}") from error
    if manifest.get("hold_out_start") != cat.hold_out_start.isoformat():
        raise RunError(
            f"manifest hold_out_start {manifest.get('hold_out_start')} "
            f"is not the catalogue's {cat.hold_out_start}"
        )
    if (folder / "holdout").exists():
        raise RunError("the folder holds hold-out data: remove holdout/ (it is opened once, later)")
    funds = manifest.get("funds", {})
    files = {f"{t}.csv": info["dev_sha256"] for t, info in funds.items()}
    files |= {f"series/{n}.csv": info["dev_sha256"] for n, info in manifest.get("series", {}).items()}
    present = {p.relative_to(folder / "dev").as_posix() for p in (folder / "dev").rglob("*.csv")}
    if present != set(files):
        raise RunError(f"dev/ files differ from the manifest: {sorted(present ^ set(files))}")
    for name, expected in files.items():
        path = folder / "dev" / name
        if _sha256(path) != expected:
            raise RunError(f"{name} does not match its manifest hash")
        with path.open(newline="") as file:
            late = [r["date"] for r in csv.DictReader(file) if r["date"] >= cat.hold_out_start.isoformat()]
        if late:
            raise RunError(f"{name} has dates on or after the hold-out start ({late[0]})")
    return manifest, _sha256(folder / "manifest.json")


def load_data(folder: Path, e: exp.Experiment, cat: catalogue.Catalogue, minutes: Path | None = None) -> Data:
    manifest, sha = verify(folder, cat)
    tickers = cat.universe(e.universe) if e.universe else ()
    extra = [t for b in e.benchmarks if b.universe for t in cat.universe(b.universe) if t not in tickers]
    missing = sorted(set(tickers) - set(manifest["funds"]))
    if missing:
        raise RunError(f"the export lacks funds of universe {e.universe}: {missing}")
    missing = sorted(set(extra) - set(manifest["funds"]))
    if missing:
        raise RunError(f"the export lacks benchmark funds: {missing}")
    pools = [cat.pool(p) for p in e.pools]
    loaded = {}
    for ticker in dict.fromkeys([*tickers, *extra]):
        instrument = Instrument(ticker, Currency(manifest["funds"][ticker]["currency"]))
        bars = load_bars_csv(folder / "dev" / f"{ticker}.csv", instrument)
        start = e.fund_starts.get(ticker, date.min)
        loaded[instrument] = [b for b in bars if b.day >= start and any(p.holds(b.day) for p in pools)]
        if not loaded[instrument]:
            raise RunError(f"{ticker} has no data in the pools {list(e.pools)}")
    history = {i: bars for i, bars in loaded.items() if i.ticker in tickers}
    if e.calendar:  # the strategy's funds trade on the calendar funds' sessions once they have them
        sessions = {b.day for i, bars in history.items() if i.ticker in e.calendar for b in bars}
        first = min(sessions)
        history = {i: [b for b in bars if b.day < first or b.day in sessions] for i, bars in history.items()}
    if e.common_start:  # every series from the first day all funds have
        start = max(bars[0].day for bars in history.values())
        history = {i: [b for b in bars if b.day >= start] for i, bars in history.items()}
    others = {i: bars for i, bars in loaded.items() if i.ticker not in tickers}
    rate_file = folder / "dev" / BANK_RATE
    bank_rate = None
    if rate_file.is_file():
        with rate_file.open(newline="") as file:
            bank_rate = {date.fromisoformat(r["date"]): float(r["value"]) for r in csv.DictReader(file)}
    if e.engine == "intraday":
        if minutes is None:
            raise RunError(f"{e.id} is an intraday experiment: give its minute export with --minutes")
        try:
            if e.strategy in time_of_day.STRATEGIES:
                return Data(sha, history, others, bank_rate, fx=fx_minutes.load(minutes, cat.hold_out_start))
            loaded_minutes = minute_bars.load(minutes, cat.hold_out_start)
        except minute_bars.IntradayDataError as error:
            raise RunError(f"minute export: {error}") from error
        return Data(sha, history, others, bank_rate, loaded_minutes)
    if minutes is not None:
        raise RunError(f"{e.id} is a daily experiment: --minutes is for intraday ones")
    return Data(sha, history, others, bank_rate)


def check_pins(e: exp.Experiment, data: Data) -> None:
    """An experiment with pinned inputs runs only on exactly those."""
    pins = e.pins
    if e.engine == "intraday" and "manifest_sha256" in pins and "minutes_manifest_sha256" not in pins:
        raise RunError(f"{e.id} pins its research export but not its minute export: pin both before the run")
    if "manifest_sha256" in pins and data.manifest_sha256 != pins["manifest_sha256"]:
        raise RunError(f"{e.id} is pinned to another export (manifest {data.manifest_sha256[:12]})")
    funds = [i.ticker for i in data.history]
    if "funds" in pins and funds != list(pins["funds"]):
        raise RunError(f"{e.id} is pinned to the funds {list(pins['funds'])} in that order, not {funds}")
    if "series_start" in pins:
        first = min(b.day for bars in data.history.values() for b in bars)
        if first != pins["series_start"]:
            raise RunError(f"{e.id} expects the series to start {pins['series_start']}, not {first}")
    minutes_sha = next((m.manifest_sha256 for m in (data.minutes, data.fx) if m is not None), None)
    if "minutes_manifest_sha256" in pins and minutes_sha != pins["minutes_manifest_sha256"]:
        raise RunError(f"{e.id} is pinned to another minute export (manifest {(minutes_sha or '')[:12]})")


def evaluation_start(e: exp.Experiment, history: Mapping[Instrument, Sequence[Bar]]) -> date:
    """The pinned date, or the first month end on which every fund (or `min_funds` of them) has
    the experiment's closes."""
    if e.evaluation_start is not None:
        return e.evaluation_start
    days = sorted({b.day for bars in history.values() for b in bars})
    need = e.evaluation_closes or 0
    funds = e.evaluation_min_funds or len(history)
    for month_end in sorted(month_end_days(days)):
        ready = sum(1 for bars in history.values() if sum(1 for b in bars if b.day <= month_end) >= need)
        if ready >= funds:
            return month_end
    raise RunError(f"no month end with {need} closes for {funds} funds")


# --- runs ----------------------------------------------------------------------------------
def config_hash(e: exp.Experiment, cat: catalogue.Catalogue, spec: exp.RunSpec, costs: str, cash: str) -> str:
    """Canonical JSON of the run's configuration, hashed; the data (manifest) and evaluation start
    are in the report, not the hash, so equal hashes are equal configurations."""
    if e.engine == "intraday":
        return _hash(
            {
                "engine": e.engine,
                "strategy": e.strategy,
                "params": spec.params,
                "cost": str(e.costs[costs]),
                "cash": cash,
                "instrument": e.instrument,
                "evaluation_start": str(e.evaluation_start),
                "initial_cash": str(e.initial_cash),
            }
        )
    key = {
        "strategy": e.strategy,
        "params": spec.params,
        "cost": str(e.costs[costs]),
        "cash": cash,
        "universe": list(cat.universe(e.universe)),
        "pools": list(e.pools),
        "common_start": e.common_start,
        "initial_cash": str(e.initial_cash),
        "step": str(e.quantity_step),
    }
    if e.fund_starts:  # only when set, so earlier experiments' logged hashes stay valid
        key["fund_starts"] = {t: d.isoformat() for t, d in sorted(e.fund_starts.items())}
    if e.calendar:
        key["calendar"] = sorted(e.calendar)  # the union: order is no part of it
    return _hash(key)


def _hash(key: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()[:12]


def _config(e: exp.Experiment, data: Data, costs: str, cash: str) -> BacktestConfig:
    return BacktestConfig(
        initial_cash=e.initial_cash,
        steps=dict.fromkeys(data.history, e.quantity_step),
        costs=CostModel(e.costs[costs]),
        cash_rate=data.cash_percent(cash),
        quote_last_close=bool(
            e.calendar
        ),  # funds off the calendar's exchange are sized from their last close
    )


def run_one(  # noqa: PLR0913, PLR0917 - one run's inputs
    e: exp.Experiment, data: Data, start: date, spec: exp.RunSpec, costs: str, cash: str
) -> tuple[Run, Result]:
    """The run's statistics, and the engine's full result (its decisions and fills) beside them."""
    result = run(data.history, registry.build(e.strategy, spec.params), _config(e, data, costs, cash))
    kept = [(d, float(v)) for d, v in result.equity if d >= start]
    return Run(
        f"{e.log_prefix}{spec.name}",
        spec.label,
        costs,
        cash,
        spec.params,
        [d for d, _ in kept],
        [v for _, v in kept],
        data.cash_rate(e.cash[0]),  # every Sharpe is over the base case's rate (ADR-0022)
    ), result


def average_exposure(result: Result, start: date) -> float:
    """The run's invested share of equity at each close from `start`, averaged."""
    kept = [(e, c) for (d, e), c in zip(result.equity, result.cash, strict=True) if d >= start]
    return statistics.fmean(1 - float(c) / float(e) for e, c in kept)


def same_decisions_when_cut(
    history: Mapping[Instrument, Sequence[Bar]], strategy: Strategy, config: BacktestConfig, start: date
) -> bool:
    """Lookahead check on real data: a run on data ending the session after a mid-window decision
    day (the first session that shows that day's close was the decision) decides and fills the
    same up to that session as the full run."""
    days = sorted({b.day for bars in history.values() for b in bars})
    decision_days = sorted(d for d in strategy.decision_days(days) if d >= start)
    if not decision_days:
        return False
    middle = decision_days[len(decision_days) // 2]
    cut = next((d for d in days if d > middle), None)
    if cut is None:
        return False
    config = replace(config, calendar=days)  # the cut run still knows the calendar ahead, as live does
    full = run(history, strategy, config)
    part = run({i: [b for b in bars if b.day <= cut] for i, bars in history.items()}, strategy, config)
    decided = [(d, x.reason, x.approved) for d, x in full.decisions if d <= cut]
    return (
        bool(decided)
        and decided == [(d, x.reason, x.approved) for d, x in part.decisions]
        and [f for f in full.fills if f.day <= cut] == part.fills
    )


def benchmarks(  # noqa: PLR0913 - the benchmarks' inputs
    e: exp.Experiment,
    data: Data,
    cat: catalogue.Catalogue,
    start: date,
    *,
    exposure: float = 0.0,
    unconditional: Simulation | None = None,
) -> dict[str, BenchmarkSeries]:
    """Each benchmark from `start`; a static mix holds `exposure` (the base run's average) of an
    earlier one and the rest in cash at the base cash rate; an unconditional benchmark is the
    intraday rule's run taking every entry, given."""
    out: dict[str, BenchmarkSeries] = {}
    funds = {**data.history, **data.others}
    for b in e.benchmarks:
        if b.rebalance == "unconditional":
            if unconditional is None:
                raise RunError(f"benchmark {b.key} needs the intraday rule's unconditional run")
            out[b.key] = BenchmarkSeries(b.name, b.short, unconditional.days, unconditional.equity)
            continue
        if b.rebalance == "static-mix":
            base_series = out[b.of]
            mixed = criteria.static_mix(
                base_series.days, base_series.equity, exposure, data.cash_rate(e.cash[0])
            )
            name = f"{b.name}: {exposure:.0%} in {base_series.short}, the rest in cash"
            out[b.key] = BenchmarkSeries(name, b.short, base_series.days, mixed)
            continue
        tickers = set(cat.universe(b.universe))
        chosen = {i: bars for i, bars in funds.items() if i.ticker in tickers}
        if b.rebalance == "january":
            days, equity = criteria.equal_weight_yearly(
                chosen, float(e.initial_cash), start=start, join_closes=b.join_closes
            )
        else:
            held = {i: [x for x in bars if x.day >= start] for i, bars in chosen.items()}
            days, equity = criteria.equal_weight_held(held, float(e.initial_cash))
        out[b.key] = BenchmarkSeries(b.name, b.short, days, equity)
    return out


def five_year_windows(r: Run) -> list[Window]:
    """Overlapping 5-year windows stepped yearly, plus one ending on the last day; Sharpe over
    the run's cash rate, drawdown on its own equity."""

    def windows(equity: Sequence[float]) -> list[Window]:
        out = rolling_windows(r.days, equity, years=5, step_years=1)
        last = window_ending(r.days, equity, years=5)
        if last is not None and all(w.end != last.end for w in out):
            out.append(last)  # the window's last year is inside a 5-year window too
        return out

    plain = windows(r.equity)
    if not r.rate.days:
        return plain
    over = windows(excess_equity(r.days, r.equity, r.rate))
    return [Window(p.start, p.end, o.sharpe, p.max_drawdown) for p, o in zip(plain, over, strict=True)]


def risk_actions(base: Run, result: Result) -> Counter[str]:
    """Every risk decision's reason from the evaluation start on, so the report shows whether
    the stops bound."""
    start = base.days[0]
    return Counter(d.reason for day, d in result.decisions if day >= start)


def turnover(base: Run, result: Result) -> tuple[float, float]:
    """Yearly traded value as a share of average equity, and total costs in pounds."""
    start = base.days[0]
    fills = [f for f in result.fills if f.day >= start]
    traded = sum(float(f.quantity * f.price_gbp) for f in fills)
    years = max((base.days[-1] - start).days / 365.25, 1e-9)
    return traded / statistics.fmean(base.equity) / years, sum(float(f.cost) for f in fills)


# --- the trial log -------------------------------------------------------------------------
@dataclass(frozen=True)
class LogRow:
    name: str
    costs: str
    sharpe: float
    experiment: str  # "" for rows written before experiment files
    cash: str = ""  # "" for rows written before cash settings


def read_log(text: str) -> list[LogRow]:
    rows = []
    for line in text.splitlines()[2:]:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < LEGACY_CELLS:
            raise RunError(f"a malformed trial-log row: {line[:60]}")
        rows.append(
            LogRow(
                cells[0],
                cells[2],
                float(cells[4]),
                cells[7] if len(cells) > LEGACY_CELLS else "",
                cells[9] if len(cells) > CASH_CELL else "",
            )
        )
    return rows


LEGACY = frozenset({"trial-1", "trial-2"})  # experiments whose rows predate the experiment column


def _mine(e: exp.Experiment, rows: Sequence[LogRow]) -> list[LogRow]:
    """This experiment's rows: by its id, or (trials 1 and 2's rows from before experiment
    files) by its names."""
    names = {f"{e.log_prefix}{r.name}" for r in e.runs} if e.id in LEGACY else set()
    return [r for r in rows if r.experiment == e.id or (not r.experiment and r.name in names)]


def prior_sharpes(
    e: exp.Experiment, rows: Sequence[LogRow], *, rerun: bool = False, replay: bool = False
) -> tuple[list[float], list[float]]:
    """Earlier experiments' logged per-day Sharpes for this one's Deflated Sharpe, never
    recomputed; refused unless the counts are exactly the pinned ones. A replay counts the rows
    logged before the experiment's first run, as that run did."""
    own = _mine(e, rows)
    if replay and own:
        rows = rows[: rows.index(own[0])]
    gate: list[float] = []
    every: list[float] = []
    for prior_id in e.prior:
        prior = exp.load(e.path.parent / f"{prior_id}.toml")
        logged = _mine(prior, rows)
        # a configuration counts once: at the gate's costs and the base cash setting
        gate += [r.sharpe for r in logged if r.costs == prior.gate_costs and r.cash in ("", prior.cash[0])]
        every += [r.sharpe for r in logged]
    if (len(gate), len(every)) != (e.prior_gate_runs, e.prior_runs):
        raise RunError(
            f"the trial log should hold {e.prior_gate_runs} earlier runs at gate costs "
            f"and {e.prior_runs} in all "
            f"for {list(e.prior)}; found {len(gate)} and {len(every)}"
        )
    if rerun:  # a rerun is a new trial: the experiment's own earlier runs count too
        gate += [r.sharpe for r in own if r.costs == e.gate_costs and r.cash in ("", e.cash[0])]
        every += [r.sharpe for r in own]
    return gate, every


def log_lines(e: exp.Experiment, cat: catalogue.Catalogue, runs: Sequence[Run], note: str) -> str:
    """One row per run, written in one append so a failure can't log half an experiment."""
    specs = {f"{e.log_prefix}{s.name}": s for s in e.runs}
    pool = "+".join(e.pools)
    return "".join(
        f"| {r.name} | {r.label} | {r.costs} | {dict(r.params)} | {per_day_sharpe(r.excess):.6f} | "
        f"{len(r.returns)} | {note} | {e.id} | {pool} | {r.cash} | "
        f"{config_hash(e, cat, specs[r.name], r.costs, r.cash)} |\n"
        for r in runs
    )


# --- the evaluation ------------------------------------------------------------------------
@dataclass(frozen=True)
class Outcome:
    runs: dict[tuple[str, str, str], Run]  # (run name, costs, cash), in the experiment's order
    evaluation: Evaluation
    rows: list[Row]
    history_start: date
    extra: dict[str, Any]

    @property
    def go(self) -> bool:
        return criteria.go(self.rows)


def evaluate(
    e: exp.Experiment,
    data: Data,
    cat: catalogue.Catalogue,
    *,
    prior_gate: Sequence[float] = (),
    prior_all: Sequence[float] = (),
) -> Outcome:
    if e.engine == "intraday" and e.strategy in time_of_day.STRATEGIES:
        return evaluate_fx(e, data, cat, prior_gate=prior_gate, prior_all=prior_all)
    if e.engine == "intraday":
        return evaluate_intraday(e, data, cat, prior_gate=prior_gate, prior_all=prior_all)
    start = evaluation_start(e, data.history)
    done = {
        (spec.name, costs, cash): run_one(e, data, start, spec, costs, cash)
        for spec in e.runs
        for cash in e.cash
        for costs in e.costs
    }
    runs = {k: r for k, (r, _) in done.items()}
    gate_costs, base_cash = e.gate_costs, e.cash[0]
    base, base_result = done[(e.base.name, gate_costs, base_cash)]
    lookahead_ok = same_decisions_when_cut(
        data.history,
        registry.build(e.strategy, e.base.params),
        _config(e, data, gate_costs, base_cash),
        start,
    )
    windows = five_year_windows(base)
    ev = Evaluation(
        base=base,
        neighbours=[runs[(n.name, gate_costs, base_cash)] for n in e.neighbours],
        others=[r for k, r in runs.items() if (k[1], k[2]) != (gate_costs, base_cash)],
        benchmarks=benchmarks(e, data, cat, start, exposure=average_exposure(base_result, start)),
        gate_costs=gate_costs,
        samples=e.samples,
        seed=e.seed,
        block=e.block,
        lookahead_ok=lookahead_ok,
        windows=windows,
        prior_gate=prior_gate,
        prior_all=prior_all,
        trials=e.trials,
        rate=base.rate,
        pools={p: (cat.pool(p).start, cat.pool(p).end) for p in e.pools},
    )
    rows = criteria.evaluate(ev, e.gate, e.claim)
    extra = {
        "streaks": streak_quantiles(base.returns, samples=e.samples, seed=e.seed, mean_block=e.block),
        "losing_months": longest_losing_run(monthly_returns(base.days, base.equity)),
        "under_water": longest_under_water(base.equity),
        "risk": risk_actions(base, base_result),
        "turnover": turnover(base, base_result),
        "funds": len(data.history),
    }
    return Outcome(runs, ev, rows, min(b.day for bars in data.history.values() for b in bars), extra)


def run_intraday(  # noqa: PLR0913, PLR0917 - one run's inputs
    e: exp.Experiment, data: Data, start: date, spec: exp.RunSpec, costs: str, cash: str
) -> tuple[Run, Simulation]:
    """An intraday run's statistics, and its simulation (outcomes, traded value) beside them."""
    if data.minutes is None:
        raise RunError(f"{e.id} needs its minute export")
    sim = simulate(
        data.minutes.sessions,
        momentum.build(e.strategy, spec.params),
        start=start,
        cost=float(e.costs[costs]),
        rate=data.cash_rate(cash),
        initial=float(e.initial_cash),
    )
    name = f"{e.log_prefix}{spec.name}"
    return Run(
        name, spec.label, costs, cash, spec.params, sim.days, sim.equity, data.cash_rate(e.cash[0])
    ), sim


def evaluate_intraday(
    e: exp.Experiment,
    data: Data,
    cat: catalogue.Catalogue,
    *,
    prior_gate: Sequence[float] = (),
    prior_all: Sequence[float] = (),
) -> Outcome:
    """As `evaluate`, on the intraday harness: the curve starts at the close before the
    window's first session, and the benchmarks start there too."""
    if data.minutes is None or e.evaluation_start is None:
        raise RunError(f"{e.id} needs its minute export and a pinned evaluation start")
    start, sessions = e.evaluation_start, data.minutes.sessions
    done = {
        (spec.name, costs, cash): run_intraday(e, data, start, spec, costs, cash)
        for spec in e.runs
        for cash in e.cash
        for costs in e.costs
    }
    runs = {k: r for k, (r, _) in done.items()}
    gate_costs, base_cash = e.gate_costs, e.cash[0]
    base, base_sim = done[(e.base.name, gate_costs, base_cash)]
    rule = momentum.build(e.strategy, e.base.params)
    unconditional = simulate(
        sessions,
        replace(rule, always_long=True),
        start=start,
        cost=float(e.costs[gate_costs]),
        rate=data.cash_rate(base_cash),
        initial=float(e.initial_cash),
    )
    ev = Evaluation(
        base=base,
        neighbours=[runs[(n.name, gate_costs, base_cash)] for n in e.neighbours],
        others=[r for k, r in runs.items() if (k[1], k[2]) != (gate_costs, base_cash)],
        benchmarks=benchmarks(e, data, cat, base.days[0], unconditional=unconditional),
        gate_costs=gate_costs,
        samples=e.samples,
        seed=e.seed,
        block=e.block,
        lookahead_ok=same_positions_when_poisoned(sessions, rule, start),
        windows=five_year_windows(base),
        prior_gate=prior_gate,
        prior_all=prior_all,
        trials=e.trials,
        rate=base.rate,
        pools={p: (cat.pool(p).start, cat.pool(p).end) for p in e.pools},
    )
    years = max((base.days[-1] - base.days[0]).days / 365.25, 1e-9)
    extra = {
        "streaks": streak_quantiles(base.returns, samples=e.samples, seed=e.seed, mean_block=e.block),
        "losing_months": longest_losing_run(monthly_returns(base.days, base.equity)),
        "under_water": longest_under_water(base.equity),
        "risk": Counter(base_sim.outcomes),
        "risk_heading": "| Session (window) | Sessions |",
        "turnover": (base_sim.traded / statistics.fmean(base.equity) / years, base_sim.costs),
        "funds": 1,
        "series": e.instrument,
        "data_line": (
            f"Minute export manifest SHA-256 {data.minutes.manifest_sha256}; its 15:59 bar closes a median "
            f"{minute_bars.close_gap(s for s in sessions if s.day >= start):.3%} from the official close; "
            + (
                f"problems accepted at export: {len(data.minutes.problems)} "
                f"({'; '.join(data.minutes.problems)})."
                if data.minutes.problems
                else "no problems recorded at export."
            )
        ),
    }
    return Outcome(runs, ev, criteria.evaluate(ev, e.gate, e.claim), sessions[0].day, extra)


def run_fx(  # noqa: PLR0913, PLR0917 - one run's inputs
    e: exp.Experiment, data: Data, start: date, spec: exp.RunSpec, costs: str, cash: str
) -> tuple[Run, time_of_day.FxSimulation]:
    """A time-of-day run's statistics, and its simulation (leg outcomes and returns) beside them."""
    if data.fx is None:
        raise RunError(f"{e.id} needs its EUR/USD minute export")
    sim = time_of_day.simulate(
        data.fx,
        time_of_day.build(e.strategy, spec.params),
        start=start,
        cost=float(e.costs[costs]),
        rate=data.cash_rate(cash),
        initial=float(e.initial_cash),
    )
    name = f"{e.log_prefix}{spec.name}"
    return Run(
        name, spec.label, costs, cash, spec.params, sim.days, sim.equity, data.cash_rate(e.cash[0])
    ), sim


def evaluate_fx(
    e: exp.Experiment,
    data: Data,
    cat: catalogue.Catalogue,
    *,
    prior_gate: Sequence[float] = (),
    prior_all: Sequence[float] = (),
) -> Outcome:
    """As `evaluate_intraday`, for Spec D's time-of-day rule on EUR/USD: each leg's return on its
    own (gate costs, no interest) is beside the runs for the claim."""
    if data.fx is None or e.evaluation_start is None:
        raise RunError(f"{e.id} needs its EUR/USD minute export and a pinned evaluation start")
    start, fx = e.evaluation_start, data.fx
    done = {
        (spec.name, costs, cash): run_fx(e, data, start, spec, costs, cash)
        for spec in e.runs
        for cash in e.cash
        for costs in e.costs
    }
    runs = {k: r for k, (r, _) in done.items()}
    gate_costs, base_cash = e.gate_costs, e.cash[0]
    base, base_sim = done[(e.base.name, gate_costs, base_cash)]
    rule = time_of_day.build(e.strategy, e.base.params)
    ev = Evaluation(
        base=base,
        neighbours=[runs[(n.name, gate_costs, base_cash)] for n in e.neighbours],
        others=[r for k, r in runs.items() if (k[1], k[2]) != (gate_costs, base_cash)],
        benchmarks=benchmarks(e, data, cat, base.days[0]),
        gate_costs=gate_costs,
        samples=e.samples,
        seed=e.seed,
        block=e.block,
        lookahead_ok=time_of_day.same_positions_when_poisoned(fx, rule, start),
        windows=five_year_windows(base),
        prior_gate=prior_gate,
        prior_all=prior_all,
        trials=e.trials,
        rate=base.rate,
        pools={p: (cat.pool(p).start, cat.pool(p).end) for p in e.pools},
        legs=base_sim.legs,
    )
    years = max((base.days[-1] - base.days[0]).days / 365.25, 1e-9)
    window_days = sum(1 for _ in time_of_day.weekdays(start, fx.last_day))
    extra = {
        "streaks": streak_quantiles(base.returns, samples=e.samples, seed=e.seed, mean_block=e.block),
        "losing_months": longest_losing_run(monthly_returns(base.days, base.equity)),
        "under_water": longest_under_water(base.equity),
        "risk": Counter(base_sim.outcomes),
        "risk_heading": "| Leg outcome (window weekdays) | Days |",
        "turnover": (base_sim.traded / statistics.fmean(base.equity) / years, base_sim.costs),
        "funds": 1,
        "series": e.instrument,
        "data_line": (
            f"Minute export manifest SHA-256 {fx.manifest_sha256}; {fx.minutes} minutes from "
            f"{fx.first_day} to {fx.last_day} (New York), {window_days} weekdays in the window; "
            f"{fx.crossed} minutes with the bid closing above the ask; "
            + (
                f"problems accepted at export: {len(fx.problems)} ({'; '.join(fx.problems)})."
                if fx.problems
                else "no problems recorded at export."
            )
        ),
    }
    return Outcome(runs, ev, criteria.evaluate(ev, e.gate, e.claim), fx.first_day, extra)


def report(  # noqa: PLR0913 - the report's inputs
    o: Outcome, e: exp.Experiment, *, manifest_sha: str, commit: str, logged: int, spec_note: str
) -> str:
    ev, base = o.evaluation, o.evaluation.base
    primary = ev.primary
    prior = f"{' and '.join(e.prior)}'s logged runs and " if e.prior else ""
    configurations = f"{ev.figures.get('configurations', 0):.0f} configurations"
    if e.trials is not None:  # N includes specs' configurations not yet run (gate interpretation 7)
        counted = ev.figures.get("logged", 0)
        n = ev.figures.get("configurations", 0)
        configurations = f"{counted:.0f} configurations logged so far, N pinned at {n:.0f} with planned ones"
    series = o.extra.get("series", f"all {o.extra['funds']} funds")
    lines = [
        f"# {e.title}",
        "",
        f"Experiment `{e.id}` (`experiments/{e.path.name}`), spec `{e.spec}` "
        f"frozen at {e.frozen_at}{spec_note}.",
        f"Series start {o.history_start} ({series}); evaluation window {base.days[0]} to "
        f"{base.days[-1]} ({summary(base.days, base.equity)['years']:.1f} years); {primary.short} from "
        f"{primary.days[0]}.",
        f"Runner commit {commit}; {'research export ' if 'data_line' in o.extra else ''}"
        f"manifest SHA-256 {manifest_sha}; "
        f"bootstrap seed {e.seed}, {e.samples} samples,",
        f"mean block {e.block} days. Starting capital £{e.initial_cash}; {CASH_TEXT[e.cash[0]]}.",
        *([o.extra["data_line"]] if "data_line" in o.extra else []),
        f"Deflated Sharpe counts {prior}this run's ({configurations} "
        f"at {ev.gate_costs} costs, {ev.figures.get('runs', 0):.0f} runs); "
        f"the trial log holds {logged} rows.",
        "",
        f"## Gate: {('GO (criteria 1-3)' if e.gate == 'trend-v1' else 'GO') if o.go else 'NO-GO'}",
        "| Criterion | Figures | Result |",
        "|---|---|---|",
        *[
            f"| {r.criterion} | {r.figures} | {'pass' if r.ok else 'fail' if r.ok is not None else '—'} |"
            for r in o.rows
        ],
        "",
        "## Runs",
        "| Trial | Costs | CAGR | Volatility | Sharpe | Max drawdown |",
        "|---|---|---|---|---|---|",
    ]
    for r in o.runs.values():
        s = summary(r.days, r.equity, r.rate)
        cash = "" if len(e.cash) == 1 else f", cash {r.cash}"
        lines.append(
            f"| {r.name} ({r.label}){cash} | {r.costs} | {s['cagr']:.1%} | {s['volatility']:.1%} | "
            f"{s['sharpe']:.2f} | "
            f"{s['max_drawdown']:.1%} |"
        )
    for b in ev.benchmarks.values():
        s = summary(b.days, b.equity, ev.rate)
        lines.append(
            f"| {b.name} | — | {s['cagr']:.1%} | {s['volatility']:.1%} | {s['sharpe']:.2f} | "
            f"{s['max_drawdown']:.1%} |"
        )
    streaks, risk = o.extra["streaks"], o.extra["risk"]
    yearly, paid = o.extra["turnover"]
    lines += [
        "",
        f"## Base run at {ev.gate_costs} costs",
        "| 5-year window | Sharpe | Max drawdown |",
        "|---|---|---|",
        *[f"| {w.start} to {w.end} | {w.sharpe:.2f} | {w.max_drawdown:.1%} |" for w in ev.windows],
        *[
            line
            for costs in e.costs
            if costs != ev.gate_costs
            for line in (
                "",
                f"At {costs} costs (for information):",
                "",
                "| 5-year window | Sharpe | Max drawdown |",
                "|---|---|---|",
                *[
                    f"| {w.start} to {w.end} | {w.sharpe:.2f} | {w.max_drawdown:.1%} |"
                    for w in five_year_windows(o.runs[(e.base.name, costs, e.cash[0])])
                ],
            )
        ],
        "",
        f"- Longest losing streak: {o.extra['losing_months']} calendar months; longest under water: "
        f"{o.extra['under_water']} trading days.",
        f"- Bootstrap (21-day months): losing months median {streaks['losing_months_median']}, 95th "
        f"percentile {streaks['losing_months_p95']}; days under water median "
        f"{streaks['under_water_median']}, 95th percentile {streaks['under_water_p95']}.",
        f"- Turnover {yearly:.0%} of equity a year; costs £{paid:.2f} in all."
        + (f" For comparison, {e.reference}." if e.reference else ""),
        "",
        o.extra.get("risk_heading", "| Risk layer's reason | Orders |"),
        "|---|---|",
        *[f"| {reason} | {count} |" for reason, count in sorted(risk.items())],
    ]
    if e.conditions:
        lines += ["", *e.conditions.splitlines()]
    return "\n".join(lines) + "\n"


def tree_is_clean(root: Path = ROOT) -> bool:
    """No local edits to the code or experiment files that decide the result (the trial log may change)."""
    out = subprocess.run(
        ["git", "status", "--porcelain", "--", "src", "research", "experiments", ":!research/trial-log.md"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        cwd=root,
    )
    return out.returncode == 0 and not out.stdout.strip()


def _commit(root: Path = ROOT) -> str:
    out = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        cwd=root,
    )
    return out.stdout.strip() or "unknown"


def append_log(path: Path, existing: str, rows: str) -> None:
    """Append the rows; a new log gets the header, and a last row never joins the first new one."""
    if not existing:
        existing = (
            "| trial | config | costs | params | per-day sharpe | days | note "
            "| experiment | pool | cash | hash |\n"
            "|---|---|---|---|---|---|---|---|---|---|---|\n"
        )
        path.write_text(existing)
    with path.open("a") as log:
        log.write(("" if existing.endswith("\n") else "\n") + rows)


def usage_error(args: argparse.Namespace) -> str:
    """Why these arguments can't start a run, or "" if they can."""
    reason = args.rerun_reason
    if reason and (not reason.strip() or any(c in reason for c in "|\r\n")):
        return "--rerun-reason is one line of text without '|' (it is a trial-log cell)"
    if any(f is not None and f.resolve().is_relative_to(ROOT) for f in (args.data, args.minutes)):
        return "the data folder is inside the repository: keep it outside (the vendors' terms)"
    if not tree_is_clean():
        return (
            "src/, research/ or experiments/ has local edits: commit them first, so the report names the code"
        )
    if not args.experiment.resolve().is_relative_to(exp.EXPERIMENTS.resolve()):
        return f"{args.experiment} is not in {exp.EXPERIMENTS}: run committed experiment files only"
    if not args.report.parent.is_dir():
        return f"no folder for the report: {args.report.parent}"
    return ""


def main(argv: Sequence[str] | None = None) -> int:  # noqa: PLR0911 - each refusal returns
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("experiment", type=Path, help="an experiment file in experiments/")
    parser.add_argument(
        "--data", type=Path, required=True, help="the verified export folder (outside the repo)"
    )
    parser.add_argument("--report", type=Path, required=True, help="where to write the report")
    parser.add_argument(
        "--minutes", type=Path, help="intraday experiments: the verified minute export (outside the repo)"
    )
    parser.add_argument("--trial-log", type=Path, default=TRIAL_LOG)
    once = parser.add_mutually_exclusive_group()
    once.add_argument(
        "--rerun-reason", default="", help="required when this experiment already has logged runs"
    )
    once.add_argument(
        "--replay", action="store_true", help="rerun a logged experiment to check its figures; logs nothing"
    )
    args = parser.parse_args(argv)

    def refuse(message: str, code: int = 1) -> int:
        print(f"refused: {message}", file=sys.stderr)
        return code

    usage = usage_error(args)
    if usage:
        return refuse(usage, 2)
    try:
        cat = catalogue.load()
        e = exp.load(args.experiment, cat)
        unchanged = exp.spec_unchanged(e)
    except (exp.ExperimentError, catalogue.CatalogueError) as error:
        return refuse(str(error))
    if not unchanged and not args.replay:
        return refuse(
            f"{e.spec} changed since {e.frozen_at}: a changed spec is a new experiment id and a new trial"
        )
    existing = args.trial_log.read_text() if args.trial_log.exists() else ""
    try:
        rows = read_log(existing)
        prior_gate, prior_all = prior_sharpes(e, rows, rerun=bool(args.rerun_reason), replay=args.replay)
    except (RunError, exp.ExperimentError, ValueError) as error:
        return refuse(f"{args.trial_log}: {error}")
    ran = [k for k, r in enumerate(rows) if r in _mine(e, rows)]
    if args.replay and not ran:
        return refuse(f"{e.id} has no logged runs to replay", 2)
    if ran and not (args.rerun_reason or args.replay):
        return refuse(f"{e.id} already has logged runs: a rerun needs --rerun-reason (it is a new trial)", 2)
    try:
        data = load_data(args.data, e, cat, args.minutes)
        check_pins(e, data)
        for cash in e.cash:
            data.cash_percent(cash)  # a setting the export can't serve refuses before any run
    except (RunError, catalogue.CatalogueError) as error:
        return refuse(str(error))
    except KeyError as error:
        return refuse(f"the export lacks a field (manifest entry or CSV column): {error}")
    outcome = evaluate(e, data, cat, prior_gate=prior_gate, prior_all=prior_all)
    base = outcome.evaluation.base
    pinned_days = e.pins.get("return_days")
    if pinned_days is not None and len(base.returns) != pinned_days:
        return refuse(f"{len(base.returns)} return days, not the pinned {pinned_days}")
    note = (
        ""
        if unchanged
        else f" (its text has changed since: {e.spec} differs from {e.frozen_at} above its results)"
    )
    text = report(
        outcome,
        e,
        manifest_sha=data.manifest_sha256,
        commit=_commit(),
        # a replay counts the rows logged up to the experiment's first run, as that run did
        logged=(ran[0] if args.replay else len(rows)) + len(outcome.runs),
        spec_note=note,
    )
    verdict = "GO" if outcome.go else "NO-GO"
    if args.replay:
        title, rest = text.split("\n", 1)
        args.report.write_text(f"{title}\n\n{REPLAY_NOTE}\n{rest}")
        print(f"replay ({verdict}): report written to {args.report}")
        return 0
    args.report.write_text(text)  # the report first: a failure here logs nothing
    append_log(args.trial_log, existing, log_lines(e, cat, list(outcome.runs.values()), args.rerun_reason))
    print(f"{verdict}: report written to {args.report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
