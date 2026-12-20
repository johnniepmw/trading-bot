"""Experiment files, the catalogue's universes and pools, and the criteria library."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest
from research.validation import Window, annual_sharpe, buy_and_hold

from research import catalogue, criteria
from research import experiment as exp
from tests.bars import weekdays
from tradingbot.domain.market import Bar, Instrument
from tradingbot.domain.money import Currency

ROOT = exp.ROOT
TRIAL_1 = ROOT / "experiments" / "trial-1.toml"
TRIAL_2 = ROOT / "experiments" / "trial-2.toml"
SPEC_A = ROOT / "experiments" / "spec-a.toml"
UNIVERSE = ROOT / "research" / "universe.toml"


def edited(tmp_path: Path, old: str, new: str, source: Path = TRIAL_1) -> Path:
    path = tmp_path / source.name
    text = source.read_text()
    assert re.search(old, text, flags=re.M), old
    path.write_text(re.sub(old, new, text, count=1, flags=re.M))
    return path


def catalogue_with(tmp_path: Path, extra: str) -> Path:
    path = tmp_path / "universe.toml"
    path.write_text(UNIVERSE.read_text().split("[universes]")[0] + extra)
    return path


# --- S5: universes and pools ---------------------------------------------------------------
def test_the_catalogue_names_the_three_universes_and_derives_the_hold_out_pool() -> None:
    cat = catalogue.load()
    assert set(cat.universes) == {"v1-seven", "rotation-15", "tom-four"}
    assert len(cat.universe("rotation-15")) == 15
    assert list(cat.pools) == ["untouched", "seen", "holdout"]
    assert cat.pool("seen").end == cat.pool("holdout").start == cat.hold_out_start == date(2023, 1, 1)
    assert cat.pool("holdout").end is None


def test_a_universe_naming_an_unknown_fund_is_refused(tmp_path: Path) -> None:
    path = catalogue_with(tmp_path, '[universes]\nx = ["VWRP", "NOPE"]\n[pools]\nseen = "2014-06-09"\n')
    with pytest.raises(catalogue.CatalogueError, match="NOPE"):
        catalogue.load(path)


def test_a_pool_reaching_the_hold_out_is_refused(tmp_path: Path) -> None:
    path = catalogue_with(tmp_path, '[universes]\n[pools]\nseen = "2014-06-09"\nlate = "2023-06-01"\n')
    with pytest.raises(catalogue.CatalogueError, match="hold-out"):
        catalogue.load(path)


def test_a_pool_named_holdout_is_refused(tmp_path: Path) -> None:
    path = catalogue_with(tmp_path, '[universes]\n[pools]\nholdout = "2020-01-01"\n')
    with pytest.raises(catalogue.CatalogueError):
        catalogue.load(path)


def test_a_pool_holds_its_start_but_not_the_next_pools() -> None:
    seen = catalogue.load().pool("seen")
    assert seen.holds(date(2014, 6, 9))
    assert not seen.holds(date(2014, 6, 6))
    assert not seen.holds(date(2023, 1, 3))


# --- experiment files ----------------------------------------------------------------------
def test_an_unknown_strategy_is_refused(tmp_path: Path) -> None:
    with pytest.raises(exp.ExperimentError, match="unknown strategy"):
        exp.load(edited(tmp_path, r'^strategy = "trend"', 'strategy = "nope"'))


def test_an_unknown_parameter_is_refused(tmp_path: Path) -> None:
    with pytest.raises(exp.ExperimentError, match="unknown parameters"):
        exp.load(edited(tmp_path, r"^sma_days = 150", "sma_dayz = 150"))


def test_an_unknown_universe_is_refused(tmp_path: Path) -> None:
    with pytest.raises(exp.ExperimentError, match="unknown universe"):
        exp.load(edited(tmp_path, r'^universe = "v1-seven"', 'universe = "nope"'))


def test_the_hold_out_is_never_a_pool(tmp_path: Path) -> None:
    with pytest.raises(exp.ExperimentError, match="one-look"):
        exp.load(edited(tmp_path, r'^pools = \["seen"\]', 'pools = ["seen", "holdout"]'))


def test_pools_must_be_consecutive_and_in_date_order(tmp_path: Path) -> None:
    with pytest.raises(exp.ExperimentError, match="consecutive"):
        exp.load(edited(tmp_path, r'^pools = \["seen"\]', 'pools = ["seen", "untouched"]'))


def test_two_consecutive_pools_are_accepted(tmp_path: Path) -> None:
    assert exp.load(edited(tmp_path, r'^pools = \["seen"\]', 'pools = ["untouched", "seen"]')).pools == (
        "untouched",
        "seen",
    )


def test_an_unknown_gate_profile_is_refused(tmp_path: Path) -> None:
    with pytest.raises(exp.ExperimentError, match="gate profile"):
        exp.load(edited(tmp_path, r'^gate = "trend-v1"', 'gate = "nope"'))


def test_a_run_without_a_label_is_refused(tmp_path: Path) -> None:
    with pytest.raises(exp.ExperimentError, match="label"):
        exp.load(edited(tmp_path, r'^label = "sma150-vol10"\n', ""))


def test_a_negative_cost_is_refused(tmp_path: Path) -> None:
    with pytest.raises(exp.ExperimentError, match="costs"):
        exp.load(edited(tmp_path, r'"1x" = "0.0015"', '"1x" = "-0.0015"'))


def test_a_missing_field_is_refused(tmp_path: Path) -> None:
    with pytest.raises(exp.ExperimentError, match="missing or malformed"):
        exp.load(edited(tmp_path, r"^initial_cash = .*$", ""))


def test_the_first_cost_level_is_the_gates_and_neighbours_inherit_the_base_params() -> None:
    e = exp.load(ROOT / "experiments" / "trial-2.toml")
    assert e.gate_costs == "2x"
    assert all(r.params["signal_months"] == [3, 6, 9, 12] for r in e.runs)


# --- S2: the frozen spec --------------------------------------------------------------------
SPEC = "# Title\n\nStatus: approved\n\n## Rule\nhold 4\n\n## Results: dev\nNO-GO\n"


def test_status_lines_and_results_are_not_part_of_the_frozen_text() -> None:
    later = SPEC.replace("Status: approved", "Status: run, NO-GO") + "\n## Results: hold-out\nmore\n"
    assert exp.spec_text(later) == exp.spec_text(SPEC) == "## Rule\nhold 4"


def test_results_appended_to_a_spec_frozen_without_any_leave_it_unchanged() -> None:
    frozen = "# Title\n\n## Rule\nhold 4\n"
    assert exp.spec_text(frozen + "\n## Results: dev\nNO-GO\n") == exp.spec_text(frozen)


@pytest.mark.parametrize(
    "spec",
    ["docs/strategies/../../AGENTS.md", "AGENTS.md", "docs/runbooks/deploys.md", "docs/strategies/x.txt"],
)
def test_a_spec_outside_docs_strategies_is_refused(tmp_path: Path, spec: str) -> None:
    path = edited(tmp_path, r'^spec = ".*"', f'spec = "{spec}"')
    with pytest.raises(exp.ExperimentError, match="under docs/strategies/"):
        exp.load(path)


def test_a_min_funds_of_zero_is_refused(tmp_path: Path) -> None:
    path = edited(tmp_path, r"min_funds = 8", "min_funds = 0", SPEC_A)
    with pytest.raises(exp.ExperimentError, match="min_funds is at least 1"):
        exp.load(path)


def test_a_claim_on_a_pool_the_experiment_does_not_load_is_refused(tmp_path: Path) -> None:
    path = edited(tmp_path, r"^pools = .*$", 'pools = ["seen"]', SPEC_A)
    path.write_text(
        path.read_text().replace(
            "[bootstrap]",
            """[[claim]]
criterion = "pool_sharpe_above"
label = "Untouched period alone"
pool = "untouched"
sharpe = 0.5

[bootstrap]""",
            1,
        )
    )
    with pytest.raises(exp.ExperimentError, match="claim pool 'untouched'"):
        exp.load(path)


def test_a_missing_spec_file_is_refused(tmp_path: Path) -> None:
    e = exp.load(edited(tmp_path, r'^spec = ".*"', 'spec = "docs/strategies/no-such-spec.md"'))
    with pytest.raises(exp.ExperimentError, match="no-such-spec"):
        exp.spec_unchanged(e)


def test_a_rule_edit_changes_the_frozen_text() -> None:
    assert exp.spec_text(SPEC.replace("hold 4", "hold 5")) != exp.spec_text(SPEC)


def test_an_unreadable_frozen_commit_is_refused(tmp_path: Path) -> None:
    e = exp.load(edited(tmp_path, r'^frozen_at = "fbe1461"', 'frozen_at = "0000000"'))
    with pytest.raises(exp.ExperimentError, match="can't read"):
        exp.spec_unchanged(e)


def test_a_pinned_trial_count_is_read_from_the_file(tmp_path: Path) -> None:
    path = edited(tmp_path, r"^prior_runs = 14$", "prior_runs = 14\ntrials = 34", TRIAL_2)
    assert exp.load(path).trials == 34
    assert exp.load(TRIAL_2).trials is None


def test_a_pinned_trial_count_below_the_logged_and_own_configurations_is_refused(tmp_path: Path) -> None:
    path = edited(tmp_path, r"^prior_runs = 14$", "prior_runs = 14\ntrials = 13", TRIAL_2)
    with pytest.raises(exp.ExperimentError, match="trials"):
        exp.load(path)


# --- S4: the criteria library ---------------------------------------------------------------
def a_run(equity: list[float], name: str = "base") -> criteria.Run:
    days = weekdays(date(2020, 1, 1), len(equity))
    return criteria.Run(name, name, "2x", "none", {}, days, equity)


def steady(growth: float, n: int = 300, wobble: float = 0.004) -> list[float]:
    out, value = [], 1000.0
    for k in range(n):
        value *= 1 + growth + (wobble if k % 2 else -wobble)
        out.append(value)
    return out


def evaluation(
    base: list[float], neighbours: list[list[float]] = (), bench: list[float] | None = None, **kw: object
) -> criteria.Evaluation:  # type: ignore[assignment]
    b = bench or base
    days = weekdays(date(2020, 1, 1), len(b))
    return criteria.Evaluation(
        base=a_run(base),
        neighbours=[a_run(n, f"n{k}") for k, n in enumerate(neighbours)],
        others=[],
        benchmarks={"1n": criteria.BenchmarkSeries("1/N held", "1/N", days, b)},
        gate_costs="2x",
        samples=50,
        seed=1,
        block=20,
        lookahead_ok=True,
        **kw,  # type: ignore[arg-type]
    )


def test_stability_passes_at_exactly_the_fraction_and_fails_below() -> None:
    base = steady(0.001)
    ev = evaluation(base, [base])
    assert criteria.stability(ev, label="s", min_fraction=1.0).ok
    assert not criteria.stability(ev, label="s", min_fraction=1.01).ok


def test_stability_fails_a_base_at_or_below_zero() -> None:
    flat = steady(-0.001)
    assert not criteria.stability(evaluation(flat, [steady(0.001)]), label="s", min_fraction=0.75).ok


def test_criterion_1_needs_the_sharpe_and_both_deflated_sharpes() -> None:
    ev = evaluation(steady(0.001))
    row = criteria.sharpe_and_deflated_sharpe_above(ev, label="1", sharpe=0.5, dsr=0.0)
    assert row.ok and ev.figures["configurations"] == 1
    assert not criteria.sharpe_and_deflated_sharpe_above(ev, label="1", sharpe=1e6, dsr=0.0).ok


def test_criterion_1_fails_at_exactly_the_sharpe_and_passes_just_below() -> None:
    base = steady(0.001)
    s = annual_sharpe(a_run(base).returns)
    assert not criteria.sharpe_and_deflated_sharpe_above(evaluation(base), label="1", sharpe=s, dsr=0.0).ok
    assert criteria.sharpe_and_deflated_sharpe_above(evaluation(base), label="1", sharpe=s - 1e-9, dsr=0.0).ok


def test_criterion_1_fails_when_only_one_deflated_sharpe_clears_the_bar() -> None:
    ev = evaluation(steady(0.001), prior_all=[5.0, 6.0, 7.0])
    criteria.sharpe_and_deflated_sharpe_above(ev, label="1", sharpe=0.0, dsr=0.0)
    configs, runs = ev.figures["dsr_configs"], ev.figures["dsr_runs"]
    assert runs < configs
    between = (configs + runs) / 2
    assert not criteria.sharpe_and_deflated_sharpe_above(ev, label="1", sharpe=0.0, dsr=between).ok
    assert criteria.sharpe_and_deflated_sharpe_above(ev, label="1", sharpe=0.0, dsr=runs - 1e-9).ok


def test_criterion_1_counts_a_pinned_number_of_configurations() -> None:
    free = evaluation(steady(0.001), [steady(0.0009)], prior_gate=[0.02, 0.05])
    pinned = evaluation(steady(0.001), [steady(0.0009)], prior_gate=[0.02, 0.05], trials=34)
    criteria.sharpe_and_deflated_sharpe_above(free, label="1", sharpe=0.0, dsr=0.0)
    row = criteria.sharpe_and_deflated_sharpe_above(pinned, label="1", sharpe=0.0, dsr=0.0)
    assert pinned.figures["configurations"] == 34 and "(34 configurations)" in row.figures
    assert pinned.figures["dsr_configs"] < free.figures["dsr_configs"]
    assert pinned.figures["dsr_runs"] == free.figures["dsr_runs"]


def test_the_drawdown_fraction_boundary_passes() -> None:
    base = steady(0.001)
    assert criteria.max_dd_at_most(evaluation(base), label="3", fraction=1.0).ok
    assert not criteria.max_dd_at_most(evaluation(base), label="3", fraction=0.99).ok


def test_the_bootstrap_drawdown_is_against_its_limit() -> None:
    ev = evaluation(steady(0.001))
    assert criteria.bootstrap_dd95_at_most(ev, label="2", limit=1.0).ok
    assert not criteria.bootstrap_dd95_at_most(ev, label="2", limit=0.0).ok


def test_the_bootstrap_drawdown_passes_at_exactly_its_limit_and_fails_just_inside() -> None:
    ev = evaluation(steady(0.001, wobble=0.02))
    criteria.bootstrap_dd95_at_most(ev, label="2", limit=1.0)
    p95 = ev.figures["p95"]
    assert criteria.bootstrap_dd95_at_most(ev, label="2", limit=p95).ok
    assert not criteria.bootstrap_dd95_at_most(ev, label="2", limit=p95 - 1e-12).ok


def hold_out_against(sharpe_shift: float, dd_shift: float) -> bool | None:
    held = a_run(steady(0.001, wobble=0.02))
    s = criteria.summary(held.days, held.equity)
    window = Window(
        date(2020, 1, 1), date(2024, 12, 31), s["sharpe"] + sharpe_shift, s["max_drawdown"] + dd_shift
    )
    ev = evaluation(steady(0.001), windows=[window], holdout=held)
    return criteria.holdout_no_worse_than_worst_window(ev, label="4").ok


def test_the_hold_out_criterion_passes_level_with_the_worst_window() -> None:
    assert hold_out_against(0.0, 0.0)


def test_the_hold_out_criterion_fails_just_below_the_worst_sharpe() -> None:
    assert not hold_out_against(1e-9, 0.0)


def test_the_hold_out_criterion_fails_just_deeper_than_the_deepest_drawdown() -> None:
    assert not hold_out_against(0.0, -1e-6)


def test_an_experiment_whose_id_is_not_its_file_name_is_refused(tmp_path: Path) -> None:
    with pytest.raises(exp.ExperimentError, match="file's name"):
        exp.load(edited(tmp_path, r'^id = "trial-1"', 'id = "trial-9"'))


def test_a_frozen_at_that_is_not_a_commit_hash_is_refused(tmp_path: Path) -> None:
    with pytest.raises(exp.ExperimentError, match="commit hash"):
        exp.load(edited(tmp_path, r'^frozen_at = "fbe1461"', 'frozen_at = "--output=x"'))


def test_a_claim_is_refused_until_a_profile_uses_it(tmp_path: Path) -> None:
    path = edited(tmp_path, r"^\[pins\]", '[[claim]]\ncriterion = "max_dd_at_most"\n\n[pins]')
    with pytest.raises(exp.ExperimentError, match="claim"):
        exp.load(path)


def test_the_hold_out_criterion_waits_for_the_look() -> None:
    assert criteria.holdout_no_worse_than_worst_window(evaluation(steady(0.001)), label="4").ok is None


def test_the_hold_out_criterion_compares_with_the_worst_window() -> None:
    windows = [
        Window(date(2020, 1, 1), date(2024, 12, 31), 0.3, 0.10),
        Window(date(2021, 1, 1), date(2025, 12, 31), 0.6, 0.05),
    ]
    good = evaluation(steady(0.001), windows=windows, holdout=a_run(steady(0.002)))
    bad = evaluation(steady(0.001), windows=windows, holdout=a_run(steady(-0.002)))
    assert criteria.holdout_no_worse_than_worst_window(good, label="4").ok
    assert not criteria.holdout_no_worse_than_worst_window(bad, label="4").ok


def test_a_go_ignores_undecided_rows_and_needs_every_decided_one() -> None:
    assert criteria.go([criteria.Row("a", "", True), criteria.Row("b", "", None)])
    assert not criteria.go([criteria.Row("a", "", True), criteria.Row("b", "", False)])


def test_the_trend_v1_profile_has_the_old_gates_rows_in_order() -> None:
    labels = [p[1]["label"] for p in criteria.profile("trend-v1", "2x")]
    assert [label.split(" ")[0] for label in labels] == ["Lookahead:", "Stability:", "1.", "2.", "3.", "4."]


def test_an_unknown_profile_is_refused() -> None:
    with pytest.raises(KeyError):
        criteria.profile("nope", "2x")


def test_the_held_1n_equals_the_validation_modules() -> None:
    days = weekdays(date(2020, 1, 1), 30)
    a, b = Instrument("A", Currency.GBP), Instrument("B", Currency.GBX)
    history = {
        a: [Bar(a, d, 100 + k, 100 + k) for k, d in enumerate(days)],
        b: [Bar(b, d, 5000 - k, 5000 - k) for k, d in enumerate(days[3:])],
    }
    held_days, equity = criteria.equal_weight_held(history, 1000.0)
    assert equity == buy_and_hold(history, 1000.0)
    assert held_days[0] == days[3]
