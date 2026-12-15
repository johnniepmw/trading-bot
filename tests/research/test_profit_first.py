"""The profit-first slice: cash interest, Sharpe over the cash rate, yearly 1/N, the minimum
fund count and ADR-0022's profile, on synthetic data (no market data in the repo, ADR-0014)."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from research.validation import annual_sharpe, deflated_sharpe, returns_of

from research import catalogue, criteria
from research import experiment as exp
from research import run_experiment as rx
from tests.bars import weekdays
from tests.research.test_experiment import a_run, evaluation, steady
from tests.research.test_run_backtest import write_export
from tradingbot.domain.market import Bar, Instrument
from tradingbot.domain.money import Currency

TRIAL_1 = rx.ROOT / "experiments" / "trial-1.toml"
CLAIM = """
[[claim]]
criterion = "beats_benchmark"
label = "3. CAGR above its own 1/N"
benchmark = "1n7"
sharpe = false
"""
ONE_N_7 = """
[benchmarks.1n7]
name = "1/N-7 (no costs, rebalanced each January)"
short = "1/N-7"
universe = "v1-seven"
rebalance = "january"
"""


def profit_first(folder: Path, *, cash: str = '["bankrate-0.25", "none"]', claim: str = CLAIM) -> Path:
    """Trial 1's file under the profit-first gate: interest on cash, both pools, 1/N-7."""
    text = TRIAL_1.read_text().split("[pins]")[0]
    text = re.sub(r'^id = ".*"', 'id = "pf"', text, flags=re.M)
    text = re.sub(r'^gate = ".*"', 'gate = "profit-first"', text, flags=re.M)
    text = re.sub(r"^cash = .*", f"cash = {cash}", text, flags=re.M)
    text = re.sub(r"^pools = .*", 'pools = ["untouched", "seen"]', text, flags=re.M)
    text = re.sub(r"samples = \d+", "samples = 50", text)
    text = text.replace("[benchmarks.1n]", ONE_N_7 + "\n[benchmarks.1n]") + claim
    path = folder / "pf.toml"
    path.write_text(text)
    return path


def with_bank_rate(root: Path, rows: str = "2019-01-01,0.75\n2020-03-19,0.10\n") -> Path:
    series = root / "dev" / "series"
    series.mkdir(exist_ok=True)
    path = series / "BANKRATE.csv"
    path.write_text("date,value\n" + rows)
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["series"] = {"BANKRATE": {"dev_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}}
    (root / "manifest.json").write_text(json.dumps(manifest))
    return root


@pytest.fixture(scope="module")
def export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return with_bank_rate(write_export(tmp_path_factory.mktemp("export")), "2019-01-01,5.25\n")


@pytest.fixture(autouse=True)
def experiments_here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exp, "EXPERIMENTS", tmp_path)
    monkeypatch.setattr(rx, "tree_is_clean", lambda: True)
    monkeypatch.setattr(exp, "spec_unchanged", lambda e: True)


# --- P1: interest on cash -------------------------------------------------------------------
def test_cash_earns_bank_rate_minus_a_quarter_point_never_below_zero() -> None:
    data = rx.Data("", {}, bank_rate={date(2019, 1, 1): 0.75, date(2020, 3, 19): 0.10})
    assert data.cash_percent("bankrate-0.25") == {date(2019, 1, 1): 0.5, date(2020, 3, 19): 0.0}


def test_no_interest_setting_gives_the_engine_no_rate() -> None:
    assert rx.Data("", {}).cash_percent("none") is None


def test_interest_without_the_bank_rate_series_is_refused() -> None:
    with pytest.raises(rx.RunError, match="BANKRATE"):
        rx.Data("", {}).cash_percent("bankrate-0.25")


def test_a_run_with_interest_ends_with_more_than_the_same_run_without(export: Path, tmp_path: Path) -> None:
    e = exp.load(profit_first(tmp_path))
    data = rx.load_data(export, e, catalogue.load())
    start = rx.evaluation_start(e, data.history)
    paid, _ = rx.run_one(e, data, start, e.base, "2x", "bankrate-0.25")
    unpaid, _ = rx.run_one(e, data, start, e.base, "2x", "none")
    assert paid.equity[-1] > unpaid.equity[-1]


# --- P2: Sharpe over the cash rate ----------------------------------------------------------
def test_a_days_cash_return_is_the_engines_accrual_on_a_pound() -> None:
    rate = criteria.CashRate((date(2020, 1, 1),), (0.0365,))
    assert rate.returns([date(2020, 1, 3), date(2020, 1, 6)]) == pytest.approx([0.0003])


def test_sharpe_is_over_the_cash_rate() -> None:
    run = a_run(steady(0.001))
    paid = replace(run, rate=criteria.CashRate((date(2019, 1, 1),), (0.05,)))
    cash = paid.rate.returns(run.days)
    assert paid.excess == pytest.approx([r - c for r, c in zip(run.returns, cash, strict=True)])
    assert annual_sharpe(paid.excess) < annual_sharpe(run.returns)


def test_no_interest_leaves_returns_exactly_as_they_are() -> None:
    run = a_run(steady(0.001))
    assert run.excess == run.returns


def test_the_trial_log_holds_the_sharpe_over_the_cash_rate(export: Path, tmp_path: Path) -> None:
    path = profit_first(tmp_path)
    assert rx.main([str(path), "--data", str(export), "--report", str(tmp_path / "r.md"),
                    "--trial-log", str(tmp_path / "log.md")]) == 0  # fmt: skip
    rows = rx.read_log((tmp_path / "log.md").read_text())
    e = exp.load(path)
    data = rx.load_data(export, e, catalogue.load())
    base, _ = rx.run_one(e, data, rx.evaluation_start(e, data.history), e.base, "2x", "bankrate-0.25")
    assert rows[0].sharpe == pytest.approx(criteria.per_day_sharpe(base.excess), abs=1e-6)
    assert rows[0].sharpe != pytest.approx(criteria.per_day_sharpe(base.returns), abs=1e-6)


# --- P3: 1/N rebalanced each January, funds joining -----------------------------------------
def bars(instrument: Instrument, days: list[date], closes: list[float]) -> list[Bar]:
    return [Bar(instrument, d, c, c) for d, c in zip(days, closes, strict=True)]


A, B = Instrument("A", Currency.GBP), Instrument("B", Currency.GBP)
DAYS = [date(2020, 12, 30), date(2020, 12, 31), date(2021, 1, 4), date(2021, 1, 5)]


def test_yearly_1n_resets_to_equal_weights_on_the_years_first_session() -> None:
    history = {A: bars(A, DAYS, [100, 200, 200, 100]), B: bars(B, DAYS, [100, 100, 100, 100])}
    days, equity = criteria.equal_weight_yearly(history, 1000.0, start=DAYS[0], join_closes=0)
    # 500 each; A doubles: 1500; January resets to 750 each; A halves: 375 + 750
    assert (days, equity) == (DAYS, [1000.0, 1500.0, 1500.0, 1125.0])


def test_a_fund_joins_when_its_history_starts_and_weights_reset() -> None:
    history = {A: bars(A, DAYS[:3], [100, 200, 400]), B: bars(B, DAYS[1:3], [50, 50])}
    _, equity = criteria.equal_weight_yearly(history, 1000.0, start=DAYS[0], join_closes=0)
    # all in A to 2000; B joins on its first close: 1000 each; A doubles again: 2000 + 1000
    assert equity == [1000.0, 2000.0, 3000.0]


def test_a_fund_joins_only_once_it_has_the_closes_asked_for() -> None:
    history = {A: bars(A, DAYS, [100, 100, 100, 200]), B: bars(B, DAYS[1:], [100, 100, 100])}
    _, equity = criteria.equal_weight_yearly(history, 1000.0, start=DAYS[0], join_closes=3)
    # B reaches 3 closes on 2021-01-05, after A doubled that day while it held everything
    assert equity == [1000.0, 1000.0, 1000.0, 2000.0]


def test_a_missing_close_values_the_fund_at_its_last_close() -> None:
    history = {A: bars(A, DAYS, [100, 100, 100, 100]), B: bars(B, [DAYS[0], DAYS[2]], [100, 110])}
    _, equity = criteria.equal_weight_yearly(history, 1000.0, start=DAYS[0], join_closes=0)
    assert equity[1] == 1000.0


# --- P4: the minimum fund count -------------------------------------------------------------
def test_the_evaluation_starts_when_enough_funds_have_the_closes(export: Path, tmp_path: Path) -> None:
    e = replace(exp.load(profit_first(tmp_path)), common_start=False)
    data = rx.load_data(export, e, catalogue.load())
    every = replace(e, evaluation_closes=30, evaluation_min_funds=None)
    six = replace(e, evaluation_closes=30, evaluation_min_funds=6)  # EMIM starts 20 days late
    assert rx.evaluation_start(six, data.history) < rx.evaluation_start(every, data.history)


# --- P5: the profile and its criteria ---------------------------------------------------------
def test_the_profit_first_profile_has_adr_0022s_rows_in_order() -> None:
    items = criteria.profile("profit-first", "2x")
    names = [i if isinstance(i, str) else i[0] for i in items]
    assert names == [
        "lookahead",
        "stability",
        "sharpe_and_deflated_sharpe_above",
        "bootstrap_dd95_at_most",
        criteria.CLAIM,
        "max_dd_at_most",
        "beats_benchmark",
        "pool_sharpe_above",
        "holdout_no_worse_than_worst_window",
    ]


def test_the_claim_rows_take_criterion_3s_place() -> None:
    ev = evaluation(steady(0.001), bench=steady(0.0005))
    claim = [{"criterion": "max_dd_at_most", "label": "3. my claim", "fraction": 1.0}]
    ev = replace(
        ev, benchmarks={"1n7": ev.primary}, pools={"untouched": (date(1990, 1, 1), date(2014, 6, 9))}
    )
    rows = criteria.evaluate(ev, "profit-first", claim)
    assert [r.criterion for r in rows][4:6] == ["3. my claim", "3. Maximum drawdown no deeper than 1/N-7's"]


def test_beating_a_benchmark_needs_both_figures_strictly_above() -> None:
    ev = evaluation(steady(0.001), bench=steady(0.001))
    assert not criteria.beats_benchmark(ev, label="5", benchmark="1n").ok  # level is not above
    assert criteria.beats_benchmark(
        evaluation(steady(0.001), bench=steady(0.0009)), label="5", benchmark="1n"
    ).ok


def test_a_claim_can_test_cagr_alone() -> None:
    ev = evaluation(steady(0.001, wobble=0.01), bench=steady(0.0008))
    assert criteria.beats_benchmark(ev, label="3", benchmark="1n", sharpe=False).ok
    assert not criteria.beats_benchmark(ev, label="3", benchmark="1n").ok


def pool_row(sharpe: float) -> bool | None:
    run = a_run(steady(0.001))
    pools = {"untouched": (date(1990, 1, 1), run.days[100])}
    s = annual_sharpe(returns_of(run.equity[:100]))
    ev = replace(evaluation(run.equity), pools=pools)
    return criteria.pool_sharpe_above(ev, label="u", pool="untouched", sharpe=s + sharpe).ok


def test_the_untouched_part_fails_at_exactly_the_bar_and_passes_just_below() -> None:
    assert not pool_row(0.0)
    assert pool_row(-1e-9)


def test_an_untouched_part_with_no_days_fails() -> None:
    ev = replace(evaluation(steady(0.001)), pools={"untouched": (date(1990, 1, 1), date(2014, 6, 9))})
    row = criteria.pool_sharpe_above(ev, label="u", pool="untouched", sharpe=0.5)
    assert row.ok is False
    assert "no days" in row.figures


def test_a_profit_first_run_reports_every_row_and_logs_its_cash_setting(export: Path, tmp_path: Path) -> None:
    path = profit_first(tmp_path)
    assert rx.main([str(path), "--data", str(export), "--report", str(tmp_path / "r.md"),
                    "--trial-log", str(tmp_path / "log.md")]) == 0  # fmt: skip
    report = (tmp_path / "r.md").read_text()
    assert "| 3. CAGR above its own 1/N |" in report
    assert "| 5. CAGR and Sharpe above 1/N-7's (2x costs) |" in report
    assert "no days in the untouched pool" in report
    cells = [line.split("|")[10].strip() for line in (tmp_path / "log.md").read_text().splitlines()[2:]]
    assert set(cells) == {"bankrate-0.25", "none"}


# --- P6: the loader -------------------------------------------------------------------------
def test_profit_first_without_a_1n7_benchmark_is_refused(tmp_path: Path) -> None:
    path = profit_first(tmp_path, claim=CLAIM.replace("1n7", "1n"))
    path.write_text(path.read_text().replace(ONE_N_7, ""))
    with pytest.raises(exp.ExperimentError, match="1/N-7"):
        exp.load(path)


def test_profit_first_without_the_untouched_pool_is_refused(tmp_path: Path) -> None:
    path = profit_first(tmp_path)
    path.write_text(path.read_text().replace('pools = ["untouched", "seen"]', 'pools = ["seen"]'))
    with pytest.raises(exp.ExperimentError, match="untouched"):
        exp.load(path)


def test_profit_first_without_a_claim_is_refused(tmp_path: Path) -> None:
    with pytest.raises(exp.ExperimentError, match="claim"):
        exp.load(profit_first(tmp_path, claim=""))


def test_a_claim_naming_an_unknown_criterion_is_refused(tmp_path: Path) -> None:
    with pytest.raises(exp.ExperimentError, match="known criterion"):
        exp.load(profit_first(tmp_path, claim=CLAIM.replace("beats_benchmark", "nope")))


def test_a_claim_naming_an_undefined_benchmark_is_refused(tmp_path: Path) -> None:
    with pytest.raises(exp.ExperimentError, match="not defined"):
        exp.load(profit_first(tmp_path, claim=CLAIM.replace('"1n7"', '"own"')))


# --- P7: the report -------------------------------------------------------------------------
def test_the_report_states_the_cash_rate(export: Path, tmp_path: Path) -> None:
    path = profit_first(tmp_path)
    assert rx.main([str(path), "--data", str(export), "--report", str(tmp_path / "r.md"),
                    "--trial-log", str(tmp_path / "log.md")]) == 0  # fmt: skip
    assert "cash earns Bank Rate minus 0.25 points" in (tmp_path / "r.md").read_text()


def test_the_report_shows_windows_at_every_cost_level(export: Path, tmp_path: Path) -> None:
    path = profit_first(tmp_path)
    assert rx.main([str(path), "--data", str(export), "--report", str(tmp_path / "r.md"),
                    "--trial-log", str(tmp_path / "log.md")]) == 0  # fmt: skip
    assert "At 1x costs (for information):" in (tmp_path / "r.md").read_text()


def test_window_sharpes_are_over_the_cash_rate_and_drawdowns_are_not() -> None:
    plain = replace(a_run(steady(0.0005, n=1600, wobble=0.01)), days=weekdays(date(2010, 1, 1), 1600))
    paid = replace(plain, rate=criteria.CashRate((date(2009, 1, 1),), (0.05,)))
    a, b = rx.five_year_windows(plain), rx.five_year_windows(paid)
    assert [w.max_drawdown for w in a] == [w.max_drawdown for w in b]
    assert all(y.sharpe < x.sharpe for x, y in zip(a, b, strict=True))


# --- review fixes ---------------------------------------------------------------------------
def test_the_deflated_sharpe_is_over_the_cash_rate() -> None:
    run = replace(a_run(steady(0.001, wobble=0.01)), rate=criteria.CashRate((date(2019, 1, 1),), (0.05,)))
    ev = replace(evaluation(run.equity), base=run)
    criteria.sharpe_and_deflated_sharpe_above(ev, label="1", sharpe=0.0, dsr=0.0)
    configs = [criteria.per_day_sharpe(run.excess)]
    assert ev.figures["dsr_configs"] == deflated_sharpe(run.excess, configs)
    assert ev.figures["dsr_configs"] != deflated_sharpe(run.returns, configs)


def test_criterion_5_measures_the_benchmarks_sharpe_over_the_cash_rate() -> None:
    rate = criteria.CashRate((date(2019, 1, 1),), (0.05,))
    base = a_run(steady(0.001, wobble=0.01))
    ev = replace(evaluation(base.equity, bench=steady(0.0008)), base=replace(base, rate=rate), rate=rate)
    row = criteria.beats_benchmark(ev, label="5", benchmark="1n")
    b = ev.primary
    assert (
        f"{criteria.summary(b.days, b.equity, rate)['sharpe']:.2f}" in row.figures.split("against 1/N ")[-1]
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('universe = "v1-seven"', 'universe = "tom-four"'),
        ('rebalance = "january"', 'rebalance = "never"'),
        ('rebalance = "january"', 'rebalance = "january"\njoin_closes = 252'),
    ],
)
def test_a_1n7_that_is_not_adr_0022s_is_refused(tmp_path: Path, old: str, new: str) -> None:
    path = profit_first(tmp_path)
    path.write_text(path.read_text().replace(ONE_N_7, ONE_N_7.replace(old, new)))
    with pytest.raises(exp.ExperimentError, match="ADR-0022's"):
        exp.load(path)


@pytest.mark.parametrize("cash", ['["none"]', '["none", "bankrate-0.25"]', '["bankrate-0.25"]'])
def test_profit_first_needs_interest_as_the_base_case_and_the_0_percent_run(
    tmp_path: Path, cash: str
) -> None:
    with pytest.raises(exp.ExperimentError, match="base case is bankrate"):
        exp.load(profit_first(tmp_path, cash=cash))


def test_a_claim_that_can_never_fail_is_refused(tmp_path: Path) -> None:
    claim = '\n[[claim]]\ncriterion = "holdout_no_worse_than_worst_window"\nlabel = "3. x"\n'
    with pytest.raises(exp.ExperimentError, match="known criterion"):
        exp.load(profit_first(tmp_path, claim=claim))


def test_a_claim_with_a_misspelt_parameter_is_refused_at_load(tmp_path: Path) -> None:
    with pytest.raises(exp.ExperimentError, match=re.escape("3. CAGR above its own 1/N")):
        exp.load(profit_first(tmp_path, claim=CLAIM.replace("sharpe = false", "sharp = false")))


def test_interest_the_export_cant_serve_is_refused_before_any_run(tmp_path: Path) -> None:
    root = write_export(tmp_path / "data")
    path = profit_first(tmp_path)
    assert rx.main([str(path), "--data", str(root), "--report", str(tmp_path / "r.md"),
                    "--trial-log", str(tmp_path / "log.md")]) == 1  # fmt: skip
    assert not (tmp_path / "log.md").exists()


def test_the_runs_table_names_each_runs_cash_setting(export: Path, tmp_path: Path) -> None:
    path = profit_first(tmp_path)
    assert rx.main([str(path), "--data", str(export), "--report", str(tmp_path / "r.md"),
                    "--trial-log", str(tmp_path / "log.md")]) == 0  # fmt: skip
    report = (tmp_path / "r.md").read_text()
    assert "| base (sma210-vol10), cash none | 2x |" in report
    assert "| base (sma210-vol10), cash bankrate-0.25 | 2x |" in report
