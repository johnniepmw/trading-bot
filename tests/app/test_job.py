"""The job's commands on fakes and a local store (Phase 2 step 2b: AC4, AC6 to AC9)."""

from __future__ import annotations

import ast
import json
import logging
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.brokers.t212_sim import Trading212Sim
from tests.ledgers import closes_ledgers  # noqa: F401 - autouse: close what tests open
from tradingbot.app.__main__ import build_flags
from tradingbot.app.cycle import CycleStopError
from tradingbot.app.daily_email import EmailError, Sender
from tradingbot.app.job import (
    EXIT_OK,
    EXIT_SKIPPED,
    EXIT_STOPPED,
    FAKE_ACCOUNT_OBJECT,
    Job,
    JobConfigError,
    build_job,
    check_prod_ready,
    wiring_from,
)
from tradingbot.app.local_store import LocalObjectStore
from tradingbot.app.remote_ledger import LEDGER_OBJECT, LOCK_OBJECT, MARK_OBJECT
from tradingbot.brokers.port import BrokerError
from tradingbot.brokers.trading212.broker import Trading212Broker
from tradingbot.brokers.trading212.client import DEMO_BASE, Trading212Client
from tradingbot.config.load import BUNDLED, load_config
from tradingbot.data.prices import DataError
from tradingbot.ledger.store import IntentState, Ledger, LedgerError

SETUP_DAY = datetime(2026, 11, 30, 7, 15, tzinfo=UTC)  # a Monday
RUN_DAY = datetime(2026, 12, 1, 7, 15, tzinfo=UTC)  # the first run after November's month end
SRC = Path(__file__).resolve().parents[2] / "src" / "tradingbot"


def env_for(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        "APP_ENV": "test",
        "LEDGER_BUCKET": "ledger",
        "LOCK_BUCKET": "locks",
        "PAUSE_BUCKET": "pause",
        "LOCAL_STORE_DIR": str(tmp_path / "store"),
        "FLAG_NEW_ORDERS": "on",
        **extra,
    }


def job_at(tmp_path: Path, when: datetime, **extra: str) -> Job:
    env = env_for(tmp_path, **extra)
    return build_job(env, build_flags(env), clock=lambda: when)


def store(tmp_path: Path) -> LocalObjectStore:
    return LocalObjectStore(tmp_path / "store", clock=lambda: RUN_DAY)


def fake_orders(tmp_path: Path) -> list[dict[str, str]]:
    s = store(tmp_path)
    info = s.info("ledger", FAKE_ACCOUNT_OBJECT)
    assert info is not None
    orders: list[dict[str, str]] = json.loads(s.read("ledger", FAKE_ACCOUNT_OBJECT, info.generation))[
        "orders"
    ]
    return orders


@pytest.fixture
def set_up(tmp_path: Path) -> Path:
    assert job_at(tmp_path, SETUP_DAY).setup("1000") == EXIT_OK
    return tmp_path


# --- wiring (AC4) ---------------------------------------------------------------------
@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"APP_ENV": "production"}, "APP_ENV"),
        ({"LEDGER_BUCKET": ""}, "LEDGER_BUCKET"),
        ({"LOCK_BUCKET": "ledger"}, "separate"),
        ({"LOCAL_STORE_DIR": ""}, "LOCAL_STORE_DIR"),
        (
            {
                "APP_ENV": "staging",
                "LEDGER_BUCKET": "p-staging-l",
                "LOCK_BUCKET": "p-staging-k",
                "PAUSE_BUCKET": "p-staging-p",
            },
            "local and test runs only",
        ),  # a directory store outside local/test
    ],
)
def test_bad_wiring_refuses_to_start(tmp_path: Path, change: dict[str, str], message: str) -> None:
    with pytest.raises(JobConfigError, match=message):
        wiring_from(env_for(tmp_path, **change))


def test_prod_refuses_unverified_instruments(tmp_path: Path) -> None:
    wiring = wiring_from(
        {
            "APP_ENV": "prod",
            "LEDGER_BUCKET": "p-prod-ledger",
            "LOCK_BUCKET": "p-prod-locks",
            "PAUSE_BUCKET": "p-prod-pause",
        }
    )
    with pytest.raises(JobConfigError, match="unverified"):
        check_prod_ready(wiring, replace(load_config(), instruments_verified=False))


def prod_job(tmp_path: Path) -> Job:
    wiring = wiring_from(
        {
            "APP_ENV": "prod",
            "LEDGER_BUCKET": "p-prod-ledger",
            "LOCK_BUCKET": "p-prod-locks",
            "PAUSE_BUCKET": "p-prod-pause",
        }
    )
    config = replace(load_config(), instruments_verified=True)
    return Job(
        wiring=wiring,
        config=config,
        store=store(tmp_path),
        flags=build_flags({"APP_ENV": "test"}),
        clock=lambda: RUN_DAY,
    )


def test_prod_with_verified_instruments_is_ready(tmp_path: Path) -> None:
    job = prod_job(tmp_path)
    check_prod_ready(job.wiring, job.config)  # no error


def test_prod_trades_the_trading_212_demo_account(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = tmp_path / "key"
    key.write_text("abc:def")
    monkeypatch.setattr("tradingbot.brokers.trading212.client.CREDENTIALS_PATH", key)
    assert isinstance(prod_job(tmp_path).broker(), Trading212Broker)


def test_prod_without_the_demo_key_cannot_build_its_broker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tradingbot.brokers.trading212.client.CREDENTIALS_PATH", tmp_path / "missing")
    with pytest.raises(BrokerError, match="unreadable"):
        prod_job(tmp_path).broker()


@pytest.fixture
def prod_sim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Trading212Sim:
    """Prod wired to the Trading 212 simulator: £800 cash and 2 VWRP at £100 (equity £1,000)."""
    sim = Trading212Sim(Decimal(800), {"VWRPl_EQ": Decimal(100)})
    sim.held["VWRPl_EQ"] = Decimal(2)
    key = tmp_path / "key"
    key.write_text("abc:def")
    monkeypatch.setattr("tradingbot.brokers.trading212.client.CREDENTIALS_PATH", key)
    monkeypatch.setattr("tradingbot.app.job.broker_transport", lambda: sim)
    monkeypatch.setattr("tradingbot.brokers.trading212.client.time.sleep", lambda _: None)
    return sim


@pytest.mark.usefixtures("prod_sim")
def test_prod_setup_seeds_the_mark_from_the_brokers_equity(tmp_path: Path) -> None:
    assert prod_job(tmp_path).setup("1000") == EXIT_OK  # equity, not the £800 cash
    s = store(tmp_path)
    mark = s.info("p-prod-locks", MARK_OBJECT)
    assert mark is not None
    assert Decimal(json.loads(s.read("p-prod-locks", MARK_OBJECT, mark.generation))["amount"]) == 1000
    assert s.info("p-prod-ledger", FAKE_ACCOUNT_OBJECT) is None  # prod never makes a fake account


@pytest.mark.usefixtures("prod_sim")
def test_prod_setup_refuses_a_figure_that_doesnt_match_the_broker(tmp_path: Path) -> None:
    assert prod_job(tmp_path).setup("800") == EXIT_STOPPED
    assert store(tmp_path).info("p-prod-ledger", LEDGER_OBJECT) is None


@pytest.mark.usefixtures("prod_sim")
def test_prod_run_without_the_demo_key_stops_with_an_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert prod_job(tmp_path).setup("1000") == EXIT_OK
    monkeypatch.setattr("tradingbot.brokers.trading212.client.CREDENTIALS_PATH", tmp_path / "missing")
    with caplog.at_level(logging.ERROR):
        assert prod_job(tmp_path).run() == EXIT_STOPPED
    assert "cycle stopped: Trading 212 key unreadable" in caplog.text


def test_prod_never_uses_the_fake_account(tmp_path: Path) -> None:
    with pytest.raises(JobConfigError, match="fake broker"):
        prod_job(tmp_path).fake_account()


def test_a_live_operator_secret_builds_nothing_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # AC8: even a valid live setting builds only the demo client (and the job says so)
    secret = tmp_path / "operator"
    secret.write_text('{"mode": "live", "capital_gbp": "500"}')
    key = tmp_path / "key"
    key.write_text("abc:def")
    monkeypatch.setattr("tradingbot.brokers.trading212.client.CREDENTIALS_PATH", key)
    built: list[Trading212Client] = []

    class Recording(Trading212Client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            built.append(self)

    monkeypatch.setattr("tradingbot.app.job.Trading212Client", Recording)
    job = replace(
        prod_job(tmp_path), config=replace(prod_job(tmp_path).config, operator_secret_path=str(secret))
    )
    with caplog.at_level(logging.ERROR):
        job.run()  # stops (no prod ledger here) after building nothing live
        job.broker()
    assert "not available in Phase 2" in caplog.text
    assert [c.base for c in built] == [DEMO_BASE]


def test_only_the_job_wires_the_trading_212_adapter() -> None:
    # demo only: the adapter's client refuses any other host (ADR-0009)
    adapter = SRC / "brokers" / "trading212"
    users = sorted(
        str(p.relative_to(SRC))
        for p in SRC.rglob("*.py")
        if adapter not in p.parents and "brokers.trading212" in p.read_text()
    )
    assert users == ["app/job.py"]


# --- setup (AC9) ----------------------------------------------------------------------
def test_setup_creates_the_ledger_and_seeds_the_mark(set_up: Path) -> None:
    s = store(set_up)
    assert s.info("ledger", LEDGER_OBJECT) is not None
    assert s.info("locks", LOCK_OBJECT) is None  # released


def test_setup_refuses_an_equity_that_doesnt_match_the_broker(tmp_path: Path) -> None:
    assert job_at(tmp_path, SETUP_DAY).setup("1200") == EXIT_STOPPED
    assert store(tmp_path).info("ledger", LEDGER_OBJECT) is None


def test_setup_refuses_a_second_time(set_up: Path) -> None:
    assert job_at(set_up, SETUP_DAY).setup("1000") == EXIT_STOPPED


def test_setup_refuses_an_amount_that_isnt_one(tmp_path: Path) -> None:
    assert job_at(tmp_path, SETUP_DAY).setup("lots") == EXIT_STOPPED


# --- run (AC4, AC7) --------------------------------------------------------------------
def test_a_run_without_a_ledger_stops(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR):
        assert job_at(tmp_path, RUN_DAY).run() == EXIT_STOPPED
    assert "ledger missing" in caplog.text


def test_a_month_end_run_sends_orders_and_saves_everything(
    set_up: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        assert job_at(set_up, RUN_DAY).run() == EXIT_OK
    sent = fake_orders(set_up)
    assert sent  # the synthetic prices put some funds in trend
    assert "run completed" in caplog.text
    assert store(set_up).info("locks", LOCK_OBJECT) is None


def test_every_order_sent_is_on_its_funds_configured_step(set_up: Path) -> None:
    # incident 2026-12-02: IGLT takes only 2 decimals; sizing must round each fund to its own step
    assert job_at(set_up, RUN_DAY).run() == EXIT_OK
    steps = {i.ticker: step for i, step in load_config(BUNDLED).universe.items()}
    sent = fake_orders(set_up)
    assert sent  # (this synthetic month end doesn't buy IGLT; the adapter tests cover it)
    assert all(Decimal(o["quantity"]) % steps[o["ticker"]] == 0 for o in sent)


def test_a_second_run_the_same_day_sends_nothing_more(set_up: Path) -> None:
    job_at(set_up, RUN_DAY).run()
    first = len(fake_orders(set_up))
    assert job_at(set_up, RUN_DAY).run() == EXIT_OK  # a new run ID per attempt
    assert len(fake_orders(set_up)) == first


def test_the_kill_switch_stops_sending(set_up: Path) -> None:
    assert job_at(set_up, RUN_DAY, FLAG_NEW_ORDERS="off").run() == EXIT_STOPPED
    assert fake_orders(set_up) == []


def test_a_held_lock_skips_the_run(set_up: Path, caplog: pytest.LogCaptureFixture) -> None:
    store(set_up).write(
        "locks", LOCK_OBJECT, b'{"execution": "x", "run_id": "y", "holder": "run"}', if_generation_match=0
    )
    with caplog.at_level(logging.WARNING):
        assert job_at(set_up, RUN_DAY).run() == EXIT_SKIPPED
    assert "run skipped" in caplog.text
    assert fake_orders(set_up) == []


def test_a_non_trading_day_does_nothing(set_up: Path) -> None:
    christmas = datetime(2026, 12, 25, 7, 15, tzinfo=UTC)
    assert job_at(set_up, christmas).run() == EXIT_OK
    assert fake_orders(set_up) == []


def test_a_date_past_the_calendar_stops_the_run(set_up: Path) -> None:
    assert job_at(set_up, datetime(2028, 1, 4, 7, 15, tzinfo=UTC)).run() == EXIT_STOPPED


def saved_ledger(tmp_path: Path) -> Ledger:
    s = store(tmp_path)
    info = s.info("ledger", LEDGER_OBJECT)
    assert info is not None
    path = tmp_path / "check.sqlite"
    path.write_bytes(s.read("ledger", LEDGER_OBJECT, info.generation))
    return Ledger.open(path)


def test_a_run_stores_the_closes_of_every_fund_and_the_benchmark(set_up: Path) -> None:
    job_at(set_up, RUN_DAY).run()
    ledger = saved_ledger(set_up)
    [levels] = ledger.levels().values()
    ledger.close()
    tickers = {r.instrument.ticker for r in levels}
    assert tickers == {i.ticker for i in load_config().universe} | {"SSAC"}


class Crash(BaseException):
    """The process dies mid-send."""


def test_drill_a_crash_mid_send_then_a_fresh_run_sends_nothing_twice(
    set_up: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tradingbot.app.remote_ledger import RemoteLedger  # noqa: PLC0415 - patched below

    original = RemoteLedger.checkpoint
    calls = 0

    def crash_after_the_first_send(self: RemoteLedger) -> None:
        nonlocal calls
        calls += 1
        if calls == 3:  # after reconcile, before order 1, then here: order 1 sent, not yet saved
            raise Crash
        original(self)

    monkeypatch.setattr(RemoteLedger, "checkpoint", crash_after_the_first_send)
    with pytest.raises(Crash):
        job_at(set_up, RUN_DAY).run()
    monkeypatch.setattr(RemoteLedger, "checkpoint", original)
    assert len(fake_orders(set_up)) == 1  # order 1 reached the broker; the remote ledger says intended

    first_order = fake_orders(set_up)[0]["id"]

    assert job_at(set_up, RUN_DAY).run() == EXIT_OK  # a fresh run with a new run ID
    tickers = [o["ticker"] for o in fake_orders(set_up)]
    assert len(tickers) > 1  # the rest of the month end was sent
    assert len(tickers) == len(set(tickers))  # and nothing twice
    ledger = saved_ledger(set_up)
    [matched] = [i for i in ledger.settled() if i.broker_order_id == first_order]
    assert matched.state is IntentState.FILLED  # reconcile linked the saved intent to its broker order
    # (a real crash would also leave the lock held until `ops unlock`; `release` runs here)


# --- dry run (AC6) ----------------------------------------------------------------------
def test_a_dry_run_reports_and_touches_nothing(set_up: Path, caplog: pytest.LogCaptureFixture) -> None:
    before = {p: p.read_bytes() for p in (set_up / "store").rglob("*") if p.is_file()}
    with caplog.at_level(logging.INFO):
        assert job_at(set_up, RUN_DAY).dry_run() == EXIT_OK
    after = {p: p.read_bytes() for p in (set_up / "store").rglob("*") if p.is_file()}
    assert after == before  # no upload, no lock, nothing rewritten
    assert fake_orders(set_up) == []
    assert "order(s) would be sent" in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_a_dry_run_that_stops_exits_non_zero_without_cycle_stopped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        assert job_at(tmp_path, RUN_DAY).dry_run() == EXIT_STOPPED  # no ledger
    assert "dry run stopped" in caplog.text
    assert "cycle stopped" not in caplog.text


# --- the deploy pipeline's check (ADR-0019) -----------------------------------------
def test_a_deploy_check_passes_before_prod_has_a_ledger(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    job = job_at(tmp_path, RUN_DAY)
    job.fake_account().save(job.fake_account().load(new=True))  # a broker, but no ledger yet
    with caplog.at_level(logging.INFO):
        assert job.dry_run(deploy_check=True) == EXIT_OK
    assert "ledger missing" in caplog.text
    assert "a business stop, not a fault in this image" in caplog.text


@pytest.mark.parametrize(
    "stop",
    [CycleStopError("signal-day close missing"), DataError("EODHD answered 503")],
    ids=["cycle", "data"],
)
def test_a_deploy_check_passes_when_the_cycle_stops_for_the_world(
    set_up: Path, monkeypatch: pytest.MonkeyPatch, stop: Exception
) -> None:
    def stopped(*_: object, **__: object) -> None:
        raise stop

    monkeypatch.setattr("tradingbot.app.cycle._decide", stopped)
    assert job_at(set_up, RUN_DAY).dry_run(deploy_check=True) == EXIT_OK
    assert job_at(set_up, RUN_DAY).dry_run() == EXIT_STOPPED  # an owner's own dry run still says so


def test_a_deploy_check_fails_on_a_ledger_invariant_error(
    set_up: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def invariant(*_: object, **__: object) -> None:
        raise LedgerError("equity is in GBP")

    monkeypatch.setattr("tradingbot.app.cycle._decide", invariant)
    assert job_at(set_up, RUN_DAY).dry_run(deploy_check=True) == EXIT_STOPPED


def test_a_deploy_check_fails_on_a_wiring_value_error(set_up: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object, **__: object) -> None:
        raise ValueError("day is out of range for month")

    monkeypatch.setattr("tradingbot.app.calendar.TradingCalendar.signal_day", broken)
    assert job_at(set_up, RUN_DAY).dry_run(deploy_check=True) == EXIT_STOPPED


def test_a_deploy_check_fails_on_a_ledger_that_wont_open(set_up: Path) -> None:
    s = store(set_up)
    info = s.info("ledger", LEDGER_OBJECT)
    assert info is not None
    s.write("ledger", LEDGER_OBJECT, b"not sqlite", if_generation_match=info.generation)
    assert job_at(set_up, RUN_DAY).dry_run(deploy_check=True) == EXIT_STOPPED


def test_a_deploy_check_fails_on_a_bug(set_up: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def bug(*_: object, **__: object) -> None:
        raise TypeError("unsupported operand")

    monkeypatch.setattr("tradingbot.app.cycle._decide", bug)
    assert job_at(set_up, RUN_DAY).dry_run(deploy_check=True) == EXIT_STOPPED


def test_a_deploy_check_fails_on_an_unexpected_error_outside_the_cycle(
    set_up: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def bug(*_: object, **__: object) -> None:
        raise KeyError("x")

    monkeypatch.setattr("tradingbot.app.job.dry_run_cycle", bug)
    assert job_at(set_up, RUN_DAY).dry_run(deploy_check=True) == EXIT_STOPPED


def test_a_dry_run_ignores_a_held_lock(set_up: Path) -> None:
    store(set_up).write("locks", LOCK_OBJECT, b"{}", if_generation_match=0)
    assert job_at(set_up, RUN_DAY).dry_run() == EXIT_OK


@pytest.mark.parametrize(
    ("path", "name"), [("cycle.py", "dry_run_cycle"), ("cycle.py", "_decide"), ("job.py", "dry_run")]
)
def test_the_dry_run_path_cant_reach_sending(path: str, name: str) -> None:
    # type-level: dry_run_cycle and _decide take a BrokerReader, which has no `place` (mypy);
    # and none of these functions mentions execute, place, run_cycle or checkpoint
    tree = ast.parse((SRC / "app" / path).read_text())
    [func] = [f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name == name]
    used = {n.id for n in ast.walk(func) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(func) if isinstance(n, ast.Attribute)
    }
    assert not used & {"execute", "place", "run_cycle", "checkpoint"}


# --- the fakes the job runs on --------------------------------------------------------
def test_the_fake_account_survives_a_round_trip() -> None:
    from tradingbot.brokers.fake.broker import FakeBroker  # noqa: PLC0415
    from tradingbot.domain.approval import ApprovedOrder  # noqa: PLC0415
    from tradingbot.domain.market import Instrument, Order, Side  # noqa: PLC0415
    from tradingbot.domain.money import Currency, Money  # noqa: PLC0415

    vwrp = Instrument("VWRP", Currency.GBP)
    quotes = {vwrp: Money(Decimal(100), Currency.GBP)}
    broker = FakeBroker(Money(Decimal(1000), Currency.GBP), quotes)
    broker.now = lambda: RUN_DAY
    broker.place(ApprovedOrder(Order(vwrp, Side.BUY, Decimal("2.5"))))
    again = FakeBroker.load(json.loads(json.dumps(broker.dump())), quotes)
    assert (again.account(), again.positions(), again.recent_orders()) == (
        broker.account(),
        broker.positions(),
        broker.recent_orders(),
    )


def test_synthetic_prices_pass_the_history_checks() -> None:
    from datetime import date  # noqa: PLC0415

    from tradingbot.data.prices import validate_history  # noqa: PLC0415
    from tradingbot.data.synthetic import SyntheticHistory  # noqa: PLC0415

    history = SyntheticHistory()
    universe = load_config().universe
    checked = [
        validate_history(i, history.daily_bars(i, date(2025, 1, 1), date(2026, 11, 30))) for i in universe
    ]
    assert all(len(bars) > 400 for bars in checked)


def test_the_local_store_keeps_generations_and_versions(tmp_path: Path) -> None:
    from tradingbot.app.storage import PreconditionFailedError  # noqa: PLC0415

    s = store(tmp_path)
    first = s.write("b", "o", b"one", if_generation_match=0)
    with pytest.raises(PreconditionFailedError):
        s.write("b", "o", b"two", if_generation_match=0)
    second = s.write("b", "o", b"two", if_generation_match=first.generation)
    s.delete("b", "o", if_generation_match=second.generation)
    assert s.info("b", "o") is None
    assert s.has_any_version("b", "o")
    assert s.read("b", "o", first.generation) == b"one"


def test_a_dry_run_reports_account_vetoes_without_alerting(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert job_at(tmp_path, RUN_DAY).setup("1000") == EXIT_OK  # seeded today: no day-start equity yet
    with caplog.at_level(logging.WARNING):
        job_at(tmp_path, RUN_DAY).dry_run()
    assert "no day-start equity" in caplog.text  # a run would alert on this
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


class BrokenStore(LocalObjectStore):
    """A bucket the job's identity can't use (HTTP 403)."""

    def info(self, bucket: str, name: str) -> None:  # type: ignore[override]
        from tradingbot.app.storage import StorageError  # noqa: PLC0415

        raise StorageError(f"info {name}: HTTP 403")


def broken_job(tmp_path: Path, when: datetime) -> Job:
    return replace(job_at(tmp_path, when), store=BrokenStore(tmp_path / "store"))


def test_a_storage_failure_stops_the_run_with_an_alert(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR):
        assert broken_job(tmp_path, RUN_DAY).run() == EXIT_STOPPED
    assert any(
        r.getMessage().startswith("cycle stopped: ") and "403" in r.getMessage() for r in caplog.records
    )


def test_a_storage_failure_stops_setup_with_an_alert(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR):
        assert broken_job(tmp_path, SETUP_DAY).setup("1000") == EXIT_STOPPED
    assert "setup refused" in caplog.text


def test_a_storage_failure_stops_a_dry_run_with_its_own_line(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        assert broken_job(tmp_path, RUN_DAY).dry_run() == EXIT_STOPPED
    assert "dry run stopped" in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.parametrize("equity", ["NaN", "Infinity", "-5"])
def test_setup_refuses_an_equity_that_isnt_a_positive_amount(tmp_path: Path, equity: str) -> None:
    assert job_at(tmp_path, SETUP_DAY).setup(equity) == EXIT_STOPPED
    assert store(tmp_path).info("ledger", LEDGER_OBJECT) is None


# --- hardening from the security review ------------------------------------------------
@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"APP_ENV": "staging", "LOCAL_STORE_DIR": "", "LEDGER_BUCKET": "p-prod-ledger"}, "staging"),
        (
            {
                "APP_ENV": "staging",
                "LOCAL_STORE_DIR": "",
                "LOCK_BUCKET": "p-prod-locks",
                "LEDGER_BUCKET": "p-staging-l",
            },
            "staging",
        ),
        ({"CLOUD_RUN_JOB": "trading-bot-prod"}, "Cloud Run"),  # a directory store on Cloud Run
    ],
)
def test_wiring_binds_buckets_and_stores_to_the_environment(
    tmp_path: Path, change: dict[str, str], message: str
) -> None:
    with pytest.raises(JobConfigError, match=message):
        wiring_from(env_for(tmp_path, **change))


def test_staging_buckets_named_for_staging_are_accepted(tmp_path: Path) -> None:
    env = env_for(
        tmp_path,
        APP_ENV="staging",
        LOCAL_STORE_DIR="",
        LEDGER_BUCKET="p-staging-ledger",
        LOCK_BUCKET="p-staging-locks",
        PAUSE_BUCKET="p-staging-pause",
    )
    assert wiring_from(env).app_env == "staging"


def test_prod_prices_come_from_eodhd_with_the_mounted_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tradingbot.app import eodhd  # noqa: PLC0415

    key = tmp_path / "key"
    key.write_text("abc")
    monkeypatch.setattr(eodhd, "KEY_PATH", key)
    job = job_at(tmp_path, RUN_DAY)
    prod = replace(job, wiring=replace(job.wiring, app_env="prod"))
    assert isinstance(prod.history(), eodhd.EodhdHistory)


def test_fakes_are_never_built_for_prod(tmp_path: Path) -> None:
    job = job_at(tmp_path, RUN_DAY)
    prod = replace(job, wiring=replace(job.wiring, app_env="prod"))
    with pytest.raises(JobConfigError, match="fake"):
        prod.fake_account()
    with pytest.raises(DataError, match="EODHD key"):  # prod reads EODHD, never synthetic prices
        prod.history()


def test_a_run_refuses_a_missing_fake_account(set_up: Path, caplog: pytest.LogCaptureFixture) -> None:
    store(set_up).delete(
        "ledger",
        FAKE_ACCOUNT_OBJECT,
        if_generation_match=store(set_up).info("ledger", FAKE_ACCOUNT_OBJECT).generation,
    )  # type: ignore[union-attr]
    with caplog.at_level(logging.ERROR):
        assert job_at(set_up, RUN_DAY).run() == EXIT_STOPPED
    assert "fake account missing" in caplog.text


def test_the_dry_runs_broker_has_no_place_at_run_time() -> None:
    from tradingbot.brokers.fake.broker import FakeBroker  # noqa: PLC0415
    from tradingbot.brokers.port import read_only  # noqa: PLC0415
    from tradingbot.domain.money import Currency, Money  # noqa: PLC0415

    reader = read_only(FakeBroker(Money(Decimal(1000), Currency.GBP), {}))
    assert not hasattr(reader, "place")
    assert reader.account().cash == Money(Decimal(1000), Currency.GBP)


def test_a_calendar_about_to_run_out_warns_on_mondays(set_up: Path, caplog: pytest.LogCaptureFixture) -> None:
    monday = datetime(2027, 11, 15, 7, 15, tzinfo=UTC)  # 46 days before the calendar ends
    with caplog.at_level(logging.WARNING):
        job_at(set_up, monday).run()
    [line] = [r for r in caplog.records if getattr(r, "alert", None) == "calendar_ending"]
    assert "2027-12-31" in line.getMessage()


def test_the_calendar_warning_is_weekly_not_daily(set_up: Path, caplog: pytest.LogCaptureFixture) -> None:
    tuesday = datetime(2027, 11, 16, 7, 15, tzinfo=UTC)
    with caplog.at_level(logging.WARNING):
        job_at(set_up, tuesday).run()
    assert not [r for r in caplog.records if getattr(r, "alert", None) == "calendar_ending"]


def test_no_calendar_warning_while_far_from_the_end(set_up: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        job_at(set_up, datetime(2026, 11, 30, 7, 15, tzinfo=UTC)).run()  # a Monday, 13 months out
    assert not [r for r in caplog.records if getattr(r, "alert", None) == "calendar_ending"]


@pytest.mark.parametrize("app_env", ["staging", "prod"])
def test_a_fake_clock_is_refused_outside_local_and_test(app_env: str) -> None:
    env = {
        "APP_ENV": app_env,
        "LEDGER_BUCKET": f"p-ledger-{app_env}",
        "LOCK_BUCKET": f"p-locks-{app_env}",
        "PAUSE_BUCKET": f"p-pause-{app_env}",
        "FAKE_NOW": "2026-12-01T07:15:00+00:00",
    }
    with pytest.raises(JobConfigError, match="FAKE_NOW"):
        wiring_from(env)


def test_a_fake_clock_drives_a_local_run(tmp_path: Path) -> None:
    env = env_for(tmp_path, FAKE_NOW="2026-12-01T07:15:00+00:00")
    assert build_job(env, build_flags(env)).clock() == RUN_DAY


@pytest.mark.parametrize("value", ["tomorrow", "2026-12-01T07:15:00"])  # unreadable, or not UTC
def test_a_bad_fake_clock_is_refused(tmp_path: Path, value: str) -> None:
    with pytest.raises(JobConfigError, match="FAKE_NOW"):
        wiring_from(env_for(tmp_path, FAKE_NOW=value))


# --- staging-only reset (tech debt) ---------------------------------------------------------
def test_a_reset_starts_staging_afresh(set_up: Path, caplog: pytest.LogCaptureFixture) -> None:
    job_at(set_up, RUN_DAY).run()
    assert fake_orders(set_up)  # some fake trading happened
    with caplog.at_level(logging.WARNING):
        assert job_at(set_up, RUN_DAY).setup("1000", reset=True) == EXIT_OK
    assert fake_orders(set_up) == []  # a fresh fake account
    assert [getattr(r, "alert", None) for r in caplog.records if "reset" in r.getMessage()] == [
        "ledger_reset"
    ]
    ledger = saved_ledger(set_up)
    assert (ledger.open_intents(), ledger.settled()) == ([], [])  # a fresh ledger


def test_a_reset_ledger_runs_normally(set_up: Path) -> None:
    job_at(set_up, RUN_DAY).run()
    job_at(set_up, RUN_DAY).setup("1000", reset=True)
    assert (
        job_at(set_up, RUN_DAY).run() == EXIT_OK
    )  # the reset ledger runs (buys vetoed: no day-start equity yet)


def test_without_reset_a_second_setup_is_still_refused(set_up: Path) -> None:
    assert job_at(set_up, RUN_DAY).setup("1000") == EXIT_STOPPED


def test_prod_refuses_a_reset(tmp_path: Path) -> None:
    job = job_at(tmp_path, RUN_DAY)
    prod = replace(job, wiring=replace(job.wiring, app_env="prod"))
    with pytest.raises(JobConfigError, match="reset"):
        prod.setup("1000", reset=True)


def test_a_reset_needs_the_lock(set_up: Path) -> None:
    store(set_up).write(
        "locks", LOCK_OBJECT, b'{"execution": "x", "run_id": "y", "holder": "run"}', if_generation_match=0
    )
    assert job_at(set_up, RUN_DAY).setup("1000", reset=True) == EXIT_STOPPED
    assert store(set_up).info("ledger", LEDGER_OBJECT) is not None  # nothing cleared


def test_a_reset_with_nothing_to_clear_is_a_plain_setup(tmp_path: Path) -> None:
    assert job_at(tmp_path, SETUP_DAY).setup("1000", reset=True) == EXIT_OK


# --- the daily email (monitoring step 5) ---------------------------------------------
@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr("tradingbot.app.job.read_sender", lambda: Sender("bot@example.com", "pw"))
    monkeypatch.setattr(
        "tradingbot.app.job.send", lambda sender, to, subject, body: sent.append((to, subject, body))
    )
    return sent


EMAIL = {"FLAG_DAILY_EMAIL": "on", "EMAIL_TO": "owner@example.com"}


def test_a_run_emails_the_glance_when_the_flag_is_on(
    set_up: Path, outbox: list[tuple[str, str, str]]
) -> None:
    assert job_at(set_up, RUN_DAY, **EMAIL).run() == EXIT_OK
    ((to, subject, body),) = outbox
    assert to == "owner@example.com"
    assert subject.startswith("Trading bot (test) ")
    lines = body.split("\n\n")[0].splitlines()
    assert len(lines) == 7
    assert lines[0].startswith("[OK]   Run: completed")
    assert lines[3].endswith("on £1,000.00")  # since setup, from the seeded mark


def test_no_email_while_the_flag_is_off(set_up: Path, outbox: list[tuple[str, str, str]]) -> None:
    assert job_at(set_up, RUN_DAY, EMAIL_TO="owner@example.com").run() == EXIT_OK
    assert outbox == []


def test_a_stopped_run_still_emails_with_a_stop_line(
    set_up: Path, outbox: list[tuple[str, str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def stop(*_: object, **__: object) -> None:
        raise CycleStopError("not reconciled: test")

    monkeypatch.setattr("tradingbot.app.cycle._decide", stop)
    assert job_at(set_up, RUN_DAY, **EMAIL).run() == EXIT_STOPPED
    ((_, subject, body),) = outbox
    assert subject.endswith(": ACTION")
    assert "[STOP] Run: STOPPED" in body and "not reconciled: test" in body


def test_a_failed_email_never_changes_the_run(
    set_up: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(*_: object) -> None:
        raise EmailError("sending failed (SMTPAuthenticationError)")

    monkeypatch.setattr("tradingbot.app.job.read_sender", lambda: Sender("bot@example.com", "pw"))
    monkeypatch.setattr("tradingbot.app.job.send", refuse)
    with caplog.at_level(logging.WARNING):
        assert job_at(set_up, RUN_DAY, **EMAIL).run() == EXIT_OK
    (record,) = [r for r in caplog.records if r.getMessage().startswith("daily email not sent")]
    assert getattr(record, "alert", None) == "email_failed"


def test_no_recipient_is_an_email_failure_not_a_run_failure(
    set_up: Path, outbox: list[tuple[str, str, str]], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        assert job_at(set_up, RUN_DAY, FLAG_DAILY_EMAIL="on").run() == EXIT_OK
    assert outbox == []
    assert "daily email not sent: EmailError: EMAIL_TO is not set" in caplog.text


def test_dry_runs_and_setup_send_no_email(tmp_path: Path, outbox: list[tuple[str, str, str]]) -> None:
    assert job_at(tmp_path, SETUP_DAY, **EMAIL).setup("1000") == EXIT_OK
    assert job_at(tmp_path, RUN_DAY, **EMAIL).dry_run() in (EXIT_OK, EXIT_STOPPED)
    assert outbox == []


def test_a_failed_email_keeps_a_stopped_run_stopped(set_up: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def stop(*_: object, **__: object) -> None:
        raise CycleStopError("not reconciled: test")

    def refuse(*_: object) -> None:
        raise EmailError("sending failed (TimeoutError)")

    monkeypatch.setattr("tradingbot.app.cycle._decide", stop)
    monkeypatch.setattr("tradingbot.app.job.read_sender", lambda: Sender("bot@example.com", "pw"))
    monkeypatch.setattr("tradingbot.app.job.send", refuse)
    assert job_at(set_up, RUN_DAY, **EMAIL).run() == EXIT_STOPPED


def test_an_error_gathering_the_glance_never_changes_the_run(
    set_up: Path,
    outbox: list[tuple[str, str, str]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise LedgerError("unexpected")

    monkeypatch.setattr("tradingbot.app.job.glance_input", broken)
    with caplog.at_level(logging.WARNING):
        assert job_at(set_up, RUN_DAY, **EMAIL).run() == EXIT_OK
    assert outbox == []
    assert "daily email not sent: LedgerError: unexpected" in caplog.text


def test_a_broker_that_cant_be_built_still_emails_a_stop(
    set_up: Path, outbox: list[tuple[str, str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_broker(self: object) -> None:
        raise BrokerError("Trading 212 key unreadable (FileNotFoundError)")

    monkeypatch.setattr(Job, "broker", no_broker)
    assert job_at(set_up, RUN_DAY, **EMAIL).run() == EXIT_STOPPED
    ((_, subject, body),) = outbox
    assert subject.endswith(": ACTION")
    assert "broker unavailable: Trading 212 key unreadable" in body


def test_the_email_goes_out_after_the_lock_is_released(set_up: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lock_at_send: list[object] = []
    monkeypatch.setattr("tradingbot.app.job.read_sender", lambda: Sender("bot@example.com", "pw"))
    monkeypatch.setattr(
        "tradingbot.app.job.send", lambda *_: lock_at_send.append(store(set_up).info("locks", LOCK_OBJECT))
    )
    assert job_at(set_up, RUN_DAY, **EMAIL).run() == EXIT_OK
    assert lock_at_send == [None]  # a slow mail server can never leave the lock stale
