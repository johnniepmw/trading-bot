"""The paper-trading acceptance plan's agent drills (D4, E2, E4, E6), run through the job on fakes
and a local store standing in for the buckets: each drill goes through the whole run (lock,
ledger download and upload, the fake account saved between runs, alerts by kind). Staging's legs
need the owner's Cloud Shell (docs/exec-plans/active/2026-11-23-paper-trading-acceptance.md)."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from tests.app.test_job import RUN_DAY, SETUP_DAY, fake_orders, job_at, saved_ledger
from tests.ledgers import closes_ledgers  # noqa: F401 - autouse: close what tests open
from tradingbot.app.alerts import alert_kind
from tradingbot.app.job import EXIT_OK, EXIT_STOPPED, FAKE_ACCOUNT_OBJECT, Job
from tradingbot.app.local_store import LocalObjectStore
from tradingbot.app.remote_ledger import LOCK_OBJECT
from tradingbot.brokers.fake.broker import FakeBroker
from tradingbot.domain.money import Money
from tradingbot.ledger.store import IntentState, Ledger

NEXT_DAY = datetime(2026, 12, 2, 7, 15, tzinfo=UTC)
# the first run after January's month end (December's is a poor drill day on fakes: synthetic
# prices have a bar on 1 January, a London holiday, so its closes are never verified)
FEBRUARY = datetime(2027, 2, 1, 7, 15, tzinfo=UTC)


def alerts(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [kind for r in caplog.records if (kind := alert_kind(r)) is not None]


@contextmanager
def ledger_of(tmp_path: Path) -> Iterator[Ledger]:
    """The saved ledger's copy, closed after reading."""
    ledger = saved_ledger(tmp_path)
    try:
        yield ledger
    finally:
        ledger.close()


def store_at(tmp_path: Path, when: datetime) -> LocalObjectStore:
    return LocalObjectStore(tmp_path / "store", clock=lambda: when)


def with_broker(monkeypatch: pytest.MonkeyPatch, change: Callable[[FakeBroker], None]) -> None:
    """The next job's saved fake account, changed once loaded (a fault the drill plants)."""
    original = Job.broker

    def changed(self: Job) -> FakeBroker:
        broker = original(self)
        assert isinstance(broker, FakeBroker)
        change(broker)
        return broker

    monkeypatch.setattr(Job, "broker", changed)


def cut_cash(tmp_path: Path, fraction: Decimal, recorded: datetime) -> None:
    """Take `fraction` of the equity recorded on `recorded`'s day out of the fake account's cash
    (a loss, not a withdrawal: the ledger sees no transaction)."""
    s = store_at(tmp_path, NEXT_DAY)
    info = s.info("ledger", FAKE_ACCOUNT_OBJECT)
    assert info is not None
    state = json.loads(s.read("ledger", FAKE_ACCOUNT_OBJECT, info.generation))
    with ledger_of(tmp_path) as ledger:
        equity = ledger.equity_on(recorded.date())
    assert equity is not None
    state["cash"] = str(Decimal(state["cash"]) - fraction * equity.amount)
    assert Decimal(state["cash"]) >= 0
    s.write("ledger", FAKE_ACCOUNT_OBJECT, json.dumps(state).encode(), if_generation_match=info.generation)


@pytest.fixture
def traded(tmp_path: Path) -> Path:
    """Set up, then November's month end bought the funds in trend."""
    assert job_at(tmp_path, SETUP_DAY).setup("1000") == EXIT_OK
    assert job_at(tmp_path, RUN_DAY).run() == EXIT_OK
    assert fake_orders(tmp_path)
    return tmp_path


# --- D4: a stale lock --------------------------------------------------------------------
def test_drill_d4_a_stale_lock_stops_runs_with_an_alert_until_the_owner_clears_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert job_at(tmp_path, SETUP_DAY).setup("1000") == EXIT_OK
    planted = b'{"execution": "trading-bot-test-dead", "run_id": "r-dead", "holder": "run"}'
    store_at(tmp_path, RUN_DAY - timedelta(hours=2)).write(
        "locks", LOCK_OBJECT, planted, if_generation_match=0
    )
    with caplog.at_level(logging.WARNING):
        assert job_at(tmp_path, RUN_DAY).run() == EXIT_STOPPED
    assert "stale_lock" in alerts(caplog)
    assert "trading-bot-test-dead" in caplog.text
    assert fake_orders(tmp_path) == []
    held = store_at(tmp_path, RUN_DAY).info("locks", LOCK_OBJECT)
    assert held is not None  # the run doesn't clear it: the owner does (stale-lock.md step 3)
    store_at(tmp_path, RUN_DAY).delete("locks", LOCK_OBJECT, if_generation_match=held.generation)
    assert job_at(tmp_path, RUN_DAY).run() == EXIT_OK
    assert fake_orders(tmp_path)


# --- E2: an order whose outcome is unknown ------------------------------------------------
def test_drill_e2_an_order_timing_out_after_acceptance_is_matched_next_run_and_never_resent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert job_at(tmp_path, SETUP_DAY).setup("1000") == EXIT_OK
    with monkeypatch.context() as faulty:  # the fault for this run only (the ledger tracking stays)
        with_broker(faulty, lambda b: setattr(b, "timeout_after_accepting_next", True))
        with caplog.at_level(logging.WARNING):
            assert job_at(tmp_path, RUN_DAY).run() == EXIT_STOPPED
    assert "cycle_stopped" in alerts(caplog)
    assert "outcome unknown" in caplog.text
    [accepted] = fake_orders(tmp_path)  # the broker has it; the run stopped there
    with ledger_of(tmp_path) as ledger:
        assert [i.state for i in ledger.open_intents()] == [IntentState.UNKNOWN]
    assert job_at(tmp_path, RUN_DAY).run() == EXIT_OK
    tickers = [o["ticker"] for o in fake_orders(tmp_path)]
    assert len(tickers) == len(set(tickers)) > 1  # the rest sent, nothing twice
    with ledger_of(tmp_path) as ledger:
        [matched] = [i for i in ledger.settled() if i.broker_order_id == accepted["id"]]
    assert matched.state is IntentState.FILLED


# --- E4: a price that disagrees with the broker -------------------------------------------
def test_drill_e4_a_held_funds_broker_price_3_percent_off_stops_the_month_end(
    traded: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    before = len(fake_orders(traded))

    def off(broker: FakeBroker) -> None:  # held funds only (Trading 212 prices only those), valued with them
        held = {p.instrument for p in broker.positions()}
        broker.quotes = {
            i: Money(q.amount * Decimal("1.03"), q.currency) if i in held else q
            for i, q in broker.quotes.items()
        }
        held_tickers.update(i.ticker for i in held)

    held_tickers: set[str] = set()

    with_broker(monkeypatch, off)
    with caplog.at_level(logging.WARNING):
        assert job_at(traded, FEBRUARY).run() == EXIT_STOPPED
    assert "cycle_stopped" in alerts(caplog)
    [failed] = [r.getMessage() for r in caplog.records if "price cross-check failed" in r.getMessage()]
    assert failed.split("price cross-check failed for ")[1].split(":")[0] in held_tickers
    assert len(fake_orders(traded)) == before


# --- E6: drawdown alerts and the halved cap -----------------------------------------------
def test_drill_e6_equity_falling_through_5_and_10_percent_alerts_once_per_level_and_halves_the_cap(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    day = {d: datetime(2026, 11, d, 7, 15, tzinfo=UTC) for d in (19, 20, 23, 24, 25, 30)}
    assert job_at(tmp_path, day[19]).setup("1000") == EXIT_OK
    # the first run skips October's month end once (its closes were never verified: as prod's A6)
    assert job_at(tmp_path, day[20]).run() == EXIT_STOPPED
    assert job_at(tmp_path, day[23]).run() == EXIT_OK  # all cash: equity at the mark
    cut_cash(tmp_path, Decimal("0.06"), day[23])
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        assert job_at(tmp_path, day[24]).run() == EXIT_OK
    assert "drawdown crossed 5%" in caplog.text
    assert alerts(caplog).count("drawdown") == 1
    cut_cash(tmp_path, Decimal("0.06"), day[24])
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        assert job_at(tmp_path, day[25]).run() == EXIT_OK
    assert "drawdown crossed 10%" in caplog.text
    assert "drawdown crossed 5%" not in caplog.text  # each level alerts once
    assert alerts(caplog).count("drawdown") == 1
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        assert job_at(tmp_path, day[30]).run() == EXIT_OK  # the day-start equity for the month end
    assert alerts(caplog).count("drawdown") == 0
    assert job_at(tmp_path, RUN_DAY).run() == EXIT_OK  # November's month end, 11.6% down
    with ledger_of(tmp_path) as ledger:
        mark, equity = ledger.high_water_mark(), ledger.equity_on(RUN_DAY.date())
        month_end = max(ledger.runs(), key=lambda r: r.started_at)
        buys = [
            d for d in ledger.decisions(month_end.run_id) if d.side.value == "BUY" and d.approved_quantity
        ]
    assert mark is not None
    assert equity is not None
    assert equity.amount < Decimal("0.90") * mark.amount
    assert buys  # the month end buys from cash, its targets (14%) above the halved cap (12.5%)
    assert all(d.reason.endswith("to the position cap") for d in buys)
    assert all(
        d.approved_quantity * d.quote.to_gbp().amount <= Decimal("0.125") * equity.amount
        for d in buys
        if d.approved_quantity is not None and d.quote is not None
    )
