"""Spec D's experiment file, its claim criteria, and a run through the runner on synthetic exports
(no market data in the repo, ADR-0014)."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest
from research.criteria import Evaluation, Run

from research import catalogue, criteria
from research import experiment as exp
from research import run_experiment as rx
from research.intraday import time_of_day
from tests.research.export import write_export
from tests.research.intraday.fx_export import synthetic_minutes, write_fx_export
from tests.research.test_profit_first import with_bank_rate

SPEC_D = rx.ROOT / "experiments" / "spec-d.toml"
DAYS = [date(2020, 1, 2), date(2020, 1, 3), date(2020, 1, 6), date(2020, 1, 7)]


def test_spec_d_pins_the_schedule_its_neighbours_costs_and_claim() -> None:
    e = exp.load(SPEC_D)
    assert (e.engine, e.strategy, e.instrument, e.gate, e.trials, e.evaluation_start) == (
        "intraday",
        "eurusd-time-of-day",
        "EUR/USD",
        "profit-first-intraday",
        34,
        date(2008, 1, 2),
    )
    assert [tuple(r.params.values()) for r in e.runs] == [
        ("02:00", "08:00", "16:00"),
        ("01:00", "07:00", "15:00"),
        ("03:00", "09:00", "17:00"),
    ]
    assert [str(c) for c in e.costs.values()] == ["0.00017", "0.000085"]
    assert e.cash == ("bankrate-0.25", "none")
    assert [c["criterion"] for c in e.claim] == ["legs_return_positive", "period_return_positive"]
    assert (e.claim[1]["costs"], e.claim[1]["cash"], e.claim[1]["start"], e.claim[1]["end"]) == (
        "1x",
        "none",
        date(2018, 1, 2),
        date(2022, 12, 30),
    )


def test_spec_d_is_tested_against_the_spec_as_frozen() -> None:
    assert exp.spec_unchanged(exp.load(SPEC_D))


def test_spec_d_counts_the_31_earlier_configurations_once() -> None:
    gate, every = rx.prior_sharpes(
        exp.load(SPEC_D), rx.read_log((rx.ROOT / "research" / "trial-log.md").read_text())
    )
    assert (len(gate), len(every)) == (31, 164)


# --- the claim's criteria ------------------------------------------------------------------
def a_run(equity: list[float], costs: str = "2x", cash: str = "none", label: str = "base") -> Run:
    return Run("d-base", label, costs, cash, {}, DAYS, equity)


def evaluation(
    base: Run, others: list[Run] | None = None, legs: dict[str, float] | None = None
) -> Evaluation:
    return Evaluation(base, [], others or [], {}, "2x", 10, 1, 5, True, legs=legs or {})


def test_the_legs_claim_needs_every_leg_positive() -> None:
    base = a_run([1, 1, 1, 1])
    passing = criteria.legs_return_positive(evaluation(base, legs={"a": 0.01, "b": 0.02}), label="3a")
    failing = criteria.legs_return_positive(evaluation(base, legs={"a": 0.01, "b": -0.02}), label="3a")
    assert (passing.ok, passing.figures, failing.ok) == (True, "a +1.0%, b +2.0%", False)


def test_the_legs_claim_fails_without_legs() -> None:
    assert criteria.legs_return_positive(evaluation(a_run([1, 1, 1, 1])), label="3a").ok is False


def test_the_period_claim_reads_the_base_at_its_costs_and_cash_from_the_day_before_the_period() -> None:
    base = a_run([100, 120, 90, 95])
    other = a_run([100, 50, 110, 121], costs="1x")
    neighbour = a_run([100, 10, 10, 10], costs="1x", label="neighbour")
    row = criteria.period_return_positive(
        evaluation(base, [neighbour, other]),
        label="3b",
        costs="1x",
        cash="none",
        start=date(2020, 1, 4),
        end=date(2020, 1, 7),
    )
    assert (row.ok, row.figures) == (True, "+142.0% from 2020-01-06 to 2020-01-07")


@pytest.mark.parametrize(
    ("costs", "start", "message"),
    [
        ("3x", date(2020, 1, 4), "no base run at 3x costs"),
        ("2x", date(2020, 1, 8), "no days"),
        ("2x", date(2020, 1, 1), "no days"),  # the period starts with the run: no day before it
    ],
)
def test_the_period_claim_fails_without_its_run_or_days(costs: str, start: date, message: str) -> None:
    row = criteria.period_return_positive(
        evaluation(a_run([1, 2, 3, 4])),
        label="3b",
        costs=costs,
        cash="none",
        start=start,
        end=date(2020, 1, 9),
    )
    assert row.ok is False
    assert message in row.figures


def test_the_period_claim_fails_on_a_loss() -> None:
    row = criteria.period_return_positive(
        evaluation(a_run([100, 120, 90, 95])),
        label="3b",
        costs="2x",
        cash="none",
        start=date(2020, 1, 3),
        end=date(2020, 1, 7),
    )
    assert (row.ok, row.figures) == (False, "-5.0% from 2020-01-03 to 2020-01-07")


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('costs = "1x"', 'costs = "3x"', "claim costs"),
        ('cash = "none"', 'cash = "zero"', "claim cash"),
        ('flat_from = "17:00"', 'flat_from = "18:00"', "17:00"),
        ('long_from = "08:00"', 'long_from = "08:30"', "whole New York hours"),
    ],
)
def test_a_spec_d_file_with_an_unknown_claim_setting_or_a_bad_schedule_is_refused(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    path = tmp_path / "spec-d.toml"
    path.write_text(SPEC_D.read_text().replace(old, new))
    with pytest.raises(exp.ExperimentError, match=message):
        exp.load(path)


# --- a run on synthetic exports ------------------------------------------------------------
@pytest.fixture
def experiments_here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exp, "EXPERIMENTS", tmp_path)
    monkeypatch.setattr(rx, "tree_is_clean", lambda: True)
    monkeypatch.setattr(exp, "spec_unchanged", lambda e: True)


def synthetic(folder: Path) -> Path:
    """Spec D's file for synthetic data: no pins, no earlier trials, a 2020 window, a small bootstrap."""
    text = SPEC_D.read_text().split("[pins]")[0]
    text = re.sub(r"^prior = .*", "prior = []", text, flags=re.M)
    text = re.sub(r"^prior_(gate_)?runs = \d+", "prior_\\1runs = 0", text, flags=re.M)
    text = re.sub(r"^evaluation_start = \S+", "evaluation_start = 2020-03-02", text, flags=re.M)
    text = re.sub(r"^start = \S+", "start = 2021-01-04", text, flags=re.M)
    text = re.sub(r"samples = \d+", "samples = 50", text)
    path = folder / SPEC_D.name
    path.write_text(text)
    return path


@pytest.fixture(scope="module")
def exports(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    root = tmp_path_factory.mktemp("exports")
    research = with_bank_rate(write_export(root / "research"))
    minutes = write_fx_export(root / "eurusd", synthetic_minutes(date(2020, 1, 1), date(2021, 6, 30)))
    return research, minutes


def run_main(experiment: Path, exports: tuple[Path, Path], tmp_path: Path) -> int:
    research, minutes = exports
    files = ["--report", str(tmp_path / "r.md"), "--trial-log", str(tmp_path / "log.md")]
    return rx.main([str(experiment), "--data", str(research), "--minutes", str(minutes), *files])


@pytest.mark.usefixtures("experiments_here")
def test_a_run_of_spec_d_reports_its_claim_legs_and_data_and_logs_12_rows(
    exports: tuple[Path, Path], tmp_path: Path
) -> None:
    assert run_main(synthetic(tmp_path), exports, tmp_path) == 0
    report = (tmp_path / "r.md").read_text()
    rows = (tmp_path / "log.md").read_text().splitlines()[2:]
    assert "Series start 2020-01-01 (EUR/USD); evaluation window 2020-02-28 to 2021-06-30" in report
    assert "| same positions | pass |" in report
    assert re.search(
        r"\| 3a\. Each leg's own return .* \| morning short [+-]\d+\.\d%, afternoon long [+-]", report
    )
    assert re.search(
        r"\| 3b\. The 2018-2022 return positive .* \| [+-]\d+\.\d% from 2021-01-04 to 2021-06-30", report
    )
    assert re.search(
        r"Minute export manifest SHA-256 [0-9a-f]{64}; \d+ minutes from 2020-01-01 to 2021-06-30 "
        r"\(New York\), 348 weekdays",
        report,
    )
    assert "| afternoon long: traded |" in report
    assert len(rows) == 12
    assert all("| spec-d | untouched+seen |" in r for r in rows)


@pytest.mark.usefixtures("experiments_here")
def test_the_later_neighbour_closes_friday_at_the_last_quote_before_17_00(
    exports: tuple[Path, Path], tmp_path: Path
) -> None:
    research, minutes = exports
    e, cat = exp.load(synthetic(tmp_path)), catalogue.load()
    data = rx.load_data(research, e, cat, minutes)
    _, sim = rx.run_fx(e, data, date(2020, 3, 2), e.neighbours[1], "2x", "none")
    assert sim.outcomes["afternoon long: closed at the last quote before 17:00"] > 60
    assert data.fx is not None
    assert time_of_day.same_positions_when_poisoned(data.fx, time_of_day.TimeOfDayParams(), date(2020, 3, 2))


def test_the_claims_legs_are_the_base_runs_at_the_gate_costs_and_base_cash(
    exports: tuple[Path, Path], tmp_path: Path
) -> None:
    research, minutes = exports
    e, cat = exp.load(synthetic(tmp_path)), catalogue.load()
    data = rx.load_data(research, e, cat, minutes)
    _, base = rx.run_fx(e, data, date(2020, 3, 2), e.base, "2x", "bankrate-0.25")
    _, cheaper = rx.run_fx(e, data, date(2020, 3, 2), e.base, "1x", "bankrate-0.25")
    assert rx.evaluate(e, data, cat).evaluation.legs == base.legs != cheaper.legs


def test_spec_d_pinned_to_its_research_export_alone_is_refused(
    exports: tuple[Path, Path], tmp_path: Path
) -> None:
    research, minutes = exports
    path = synthetic(tmp_path)
    path.write_text(path.read_text() + '\n[pins]\nmanifest_sha256 = "abc"\n')
    e = exp.load(path)
    with pytest.raises(rx.RunError, match="pin both"):
        rx.check_pins(e, rx.load_data(research, e, catalogue.load(), minutes))


def test_another_minute_export_than_the_pinned_one_is_refused(
    exports: tuple[Path, Path], tmp_path: Path
) -> None:
    research, minutes = exports
    path = synthetic(tmp_path)
    path.write_text(path.read_text() + '\n[pins]\nminutes_manifest_sha256 = "abc"\n')
    e = exp.load(path)
    with pytest.raises(rx.RunError, match="another minute export"):
        rx.check_pins(e, rx.load_data(research, e, catalogue.load(), minutes))


def test_spec_d_reads_its_minutes_with_the_fx_loader(exports: tuple[Path, Path], tmp_path: Path) -> None:
    research, _ = exports
    spy = write_fx_export(tmp_path / "spy", [])
    with pytest.raises(rx.RunError, match="eurusd"):
        rx.load_data(research, exp.load(synthetic(tmp_path)), catalogue.load(), spy)
