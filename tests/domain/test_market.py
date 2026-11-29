from __future__ import annotations

import math
from datetime import date
from decimal import Decimal

import pytest

from tradingbot.domain.market import Bar, Instrument, Order, Position, Side, price_money
from tradingbot.domain.money import Currency, Money

VWRP = Instrument("VWRP", Currency.GBP)
SGLN = Instrument("SGLN", Currency.GBX)


def test_instrument_has_a_ticker_and_quote_currency() -> None:
    assert VWRP.ticker == "VWRP"
    assert SGLN.currency is Currency.GBX


@pytest.mark.parametrize("ticker", ["", " ", "vw rp"])
def test_instrument_rejects_blank_or_spaced_tickers(ticker: str) -> None:
    with pytest.raises(ValueError, match="ticker"):
        Instrument(ticker, Currency.GBP)


def test_instrument_currency_must_be_a_currency() -> None:
    with pytest.raises(TypeError, match="Currency"):
        Instrument("VWRP", "GBP")  # type: ignore[arg-type]


def test_bar_holds_a_day_with_open_and_close() -> None:
    bar = Bar(VWRP, date(2026, 11, 20), open=101.5, close=102.0)
    assert (bar.day, bar.open, bar.close) == (date(2026, 11, 20), 101.5, 102.0)


@pytest.mark.parametrize("price", [0.0, -1.0, math.nan, math.inf])
def test_bar_prices_must_be_positive_and_finite(price: float) -> None:
    with pytest.raises(ValueError, match="price"):
        Bar(VWRP, date(2026, 11, 20), open=price, close=1.0)
    with pytest.raises(ValueError, match="price"):
        Bar(VWRP, date(2026, 11, 20), open=1.0, close=price)


def test_order_quantity_is_a_positive_decimal() -> None:
    order = Order(VWRP, Side.BUY, Decimal("0.5"))
    assert order.quantity == Decimal("0.5")
    for bad in (Decimal(0), Decimal(-1), Decimal("NaN"), Decimal("Infinity")):
        with pytest.raises(ValueError, match="quantity"):
            Order(VWRP, Side.SELL, bad)
    with pytest.raises(TypeError, match="Decimal"):
        Order(VWRP, Side.BUY, 0.5)  # type: ignore[arg-type]


def test_side_must_be_a_side() -> None:
    with pytest.raises(TypeError, match="Side"):
        Order(VWRP, "BUY", Decimal(1))  # type: ignore[arg-type]


def test_position_quantity_is_a_non_negative_decimal() -> None:
    assert Position(VWRP, Decimal(0)).quantity == Decimal(0)
    with pytest.raises(ValueError, match="quantity"):
        Position(VWRP, Decimal("-0.1"))  # long-or-cash: no shorts
    with pytest.raises(TypeError, match="Decimal"):
        Position(VWRP, 1)  # type: ignore[arg-type]


def test_price_is_the_one_place_a_float_price_becomes_money() -> None:
    assert price_money(VWRP, 101.5) == Money(Decimal("101.5"), Currency.GBP)
    # GBX stays GBX: pounds and pence are never mixed implicitly
    assert price_money(SGLN, 3712.0) == Money(Decimal("3712.0"), Currency.GBX)
    # shortest repr, not the binary expansion of the float
    assert price_money(VWRP, 0.1).amount == Decimal("0.1")


@pytest.mark.parametrize("bad", [0.0, -2.0, math.nan, math.inf])
def test_price_money_rejects_non_positive_or_non_finite(bad: float) -> None:
    with pytest.raises(ValueError, match="price"):
        price_money(VWRP, bad)


def test_price_money_accepts_float_subclasses_with_odd_reprs() -> None:
    class Scalar(float):  # numpy 2 scalars repr as "np.float64(101.5)"
        def __repr__(self) -> str:
            return f"np.float64({float(self)})"

    assert price_money(VWRP, Scalar(101.5)) == Money(Decimal("101.5"), Currency.GBP)


@pytest.mark.parametrize("ticker", ["SSAC", "ssac", "SSAC.L", "SSACl_EQ", "ssac.uk"])
def test_every_spelling_of_the_benchmark_is_recognised(ticker: str) -> None:
    from tradingbot.domain.market import is_benchmark_only  # noqa: PLC0415

    assert is_benchmark_only(ticker)


@pytest.mark.parametrize("ticker", ["VWRP", "SGLN", "VWRPl_EQ", "S"])
def test_traded_funds_are_not_the_benchmark(ticker: str) -> None:
    from tradingbot.domain.market import is_benchmark_only  # noqa: PLC0415

    assert not is_benchmark_only(ticker)


# --- gaps found by mutation testing (2026-11-29) ---------------------------------------
@pytest.mark.parametrize(
    ("ticker", "base"),
    [
        ("SSAC.L.X", "SSAC"),  # only the first segment counts
        ("SSACl_EQ_X", "SSAC"),
        ("Xl_EQ", "X"),  # a one-letter code keeps the London mark rule
        ("Ssacl", "SSACL"),  # the mark needs an all-capitals code before it
        ("SSAcl", "SSACL"),
    ],
)
def test_base_ticker_edge_cases(ticker: str, base: str) -> None:
    from tradingbot.domain.market import base_ticker  # noqa: PLC0415

    assert base_ticker(ticker) == base


@pytest.mark.parametrize(("field", "kwargs"), [("bar open", {"open": 0.0}), ("bar close", {"close": 0.0})])
def test_a_bad_bar_price_names_the_field(field: str, kwargs: dict[str, float]) -> None:
    values = {"open": 1.0, "close": 1.0} | kwargs
    with pytest.raises(ValueError, match=rf"^{field} price must be positive"):
        Bar(VWRP, date(2024, 1, 2), **values)


def test_a_bad_price_for_money_names_the_instrument_field() -> None:
    with pytest.raises(ValueError, match=r"^instrument price must be positive"):
        price_money(VWRP, -1.0)


def test_a_negative_position_names_the_field() -> None:
    with pytest.raises(ValueError, match=r"^position quantity must not be negative"):
        Position(VWRP, Decimal(-1))


def test_a_non_decimal_quantity_names_the_field_and_its_type() -> None:
    with pytest.raises(TypeError, match=r"^position quantity must be a Decimal, got float$"):
        Position(VWRP, 1.0)  # type: ignore[arg-type]


def test_a_non_positive_order_names_the_field() -> None:
    with pytest.raises(ValueError, match=r"^order quantity must be positive"):
        Order(VWRP, Side.BUY, Decimal(0))


def test_a_non_decimal_order_quantity_names_the_field() -> None:
    with pytest.raises(TypeError, match=r"^order quantity must be a Decimal, got int$"):
        Order(VWRP, Side.BUY, 1)  # type: ignore[arg-type]
