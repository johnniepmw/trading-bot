"""The trend backtest reproduces the pre-refactor engine exactly (plan AC1, synthetic half)."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from tests.backtest.golden import STEPS, cases, fingerprint
from tradingbot.backtest.engine import BacktestConfig, CostModel, run
from tradingbot.strategy.trend import TrendParams, TrendStrategy

GOLDEN = json.loads(Path(__file__).with_name("golden_trend.json").read_text())
CASES = cases()


@pytest.mark.parametrize("name", sorted(GOLDEN))
def test_every_golden_case_reproduces_the_pre_refactor_engine(name: str) -> None:
    history, params = CASES[name]
    params = dict(params)
    cash = params.pop("initial_cash", Decimal(1000))
    costs = CostModel(params.pop("cost_per_side", Decimal("0.0015")))
    strategy = TrendStrategy(TrendParams(**params))
    result = run(history, strategy, BacktestConfig(initial_cash=cash, steps=STEPS, costs=costs))
    assert fingerprint(result) == GOLDEN[name]


def test_the_golden_file_covers_every_case() -> None:
    assert sorted(GOLDEN) == sorted(CASES)
