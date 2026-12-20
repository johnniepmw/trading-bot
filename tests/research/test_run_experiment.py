"""The experiment runner on synthetic exports (no real market data in the repo, ADR-0014)."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from research import catalogue, criteria
from research import experiment as exp
from research import run_experiment as rx
from tests.research.export import write_export
from tradingbot.backtest import engine
from tradingbot.strategy import registry

TRIAL_1 = rx.ROOT / "experiments" / "trial-1.toml"
TRIAL_2 = rx.ROOT / "experiments" / "trial-2.toml"
# the deleted research/run_backtest.py's figures on the same synthetic export, recorded before it went
OLD = json.loads((Path(__file__).parent / "old_runner_trial_1.json").read_text())


def digest(values: Sequence[object]) -> str:
    return hashlib.sha256(json.dumps(list(values), default=str).encode()).hexdigest()


def experiment_file(folder: Path, source: Path = TRIAL_1, *, samples: int = 50, seed: int = 1) -> Path:
    """A copy of a trial's file for synthetic data: no pins, a small bootstrap."""
    text = source.read_text().split("[pins]")[0]
    text = re.sub(r"samples = \d+", f"samples = {samples}", text)
    text = re.sub(r"seed = \d+", f"seed = {seed}", text)
    path = folder / source.name
    path.write_text(text)
    return path


@pytest.fixture(scope="module")
def export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_export(tmp_path_factory.mktemp("export"))


@pytest.fixture(scope="module")
def trial_1(tmp_path_factory: pytest.TempPathFactory) -> exp.Experiment:
    return exp.load(experiment_file(tmp_path_factory.mktemp("experiments")))


@pytest.fixture(scope="module")
def outcome(export: Path, trial_1: exp.Experiment) -> rx.Outcome:
    cat = catalogue.load()
    return rx.evaluate(trial_1, rx.load_data(export, trial_1, cat), cat)


@pytest.fixture(autouse=True)
def experiments_here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Copies of the trials in a test's folder count as committed experiment files."""
    monkeypatch.setattr(exp, "EXPERIMENTS", tmp_path)


@pytest.fixture
def quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    """A clean tree and an unchanged spec, as a real run requires."""
    monkeypatch.setattr(rx, "tree_is_clean", lambda: True)
    monkeypatch.setattr(exp, "spec_unchanged", lambda e: True)


def run_main(experiment: Path, export: Path, tmp_path: Path, *extra: str) -> int:
    return rx.main(
        [
            str(experiment),
            "--data",
            str(export),
            "--report",
            str(tmp_path / "report.md"),
            "--trial-log",
            str(tmp_path / "log.md"),
            *extra,
        ]
    )


# --- S1: the same figures as the old runner ------------------------------------------------
def test_trial_1_gives_the_old_runners_figures_on_the_same_export(outcome: rx.Outcome) -> None:
    # the lookahead row's wording changed with the new runner; its result didn't
    assert [[r.criterion, r.figures, r.ok] for r in outcome.rows][1:] == OLD["rows"]
    assert outcome.rows[0].ok == OLD["lookahead_ok"]
    assert criteria.go(outcome.rows) == OLD["go"]
    for key, old in OLD["runs"].items():
        name, costs = key.split("|")
        new = outcome.runs[(name, costs, "none")]
        assert {"days": digest(new.days), "equity": digest(new.equity), "n": len(new.equity)} == old
    assert digest(outcome.evaluation.primary.equity) == OLD["benchmark"]
    assert outcome.extra["streaks"] == OLD["streaks"]
    assert list(outcome.extra["turnover"]) == OLD["turnover"]
    assert dict(outcome.extra["risk"]) == OLD["risk"]
    assert [[str(w.start), str(w.end), w.sharpe] for w in outcome.evaluation.windows] == OLD["windows"]


def test_trial_2_counts_trial_1s_logged_runs_as_the_old_runner_did(tmp_path: Path) -> None:
    folder = tmp_path / "experiments"
    folder.mkdir()
    experiment_file(folder, TRIAL_1)
    e = exp.load(experiment_file(folder, TRIAL_2))
    gate, every = rx.prior_sharpes(e, rx.read_log((rx.ROOT / "research" / "trial-log.md").read_text()))
    assert {"gate": gate, "every": every} == OLD["trial_2_prior"]


def test_trial_2_pins_trial_1s_evaluation_start() -> None:
    assert exp.load(TRIAL_2).evaluation_start == date(2015, 7, 31)


def test_the_trial_files_load_and_pin_the_2026_11_export() -> None:
    for path in (TRIAL_1, TRIAL_2):
        e = exp.load(path)
        assert {"manifest_sha256": e.pins["manifest_sha256"], "return_days": e.pins["return_days"]} == OLD[
            "trial_1_pins"
        ]
        assert [r.params.get("sma_days") for r in e.runs] == [210, 150, 180, 240, 270, 210, 210]
        assert (e.pins["funds"], e.pins["series_start"]) == (
            ["VWRP", "VUKE", "EMIM", "IGLT", "VAGP", "INXG", "SGLN"],
            date(2014, 6, 9),
        )
        assert sorted(catalogue.load().universe(e.universe)) == OLD["seven"]


# --- S2 and S6: refusals and the trial log -------------------------------------------------
@pytest.mark.usefixtures("quiet")
def test_a_run_logs_every_run_once_with_its_experiment_pool_cash_and_hash(
    export: Path, tmp_path: Path
) -> None:
    assert run_main(experiment_file(tmp_path), export, tmp_path) == 0
    lines = (tmp_path / "log.md").read_text().splitlines()[2:]
    cells = [[c.strip() for c in line.strip("|").split("|")] for line in lines]
    assert len(cells) == 14
    assert {(c[7], c[8], c[9]) for c in cells} == {("trial-1", "seen", "none")}
    assert len({c[10] for c in cells}) == 14
    report = (tmp_path / "report.md").read_text()
    assert "; the trial log holds 14 rows." in report
    assert re.search(
        r"Runner commit \S+; manifest SHA-256 [0-9a-f]{64}; bootstrap seed 1, 50 samples,", report
    )


@pytest.mark.usefixtures("quiet")
def test_a_replay_of_trial_2_counts_the_rows_logged_when_it_ran(export: Path, tmp_path: Path) -> None:
    one, two = experiment_file(tmp_path, TRIAL_1), experiment_file(tmp_path, TRIAL_2)
    assert run_main(one, export, tmp_path) == 0
    assert run_main(two, export, tmp_path) == 0
    first = (tmp_path / "report.md").read_text()
    assert run_main(two, export, tmp_path, "--replay") == 0
    replayed = (tmp_path / "report.md").read_text()
    assert "; the trial log holds 28 rows." in first
    assert replayed.replace(f"\n{rx.REPLAY_NOTE}\n", "", 1).replace("\n\n\n", "\n\n", 1) == first


@pytest.mark.usefixtures("quiet")
def test_a_rerun_reason_is_the_note_on_every_new_row(export: Path, tmp_path: Path) -> None:
    path = experiment_file(tmp_path)
    assert run_main(path, export, tmp_path) == 0
    assert run_main(path, export, tmp_path, "--rerun-reason", "fixed X") == 0
    notes = [line.split("|")[7].strip() for line in (tmp_path / "log.md").read_text().splitlines()[2:]]
    assert notes == [""] * 14 + ["fixed X"] * 14


@pytest.mark.usefixtures("quiet")
def test_a_report_that_cant_be_written_logs_nothing(export: Path, tmp_path: Path) -> None:
    code = rx.main([str(experiment_file(tmp_path)), "--data", str(export), "--report",
                    str(tmp_path / "missing" / "r.md"), "--trial-log", str(tmp_path / "log.md")])  # fmt: skip
    assert code == 2
    assert not (tmp_path / "log.md").exists()


def test_a_replay_cant_also_be_a_rerun(export: Path, tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        run_main(experiment_file(tmp_path), export, tmp_path, "--replay", "--rerun-reason", "x")


@pytest.mark.usefixtures("quiet")
def test_a_second_run_without_a_reason_is_refused(export: Path, tmp_path: Path) -> None:
    path = experiment_file(tmp_path)
    assert run_main(path, export, tmp_path) == 0
    before = (tmp_path / "log.md").read_text()
    assert run_main(path, export, tmp_path) == 2
    assert (tmp_path / "log.md").read_text() == before


@pytest.mark.usefixtures("quiet")
def test_a_rerun_counts_its_own_earlier_runs_in_the_deflated_sharpe(export: Path, tmp_path: Path) -> None:
    path = experiment_file(tmp_path)
    assert run_main(path, export, tmp_path) == 0
    assert run_main(path, export, tmp_path, "--rerun-reason", "a fixed bug") == 0
    assert "(14 configurations at 2x costs, 28 runs)" in (tmp_path / "report.md").read_text()


@pytest.mark.usefixtures("quiet")
def test_a_manifest_entry_without_a_hash_is_refused_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_export(tmp_path / "data")
    manifest = json.loads((root / "manifest.json").read_text())
    del manifest["funds"]["VWRP"]["dev_sha256"]
    (root / "manifest.json").write_text(json.dumps(manifest))
    assert run_main(experiment_file(tmp_path), root, tmp_path) == 1
    assert "lacks a field" in capsys.readouterr().err


@pytest.mark.usefixtures("quiet")
def test_a_replay_writes_the_report_and_logs_nothing(export: Path, tmp_path: Path) -> None:
    path = experiment_file(tmp_path)
    assert run_main(path, export, tmp_path) == 0
    before = (tmp_path / "log.md").read_text()
    first = (tmp_path / "report.md").read_text()
    assert run_main(path, export, tmp_path, "--replay") == 0
    replayed = (tmp_path / "report.md").read_text()
    assert (tmp_path / "log.md").read_text() == before
    assert rx.REPLAY_NOTE in replayed
    assert replayed.replace(f"\n{rx.REPLAY_NOTE}\n", "", 1).replace("\n\n\n", "\n\n", 1) == first


@pytest.mark.usefixtures("quiet")
def test_a_replay_of_an_experiment_with_no_runs_is_refused(export: Path, tmp_path: Path) -> None:
    assert run_main(experiment_file(tmp_path), export, tmp_path, "--replay") == 2


def test_a_changed_spec_is_refused_for_a_new_run(
    export: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(rx, "tree_is_clean", lambda: True)
    monkeypatch.setattr(exp, "spec_unchanged", lambda e: False)
    assert run_main(experiment_file(tmp_path), export, tmp_path) == 1
    assert "changed since" in capsys.readouterr().err
    assert not (tmp_path / "log.md").exists()


def test_a_changed_spec_is_stated_in_a_replay(
    export: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rx, "tree_is_clean", lambda: True)
    monkeypatch.setattr(exp, "spec_unchanged", lambda e: True)
    path = experiment_file(tmp_path)
    assert run_main(path, export, tmp_path) == 0
    monkeypatch.setattr(exp, "spec_unchanged", lambda e: False)
    assert run_main(path, export, tmp_path, "--replay") == 0
    assert "its text has changed since" in (tmp_path / "report.md").read_text()


@pytest.mark.usefixtures("quiet")
def test_a_holdout_folder_is_refused(tmp_path: Path) -> None:
    root = write_export(tmp_path / "data")
    (root / "holdout").mkdir()
    assert run_main(experiment_file(tmp_path), root, tmp_path) == 1
    assert not (tmp_path / "log.md").exists()


def test_a_changed_file_is_refused(tmp_path: Path, trial_1: exp.Experiment) -> None:
    root = write_export(tmp_path)
    path = root / "dev" / "VWRP.csv"
    path.write_text(path.read_text().replace("2020-01-01", "2020-01-01 "))
    with pytest.raises(rx.RunError, match="hash"):
        rx.load_data(root, trial_1, catalogue.load())


def test_a_series_file_is_hash_checked_too(tmp_path: Path, trial_1: exp.Experiment) -> None:
    root = write_export(tmp_path)
    (root / "dev" / "series").mkdir()
    series = root / "dev" / "series" / "BANKRATE.csv"
    series.write_text("date,value\n2020-01-01,0.75\n")
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["series"] = {"BANKRATE": {"dev_sha256": "0" * 64}}
    (root / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(rx.RunError, match=r"series/BANKRATE\.csv does not match"):
        rx.load_data(root, trial_1, catalogue.load())


def test_a_date_on_or_after_the_hold_out_start_is_refused(tmp_path: Path, trial_1: exp.Experiment) -> None:
    root = write_export(tmp_path)
    path = root / "dev" / "VUKE.csv"
    path.write_text(path.read_text() + "2023-01-03,100.0,100.0,GBP\n")
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["funds"]["VUKE"]["dev_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (root / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(rx.RunError, match="on or after the hold-out start"):
        rx.load_data(root, trial_1, catalogue.load())


def test_another_export_than_the_pinned_one_is_refused(export: Path) -> None:
    e = exp.load(TRIAL_1)
    with pytest.raises(rx.RunError, match="pinned to another export"):
        rx.check_pins(e, rx.load_data(export, e, catalogue.load()))


def test_a_pinned_return_day_count_that_differs_is_refused(
    export: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rx, "tree_is_clean", lambda: True)
    monkeypatch.setattr(exp, "spec_unchanged", lambda e: True)
    path = experiment_file(tmp_path)
    path.write_text(path.read_text() + "[pins]\nreturn_days = 5\n")
    assert run_main(path, export, tmp_path) == 1
    assert not (tmp_path / "log.md").exists()


def test_the_data_folder_must_be_outside_the_repo(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_main(experiment_file(tmp_path), rx.ROOT / "research", tmp_path) == 2
    assert "inside the repository" in capsys.readouterr().err


def test_the_minute_export_must_be_outside_the_repo(
    export: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_main(experiment_file(tmp_path), export, tmp_path, "--minutes", str(rx.ROOT / "research")) == 2
    assert "inside the repository" in capsys.readouterr().err


def test_a_manifest_with_another_hold_out_start_is_refused(tmp_path: Path, trial_1: exp.Experiment) -> None:
    root = write_export(tmp_path / "data")
    manifest = json.loads((root / "manifest.json").read_text())
    (root / "manifest.json").write_text(json.dumps({**manifest, "hold_out_start": "2024-01-01"}))
    with pytest.raises(rx.RunError, match="hold_out_start"):
        rx.load_data(root, trial_1, catalogue.load())


def test_local_edits_are_refused(export: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rx, "tree_is_clean", lambda: False)
    assert run_main(experiment_file(tmp_path), export, tmp_path) == 2
    assert not (tmp_path / "log.md").exists()


def test_the_lookahead_check_catches_a_strategy_that_peeks_ahead(
    export: Path, trial_1: exp.Experiment, monkeypatch: pytest.MonkeyPatch
) -> None:
    honest = engine.MarketView

    def peeking(history, as_of, cash_rate=None):  # type: ignore[no-untyped-def]
        return honest(history, as_of + timedelta(days=5), cash_rate)

    cat = catalogue.load()
    data = rx.load_data(export, trial_1, cat)
    args = (
        data.history,
        registry.build(trial_1.strategy, trial_1.base.params),
        rx._config(trial_1, data, "2x", "none"),
    )
    start = rx.evaluation_start(trial_1, data.history)
    assert rx.same_decisions_when_cut(*args, start)
    monkeypatch.setattr(engine, "MarketView", peeking)
    assert not rx.same_decisions_when_cut(*args, start)


def test_a_failed_lookahead_check_fails_the_first_row(
    export: Path, trial_1: exp.Experiment, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rx, "same_decisions_when_cut", lambda *_: False)
    cat = catalogue.load()
    row = rx.evaluate(trial_1, rx.load_data(export, trial_1, cat), cat).rows[0]
    assert (row.figures, row.ok) == ("decisions differ", False)


def test_trial_2s_lookahead_cut_follows_a_quarter_end(
    export: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trial_2 = exp.load(experiment_file(tmp_path, TRIAL_2))
    data = rx.load_data(export, trial_2, catalogue.load())
    ends: list[date] = []
    honest = rx.run

    def spy(history, strategy, config):  # type: ignore[no-untyped-def]
        ends.append(max(b.day for bars in history.values() for b in bars))
        return honest(history, strategy, config)

    monkeypatch.setattr(rx, "run", spy)
    start = rx.evaluation_start(trial_2, data.history)
    rx.same_decisions_when_cut(data.history, registry.build(trial_2.strategy, trial_2.base.params),
                               rx._config(trial_2, data, "2x", "none"), start)  # fmt: skip
    days = sorted({b.day for bars in data.history.values() for b in bars})
    decided = days[days.index(ends[1]) - 1]
    assert (decided.month % 3, days[days.index(decided) + 1].month != decided.month) == (0, True)
    strategy = registry.build(trial_2.strategy, trial_2.base.params)
    assert {d.month % 3 for d in strategy.decision_days(days) if d >= start} == {0}


def test_the_last_five_year_window_ends_on_the_last_day() -> None:
    days = [
        date(2010, 1, 1) + timedelta(days=k)
        for k in range(2400)
        if (date(2010, 1, 1) + timedelta(days=k)).weekday() < 5
    ]
    r = criteria.Run(
        "base", "base", "2x", "none", {}, days, [1000.0 + k + (k % 2) * 3 for k in range(len(days))]
    )
    assert rx.five_year_windows(r)[-1].end == days[-1]


@pytest.mark.usefixtures("quiet")
def test_a_replay_of_trial_2_after_a_trial_1_rerun_counts_what_trial_2_counted(
    export: Path, tmp_path: Path
) -> None:
    one, two = experiment_file(tmp_path, TRIAL_1), experiment_file(tmp_path, TRIAL_2)
    assert run_main(one, export, tmp_path) == 0
    assert run_main(two, export, tmp_path) == 0
    first = (tmp_path / "report.md").read_text()
    assert run_main(one, export, tmp_path, "--rerun-reason", "a fix") == 0
    assert run_main(two, export, tmp_path, "--replay") == 0
    replayed = (tmp_path / "report.md").read_text()
    assert replayed.replace(f"\n{rx.REPLAY_NOTE}\n", "", 1).replace("\n\n\n", "\n\n", 1) == first


@pytest.mark.usefixtures("quiet")
def test_trial_2_is_refused_when_trial_1s_runs_are_not_all_logged(export: Path, tmp_path: Path) -> None:
    folder = tmp_path / "experiments"
    folder.mkdir()
    experiment_file(folder, TRIAL_1)
    assert run_main(experiment_file(folder, TRIAL_2), export, tmp_path) == 1


def test_a_legacy_row_counts_by_name_and_a_new_row_by_experiment() -> None:
    log = (
        "| trial | config | costs | params | per-day sharpe | days | note |\n|---|\n"
        "| base | c | 2x | {} | 0.1 | 5 |  |\n"
        "| base | c | 2x | {} | 0.2 | 5 |  | other | seen | none | h |\n"
    )
    e = exp.load(TRIAL_1)
    assert [r.sharpe for r in rx._mine(e, rx.read_log(log))] == [0.1]


def test_a_malformed_trial_log_row_is_refused() -> None:
    with pytest.raises(rx.RunError, match="malformed"):
        rx.read_log("| h |\n|---|\n| base | 0.1 |\n")


def test_a_hash_changes_with_any_input_that_decides_the_figures() -> None:
    e = exp.load(TRIAL_1)
    cat = catalogue.load()
    base = rx.config_hash(e, cat, e.base, "2x", "none")
    assert base == rx.config_hash(e, cat, e.base, "2x", "none")
    assert base != rx.config_hash(e, cat, e.base, "1x", "none")
    assert base != rx.config_hash(e, cat, e.neighbours[0], "2x", "none")


def test_the_evaluation_start_is_the_first_month_end_with_enough_closes(
    export: Path, trial_1: exp.Experiment, outcome: rx.Outcome
) -> None:
    assert str(outcome.evaluation.base.days[0]) == OLD["evaluation_start"]


def test_benchmarks_use_the_old_1n(outcome: rx.Outcome) -> None:
    assert outcome.evaluation.primary.short == "1/N"
    assert criteria.go(outcome.rows) == OLD["go"]


# --- review fixes: refusals ----------------------------------------------------------------
@pytest.mark.usefixtures("quiet")
@pytest.mark.parametrize("reason", ["a | b", "a\nb", "   "])
def test_a_rerun_reason_that_would_break_the_log_row_is_refused(
    export: Path, tmp_path: Path, reason: str
) -> None:
    assert run_main(experiment_file(tmp_path), export, tmp_path, "--rerun-reason", reason) == 2
    assert not (tmp_path / "log.md").exists()


@pytest.mark.usefixtures("quiet")
def test_an_experiment_file_outside_experiments_is_refused(
    export: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(exp, "EXPERIMENTS", tmp_path / "experiments")
    assert run_main(experiment_file(tmp_path), export, tmp_path) == 2
    assert not (tmp_path / "log.md").exists()


def test_a_pinned_fund_order_that_differs_is_refused(export: Path, trial_1: exp.Experiment) -> None:
    data = rx.load_data(export, trial_1, catalogue.load())
    pinned = replace(trial_1, pins={"funds": ["VUKE", "VWRP", "EMIM", "IGLT", "VAGP", "INXG", "SGLN"]})
    with pytest.raises(rx.RunError, match="pinned to the funds"):
        rx.check_pins(pinned, data)


def test_a_pinned_series_start_that_differs_is_refused(export: Path, trial_1: exp.Experiment) -> None:
    data = rx.load_data(export, trial_1, catalogue.load())
    with pytest.raises(rx.RunError, match="expects the series to start"):
        rx.check_pins(replace(trial_1, pins={"series_start": date(2014, 6, 9)}), data)


def test_a_csv_not_in_the_manifest_is_refused(tmp_path: Path, trial_1: exp.Experiment) -> None:
    root = write_export(tmp_path)
    (root / "dev" / "EXTRA.csv").write_text("date,open,close,currency\n")
    with pytest.raises(rx.RunError, match="differ from the manifest"):
        rx.load_data(root, trial_1, catalogue.load())


def test_a_manifest_file_that_is_missing_is_refused(tmp_path: Path, trial_1: exp.Experiment) -> None:
    root = write_export(tmp_path)
    (root / "dev" / "SGLN.csv").unlink()
    with pytest.raises(rx.RunError, match="differ from the manifest"):
        rx.load_data(root, trial_1, catalogue.load())


def test_an_export_without_a_universe_fund_is_refused(tmp_path: Path, trial_1: exp.Experiment) -> None:
    root = write_export(tmp_path)
    (root / "dev" / "SGLN.csv").unlink()
    manifest = json.loads((root / "manifest.json").read_text())
    del manifest["funds"]["SGLN"]
    (root / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(rx.RunError, match="lacks funds"):
        rx.load_data(root, trial_1, catalogue.load())


def test_a_pool_the_data_does_not_reach_is_refused(export: Path, trial_1: exp.Experiment) -> None:
    with pytest.raises(rx.RunError, match="no data in the pools"):
        rx.load_data(export, replace(trial_1, pools=("untouched",)), catalogue.load())


def test_a_new_experiment_does_not_claim_trial_1s_legacy_rows() -> None:
    log = "| h |\n|---|\n| base | c | 2x | {} | 0.1 | 5 |  |\n"
    other = replace(exp.load(TRIAL_1), id="spec-a")
    assert rx._mine(other, rx.read_log(log)) == []


@pytest.mark.usefixtures("quiet")
def test_a_log_without_a_final_newline_gets_its_rows_on_their_own_lines(export: Path, tmp_path: Path) -> None:
    path = experiment_file(tmp_path)
    assert run_main(path, export, tmp_path) == 0
    log = tmp_path / "log.md"
    log.write_text(log.read_text().rstrip("\n"))
    assert run_main(path, export, tmp_path, "--rerun-reason", "a fixed bug") == 0
    assert all(line.count("|") in {8, 12} for line in log.read_text().splitlines()[2:])


# --- Spec A: a fund's research history can start later than its file -------------------------
def test_a_fund_start_drops_that_funds_earlier_bars_only(export: Path, trial_1: exp.Experiment) -> None:
    cut = replace(trial_1, fund_starts={"VUKE": date(2020, 3, 2)}, common_start=False)
    data = rx.load_data(export, cut, catalogue.load())
    firsts = {i.ticker: bars[0].day for i, bars in data.history.items()}
    assert firsts["VUKE"] == date(2020, 3, 2)
    assert firsts["IGLT"] == date(2020, 1, 1)


def test_fund_starts_are_read_from_the_file(tmp_path: Path) -> None:
    path = experiment_file(tmp_path)
    path.write_text(path.read_text() + "\n[fund_starts]\nVUKE = 2020-03-02\n")
    assert exp.load(path).fund_starts == {"VUKE": date(2020, 3, 2)}


def test_a_fund_start_for_a_fund_the_experiment_never_loads_is_refused(tmp_path: Path) -> None:
    path = experiment_file(tmp_path)
    path.write_text(path.read_text() + "\n[fund_starts]\nCMOP = 2020-03-02\n")
    with pytest.raises(exp.ExperimentError, match="fund_starts"):
        exp.load(path)


def test_a_fund_start_given_as_a_datetime_is_refused(tmp_path: Path) -> None:
    path = experiment_file(tmp_path)
    path.write_text(path.read_text() + "\n[fund_starts]\nVUKE = 2020-03-02T00:00:00\n")
    with pytest.raises(exp.ExperimentError, match="not a date"):
        exp.load(path)


def test_a_fund_start_changes_the_configuration_hash(trial_1: exp.Experiment) -> None:
    cat = catalogue.load()
    cut = replace(trial_1, fund_starts={"VUKE": date(2020, 3, 2)})
    assert rx.config_hash(cut, cat, cut.base, "2x", "none") != rx.config_hash(
        trial_1, cat, trial_1.base, "2x", "none"
    )


def test_an_earlier_experiments_configurations_count_once_at_its_base_cash_setting() -> None:
    spec_a = exp.load(rx.ROOT / "experiments" / "spec-a.toml")
    later = replace(spec_a, id="later", prior=("spec-a",), prior_gate_runs=5, prior_runs=40)
    gate, every = rx.prior_sharpes(later, rx.read_log((rx.ROOT / "research" / "trial-log.md").read_text()))
    assert (len(gate), len(every)) == (5, 40)


GAP = date(2020, 3, 2)


@pytest.fixture(scope="module")
def vuke_gap_export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The synthetic export with VUKE missing one day (as the real VUKE misses two in 2008)."""
    gap = GAP
    root = write_export(tmp_path_factory.mktemp("calendar-export"))
    path = root / "dev" / "VUKE.csv"
    path.write_text(
        "".join(
            line
            for line in path.read_text().splitlines(keepends=True)
            if not line.startswith(gap.isoformat())
        )
    )
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["funds"]["VUKE"]["dev_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (root / "manifest.json").write_text(json.dumps(manifest))
    return root


def test_a_calendar_fund_limits_the_strategys_days_to_its_sessions(
    vuke_gap_export: Path, trial_1: exp.Experiment
) -> None:
    cut = replace(trial_1, calendar=("VUKE",), common_start=False)
    data = rx.load_data(vuke_gap_export, cut, catalogue.load())
    assert all(GAP not in {b.day for b in bars} for bars in data.history.values())


def test_several_calendar_funds_give_the_union_of_their_sessions(
    vuke_gap_export: Path, trial_1: exp.Experiment
) -> None:
    cut = replace(trial_1, calendar=("VUKE", "IGLT"), common_start=False)
    data = rx.load_data(vuke_gap_export, cut, catalogue.load())
    assert all(GAP in {b.day for b in bars} for i, bars in data.history.items() if i.ticker != "VUKE")


def test_a_calendar_fund_outside_the_universe_is_refused(tmp_path: Path) -> None:
    path = experiment_file(tmp_path)
    path.write_text(re.sub(r"^strategy = ", 'calendar = ["VUSA"]\nstrategy = ', path.read_text(), flags=re.M))
    with pytest.raises(exp.ExperimentError, match="calendar"):
        exp.load(path)


def test_a_calendar_changes_the_configuration_hash(trial_1: exp.Experiment) -> None:
    cat = catalogue.load()
    cut = replace(trial_1, calendar=("VUKE",))
    assert rx.config_hash(cut, cat, cut.base, "2x", "none") != rx.config_hash(
        trial_1, cat, trial_1.base, "2x", "none"
    )


# --- Spec B: a static mix of a benchmark and cash at the strategy's average exposure -------------
def test_a_static_mix_resets_to_its_exposure_each_session() -> None:
    days = [date(2020, 1, 1), date(2020, 1, 2), date(2020, 1, 3)]
    rate = criteria.CashRate((date(2020, 1, 1),), (0.0365,))  # 0.01% a calendar day
    mixed = criteria.static_mix(days, [100.0, 110.0, 99.0], exposure=0.25, rate=rate)
    assert mixed == pytest.approx([100.0, 100 * 1.025075, 100 * 1.025075 * (1 - 0.025 + 0.75 * 0.0001)])


def test_a_static_mix_must_name_an_earlier_held_benchmark(tmp_path: Path) -> None:
    path = experiment_file(tmp_path)
    path.write_text(
        path.read_text()
        + '\n[benchmarks.mix]\nname = "mix"\nuniverse = "v1-seven"\n'
        + 'rebalance = "static-mix"\nof = "nothing"\n'
    )
    with pytest.raises(exp.ExperimentError, match="static-mix"):
        exp.load(path)


def test_the_static_mix_benchmark_uses_the_base_runs_average_exposure(
    export: Path, tmp_path: Path, trial_1: exp.Experiment
) -> None:
    mix = exp.Benchmark("mix", "Static mix", "mix", "v1-seven", "static-mix", of="1n")
    e = replace(trial_1, benchmarks=(*trial_1.benchmarks, mix))
    cat = catalogue.load()
    series = rx.benchmarks(e, rx.load_data(export, e, cat), cat, date(2020, 6, 1), exposure=0.5)
    held = series["1n"]
    assert series["mix"].days == held.days and "50%" in series["mix"].name
    assert series["mix"].equity == pytest.approx(
        criteria.static_mix(held.days, held.equity, 0.5, criteria.NO_INTEREST)
    )


def test_the_average_exposure_is_the_invested_share_of_equity_from_the_start() -> None:
    days = [date(2020, 1, 1), date(2020, 1, 2), date(2020, 1, 3)]
    result = rx.Result([(d, Decimal(100)) for d in days], [Decimal(100), Decimal(25), Decimal(75)], [], [])
    assert rx.average_exposure(result, date(2020, 1, 2)) == pytest.approx(0.5)
