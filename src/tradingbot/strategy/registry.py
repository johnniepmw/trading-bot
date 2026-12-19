"""Strategy names to plug-ins (ADR-0021). Only `app` and `research` resolve names."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import fields
from typing import Any

from tradingbot.strategy.base import Strategy
from tradingbot.strategy.rotation import RotationParams, RotationStrategy
from tradingbot.strategy.trend import TrendParams, TrendStrategy
from tradingbot.strategy.turn_of_month import TurnParams, TurnStrategy


def _trend(params: TrendParams) -> Strategy:
    return TrendStrategy(params)


def _rotation(params: RotationParams) -> Strategy:
    return RotationStrategy(params)


def _turn(params: TurnParams) -> Strategy:
    return TurnStrategy(params)


# name -> (params class, constructor); a new strategy adds one line here. `Any` because each
# entry pairs its own params class with its constructor, which a Mapping can't type per entry.
REGISTRY: Mapping[str, tuple[type[Any], Callable[[Any], Strategy]]] = {
    "trend": (TrendParams, _trend),
    "rotation": (RotationParams, _rotation),
    "turn-of-month": (TurnParams, _turn),
}


def build(name: str, params: Mapping[str, object] | None = None) -> Strategy:
    """The named strategy with `params` (as an experiment file gives them) over its defaults."""
    if name not in REGISTRY:
        raise KeyError(f"unknown strategy {name!r}; known: {sorted(REGISTRY)}")
    params_class, make = REGISTRY[name]
    given = dict(params or {})
    unknown = set(given) - {f.name for f in fields(params_class)}
    if unknown:
        raise ValueError(f"{name}: unknown parameters {sorted(unknown)}")
    return make(params_class(**given))
