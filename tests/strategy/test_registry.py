from __future__ import annotations

import pytest

from tradingbot.strategy.registry import REGISTRY, build
from tradingbot.strategy.rotation import RotationParams, RotationStrategy
from tradingbot.strategy.trend import TrendParams, TrendStrategy
from tradingbot.strategy.turn_of_month import TurnParams, TurnStrategy


def test_trend_is_registered_with_the_specs_defaults() -> None:
    assert build("trend") == TrendStrategy(TrendParams())
    assert set(REGISTRY) == {"trend", "rotation", "turn-of-month"}


def test_rotation_is_registered_with_the_specs_defaults() -> None:
    assert build("rotation") == RotationStrategy(RotationParams())


def test_turn_of_month_is_registered_with_the_specs_defaults() -> None:
    assert build("turn-of-month") == TurnStrategy(TurnParams())


def test_experiment_params_override_the_defaults() -> None:
    built = build("trend", {"sma_days": 150, "signal_months": [3, 6, 9, 12]})
    assert built == TrendStrategy(TrendParams(sma_days=150, signal_months=frozenset({3, 6, 9, 12})))


def test_an_unknown_strategy_is_refused() -> None:
    with pytest.raises(KeyError, match="unknown strategy 'momentum'"):
        build("momentum")


def test_an_unknown_parameter_is_refused() -> None:
    with pytest.raises(ValueError, match=r"unknown parameters \['smadays'\]"):
        build("trend", {"smadays": 150})
