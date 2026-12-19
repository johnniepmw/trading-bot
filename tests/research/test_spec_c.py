"""Spec C's experiment files (C1 long-only, C2 long-short), and runs of them through the runner on
synthetic exports (no market data in the repo, ADR-0014)."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest
from research.intraday.simulate import simulate

from research import catalogue, criteria
from research import experiment as exp
from research import run_experiment as rx
from research.intraday import momentum
from tests.research.intraday.export import synthetic_days, write_minute_export
from tests.research.test_profit_first import with_bank_rate
from tests.research.test_run_backtest import write_export

SPEC_C1 = rx.ROOT / "experiments" / "spec-c1.toml"
SPEC_C2 = rx.ROOT / "experiments" / "spec-c2.toml"
NEIGHBOURS = [{}, {"signal_from": "open"}, {"signal_at": "10:30"}, {"entry": "15:45"}]


def test_spec_c1_pins_the_rule_its_neighbours_costs_and_claim() -> None:
    e = exp.load(SPEC_C1)
    assert (e.engine, e.strategy, e.instrument, e.gate, e.trials, e.evaluation_start) == (
        "intraday",
        "intraday-momentum",
        "SPY",
        "profit-first-intraday",
        34,
        date(2016, 1, 4),
    )
    base = {"signal_from": "previous-close", "signal_at": "10:00", "entry": "15:30", "short": False}
    assert [r.params for r in e.runs] == [{**base, **n} for n in NEIGHBOURS]
    assert [str(c) for c in e.costs.values()] == ["0.0002", "0.0001", "0.0010", "0.0005"]
    assert e.cash == ("bankrate-0.25", "none")
    assert [(b.key, b.rebalance) for b in e.benchmarks] == [
        ("1n7", "january"),
        ("unconditional", "unconditional"),
    ]
    assert [(c["benchmark"], c.get("cagr", True), c.get("sharpe", True)) for c in e.claim] == [
        ("unconditional", False, True)
    ]


def test_spec_c2_differs_from_c1_only_in_shorting_and_its_trial_log_identity() -> None:
    c1, c2 = exp.load(SPEC_C1), exp.load(SPEC_C2)
    assert [r.params for r in c2.runs] == [{**r.params, "short": True} for r in c1.runs]
    assert (c2.log_prefix, c2.prior[-1], c2.prior_gate_runs, c2.prior_runs) == ("c2-", "spec-c1", 27, 132)
    assert (c1.costs, c1.cash, c1.benchmarks, c1.claim, c1.trials) == (
        c2.costs,
        c2.cash,
        c2.benchmarks,
        c2.claim,
        c2.trials,
    )


def test_spec_c_is_tested_against_the_spec_as_frozen() -> None:
    assert exp.spec_unchanged(exp.load(SPEC_C1))
    assert exp.spec_unchanged(exp.load(SPEC_C2))


def test_spec_c1_counts_the_23_earlier_configurations_once() -> None:
    gate, every = rx.prior_sharpes(
        exp.load(SPEC_C1), rx.read_log((rx.ROOT / "research" / "trial-log.md").read_text())
    )
    assert (len(gate), len(every)) == (23, 100)


def test_the_intraday_profile_is_profit_first_without_the_untouched_period() -> None:
    daily = [i if isinstance(i, str) else i[0] for i in criteria.profile("profit-first", "2x")]
    intraday = [i if isinstance(i, str) else i[0] for i in criteria.profile("profit-first-intraday", "2x")]
    assert intraday == [c for c in daily if c != "pool_sharpe_above"]


@pytest.fixture
def experiments_here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exp, "EXPERIMENTS", tmp_path)
    monkeypatch.setattr(rx, "tree_is_clean", lambda: True)
    monkeypatch.setattr(exp, "spec_unchanged", lambda e: True)


def synthetic(source: Path, folder: Path) -> Path:
    """Spec C's file for synthetic data: no pins, no earlier trials, a 2020 start, a small bootstrap."""
    text = source.read_text().split("[pins]")[0]
    text = re.sub(r"^prior = .*", "prior = []", text, flags=re.M)
    text = re.sub(r"^prior_(gate_)?runs = \d+", "prior_\\1runs = 0", text, flags=re.M)
    text = re.sub(r"^evaluation_start = \S+", "evaluation_start = 2020-03-02", text, flags=re.M)
    text = re.sub(r"samples = \d+", "samples = 50", text)
    path = folder / source.name
    path.write_text(text)
    return path


@pytest.fixture(scope="module")
def exports(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    root = tmp_path_factory.mktemp("exports")
    research = with_bank_rate(write_export(root / "research"))
    minutes = write_minute_export(root / "spy", synthetic_days(date(2020, 1, 1), date(2021, 6, 30)))
    return research, minutes


def run_main(experiment: Path, exports: tuple[Path, Path], tmp_path: Path, *extra: str) -> int:
    research, minutes = exports
    files = ["--report", str(tmp_path / "r.md"), "--trial-log", str(tmp_path / "log.md")]
    return rx.main([str(experiment), "--data", str(research), "--minutes", str(minutes), *files, *extra])


@pytest.mark.usefixtures("experiments_here")
def test_a_run_of_spec_c1_reports_its_claim_and_logs_32_rows(
    exports: tuple[Path, Path], tmp_path: Path
) -> None:
    assert run_main(synthetic(SPEC_C1, tmp_path), exports, tmp_path) == 0
    report = (tmp_path / "r.md").read_text()
    rows = (tmp_path / "log.md").read_text().splitlines()[2:]
    assert "Series start 2020-01-01 (SPY); evaluation window 2020-02-28 to 2021-06-30" in report
    assert "| Lookahead: every position is the same" in report
    assert "| same positions | pass |" in report
    assert (
        "| 3. Sharpe above the unconditional version, long every last half-hour (2x costs) | Sharpe" in report
    )
    assert "Untouched period" not in report
    assert re.search(r"Minute export manifest SHA-256 [0-9a-f]{64}; its 15:59 bar closes a median \d", report)
    assert "no problems recorded at export." in report
    assert "; research export manifest SHA-256 " in report
    assert "| flat: early close | 2 |" in report  # 2020-11-27 and 2020-12-24
    assert len(rows) == 32
    assert all("| spec-c1 | seen |" in r for r in rows)


def test_the_unconditional_benchmark_takes_every_entry_at_the_gate_costs_and_base_cash(
    exports: tuple[Path, Path], tmp_path: Path
) -> None:
    research, minutes = exports
    e, cat = exp.load(synthetic(SPEC_C1, tmp_path)), catalogue.load()
    data = rx.load_data(research, e, cat, minutes)
    assert data.minutes is not None
    outcome = rx.evaluate(e, data, cat)
    expected = simulate(
        data.minutes.sessions,
        momentum.params_from({"always_long": True}),
        start=date(2020, 3, 2),
        cost=0.0002,
        rate=data.cash_rate("bankrate-0.25"),
        initial=1000.0,
    )
    assert outcome.evaluation.benchmarks["unconditional"].equity == expected.equity


@pytest.mark.usefixtures("experiments_here")
def test_c2_runs_after_c1_and_shorts(exports: tuple[Path, Path], tmp_path: Path) -> None:
    c1 = synthetic(SPEC_C1, tmp_path)
    c2 = synthetic(SPEC_C2, tmp_path)
    text = re.sub(r"^prior = .*", 'prior = ["spec-c1"]', c2.read_text(), flags=re.M)
    text = text.replace("prior_gate_runs = 0", "prior_gate_runs = 4")
    c2.write_text(text.replace("prior_runs = 0", "prior_runs = 32"))
    assert run_main(c1, exports, tmp_path) == 0
    assert run_main(c2, exports, tmp_path) == 0
    assert "| short |" in (tmp_path / "r.md").read_text()
    assert len((tmp_path / "log.md").read_text().splitlines()[2:]) == 64


@pytest.mark.usefixtures("experiments_here")
def test_an_intraday_experiment_without_its_minute_export_is_refused(
    exports: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    research, _ = exports
    code = rx.main([str(synthetic(SPEC_C1, tmp_path)), "--data", str(research),
                    "--report", str(tmp_path / "r.md"), "--trial-log", str(tmp_path / "log.md")])  # fmt: skip
    assert code == 1
    assert "--minutes" in capsys.readouterr().err
    assert not (tmp_path / "log.md").exists()


def test_a_daily_experiment_given_a_minute_export_is_refused(exports: tuple[Path, Path]) -> None:
    research, minutes = exports
    e = exp.load(rx.ROOT / "experiments" / "trial-1.toml")
    with pytest.raises(rx.RunError, match="--minutes is for intraday"):
        rx.load_data(research, e, catalogue.load(), minutes)


def test_another_minute_export_than_the_pinned_one_is_refused(
    exports: tuple[Path, Path], tmp_path: Path
) -> None:
    research, minutes = exports
    path = synthetic(SPEC_C1, tmp_path)
    path.write_text(path.read_text() + '\n[pins]\nminutes_manifest_sha256 = "abc"\n')
    e = exp.load(path)
    with pytest.raises(rx.RunError, match="another minute export"):
        rx.check_pins(e, rx.load_data(research, e, catalogue.load(), minutes))


def test_the_configuration_hash_changes_with_the_rule_and_the_window() -> None:
    e, cat = exp.load(SPEC_C1), catalogue.load()
    hashes = {rx.config_hash(e, cat, spec, "2x", "bankrate-0.25") for spec in e.runs}
    later = exp.Experiment(**{**e.__dict__, "evaluation_start": date(2016, 1, 5)})
    assert len(hashes) == 4
    assert rx.config_hash(later, cat, e.base, "2x", "bankrate-0.25") not in hashes


def test_an_intraday_file_with_a_universe_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "spec-c1.toml"
    path.write_text(
        SPEC_C1.read_text().replace('instrument = "SPY"', 'instrument = "SPY"\nuniverse = "v1-seven"')
    )
    with pytest.raises(exp.ExperimentError, match="no universe"):
        exp.load(path)


def test_an_unconditional_benchmark_in_a_daily_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "trial-1.toml"
    text = (rx.ROOT / "experiments" / "trial-1.toml").read_text()
    path.write_text(text + '\n[benchmarks.blind]\nname = "x"\nrebalance = "unconditional"\n')
    with pytest.raises(exp.ExperimentError, match="unconditional"):
        exp.load(path)


def test_an_intraday_file_under_the_daily_profile_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "spec-c1.toml"
    path.write_text(SPEC_C1.read_text().replace('gate = "profit-first-intraday"', 'gate = "profit-first"'))
    with pytest.raises(exp.ExperimentError, match="profit-first-intraday"):
        exp.load(path)


def test_an_intraday_file_with_an_entry_after_the_session_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "spec-c1.toml"
    path.write_text(SPEC_C1.read_text().replace('entry = "15:45"', 'entry = "16:15"'))
    with pytest.raises(exp.ExperimentError, match="16:00"):
        exp.load(path)
