"""Day-by-day backtest of any strategy plug-in (ADR-0015, ADR-0016, ADR-0021).

It shares `strategy`, `portfolio` and `risk` with the live job and has its own fill
simulator (it can't use `execution` or brokers). Each trading day:
1. credit interest on the cash held overnight, if the config gives a cash-rate series;
2. at the open, fill the orders risk approved on the previous decision day, at that open
   plus the cost model's cost for the instrument (sells first; a buy that the open makes
   unaffordable is shrunk to cash);
3. at the close, mark equity and the high-water mark;
4. on one of the strategy's decision days, ask it for target weights from a market view
   cut at that close, turn them into orders and pass them through `risk.review` with this
   day's state.
Sale proceeds never fund buys decided in the same run, as in live trading: buys are
limited to the cash held before that day's sells. An order for a fund with no session
that day waits for the fund's next session (until the next signal replaces it).
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_FLOOR, Context, Decimal, DivisionByZero, InvalidOperation, Overflow, localcontext

from tradingbot.data.prices import validate_history
from tradingbot.domain.market import Bar, Instrument, Order, Side, price_money
from tradingbot.domain.money import Currency, Money
from tradingbot.portfolio.weights import orders_for
from tradingbot.risk.limits import Limits
from tradingbot.risk.review import AccountState, Decision, review
from tradingbot.strategy.base import MarketView, Strategy, Targets

_CONTEXT = Context(prec=28, rounding=ROUND_FLOOR, traps=[InvalidOperation, DivisionByZero, Overflow])
ZERO = Decimal(0)
DAYS_PER_YEAR = 365  # interest accrues per calendar day, as UK savings rates do


@dataclass(frozen=True)
class CostModel:
    """Cost per side as a fraction of traded value (spread and FX): a default, with overrides
    per instrument. Moving cash costs nothing."""

    default: Decimal = Decimal("0.0015")
    overrides: Mapping[Instrument, Decimal] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for cost in (self.default, *self.overrides.values()):
            if not (cost.is_finite() and 0 <= cost < 1):
                raise ValueError(f"a cost per side must be a fraction in [0, 1), got {cost}")

    def per_side(self, instrument: Instrument) -> Decimal:
        return self.overrides.get(instrument, self.default)

    def scaled(self, multiplier: Decimal) -> CostModel:
        """Every cost times `multiplier` (an experiment's 1x, 2x... cost levels)."""
        return CostModel(self.default * multiplier, {i: c * multiplier for i, c in self.overrides.items()})


@dataclass(frozen=True)
class BacktestConfig:
    initial_cash: Decimal  # GBP
    steps: Mapping[Instrument, Decimal]  # quantity step per instrument
    costs: CostModel = field(default_factory=CostModel)
    limits: Limits = field(default_factory=Limits)
    # Interest on uninvested cash, percent a year by date (the latest on or before each day
    # applies); None means cash earns nothing.
    cash_rate: Mapping[date, float] | None = None
    # The trading calendar `Strategy.decision_days` sees, future sessions included as the live
    # calendar knows them (ADR-0021); None means the history's own days.
    calendar: Sequence[date] | None = None
    # Size a fund with no session on a decision day (a US-listed proxy on a London-only day) from
    # its last close; it fills at its next real open. Off: such a fund isn't traded that decision.
    # No age limit: meant for funds that trade to the run's end (a fund whose history stops
    # would be quoted at its final close and its buys would wait unfilled).
    quote_last_close: bool = False


@dataclass(frozen=True, slots=True)
class Fill:
    day: date  # the fill (open) date
    signal_day: date  # the month end that decided it
    instrument: Instrument
    side: Side
    quantity: Decimal
    price_gbp: Decimal
    cost: Decimal  # GBP
    holding_after: Decimal


@dataclass(frozen=True)
class Result:
    equity: list[tuple[date, Decimal]]  # GBP at each close
    cash: list[Decimal]  # GBP at each close
    fills: list[Fill]
    decisions: list[tuple[date, Decision]]
    targets: list[tuple[date, Targets]] = field(default_factory=list)  # the strategy's, per decision day
    interest: Decimal = ZERO  # GBP credited on cash over the whole run


def _gbp(bar_price: float, instrument: Instrument) -> Decimal:
    return price_money(instrument, bar_price).to_gbp().amount


@dataclass
class _Book:
    cash: Decimal
    holdings: dict[Instrument, Decimal]
    last_close: dict[Instrument, Decimal] = field(default_factory=dict)
    last_bar: dict[Instrument, Bar] = field(default_factory=dict)  # each fund's latest bar so far

    def equity(self) -> Decimal:
        return self.cash + sum((q * self.last_close[i] for i, q in self.holdings.items() if q), ZERO)


def run(history: Mapping[Instrument, Sequence[Bar]], strategy: Strategy, config: BacktestConfig) -> Result:
    """Simulate `strategy` over `history` (adjusted daily bars per instrument)."""
    for instrument, bars in history.items():
        validate_history(instrument, bars)
    with localcontext(_CONTEXT):
        return _run(history, strategy, config)


class _CashRate:
    """The latest rate on or before a day, as a Decimal fraction a year."""

    def __init__(self, series: Mapping[date, float], first_day: date) -> None:
        self._days = sorted(series)
        if not self._days or self._days[0] > first_day:
            raise ValueError(f"the cash-rate series must start on or before {first_day}")
        for day, rate in series.items():
            if not (math.isfinite(rate) and -5 <= rate <= 25):  # noqa: PLR2004 - a sane rate in percent
                raise ValueError(f"cash rate {rate} on {day} is not a plausible percentage")
        self._rates = [Decimal(repr(series[d])) / 100 for d in self._days]

    def on(self, day: date) -> Decimal:
        return self._rates[bisect.bisect_right(self._days, day) - 1]


def _run(history: Mapping[Instrument, Sequence[Bar]], strategy: Strategy, config: BacktestConfig) -> Result:
    by_day = {i: {b.day: b for b in bars} for i, bars in history.items()}
    days = sorted({d for bars in by_day.values() for d in bars})
    decision_days = strategy.decision_days(days if config.calendar is None else config.calendar)
    rate = _CashRate(config.cash_rate, days[0]) if config.cash_rate is not None and days else None
    book = _Book(config.initial_cash, {i: ZERO for i in history})
    mark = config.initial_cash
    day_start = config.initial_cash
    pending: list[tuple[date, Order]] = []
    result = Result([], [], [], [])
    interest = ZERO
    previous: date | None = None
    for day in days:
        if rate is not None and previous is not None and book.cash > 0:
            earned = book.cash * rate.on(previous) * (day - previous).days / DAYS_PER_YEAR
            book.cash += earned
            interest += earned
        previous = day
        pending = _fill(book, pending=pending, by_day=by_day, day=day, config=config, result=result)
        for i, bars in by_day.items():
            if day in bars:
                book.last_close[i] = _gbp(bars[day].close, i)
                book.last_bar[i] = bars[day]
        equity = book.equity()
        mark = max(mark, equity)
        result.equity.append((day, equity))
        result.cash.append(book.cash)
        if day in decision_days:
            pending = _decide(
                book,
                strategy=strategy,
                history=history,
                by_day=by_day,
                day=day,
                equity=equity,
                mark=mark,
                day_start=day_start,
                config=config,
                result=result,
            )
        day_start = equity
    return replace(result, interest=interest)


def _decide(  # noqa: PLR0913 - one day's full state
    book: _Book,
    *,
    strategy: Strategy,
    history: Mapping[Instrument, Sequence[Bar]],
    by_day: Mapping[Instrument, Mapping[date, Bar]],
    day: date,
    equity: Decimal,
    mark: Decimal,
    day_start: Decimal,
    config: BacktestConfig,
    result: Result,
) -> list[tuple[date, Order]]:
    targets = strategy.targets(MarketView(history, day, config.cash_rate))
    result.targets.append((day, targets))
    weights = dict.fromkeys(history, 0.0) | dict(targets.weights)
    quotes = {i: price_money(i, bars[day].close) for i, bars in by_day.items() if day in bars}
    if config.quote_last_close:  # a fund with no session today is sized from its last close
        quotes = {i: price_money(i, bar.close) for i, bar in book.last_bar.items()}
    gbp = Currency.GBP
    orders = orders_for(
        weights, holdings=book.holdings, prices=quotes, equity=Money(equity, gbp), steps=config.steps
    )
    state = AccountState(
        equity=Money(equity, gbp),
        cash=Money(book.cash, gbp),
        high_water_mark=Money(mark, gbp),
        day_start_equity=Money(day_start, gbp),
        holdings=book.holdings,
        quotes=quotes,
        quantity_steps=config.steps,
    )
    decisions = review(orders, state, config.limits)
    result.decisions.extend((day, d) for d in decisions)
    return [(day, d.approved.order) for d in decisions if d.approved is not None]


def _fill(  # noqa: PLR0913 - the day's fills need the book, the orders and the open prices
    book: _Book,
    *,
    pending: Sequence[tuple[date, Order]],
    by_day: Mapping[Instrument, Mapping[date, Bar]],
    day: date,
    config: BacktestConfig,
    result: Result,
) -> list[tuple[date, Order]]:
    """Fill what can fill at today's open; return the orders whose fund had no session
    today (they wait for its next session, until the next signal replaces them)."""
    waiting: list[tuple[date, Order]] = []
    spendable = book.cash  # before today's sells: sale proceeds never fund buys
    for signal_day, order in pending:  # risk already ordered sells before buys
        bar = by_day[order.instrument].get(day)
        if bar is None:
            waiting.append((signal_day, order))
            continue
        price = _gbp(bar.open, order.instrument)
        quantity = order.quantity
        if order.side is Side.BUY:
            # the open may gap above the signal close: never spend more than the cash
            affordable = spendable / (price * (1 + config.costs.per_side(order.instrument)))
            step = config.steps[order.instrument]
            quantity = min(quantity, (affordable / step).to_integral_value() * step)
            if quantity <= 0:
                continue
        value = quantity * price
        cost = value * config.costs.per_side(order.instrument)
        sign = 1 if order.side is Side.BUY else -1
        book.cash -= sign * value + cost
        if order.side is Side.BUY:
            spendable -= value + cost
        book.holdings[order.instrument] += sign * quantity
        result.fills.append(
            Fill(
                day,
                signal_day,
                order.instrument,
                order.side,
                quantity,
                price,
                cost,
                book.holdings[order.instrument],
            )
        )
    return waiting
