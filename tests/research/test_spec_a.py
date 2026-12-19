"""Spec A's experiment file, and a run of it through the runner on a synthetic export (no
market data in the repo, ADR-0014)."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest

from research import catalogue
from research import experiment as exp
from research import run_experiment as rx
from tests.research.test_profit_first import with_bank_rate
from tests.research.test_run_backtest import FUNDS, write_export

SPEC_A = rx.ROOT / "experiments" / "spec-a.toml"


def test_spec_a_pins_the_trial_count_the_iwdp_start_and_its_five_configurations() -> None:
    e = exp.load(SPEC_A)
    assert (e.strategy, e.universe, e.gate, e.gate_costs) == ("rotation", "rotation-15", "profit-first", "2x")
    assert e.trials == 34
    assert e.fund_starts == {"IWDP": date(2014, 1, 1)}
    assert [r.name for r in e.runs] == ["base", "w126", "w252", "skip21", "top5"]


def test_spec_a_is_tested_against_the_spec_as_frozen() -> None:
    assert exp.spec_unchanged(exp.load(SPEC_A))


@pytest.fixture
def experiments_here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exp, "EXPERIMENTS", tmp_path)
    monkeypatch.setattr(rx, "tree_is_clean", lambda: True)
    monkeypatch.setattr(exp, "spec_unchanged", lambda e: True)


def synthetic_spec_a(folder: Path) -> Path:
    """Spec A's file for synthetic data: no pins, no earlier trials, a small bootstrap."""
    text = SPEC_A.read_text().split("[pins]")[0]
    text = re.sub(r"^prior = .*", "prior = []", text, flags=re.M)
    text = re.sub(r"^prior_(gate_)?runs = \d+", "prior_\\1runs = 0", text, flags=re.M)
    text = re.sub(r"samples = \d+", "samples = 50", text)
    path = folder / "spec-a.toml"
    path.write_text(text)
    return path


@pytest.mark.usefixtures("experiments_here")
def test_a_run_of_spec_a_reports_its_claim_and_the_pinned_trial_count(tmp_path: Path) -> None:
    rotation = [t for t in catalogue.load().universe("rotation-15") if t not in FUNDS]
    export = with_bank_rate(write_export(tmp_path / "export", extra=dict.fromkeys(rotation, "GBP")))
    log = tmp_path / "log.md"
    assert rx.main([str(synthetic_spec_a(tmp_path)), "--data", str(export), "--report",
                    str(tmp_path / "r.md"), "--trial-log", str(log)]) == 0  # fmt: skip
    report = (tmp_path / "r.md").read_text()
    assert "| 3. CAGR above its own 1/N (2x costs) |" in report
    assert "| 3. Maximum drawdown no deeper than its own 1/N's (2x costs) |" in report
    assert "(34 configurations)" in report
    assert len(log.read_text().splitlines()[2:]) == 5 * 4 * 2  # configurations x costs x cash
    assert "5 configurations logged so far, N pinned at 34 with planned ones" in report
