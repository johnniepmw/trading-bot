"""The 8b runner on a synthetic export (no real market data in the repo, ADR-0014)."""

from __future__ import annotations

import hashlib
import json
import math
import random
from datetime import date
from pathlib import Path

import pytest

from research import run_backtest as rb
from tests.bars import weekdays
from tradingbot.domain.money import Currency
from tradingbot.strategy.trend import month_end_days

FUNDS = {
    "VWRP": "GBP",
    "VUKE": "GBP",
    "EMIM": "GBX",
    "IGLT": "GBP",
    "VAGP": "GBP",
    "INXG": "GBP",
    "SGLN": "GBX",
}
DAYS = 420  # about 20 months of weekdays from 2020-01-01
LATE = "EMIM"  # starts 20 days after the others, like the real EMIM


def closes(seed: int, n: int) -> list[float]:
    rng, value, out = random.Random(seed), 100.0, []  # noqa: S311 - test data, not security
    for i in range(n):
        value *= 1 + 0.0004 * math.sin(i / 40) + rng.gauss(0, 0.008)
        out.append(round(value, 4))
    return out


def write_export(root: Path, *, extra: dict[str, str] | None = None) -> Path:
    (root / "dev").mkdir(parents=True)
    funds = {}
    for seed, (ticker, currency) in enumerate([*FUNDS.items(), ("SSAC", "GBX"), *(extra or {}).items()]):
        days = weekdays(date(2020, 1, 1), DAYS)[20 if ticker == LATE else 0 :]
        rows = "".join(
            f"{d.isoformat()},{c:.6f},{c:.6f},{currency}\n"
            for d, c in zip(days, closes(seed, len(days)), strict=True)
        )
        path = root / "dev" / f"{ticker}.csv"
        path.write_text("date,open,close,currency\n" + rows)
        funds[ticker] = {"currency": currency, "dev_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    (root / "manifest.json").write_text(json.dumps({"hold_out_start": "2023-01-01", "funds": funds}))
    return root


@pytest.fixture(scope="module")
def export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_export(tmp_path_factory.mktemp("export"))


@pytest.fixture(scope="module")
def results(export: Path) -> dict[str, object]:
    manifest = rb.verify(export)
    return rb.run_all(rb.load_trade_history(export, manifest), samples=50, seed=1)


# --- AC1: the folder -------------------------------------------------------------------------
def test_a_matching_export_is_accepted(export: Path) -> None:
    assert set(rb.verify(export)["funds"]) == {*FUNDS, "SSAC"}


def test_a_changed_file_is_refused(tmp_path: Path) -> None:
    root = write_export(tmp_path)
    (root / "dev" / "VWRP.csv").write_text(
        (root / "dev" / "VWRP.csv").read_text().replace("2020-01-01", "2020-01-01 ")
    )
    with pytest.raises(rb.DevFolderError, match="hash"):
        rb.verify(root)


def test_a_csv_not_in_the_manifest_is_refused(tmp_path: Path) -> None:
    root = write_export(tmp_path)
    (root / "dev" / "EXTRA.csv").write_text("date,open,close,currency\n")
    with pytest.raises(rb.DevFolderError, match=r"EXTRA\.csv"):
        rb.verify(root)


def test_a_holdout_folder_is_refused(tmp_path: Path) -> None:
    root = write_export(tmp_path)
    (root / "holdout").mkdir()
    with pytest.raises(rb.DevFolderError, match="hold-out"):
        rb.verify(root)


def test_a_date_on_or_after_the_hold_out_start_is_refused(tmp_path: Path) -> None:
    root = write_export(tmp_path)
    path = root / "dev" / "VUKE.csv"
    path.write_text(path.read_text() + "2023-01-03,100.0,100.0,GBP\n")
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["funds"]["VUKE"]["dev_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (root / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(rb.DevFolderError, match="on or after the hold-out start"):
        rb.verify(root)


def test_a_manifest_with_another_hold_out_start_is_refused(tmp_path: Path) -> None:
    root = write_export(tmp_path)
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["hold_out_start"] = "2022-01-01"
    (root / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(rb.DevFolderError, match="hold_out_start"):
        rb.verify(root)


def test_the_data_folder_must_be_outside_the_repo(capsys: pytest.CaptureFixture[str]) -> None:
    assert rb.main(["--trial", "1", "--data", str(rb.ROOT / "research"), "--report", "/dev/null"]) == 2
    assert "inside the repository" in capsys.readouterr().err


# --- AC2: traded funds only, trimmed to a common start -------------------------------------
def test_only_traded_funds_load_and_all_start_on_the_latest_first_day(export: Path) -> None:
    history = rb.load_trade_history(export, rb.verify(export))
    assert sorted(i.ticker for i in history) == sorted(FUNDS)
    assert len({bars[0].day for bars in history.values()}) == 1
    assert next(i for i in history if i.ticker == "EMIM").currency is Currency.GBX


def test_the_benchmark_is_never_traded(results: dict[str, object]) -> None:
    trials = results["trials"]
    assert isinstance(trials, dict)
    assert all(f.instrument.ticker != "SSAC" for t in trials.values() for f in t.result.fills)


# --- AC3: one evaluation start -------------------------------------------------------------
def test_every_run_and_1_over_n_start_on_the_evaluation_start(
    results: dict[str, object], export: Path
) -> None:
    history = rb.load_trade_history(export, rb.verify(export))
    start = results["start"]
    assert isinstance(start, date)
    assert all(sum(1 for b in bars if b.day <= start) >= rb.EVALUATION_CLOSES for bars in history.values())
    trials = results["trials"]
    assert isinstance(trials, dict)
    assert {t.days[0] for t in trials.values()} == {start}
    benchmark = results["benchmark"]
    assert isinstance(benchmark, list) and len(benchmark) == len(trials[("base", "2x")].days)


def test_the_evaluation_start_is_the_first_month_end_with_enough_closes(export: Path) -> None:
    history = rb.load_trade_history(export, rb.verify(export))
    start = rb.evaluation_start(history)
    month_ends = sorted(month_end_days(sorted({b.day for bars in history.values() for b in bars})))
    before = month_ends[month_ends.index(start) - 1]
    assert min(sum(1 for b in bars if b.day <= before) for bars in history.values()) < rb.EVALUATION_CLOSES


# --- AC4: the trial log --------------------------------------------------------------------
def test_main_logs_fourteen_runs_and_refuses_a_silent_rerun(
    tmp_path: Path, export: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rb, "tree_is_clean", lambda: True)
    log, report = tmp_path / "trial-log.md", tmp_path / "report.md"
    assert (
        rb.main(["--trial", "1", "--data", str(export), "--report", str(report), "--trial-log", str(log)])
        == 0
    )
    rows = [line for line in log.read_text().splitlines()[2:] if line.startswith("|")]
    assert len(rows) == 14
    assert {r.split("|")[3].strip() for r in rows} == {"1x", "2x"}
    assert len({r.split("|")[2].strip() for r in rows}) == 7
    assert "the trial log holds 14 rows" in report.read_text()
    assert (
        rb.main(["--trial", "1", "--data", str(export), "--report", str(report), "--trial-log", str(log)])
        == 2
    )
    assert "## Gate:" in report.read_text()


def test_a_rerun_with_a_reason_is_logged_as_new_rows(
    tmp_path: Path, export: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rb, "tree_is_clean", lambda: True)
    log, report = tmp_path / "trial-log.md", tmp_path / "report.md"
    args = ["--trial", "1", "--data", str(export), "--report", str(report), "--trial-log", str(log)]
    assert rb.main(args) == 0
    assert rb.main([*args, "--rerun-reason", "fixed X"]) == 0
    assert sum(line.endswith("| fixed X |") for line in log.read_text().splitlines()) == 14
    assert "the trial log holds 28 rows" in report.read_text()


def test_local_edits_to_the_code_refuse_the_run(
    tmp_path: Path, export: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rb, "tree_is_clean", lambda: False)
    assert (
        rb.main(
            [
                "--trial",
                "1",
                "--data",
                str(export),
                "--report",
                str(tmp_path / "r.md"),
                "--trial-log",
                str(tmp_path / "l.md"),
            ]
        )
        == 2
    )
    assert not (tmp_path / "l.md").exists()


def test_a_report_that_cant_be_written_logs_nothing(
    tmp_path: Path, export: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rb, "tree_is_clean", lambda: True)
    log = tmp_path / "l.md"
    assert (
        rb.main(
            [
                "--trial",
                "1",
                "--data",
                str(export),
                "--report",
                str(tmp_path / "missing" / "r.md"),
                "--trial-log",
                str(log),
            ]
        )
        == 2
    )
    assert not log.exists()


# --- AC5-AC7: the report and the gate --------------------------------------------------------
def test_the_gate_has_the_four_criteria_and_the_stability_rule(results: dict[str, object]) -> None:
    gate = results["gate"]
    assert isinstance(gate, rb.Gate)
    assert [c[:2] for c, _, _ in gate.rows] == ["Lo", "St", "1.", "2.", "3.", "4."]
    assert gate.rows[-1][2] is None  # the hold-out isn't opened here


def test_a_non_positive_base_sharpe_fails_the_stability_rule(results: dict[str, object]) -> None:
    trials = results["trials"]
    assert isinstance(trials, dict)
    base = trials[("base", "2x")]
    falling = rb.Trial(
        "base", 210, 0.10, "2x", base.result, base.days, [100.0 - i * 0.01 for i in range(len(base.days))]
    )
    neighbours = [trials[(n, "2x")] for n, _, _ in rb.NEIGHBOURS]
    one_x = [trials[(n, "1x")] for n, _, _ in (rb.BASE, *rb.NEIGHBOURS)]
    gate, _ = rb.gate(falling, neighbours, one_x, results["benchmark"], samples=20, seed=1)  # type: ignore[arg-type]
    assert gate.rows[0][2] is False and not gate.go


def test_the_drawdown_criterion_uses_two_thirds_of_1_over_n(results: dict[str, object]) -> None:
    trials = results["trials"]
    assert isinstance(trials, dict)
    base = trials[("base", "2x")]
    deep = [100.0, 50.0, *[100.0] * (len(base.days) - 2)]  # 1/N fell 50%
    gate, figures = rb.gate(
        base,
        [trials[(n, "2x")] for n, _, _ in rb.NEIGHBOURS],
        [trials[(n, "1x")] for n, _, _ in (rb.BASE, *rb.NEIGHBOURS)],
        deep,
        samples=20,
        seed=1,
    )
    assert figures["benchmark_dd"] == pytest.approx(0.5)
    assert gate.rows[3][2] is rb.criterion_3_ok(rb.summary(base.days, base.equity)["max_drawdown"], 0.5)


def test_the_report_states_reproducibility_and_conditions(results: dict[str, object]) -> None:
    text = rb.report(results, manifest_sha="abc", commit="1234567", seed=1, samples=50, logged=14)
    assert "Runner commit 1234567; manifest SHA-256 abc; bootstrap seed 1, 50 samples" in text
    assert f"Series start {results['history_start']}" in text and "1/N from" in text
    assert "survivorship" in text and "1/N pays" in text


def test_the_bootstrap_numbers_repeat_with_the_same_seed(export: Path, results: dict[str, object]) -> None:
    again = rb.run_all(rb.load_trade_history(export, rb.verify(export)), samples=50, seed=1)
    assert again["figures"] == results["figures"] and again["streaks"] == results["streaks"]


# --- AC6: lookahead on the data itself -----------------------------------------------------
def test_a_run_cut_at_a_month_end_decides_the_same_up_to_it(results: dict[str, object]) -> None:
    assert results["lookahead_ok"] is True


def test_the_lookahead_check_catches_signals_that_peek_ahead(
    export: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import timedelta  # noqa: PLC0415

    from tradingbot.backtest import engine  # noqa: PLC0415

    honest = engine.MarketView

    def peeking(history, as_of, cash_rate=None):  # type: ignore[no-untyped-def]
        return honest(history, as_of + timedelta(days=5), cash_rate)

    monkeypatch.setattr(engine, "MarketView", peeking)
    history = rb.load_trade_history(export, rb.verify(export))
    days = sorted({b.day for bars in history.values() for b in bars})
    month_ends = sorted(m for m in month_end_days(days) if m >= rb.evaluation_start(history))
    assert not all(rb.same_decisions_when_cut(history, m) for m in month_ends)


# --- the gate's boundaries -------------------------------------------------------------------
@pytest.mark.parametrize(
    ("neighbours", "ok"),
    [([0.75, 1.0], True), ([0.7499, 1.0], False), ([2.0, 2.0], True)],
)
def test_stability_needs_every_neighbour_at_three_quarters_of_the_base(
    neighbours: list[float], ok: bool
) -> None:
    assert rb.stability_ok(1.0, neighbours) is ok


@pytest.mark.parametrize("base", [0.0, -0.1])
def test_a_base_sharpe_at_or_below_zero_fails_stability(base: float) -> None:
    assert rb.stability_ok(base, [-1.0, -2.0]) is False


@pytest.mark.parametrize(
    ("sharpe", "dsr7", "dsr14", "ok"),
    [
        (0.51, 0.95, 0.95, True),
        (0.50, 0.95, 0.95, False),  # "above 0.5"
        (0.80, 0.95, 0.85, False),  # the two trial counts disagree: fail
        (0.80, 0.85, 0.95, False),
        (0.80, 0.90, 0.95, False),  # "above 0.90"
    ],
)
def test_criterion_1_boundaries(sharpe: float, dsr7: float, dsr14: float, ok: bool) -> None:
    assert rb.criterion_1_ok(sharpe, dsr7, dsr14) is ok


@pytest.mark.parametrize(("dd", "ok"), [(0.20, True), (0.2001, False), (0.10, True)])
def test_criterion_3_is_two_thirds_of_1_over_n_exactly(dd: float, ok: bool) -> None:
    assert rb.criterion_3_ok(dd, 0.30) is ok


def test_a_failed_lookahead_check_is_a_no_go(export: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rb, "same_decisions_when_cut", lambda *args: False)
    results = rb.run_all(rb.load_trade_history(export, rb.verify(export)), samples=20, seed=1)
    gate = results["gate"]
    assert isinstance(gate, rb.Gate)
    assert gate.rows[0][2] is False and not gate.go


def test_the_last_window_ends_on_the_last_day(results: dict[str, object]) -> None:
    windows, trials = results["windows"], results["trials"]
    assert isinstance(windows, list) and isinstance(trials, dict)
    assert all(w.end <= trials[("base", "2x")].days[-1] for w in windows)


# --- strategy trial 2: quarter ends (docs/strategies/trend-quarterly.md) ----------------------
UNPINNED_2 = rb.TrialSet(2, "t2-", rb.QUARTERS, None)  # trial 2's rule on the synthetic export
UNPINNED_1 = rb.TrialSet(1, "", None, None)  # trial 1's rule on the synthetic export


@pytest.fixture(autouse=True)
def trial_1_unpinned(monkeypatch: pytest.MonkeyPatch) -> None:
    """The synthetic export isn't the 2026-11 one: runs of trial 1 here use its rule unpinned."""
    monkeypatch.setitem(rb.TRIAL_SETS, 1, UNPINNED_1)


def test_trial_1_is_pinned_to_the_2026_11_export_like_trial_2() -> None:
    pins = ("manifest_sha256", "series_start", "return_days", "funds")
    assert [getattr(rb.TRIAL_1, p) for p in pins] == [getattr(rb.TRIAL_2, p) for p in pins]


def test_trial_1_refuses_another_export(export: Path) -> None:
    history = rb.load_trade_history(export, rb.verify(export))
    with pytest.raises(rb.DevFolderError, match="trial 1 is pinned to another export"):
        rb.check_pins(rb.TRIAL_1, "not-the-2026-11-manifest", history)


def test_trial_2_decides_only_at_quarter_ends_and_names_its_runs(export: Path) -> None:
    history = rb.load_trade_history(export, rb.verify(export))
    results = rb.run_all(history, samples=20, seed=1, trial_set=UNPINNED_2)
    trials = results["trials"]
    assert isinstance(trials, dict)
    base = trials[("base", "2x")]
    assert base.name == "t2-base" and base.config == "sma210-vol10-q"
    assert {d.month for t in trials.values() for d, _ in t.result.decisions} <= rb.QUARTERS


def test_trial_2_counts_trial_1_in_the_deflated_sharpe(export: Path) -> None:
    history = rb.load_trade_history(export, rb.verify(export))
    results = rb.run_all(
        history, samples=20, seed=1, trial_set=UNPINNED_2, prior_2x=[0.03] * 7, prior_all=[0.03] * 14
    )
    figures = results["figures"]
    assert isinstance(figures, dict)
    assert (figures["configurations"], figures["runs"]) == (14, 28)


def test_trial_2s_lookahead_check_uses_its_own_rule(export: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []
    monkeypatch.setattr(
        rb, "same_decisions_when_cut", lambda h, m, months=None: seen.append((m, months)) or True
    )
    rb.run_all(rb.load_trade_history(export, rb.verify(export)), samples=20, seed=1, trial_set=UNPINNED_2)
    [(month_end, months)] = seen
    assert months == rb.QUARTERS and month_end.month in rb.QUARTERS  # type: ignore[attr-defined]


def test_trial_1s_logged_sharpes_are_read_not_recomputed() -> None:
    log = (
        "| trial | config | costs | params | per-day sharpe | days | note |\n|---|---|---|---|---|---|---|\n"
    )
    log += "".join(f"| r{i} | c{i} | {c} | {{}} | 0.0{i} | 10 |  |\n" for i in range(7) for c in ("2x", "1x"))
    two_x, everything = rb.prior_sharpes(log, rb.TRIAL_2)
    assert two_x == [0.0 + i / 100 for i in range(7)] and len(everything) == 14


def test_trial_2_refuses_a_log_without_exactly_trial_1s_runs() -> None:
    log = (
        "| trial | config | costs | params | per-day sharpe | days | note |\n|---|---|---|---|---|---|---|\n"
    )
    log += "| base | c | 2x | {} | 0.03 | 10 |  |\n"
    with pytest.raises(rb.DevFolderError, match="trial 1's 14 runs"):
        rb.prior_sharpes(log, rb.TRIAL_2)


def test_trial_2_is_pinned_to_its_export(export: Path) -> None:
    history = rb.load_trade_history(export, rb.verify(export))
    with pytest.raises(rb.DevFolderError, match="pinned to another export"):
        rb.check_pins(rb.TRIAL_2, "0" * 64, history)


def test_trial_2_is_pinned_to_its_seven_funds(export: Path) -> None:
    history = rb.load_trade_history(export, rb.verify(export))
    six = {i: b for i, b in history.items() if i.ticker != "SGLN"}
    with pytest.raises(rb.DevFolderError, match="expects the funds"):
        rb.check_pins(rb.TrialSet(2, "t2-", rb.QUARTERS, None, funds=rb.TRIAL_2.funds), "x", six)


def test_trial_2s_pins_are_the_specs_values() -> None:
    pins = rb.TRIAL_2
    assert (pins.signal_months, pins.evaluation_start, pins.series_start, pins.return_days) == (
        frozenset({3, 6, 9, 12}),
        date(2015, 7, 31),
        date(2014, 6, 9),
        1878,
    )
    assert pins.manifest_sha256 == "0ccb09ff4b59279a0e52d4886007cdc4076ce5cadb4ed6e5b47dda7a4b0e6e2f"
    assert pins.funds == frozenset({"VWRP", "VUKE", "EMIM", "IGLT", "VAGP", "INXG", "SGLN"})


def test_trial_2_refuses_a_run_without_the_pinned_return_days(
    tmp_path: Path, export: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(rb, "tree_is_clean", lambda: True)
    log, report = tmp_path / "trial-log.md", tmp_path / "report.md"
    assert (
        rb.main(["--trial", "1", "--data", str(export), "--report", str(report), "--trial-log", str(log)])
        == 0
    )
    before = log.read_text()
    monkeypatch.setitem(rb.TRIAL_SETS, 2, rb.TrialSet(2, "t2-", rb.QUARTERS, None, return_days=1))
    two = [
        "--trial",
        "2",
        "--data",
        str(export),
        "--report",
        str(tmp_path / "r2.md"),
        "--trial-log",
        str(log),
    ]
    assert rb.main(two) == 1
    assert "not the pinned 1" in capsys.readouterr().err
    assert log.read_text() == before and not (tmp_path / "r2.md").exists()


def test_a_malformed_trial_log_is_refused_cleanly(
    tmp_path: Path, export: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rb, "tree_is_clean", lambda: True)
    log = tmp_path / "l.md"
    log.write_text(
        "| trial | config | costs | params | per-day sharpe | days | note |\n"
        "|---|---|---|---|---|---|---|\n"
        "| base | c | 2x | {} | oops | 1 |  |\n"
    )
    assert (
        rb.main(
            [
                "--trial",
                "1",
                "--data",
                str(export),
                "--report",
                str(tmp_path / "r.md"),
                "--trial-log",
                str(log),
            ]
        )
        == 1
    )


def test_trial_2_is_pinned_to_its_series_start(export: Path) -> None:
    history = rb.load_trade_history(export, rb.verify(export))
    with pytest.raises(rb.DevFolderError, match="series to start 2014-06-09"):
        rb.check_pins(rb.TrialSet(2, "t2-", rb.QUARTERS, None, series_start=date(2014, 6, 9)), "x", history)


def test_trial_1_rows_dont_block_trial_2s_first_run_but_trial_2_rows_do(
    tmp_path: Path, export: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rb, "tree_is_clean", lambda: True)
    log, report = tmp_path / "trial-log.md", tmp_path / "report.md"
    one = ["--trial", "1", "--data", str(export), "--report", str(report), "--trial-log", str(log)]
    assert rb.main(one) == 0
    monkeypatch.setitem(rb.TRIAL_SETS, 2, UNPINNED_2)
    two = ["--trial", "2", "--data", str(export), "--report", str(report), "--trial-log", str(log)]
    assert rb.main(two) == 0
    rows = rb.logged_trials(log.read_text())
    assert sum(r[0].startswith("t2-") for r in rows) == 14 and len(rows) == 28
    text = report.read_text()
    assert "strategy trial 2" in text and "14 configurations" in text and "trial 1's logged runs" in text
    assert rb.main(two) == 2  # a second trial 2 run needs a reason


# --- replays (experiment platform AC1): the same figures, nothing logged ---------------------
def _without_replay_note(text: str) -> str:
    return text.replace(f"\n\n{rb.REPLAY_NOTE}", "")


def test_a_replay_reproduces_the_report_and_logs_nothing(
    tmp_path: Path, export: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rb, "tree_is_clean", lambda: True)
    log, first, again = tmp_path / "trial-log.md", tmp_path / "first.md", tmp_path / "again.md"
    common = ["--trial", "1", "--data", str(export), "--trial-log", str(log)]
    assert rb.main([*common, "--report", str(first)]) == 0
    logged = log.read_text()
    assert rb.main([*common, "--report", str(again), "--replay"]) == 0
    assert log.read_text() == logged
    assert rb.REPLAY_NOTE in again.read_text()
    assert _without_replay_note(again.read_text()) == _without_replay_note(first.read_text())


def test_a_replay_of_trial_2_counts_the_rows_logged_when_it_ran(
    tmp_path: Path, export: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rb, "tree_is_clean", lambda: True)
    monkeypatch.setitem(rb.TRIAL_SETS, 2, UNPINNED_2)
    log, first, again = tmp_path / "trial-log.md", tmp_path / "first.md", tmp_path / "again.md"
    one = ["--trial", "1", "--data", str(export), "--trial-log", str(log), "--report", str(tmp_path / "1.md")]
    two = ["--trial", "2", "--data", str(export), "--trial-log", str(log)]
    assert rb.main(one) == 0
    assert rb.main([*two, "--report", str(first)]) == 0
    assert rb.main([*two, "--report", str(again), "--replay"]) == 0
    assert _without_replay_note(again.read_text()) == _without_replay_note(first.read_text())


def test_a_replay_of_a_trial_that_never_ran_is_refused(
    tmp_path: Path, export: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rb, "tree_is_clean", lambda: True)
    log, report = tmp_path / "trial-log.md", tmp_path / "report.md"
    args = ["--trial", "1", "--data", str(export), "--report", str(report), "--trial-log", str(log)]
    assert rb.main([*args, "--replay"]) == 2
    assert not log.exists() and not report.exists()


def test_a_replay_cant_also_be_a_rerun(
    tmp_path: Path, export: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["--trial", "1", "--data", str(export), "--report", str(tmp_path / "r.md")]
    with pytest.raises(SystemExit) as exit_:
        rb.main([*args, "--replay", "--rerun-reason", "x"])
    assert exit_.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err
