"""The cost model and cash interest against hand-computed fixtures (experiment platform AC4)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import pytest

from tradingbot.backtest.engine import BacktestConfig, CostModel, run
from tradingbot.domain.market import Bar, Instrument, Side
from tradingbot.domain.money import Currency
from tradingbot.strategy.base import MarketView, Targets

EQ = Instrument("EQ", Currency.GBP)
BD = Instrument("BD", Currency.GBP)
FRI, MON, TUE, WED = date(2024, 1, 5), date(2024, 1, 8), date(2024, 1, 9), date(2024, 1, 10)


@dataclass(frozen=True)
class Fixed:
    """A stub strategy: fixed weights, decided on the given days."""

    weights: dict[Instrument, float]
    days: frozenset[date]

    @property
    def name(self) -> str:
        return "fixed"

    def warmup_closes(self) -> int:
        return 0

    def decision_days(self, sessions: Sequence[date]) -> set[date]:
        return set(self.days) & set(sessions)

    def targets(self, view: MarketView) -> Targets:
        return Targets(self.weights)


def flat(instrument: Instrument, days: Sequence[date], price: float = 10.0) -> list[Bar]:
    return [Bar(instrument, d, open=price, close=price) for d in days]


def config(**kwargs: object) -> BacktestConfig:
    return BacktestConfig(
        initial_cash=Decimal(1000),
        steps={EQ: Decimal(1), BD: Decimal(1)},
        **kwargs,  # type: ignore[arg-type]
    )


CASH = Fixed({}, frozenset())


# --- costs -----------------------------------------------------------------------------------
def test_an_override_prices_one_instruments_fills_and_the_default_the_rest() -> None:
    costs = CostModel(Decimal("0.0015"), {BD: Decimal("0.01")})
    history = {EQ: flat(EQ, [FRI, MON]), BD: flat(BD, [FRI, MON])}
    result = run(history, Fixed({EQ: 0.2, BD: 0.2}, frozenset({FRI})), config(costs=costs))
    # 200 / 10 = 20 units each at 10: £200 traded per fund
    assert {f.instrument: f.cost for f in result.fills} == {EQ: Decimal("0.3000"), BD: Decimal("2.00")}
    assert result.cash[-1] == Decimal("1000") - 400 - Decimal("2.30")


def test_scaling_multiplies_the_default_and_every_override() -> None:
    doubled = CostModel(Decimal("0.0015"), {BD: Decimal("0.01")}).scaled(Decimal(2))
    assert (doubled.per_side(EQ), doubled.per_side(BD)) == (Decimal("0.0030"), Decimal("0.02"))


@pytest.mark.parametrize("cost", [Decimal("-0.001"), Decimal(1), Decimal("NaN")])
def test_a_cost_outside_zero_to_one_is_refused(cost: Decimal) -> None:
    with pytest.raises(ValueError, match="cost per side"):
        CostModel(Decimal("0.0015"), {EQ: cost})


# --- cash interest ---------------------------------------------------------------------------
def test_cash_earns_nothing_without_a_rate() -> None:
    result = run({EQ: flat(EQ, [FRI, MON])}, CASH, config())
    assert result.interest == 0
    assert result.cash == [Decimal(1000), Decimal(1000)]


def test_a_weekend_earns_three_days_at_fridays_rate() -> None:
    rates = {FRI: 5.0, MON: 20.0}  # Monday's rate applies only from Monday on
    result = run({EQ: flat(EQ, [FRI, MON])}, CASH, config(cash_rate=rates))
    # 1000 x 5% x 3 / 365
    assert result.interest == Decimal("0.4109589041095890410958904109")
    assert result.cash[-1] == Decimal("1000.410958904109589041095890")  # 28 digits, rounded down


def test_interest_compounds_daily_on_the_cash_held() -> None:
    result = run({EQ: flat(EQ, [MON, TUE, WED])}, CASH, config(cash_rate={MON: 3.65}))
    # 1000 x 0.0365 / 365 = 0.1 on Tuesday; 1000.1 x 0.0001 = 0.10001 on Wednesday
    assert result.cash == [Decimal(1000), Decimal("1000.1"), Decimal("1000.20001")]
    assert result.interest == Decimal("0.20001")


def test_only_uninvested_cash_earns() -> None:
    history = {EQ: flat(EQ, [FRI, MON, TUE])}
    strategy = Fixed({EQ: 0.25}, frozenset({FRI}))  # 25 units at £10, within the position cap
    result = run(history, strategy, config(cash_rate={FRI: 3.65}, costs=CostModel(Decimal(0))))
    # Monday: 1000 x 0.0001 x 3 = 0.3, credited before the open; then £250 is invested
    # Tuesday: (1000.3 - 250) x 0.0001 = 0.07503
    assert [(f.side, f.quantity) for f in result.fills] == [(Side.BUY, 25)]
    assert result.cash == [Decimal(1000), Decimal("750.3"), Decimal("750.37503")]
    assert result.interest == Decimal("0.37503")


def test_a_rate_series_starting_after_the_first_day_is_refused() -> None:
    with pytest.raises(ValueError, match="must start on or before 2024-01-05"):
        run({EQ: flat(EQ, [FRI, MON])}, CASH, config(cash_rate={MON: 5.0}))


@pytest.mark.parametrize("rate", [30.0, -6.0, float("nan")])
def test_an_implausible_rate_is_refused(rate: float) -> None:
    with pytest.raises(ValueError, match="plausible"):
        run({EQ: flat(EQ, [FRI, MON])}, CASH, config(cash_rate={FRI: rate}))


def test_the_engine_keeps_each_decision_days_targets() -> None:
    result = run({EQ: flat(EQ, [FRI, MON])}, Fixed({EQ: 0.5}, frozenset({FRI})), config())
    assert result.targets == [(FRI, Targets({EQ: 0.5}))]


def test_a_negative_rate_charges_cash() -> None:
    result = run({EQ: flat(EQ, [MON, TUE])}, CASH, config(cash_rate={MON: -3.65}))
    assert result.interest == Decimal("-0.1")
    assert result.cash[-1] == Decimal("999.9")


def test_an_override_cost_limits_what_the_cash_can_buy() -> None:
    # Friday's 25% target is 25 units at £10; Monday opens at £40, so cash binds:
    # 1000 / (40 x 1.1) = 22.7 -> 22 units at a 10% override (25 at no cost)
    history = {EQ: [Bar(EQ, FRI, open=10.0, close=10.0), Bar(EQ, MON, open=40.0, close=40.0)]}
    strategy = Fixed({EQ: 0.25}, frozenset({FRI}))
    free = run(history, strategy, config(costs=CostModel(Decimal(0))))
    dear = run(history, strategy, config(costs=CostModel(Decimal(0), {EQ: Decimal("0.1")})))
    assert (free.fills[0].quantity, dear.fills[0].quantity) == (25, 22)
