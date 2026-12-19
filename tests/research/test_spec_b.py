"""Spec B's experiment file, and a run of it through the runner on a synthetic export (no
market data in the repo, ADR-0014)."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from research import catalogue
from research import experiment as exp
from research import run_experiment as rx
from tests.bars import weekdays
from tests.research.test_profit_first import with_bank_rate
from tests.research.test_run_backtest import FUNDS, write_export
from tradingbot.backtest.engine import BacktestConfig
from tradingbot.domain.market import Bar, Instrument
from tradingbot.domain.money import Currency
from tradingbot.strategy.turn_of_month import TurnStrategy

SPEC_B = rx.ROOT / "experiments" / "spec-b.toml"
SLEEVE = [Instrument(t, Currency.GBP) for t in ("VUSA", "VERX", "VUKE", "EMIM")]


def test_spec_b_pins_the_sleeve_the_calendar_and_its_four_configurations() -> None:
    e = exp.load(SPEC_B)
    assert (e.strategy, e.universe, e.calendar, e.gate, e.trials) == (
        "turn-of-month",
        "tom-four",
        ("VUKE", "VERX"),
        "profit-first",
        34,
    )
    assert [r.name for r in e.runs] == ["base", "in2", "out3", "out5"]
    assert [b.rebalance for b in e.benchmarks] == ["january", "never", "static-mix"]
    assert [r.params for r in e.runs] == [
        {"entry": -1, "exit": 4, "weight": 0.25},
        {"entry": -2, "exit": 4, "weight": 0.25},
        {"entry": -1, "exit": 3, "weight": 0.25},
        {"entry": -1, "exit": 5, "weight": 0.25},
    ]
    assert [str(c) for c in e.costs.values()] == ["0.0010", "0.0005", "0.0030", "0.0015"]
    assert (e.cash, e.evaluation_closes) == (("bankrate-0.25", "none"), 252)
    assert [(c["benchmark"], c.get("cagr", True), c.get("sharpe", True)) for c in e.claim] == [
        ("hold", False, True),
        ("mix", True, False),
    ]
    assert e.pins["manifest_sha256"].startswith("ab5859c7")


def test_spec_b_is_tested_against_the_spec_as_frozen() -> None:
    assert exp.spec_unchanged(exp.load(SPEC_B))


def test_spec_b_counts_the_19_earlier_configurations_once() -> None:
    gate, every = rx.prior_sharpes(
        exp.load(SPEC_B), rx.read_log((rx.ROOT / "research" / "trial-log.md").read_text())
    )
    assert (len(gate), len(every)) == (19, 68)


@pytest.fixture
def experiments_here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exp, "EXPERIMENTS", tmp_path)
    monkeypatch.setattr(rx, "tree_is_clean", lambda: True)
    monkeypatch.setattr(exp, "spec_unchanged", lambda e: True)


def synthetic_spec_b(folder: Path) -> Path:
    """Spec B's file for synthetic data: no pins, no earlier trials, a small bootstrap."""
    text = SPEC_B.read_text().split("[pins]")[0]
    text = re.sub(r"^prior = .*", "prior = []", text, flags=re.M)
    text = re.sub(r"^prior_(gate_)?runs = \d+", "prior_\\1runs = 0", text, flags=re.M)
    text = re.sub(r"samples = \d+", "samples = 50", text)
    path = folder / "spec-b.toml"
    path.write_text(text)
    return path


@pytest.mark.usefixtures("experiments_here")
def test_a_run_of_spec_b_passes_the_lookahead_check_and_reports_its_claim(tmp_path: Path) -> None:
    sleeve = [t for t in catalogue.load().universe("tom-four") if t not in FUNDS]
    export = with_bank_rate(write_export(tmp_path / "export", extra=dict.fromkeys(sleeve, "GBP")))
    log = tmp_path / "log.md"
    assert rx.main([str(synthetic_spec_b(tmp_path)), "--data", str(export), "--report",
                    str(tmp_path / "r.md"), "--trial-log", str(log)]) == 0  # fmt: skip
    report = (tmp_path / "r.md").read_text()
    assert "| same decisions and fills | pass |" in report
    assert "| 3. Sharpe above the sleeve's own buy-and-hold (2x costs) |" in report
    assert "in sleeve held, the rest in cash" in report
    assert len(log.read_text().splitlines()[2:]) == 4 * 4 * 2  # configurations x costs x cash


def test_the_lookahead_check_lets_an_entry_decision_see_the_calendar_ahead() -> None:
    # 120 weekdays from 2020-01-01: the middle decision is Mon 30 March, day -2 of March. Cut the
    # day after, the data can't show that March ends on the 31st; the live calendar can.
    days = weekdays(date(2020, 1, 1), 120)
    history = {i: [Bar(i, d, 100.0 + k, 100.0 + k) for k, d in enumerate(days)] for i in SLEEVE}
    config = BacktestConfig(Decimal(1000), dict.fromkeys(SLEEVE, Decimal("0.001")))
    assert rx.same_decisions_when_cut(history, TurnStrategy(), config, days[0])


def test_a_calendar_turns_on_last_close_sizing_and_its_absence_leaves_it_off() -> None:
    no_data = rx.Data("", {})
    assert rx._config(exp.load(SPEC_B), no_data, "2x", "none").quote_last_close
    trial_1 = exp.load(rx.ROOT / "experiments" / "trial-1.toml")
    assert not rx._config(trial_1, no_data, "2x", "none").quote_last_close
