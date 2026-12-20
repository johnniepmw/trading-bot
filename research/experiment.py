"""Experiment files (`experiments/*.toml`, ADR-0021): what one experiment runs, read and checked.

An experiment names the spec it tests and the commit at which that spec was frozen, a
registered strategy with base params and neighbours (param overrides), a catalogue universe
and data pools, cost levels (the first is the gate's), cash settings (the first is the base
case), benchmarks, and a gate profile. `research/run_experiment.py` runs it.
"""

from __future__ import annotations

import inspect
import re
import subprocess
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import Any

from research import catalogue, criteria
from research.intraday import momentum, time_of_day
from tradingbot.strategy import registry

ROOT = Path(__file__).resolve().parents[1]
EXPERIMENTS = ROOT / "experiments"
# "none": cash earns nothing; "bankrate-0.25": Bank Rate minus 0.25 points, floored at 0 (ADR-0022)
CASH_SETTINGS = frozenset({"none", "bankrate-0.25"})
REBALANCES = frozenset({"never", "january", "static-mix", "unconditional"})
ENGINES = frozenset({"daily", "intraday"})  # the backtest engine, or research/intraday's harness
RESULTS_HEADING = "## Results"


class ExperimentError(Exception):
    pass


@dataclass(frozen=True)
class RunSpec:
    """One configuration: the base or a neighbour."""

    name: str  # "base", "sma150", ...
    label: str  # the config's short name in reports and the trial log ("sma210-vol10")
    params: dict[str, Any]


@dataclass(frozen=True)
class Benchmark:
    key: str
    name: str  # as the report's table shows it
    short: str  # as the gate's figures show it
    universe: str  # "" for "unconditional"
    # "never": bought at the first common close; "january": yearly, funds join; "unconditional"
    # (intraday): the experiment's rule taking every entry, at the gate's costs and base cash
    rebalance: str
    join_closes: int = 0  # "january": a fund joins once it has this many closes
    of: str = ""  # "static-mix": the earlier benchmark mixed with cash at the base run's exposure


@dataclass(frozen=True)
class Experiment:
    id: str
    path: Path
    title: str
    spec: str  # repo-relative path of the spec doc
    frozen_at: str  # commit at which the spec's text above "## Results" was frozen
    log_prefix: str  # prefix of this experiment's names in the trial log
    strategy: str
    base: RunSpec
    neighbours: tuple[RunSpec, ...]
    universe: str
    pools: tuple[str, ...]  # consecutive, oldest first: one continuous window
    common_start: bool  # trim every series to the first day all funds have
    evaluation_start: date | None
    evaluation_closes: int | None  # else: the first month end with this many closes for every fund
    evaluation_min_funds: int | None  # ... or for at least this many funds
    initial_cash: Decimal
    quantity_step: Decimal
    costs: dict[str, Decimal]  # level -> cost per side; the first is the gate's
    cash: tuple[str, ...]  # the first is the base case
    benchmarks: tuple[Benchmark, ...]
    gate: str
    claim: tuple[dict[str, Any], ...]
    prior: tuple[str, ...]  # earlier experiments counted in the Deflated Sharpe
    prior_gate_runs: int
    prior_runs: int
    seed: int
    samples: int
    block: int
    pins: dict[str, Any] = field(default_factory=dict)
    trials: int | None = None  # the Deflated Sharpe's pinned N of configurations, if any
    fund_starts: dict[str, date] = field(default_factory=dict)  # research history from, per fund
    calendar: tuple[str, ...] = ()  # universe funds whose sessions (together) number the strategy's days
    conditions: str = ""
    reference: str = ""
    engine: str = "daily"
    instrument: str = ""  # intraday: the one instrument its minute export holds

    @property
    def gate_costs(self) -> str:
        return next(iter(self.costs))

    @property
    def runs(self) -> tuple[RunSpec, ...]:
        return (self.base, *self.neighbours)


def _run_spec(name: str, raw: dict[str, Any], base: dict[str, Any] | None = None) -> RunSpec:
    given = dict(raw)
    label = given.pop("label", None)
    if not isinstance(label, str) or not label:
        raise ExperimentError(f"{name}: a label is required")
    return RunSpec(name, label, {**(base or {}), **given})


def _tickers(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise TypeError(f"{value!r} is not a list of tickers")
    return tuple(str(t) for t in value)


def _a_date(value: object) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise TypeError(f"{value!r} is not a date")
    return value


def load(path: Path, cat: catalogue.Catalogue | None = None) -> Experiment:
    try:
        raw = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ExperimentError(f"{path}: not a readable experiment file ({error})") from None
    cat = cat or catalogue.load()
    try:
        base = _run_spec("base", raw["params"])
        neighbours = tuple(_run_spec(n, p, base.params) for n, p in raw.get("neighbours", {}).items())
        costs = {str(k): Decimal(str(v)) for k, v in raw["costs"].items()}
        dsr = raw.get("deflated_sharpe", {})
        boot = raw["bootstrap"]
        start = raw["evaluation_start"]
        experiment = Experiment(
            id=str(raw["id"]),
            path=path,
            title=str(raw["title"]),
            spec=str(raw["spec"]),
            frozen_at=str(raw["frozen_at"]),
            log_prefix=str(raw.get("log_prefix", "")),
            strategy=str(raw["strategy"]),
            base=base,
            neighbours=neighbours,
            universe=str(
                raw["universe"] if raw.get("engine", "daily") == "daily" else raw.get("universe", "")
            ),
            pools=tuple(str(p) for p in raw["pools"]),
            common_start=bool(raw.get("common_start", False)),
            evaluation_start=start if isinstance(start, date) else None,
            evaluation_closes=int(start["closes"]) if isinstance(start, dict) else None,
            evaluation_min_funds=int(start["min_funds"])
            if isinstance(start, dict) and "min_funds" in start
            else None,
            initial_cash=Decimal(str(raw["initial_cash"])),
            quantity_step=Decimal(str(raw["quantity_step"] if raw.get("engine", "daily") == "daily" else 0)),
            costs=costs,
            cash=tuple(str(c) for c in raw["cash"]),
            benchmarks=tuple(
                Benchmark(
                    str(k),
                    str(b["name"]),
                    str(b.get("short", k)),
                    str(b.get("universe", "")),
                    str(b["rebalance"]),
                    int(b.get("join_closes", 0)),
                    str(b.get("of", "")),
                )
                for k, b in raw["benchmarks"].items()
            ),
            gate=str(raw["gate"]),
            claim=tuple(dict(c) for c in raw.get("claim", [])),
            prior=tuple(str(p) for p in dsr.get("prior", [])),
            prior_gate_runs=int(dsr.get("prior_gate_runs", 0)),
            prior_runs=int(dsr.get("prior_runs", 0)),
            seed=int(boot["seed"]),
            samples=int(boot["samples"]),
            block=int(boot["block"]),
            pins=dict(raw.get("pins", {})),
            trials=int(dsr["trials"]) if "trials" in dsr else None,
            fund_starts={str(k): _a_date(v) for k, v in raw.get("fund_starts", {}).items()},
            calendar=_tickers(raw.get("calendar", [])),
            conditions=str(raw.get("conditions", "")).strip(),
            reference=str(raw.get("reference", "")),
            engine=str(raw.get("engine", "daily")),
            instrument=str(raw.get("instrument", "")),
        )
    except (KeyError, TypeError, ValueError, ArithmeticError) as error:
        raise ExperimentError(f"{path}: missing or malformed field ({error!r})") from None
    if experiment.evaluation_start is None and experiment.evaluation_closes is None:
        raise ExperimentError(f"{path}: evaluation_start is a date or {{ closes = N }}")
    _check_start_and_spec(path, experiment)
    _check_names(path, experiment, cat)
    if catalogue.HOLDOUT in experiment.pools:
        raise ExperimentError(f"{path}: the hold-out is read only by the one-look flag, never as a pool")
    if not costs or any(not (c.is_finite() and 0 <= c < 1) for c in costs.values()):
        raise ExperimentError(f"{path}: costs are fractions per side in [0, 1), at least one level")
    if not experiment.cash or set(experiment.cash) - CASH_SETTINGS:
        raise ExperimentError(f"{path}: cash settings are from {sorted(CASH_SETTINGS)}")
    if experiment.gate not in criteria.PROFILES:
        raise ExperimentError(
            f"{path}: unknown gate profile {experiment.gate!r}; known: {sorted(criteria.PROFILES)}"
        )
    if not experiment.benchmarks or any(b.rebalance not in REBALANCES for b in experiment.benchmarks):
        raise ExperimentError(f"{path}: at least one benchmark; rebalance is one of {sorted(REBALANCES)}")
    order = list(cat.pools)
    at = [order.index(p) for p in experiment.pools]
    if not at or at != list(range(at[0], at[0] + len(at))):
        raise ExperimentError(f"{path}: pools must be consecutive and in date order ({order})")
    if len({r.name for r in experiment.runs}) != len(experiment.runs):
        raise ExperimentError(f"{path}: run names must differ")
    if experiment.id != path.stem:
        raise ExperimentError(f"{path}: the id must be the file's name ({path.stem})")
    if not re.fullmatch(r"[0-9a-f]{7,40}", experiment.frozen_at):
        raise ExperimentError(f"{path}: frozen_at is a commit hash")
    _check_counts_and_funds(path, experiment, cat)
    _check_gate(path, experiment)
    return experiment


def _check_names(path: Path, e: Experiment, cat: catalogue.Catalogue) -> None:
    """The engine, the strategy and its params, the universes and the pools are known."""
    if e.engine not in ENGINES:
        raise ExperimentError(f"{path}: engine is one of {sorted(ENGINES)}")
    if e.engine == "intraday":
        _check_intraday(path, e)
    try:
        for run in e.runs:
            if e.engine == "intraday":
                intraday_build(e.strategy)(e.strategy, run.params)
            else:
                registry.build(e.strategy, run.params)
        universes = [e.universe] if e.engine == "daily" else []
        for name in (*universes, *(b.universe for b in e.benchmarks if b.rebalance != "unconditional")):
            cat.universe(name)
        for pool in e.pools:
            cat.pool(pool)
    except (KeyError, ValueError, TypeError, catalogue.CatalogueError) as error:
        raise ExperimentError(f"{path}: {error}") from None


def intraday_build(strategy: str) -> Callable[[str, Mapping[str, Any]], object]:
    """The intraday harness's rule builder for a strategy: Spec D's time of day, or Spec C's momentum."""
    return time_of_day.build if strategy in time_of_day.STRATEGIES else momentum.build


def _check_intraday(path: Path, e: Experiment) -> None:
    """An intraday experiment trades one instrument from its own export, over a pinned window."""
    if not e.instrument or e.universe or e.calendar or e.fund_starts or e.common_start:
        raise ExperimentError(
            f"{path}: an intraday experiment names its instrument, and no universe, calendar, "
            "fund_starts or common_start"
        )
    if e.evaluation_start is None:
        raise ExperimentError(f"{path}: an intraday experiment pins its evaluation_start date")


def _check_counts_and_funds(path: Path, e: Experiment, cat: catalogue.Catalogue) -> None:
    """The pinned trial count, `[fund_starts]`, the calendar fund and static mixes against the
    rest of the file."""
    for b in e.benchmarks:
        if (b.rebalance == "unconditional") != (not b.universe) or (
            b.rebalance == "unconditional" and e.engine != "intraday"
        ):
            raise ExperimentError(
                f"{path}: benchmark {b.key}: an unconditional benchmark (intraday only) has no "
                "universe; every other names one"
            )
    for k, b in enumerate(e.benchmarks):
        held = {x.key for x in e.benchmarks[:k] if x.rebalance != "static-mix"}
        if b.rebalance == "static-mix" and b.of not in held:
            raise ExperimentError(f"{path}: a static-mix benchmark names an earlier, held benchmark in `of`")
    named = [u for u in (e.universe, *(b.universe for b in e.benchmarks)) if u]
    loaded = {t for u in named for t in cat.universe(u)}
    if set(e.fund_starts) - loaded:
        raise ExperimentError(f"{path}: fund_starts names funds the experiment never loads")
    if e.calendar and set(e.calendar) - set(cat.universe(e.universe)):
        raise ExperimentError(f"{path}: the calendar funds {list(e.calendar)} must be in {e.universe}")
    configurations = e.prior_gate_runs + len(e.runs)
    if e.trials is not None and e.trials < configurations:
        raise ExperimentError(
            f"{path}: deflated_sharpe.trials {e.trials} is below the {configurations} "
            "configurations already counted (earlier experiments' and this one's)"
        )


def _check_start_and_spec(path: Path, experiment: Experiment) -> None:
    if experiment.evaluation_min_funds is not None and experiment.evaluation_min_funds < 1:
        raise ExperimentError(
            f"{path}: evaluation_start.min_funds is at least 1 (leave it out for every fund)"
        )
    spec = PurePosixPath(experiment.spec)
    if spec.parts[:2] != ("docs", "strategies") or ".." in spec.parts or spec.suffix != ".md":
        raise ExperimentError(f"{path}: spec is a Markdown file under docs/strategies/")


def _check_gate(path: Path, e: Experiment) -> None:
    """What the gate profile reads must be there: its claim, benchmarks and pools."""
    takes_claim = criteria.CLAIM in criteria.profile(e.gate, e.gate_costs)
    if e.claim and not takes_claim:
        raise ExperimentError(f"{path}: profile {e.gate} takes no [[claim]] rows")
    if takes_claim and not e.claim:
        raise ExperimentError(f"{path}: profile {e.gate} needs the spec's claim as [[claim]] rows")
    keys = {b.key for b in e.benchmarks}
    for c in e.claim:
        if c.get("criterion") not in criteria.CLAIMABLE or not isinstance(c.get("label"), str):
            raise ExperimentError(f"{path}: a claim row names a known criterion and a label ({c})")
        params = {k: v for k, v in c.items() if k != "criterion"}
        try:
            inspect.signature(criteria.CRITERIA[c["criterion"]]).bind(None, **params)
        except TypeError as error:
            raise ExperimentError(f"{path}: claim {c['label']!r}: {error}") from None
        if "benchmark" in c and c["benchmark"] not in keys:
            raise ExperimentError(f"{path}: claim benchmark {c['benchmark']!r} is not defined")
        if "pool" in c and c["pool"] not in e.pools:
            raise ExperimentError(f"{path}: claim pool {c['pool']!r} isn't one of the experiment's pools")
        if "costs" in c and c["costs"] not in e.costs:
            raise ExperimentError(f"{path}: claim costs {c['costs']!r} isn't one of the experiment's levels")
        if "cash" in c and c["cash"] not in e.cash:
            raise ExperimentError(f"{path}: claim cash {c['cash']!r} isn't one of the experiment's settings")
    if e.gate in {"profit-first", "profit-first-intraday"}:
        _check_profit_first(path, e)
    if (e.gate == "profit-first-intraday") != (e.engine == "intraday"):
        raise ExperimentError(f"{path}: intraday experiments, and only they, use profit-first-intraday")
    missing = set(criteria.NEEDS.get(e.gate, ())) - set(e.pools)
    if missing:
        raise ExperimentError(f"{path}: profile {e.gate} needs the pools {sorted(missing)}")


def _check_profit_first(path: Path, e: Experiment) -> None:
    """ADR-0022 fixes the comparison and the cash case; an experiment file can't loosen them."""
    one_n_7 = next((b for b in e.benchmarks if b.key == criteria.ONE_N_7), None)
    if one_n_7 is None:
        raise ExperimentError(
            f"{path}: profit-first compares with 1/N-7: define [benchmarks.{criteria.ONE_N_7}]"
        )
    if (one_n_7.universe, one_n_7.rebalance, one_n_7.join_closes) != ("v1-seven", "january", 0):
        raise ExperimentError(
            f"{path}: 1/N-7 is ADR-0022's: universe v1-seven, rebalance january, join_closes 0"
        )
    if e.cash[0] != "bankrate-0.25" or "none" not in e.cash:
        raise ExperimentError(f"{path}: profit-first's base case is bankrate-0.25, with the 0% run reported")


def spec_text(text: str) -> str:
    """A spec's frozen part: from its first `## ` heading up to its first results heading. The
    title and the status lines above the first heading change as a spec moves along (approved,
    run, results), so they don't count."""
    lines = text.splitlines(keepends=True)
    first = next((k for k, line in enumerate(lines) if line.startswith("## ")), len(lines))
    cut = next((k for k, line in enumerate(lines) if line.startswith(RESULTS_HEADING)), len(lines))
    return "".join(lines[first:cut]).rstrip()  # the blank line before a later results heading


def spec_unchanged(experiment: Experiment, root: Path = ROOT) -> bool:
    """The spec's text above "## Results" is the same as at the experiment's frozen commit."""
    shown = subprocess.run(  # noqa: S603 - git with the experiment file's own commit and path
        ["git", "show", f"{experiment.frozen_at}:{experiment.spec}"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        cwd=root,
    )
    if shown.returncode != 0:
        raise ExperimentError(
            f"can't read {experiment.spec} at {experiment.frozen_at}: {shown.stderr.strip()}"
        )
    current = root / experiment.spec
    if not current.is_file():
        raise ExperimentError(f"the spec {experiment.spec} is missing (moved or deleted)")
    return spec_text(shown.stdout) == spec_text(current.read_text())
