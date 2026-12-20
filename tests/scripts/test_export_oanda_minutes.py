"""Offline tests for scripts/export_oanda_minutes.py: a fake OANDA, no network, no real token."""

from __future__ import annotations

import gzip
import hashlib
import http.client
import importlib.util
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "export_oanda_minutes", ROOT / "scripts" / "export_oanda_minutes.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


ex = load()
TOKEN = "0123abcd-not-a-real-token"  # noqa: S105 - a fake for the tests
HEADERS = ex.read_token(lambda _label: TOKEN)
TODAY = date(2023, 1, 5)
LATER = date(2020, 2, 1)  # "today" for cache tests: the days below are settled


def candle(t: datetime, bid: str = "1.10000", ask: str = "1.10002", **changes: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "complete": True,
        "volume": 7,
        "time": t.strftime("%Y-%m-%dT%H:%M:%S.000000000Z"),
        "bid": {"o": bid, "h": bid, "l": bid, "c": bid},
        "ask": {"o": ask, "h": ask, "l": ask, "c": ask},
    }
    raw.update(changes)
    return raw


def response(candles: list[dict[str, Any]]) -> bytes:
    return json.dumps({"instrument": "EUR_USD", "granularity": "M1", "candles": candles}).encode()


class FakeOanda:
    """Three minutes from each weekday's midnight, none at weekends, unless `days` says otherwise."""

    def __init__(self, days: dict[date, bytes] | None = None) -> None:
        self.days = days or {}
        self.urls: list[str] = []
        self.headers: list[Mapping[str, str]] = []

    def __call__(self, url: str, headers: Mapping[str, str]) -> bytes:
        self.urls.append(url)
        self.headers.append(headers)
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        start = datetime.fromisoformat(query["from"].replace("Z", "+00:00"))
        if "count" in query:
            return response([candle(start)])
        if start.date() in self.days:
            return self.days[start.date()]
        if start.weekday() >= 5:
            return response([])
        return response([candle(start + timedelta(minutes=i)) for i in range(3)])


def no_sleep(_: float) -> None:
    pass


@pytest.fixture
def short_history(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "FROM", date(2022, 12, 29))  # Thursday 29 Dec 2022 to Wednesday 4 Jan 2023


def run(tmp_path: Path, oanda: FakeOanda | None = None, **kwargs: Any) -> dict[str, Any]:
    manifest: dict[str, Any] = ex.export(
        tmp_path / "eurusd",
        tmp_path / "cache",
        HEADERS,
        oanda or FakeOanda(),
        TODAY,
        sleep=no_sleep,
        **kwargs,
    )
    return manifest


def at(day: date, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(minutes=minute)


THURSDAY = date(2020, 1, 2)


# --- the token --------------------------------------------------------------------------------
def test_the_token_is_asked_for_hidden_and_sent_as_a_bearer_header() -> None:
    asked: list[str] = []

    def prompt(label: str) -> str:
        asked.append(label)
        return f"  {TOKEN}\n"

    assert ex.read_token(prompt)["Authorization"] == f"Bearer {TOKEN}"
    assert asked == ["OANDA practice API token (hidden): "]


@pytest.mark.parametrize("answer", ["", "   ", "two words", "bad\x00token", "\u201ctoken\u201d"])
def test_a_missing_or_malformed_token_is_refused_without_showing_it(answer: str) -> None:
    with pytest.raises(ex.ExportError, match="missing or malformed") as raised:
        ex.read_token(lambda _label: answer)
    assert answer.strip() == "" or answer not in str(raised.value)


@pytest.mark.usefixtures("short_history")
def test_the_token_travels_in_a_header_never_in_the_url(tmp_path: Path) -> None:
    oanda = FakeOanda()
    run(tmp_path, oanda)
    assert oanda.urls and all(TOKEN not in u for u in oanda.urls) and all(h == HEADERS for h in oanda.headers)


@pytest.mark.usefixtures("short_history")
def test_the_token_is_never_written(tmp_path: Path) -> None:
    run(tmp_path)
    written = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert written and not [
        p for p in written if TOKEN.encode() in p.read_bytes() or TOKEN.encode() in gzip_or_raw(p)
    ]


def gzip_or_raw(path: Path) -> bytes:
    body = path.read_bytes()
    return gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(ex.day_url(THURSDAY), code, "error", {}, None)  # type: ignore[arg-type]


def test_the_request_carries_the_token_in_its_authorization_header(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[urllib.request.Request] = []

    class Empty:
        def __enter__(self) -> Empty:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def read(self, _limit: int) -> bytes:
            return response([])

    def capture(request: urllib.request.Request, **_: object) -> Empty:
        sent.append(request)
        return Empty()

    monkeypatch.setattr(ex._URLOPENER, "open", capture)
    ex.default_opener(ex.day_url(THURSDAY), HEADERS)
    (request,) = sent
    assert request.get_header("Authorization") == f"Bearer {TOKEN}" and TOKEN not in request.full_url


def test_the_default_prompt_is_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex.getpass, "getpass", lambda _label: TOKEN)
    assert ex.read_token() == HEADERS


def test_an_auth_failure_does_not_show_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object, **__: object) -> bytes:
        raise http_error(401)

    monkeypatch.setattr(ex._URLOPENER, "open", refuse)
    with pytest.raises(ex.ExportError, match="refused the token") as raised:
        ex.default_opener(ex.day_url(THURSDAY), HEADERS)
    assert TOKEN not in str(raised.value) and not isinstance(raised.value, ex.TransientError)


@pytest.mark.parametrize(
    "url",
    [
        "http://api-fxpractice.oanda.com/v3/instruments/EUR_USD/candles",
        "https://api-fxpractice.oanda.com/v3/accounts",  # account endpoints: never
        "https://api-fxpractice.oanda.com:8443/v3/instruments/EUR_USD/candles",
        "https://api-fxtrade.oanda.com/v3/x",  # the live host: never
        "https://evil.example/x",
    ],
)
def test_only_https_on_the_practice_host_is_fetched(url: str) -> None:
    with pytest.raises(ex.ExportError, match="refusing"):
        ex.check_url(url)


# --- the requests -------------------------------------------------------------------------------
def test_each_day_is_one_request_for_bid_and_ask_minutes() -> None:
    url = urllib.parse.urlparse(ex.day_url(THURSDAY))
    assert (url.scheme, url.hostname, url.path) == (
        "https",
        "api-fxpractice.oanda.com",
        "/v3/instruments/EUR_USD/candles",
    )
    assert dict(urllib.parse.parse_qsl(url.query)) == {
        "price": "BA",
        "granularity": "M1",
        "from": "2020-01-02T00:00:00Z",
        "to": "2020-01-03T00:00:00Z",
    }


def test_a_candle_at_the_next_midnight_is_left_to_the_next_day() -> None:
    body = response([candle(at(THURSDAY, 1439)), candle(at(THURSDAY, 1440))])
    assert [c.t for c in ex.day_candles(THURSDAY, body)] == [at(THURSDAY, 1439)]


def test_candles_parse_as_points_for_bid_and_ask() -> None:
    raw = candle(at(THURSDAY, 5), volume=12)
    raw["bid"] = {"o": "1.12000", "h": "1.12020", "l": "1.11990", "c": "1.12010"}
    (c,) = ex.day_candles(THURSDAY, response([raw]))
    assert (c.t, c.bid, c.ask, c.volume) == (
        at(THURSDAY, 5),
        (112_000, 112_020, 111_990, 112_010),
        (110_002,) * 4,
        12,
    )


def bad(**changes: Any) -> bytes:
    return response([{**candle(at(THURSDAY)), **changes}])


@pytest.mark.parametrize(
    ("body", "match"),
    [
        (b"<html>busy</html>", "unexpected OANDA response"),
        (json.dumps({"instrument": "GBP_USD", "granularity": "M1", "candles": []}).encode(), "not EUR_USD"),
        (json.dumps({"instrument": "EUR_USD", "granularity": "M5", "candles": []}).encode(), "not EUR_USD"),
        (bad(complete=False), "incomplete"),
        (bad(time="2020-01-02T00:00:30.000000000Z"), "not on a minute"),
        (bad(time="2020-01-02T00:00:00.500000000Z"), "not on a minute"),
        (bad(time="2020-01-02T00:00:00+01:00"), "not in UTC"),
        (bad(time="2020-01-02T00:00:00,5Z"), "not on a minute"),
        (
            bad(bid={"o": "1.1000000000000000000000000000001", "h": "1.1", "l": "1.1", "c": "1.1"}),
            "short string",
        ),
        (bad(bid={"o": "1E+999999", "h": "1.1", "l": "1.1", "c": "1.1"}), "unexpected OANDA response"),
        (bad(time="2020-01-01T23:59:00.000000000Z"), "before the day"),
        (bad(bid={"o": "0.10000", "h": "0.10000", "l": "0.10000", "c": "0.10000"}), "outside"),
        (bad(bid={"o": "1.100001", "h": "1.1", "l": "1.1", "c": "1.1"}), "whole 0.00001s"),
        (bad(bid={"o": 1.1, "h": "1.1", "l": "1.1", "c": "1.1"}), "isn't a short string"),
        (bad(bid={"o": "NaN", "h": "1.1", "l": "1.1", "c": "1.1"}), "whole 0.00001s"),
        (bad(bid={"o": "1.10010", "h": "1.10000", "l": "1.09990", "c": "1.10000"}), "low-high"),
        (bad(ask={"o": "1.10000", "h": "1.10010", "l": "1.10005", "c": "1.10010"}), "low-high"),
        (bad(volume=-1), "negative volume"),
        (bad(volume=7.9), "whole number"),
        (bad(volume=True), "whole number"),
        (bad(volume="7"), "whole number"),
        (b'{"instrument": "EUR_USD", "granularity": "M1", "candles": [{"volume": 1e999}]}', "unexpected"),
        (b"[" * 100_000, "unexpected OANDA response"),
        (bad(bid=None), "unexpected OANDA response"),
        (response([candle(at(THURSDAY, 1)), candle(at(THURSDAY, 1))]), "out of order"),
        (response([candle(at(THURSDAY, 2)), candle(at(THURSDAY, 1))]), "out of order"),
    ],
)
def test_unusable_responses_refuse_the_export(body: bytes, match: str) -> None:
    with pytest.raises(ex.ExportError, match=match):
        ex.day_candles(THURSDAY, body)


@pytest.mark.parametrize("code", [429, 500, 503])
def test_server_errors_and_rate_limits_are_transient(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    def fail(*_: object, **__: object) -> bytes:
        raise http_error(code)

    monkeypatch.setattr(ex._URLOPENER, "open", fail)
    with pytest.raises(ex.TransientError):
        ex.default_opener(ex.day_url(THURSDAY), HEADERS)


def test_a_bad_request_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object, **__: object) -> bytes:
        raise http_error(400)

    monkeypatch.setattr(ex._URLOPENER, "open", fail)
    with pytest.raises(ex.ExportError, match="HTTP 400") as raised:
        ex.default_opener(ex.day_url(THURSDAY), HEADERS)
    assert not isinstance(raised.value, ex.TransientError)


def test_a_dropped_connection_is_transient_and_shows_no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    def drop(*_: object, **__: object) -> bytes:
        raise http.client.IncompleteRead(b"")

    monkeypatch.setattr(ex._URLOPENER, "open", drop)
    with pytest.raises(ex.TransientError, match="IncompleteRead") as raised:
        ex.default_opener(ex.day_url(THURSDAY), HEADERS)
    assert TOKEN not in str(raised.value)


def test_an_oversized_response_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    class Big:
        def __enter__(self) -> Big:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def read(self, limit: int) -> bytes:
            return b"x" * limit

    monkeypatch.setattr(ex._URLOPENER, "open", lambda *_, **__: Big())
    with pytest.raises(ex.ExportError, match="over"):
        ex.default_opener(ex.day_url(THURSDAY), HEADERS)


def test_transient_failures_are_retried_then_given_up(tmp_path: Path) -> None:
    waits: list[float] = []

    def failing(url: str, headers: Mapping[str, str]) -> bytes:
        raise ex.TransientError("OANDA answered HTTP 503")

    with pytest.raises(ex.TransientError, match="503"):
        ex.fetch_day(THURSDAY, HEADERS, failing, tmp_path, LATER, waits.append)
    assert waits == [10.0, 20.0, 30.0, 40.0] and list(tmp_path.iterdir()) == []


def test_a_flaky_request_succeeds_on_retry(tmp_path: Path) -> None:
    calls: list[str] = []
    oanda = FakeOanda()

    def flaky(url: str, headers: Mapping[str, str]) -> bytes:
        calls.append(url)
        if len(calls) == 1:
            raise ex.TransientError("OANDA answered HTTP 429")
        return oanda(url, headers)

    assert len(ex.fetch_day(THURSDAY, HEADERS, flaky, tmp_path, LATER, no_sleep)) == 3


# --- the cache -----------------------------------------------------------------------------------
def test_a_cached_day_is_not_fetched_again(tmp_path: Path) -> None:
    oanda = FakeOanda()
    first = ex.fetch_day(THURSDAY, HEADERS, oanda, tmp_path, LATER, no_sleep)
    again = ex.fetch_day(THURSDAY, HEADERS, oanda, tmp_path, LATER, no_sleep)
    assert len(oanda.urls) == 1 and first == again
    assert [p.name for p in tmp_path.iterdir()] == ["2020-01-02.json.gz"]


def test_a_weekday_without_minutes_is_asked_for_again(tmp_path: Path) -> None:
    ex.fetch_day(THURSDAY, HEADERS, FakeOanda({THURSDAY: response([])}), tmp_path, LATER, no_sleep)
    assert list(tmp_path.iterdir()) == []


def test_a_closed_day_without_minutes_is_cached(tmp_path: Path) -> None:
    ex.fetch_day(date(2020, 1, 4), HEADERS, FakeOanda(), tmp_path, LATER, no_sleep)
    assert [p.name for p in tmp_path.iterdir()] == ["2020-01-04.json.gz"]


def test_the_newest_two_days_are_never_cached(tmp_path: Path) -> None:
    ex.fetch_day(date(2020, 1, 30), HEADERS, FakeOanda(), tmp_path, LATER, no_sleep)
    assert list(tmp_path.iterdir()) == []


def test_a_bad_body_is_refused_and_never_cached(tmp_path: Path) -> None:
    oanda = FakeOanda({THURSDAY: b"<html>busy</html>"})
    with pytest.raises(ex.ExportError, match="unexpected"):
        ex.fetch_day(THURSDAY, HEADERS, oanda, tmp_path, LATER, no_sleep)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.usefixtures("short_history")
def test_a_resumed_run_fetches_only_the_unsettled_days(tmp_path: Path) -> None:
    run(tmp_path)
    oanda = FakeOanda()
    ex.export(tmp_path / "again", tmp_path / "cache", HEADERS, oanda, TODAY, sleep=no_sleep)
    asked = sorted(
        dict(urllib.parse.parse_qsl(urllib.parse.urlparse(u).query))["from"][:10] for u in oanda.urls
    )
    assert asked == ["2023-01-03", "2023-01-04"]


# --- progress ------------------------------------------------------------------------------------
class Clock:
    """Time moves only when a test sets it."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def progress_lines(tmp_path: Path, out: str, capsys: pytest.CaptureFixture[str]) -> list[str]:
    capsys.readouterr()
    ex.export(tmp_path / out, tmp_path / "cache", HEADERS, FakeOanda(), TODAY, sleep=no_sleep, clock=Clock())
    return capsys.readouterr().err.splitlines()


@pytest.mark.usefixtures("short_history")
def test_a_fresh_run_says_how_much_it_will_download(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = progress_lines(tmp_path, "eurusd", capsys)
    assert lines[0] == (
        "7 days to read, 2022-12-29 to 2023-01-04; "
        f"nothing yet in {tmp_path / 'cache'}; 7 to download (about 0m)"
    )


@pytest.mark.usefixtures("short_history")
def test_each_month_shows_days_done_cache_use_and_time(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = progress_lines(tmp_path, "eurusd", capsys)
    assert lines[1:] == [
        "  2022-12: 3 of 7 days (42%); this month 0 from the cache, 3 downloaded; 0m so far, about 0m left",
        "  2022 written: 6 minutes",
        "  2023-01: 7 of 7 days (100%); this month 0 from the cache, 4 downloaded; 0m so far, about 0m left",
        "  2023 written: 9 minutes",
    ]


@pytest.mark.usefixtures("short_history")
def test_a_resumed_run_shows_the_days_it_already_has(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    progress_lines(tmp_path, "eurusd", capsys)
    lines = progress_lines(tmp_path, "again", capsys)
    assert lines[0].endswith(f"resuming: 5 already in {tmp_path / 'cache'}; 2 to download (about 0m)")
    assert lines[1].startswith("  2022-12: 3 of 7 days (42%); this month 3 from the cache, 0 downloaded")
    assert lines[3].startswith("  2023-01: 7 of 7 days (100%); this month 2 from the cache, 2 downloaded")


def test_the_time_left_comes_from_the_runs_own_download_rate(capsys: pytest.CaptureFixture[str]) -> None:
    clock = Clock()
    progress = ex.Progress(total=100, cached=0, clock=clock)
    progress.start(date(2008, 1, 1), date(2008, 4, 9), Path("cache"))
    progress.day(cached=False)
    clock.now = 20.0
    for _ in range(19):
        progress.day(cached=False)
    progress.month(date(2008, 1, 31))  # 20 downloads in 20 s: the 80 left take 80 s
    assert capsys.readouterr().err.endswith("0m so far, about 1m left\n")


def test_a_resumed_runs_time_left_ignores_the_time_spent_reading_the_cache(
    capsys: pytest.CaptureFixture[str],
) -> None:
    clock = Clock()
    progress = ex.Progress(total=1_000, cached=900, clock=clock)
    progress.start(date(2008, 1, 1), date(2010, 9, 26), Path("cache"))
    for _ in range(900):
        progress.day(cached=True)
    clock.now = 7_200.0  # two hours reading the cache: no part of the download rate
    progress.day(cached=False)
    clock.now = 7_240.0
    for _ in range(9):
        progress.day(cached=False)
    progress.month(
        date(2010, 9, 26)
    )  # 10 downloads in 40 s: the 90 left take 6 min (2h 20m if timed from the start)
    assert capsys.readouterr().err.endswith("2h 01m so far, about 6m left\n")


def test_nothing_to_export_is_a_clean_refusal(tmp_path: Path) -> None:
    with pytest.raises(ex.ExportError, match="nothing to export"):
        ex.export(tmp_path / "eurusd", tmp_path / "cache", HEADERS, FakeOanda(), ex.FROM, sleep=no_sleep)


@pytest.mark.parametrize(("seconds", "text"), [(0, "0m"), (89, "1m"), (3_600, "1h 00m"), (5_430, "1h 30m")])
def test_durations_read_as_hours_and_minutes(seconds: float, text: str) -> None:
    assert ex._duration(seconds) == text


# --- the export ---------------------------------------------------------------------------------------
@pytest.mark.usefixtures("short_history")
def test_minutes_split_by_utc_year_into_dev_and_hold_out(tmp_path: Path) -> None:
    manifest = run(tmp_path)
    assert sorted(manifest["files"]) == ["dev/eurusd-2022.csv.gz", "holdout/eurusd-2023.csv.gz"]
    assert manifest["files"]["dev/eurusd-2022.csv.gz"]["last"] == "2022-12-30T00:02:00Z"
    assert manifest["files"]["holdout/eurusd-2023.csv.gz"]["first"] == "2023-01-02T00:00:00Z"


@pytest.mark.usefixtures("short_history")
def test_rows_hold_bid_and_ask_in_dollars_per_euro(tmp_path: Path) -> None:
    run(tmp_path)
    lines = (
        gzip.decompress((tmp_path / "eurusd" / "dev" / "eurusd-2022.csv.gz").read_bytes())
        .decode()
        .splitlines()
    )
    assert lines[0].split(",") == ex.HEADER
    assert (
        lines[1] == "2022-12-29T00:00:00Z,1.10000,1.10000,1.10000,1.10000,1.10002,1.10002,1.10002,1.10002,7"
    )


@pytest.mark.usefixtures("short_history")
def test_files_match_their_manifest_hashes(tmp_path: Path) -> None:
    manifest = run(tmp_path)
    out = tmp_path / "eurusd"
    assert all(
        hashlib.sha256((out / f).read_bytes()).hexdigest() == info["sha256"]
        for f, info in manifest["files"].items()
    )
    assert json.loads((out / "manifest.json").read_text())["files"] == manifest["files"]


@pytest.mark.usefixtures("short_history")
def test_the_same_data_always_hashes_the_same(tmp_path: Path) -> None:
    first = run(tmp_path)
    second = ex.export(tmp_path / "again", tmp_path / "cache", HEADERS, FakeOanda(), TODAY, sleep=no_sleep)
    assert first["files"] == second["files"]


@pytest.mark.usefixtures("short_history")
def test_closed_days_and_weekends_do_not_count_as_empty_weekdays(tmp_path: Path) -> None:
    manifest = run(tmp_path)
    # Thu 29, Fri 30 Dec, Mon 2, Tue 3, Wed 4 Jan; Sun 1 Jan is both a weekend and a closed day
    assert (manifest["checks"]["weekdays"], manifest["checks"]["weekdays_without_minutes"]) == (5, [])


@pytest.mark.usefixtures("short_history")
def test_too_many_empty_weekdays_refuse_the_export(tmp_path: Path) -> None:
    oanda = FakeOanda({date(2022, 12, 30): response([])})
    with pytest.raises(ex.ExportError, match=r"1 of 5 weekdays have no minutes \(first \['2022-12-30'\]\)"):
        run(tmp_path, oanda)
    assert not (tmp_path / "eurusd").exists() and sorted(p.name for p in tmp_path.iterdir()) == ["cache"]


def crossed_day(day: date) -> bytes:
    return response([candle(at(day, i), bid="1.10010", ask="1.10000") for i in range(3)])


@pytest.mark.usefixtures("short_history")
def test_crossed_quotes_refuse_the_export(tmp_path: Path) -> None:
    with pytest.raises(ex.ExportError, match="bid close above the ask close"):
        run(tmp_path, FakeOanda({date(2022, 12, 29): crossed_day(date(2022, 12, 29))}))


@pytest.mark.usefixtures("short_history")
def test_an_override_writes_and_records_the_problems(tmp_path: Path) -> None:
    oanda = FakeOanda({date(2022, 12, 29): crossed_day(date(2022, 12, 29))})
    manifest = run(tmp_path, oanda, accept_problems=True)
    assert manifest["accept_problems"] is True and manifest["checks"]["crossed_minutes"] == 3
    assert (
        manifest["problems"]
        and json.loads((tmp_path / "eurusd" / "manifest.json").read_text())["accept_problems"]
    )


def test_no_minutes_at_all_is_a_problem() -> None:
    assert ex.problems_of(ex.Tally()) == ["no minutes at all"]


def test_a_folder_with_files_is_refused(tmp_path: Path) -> None:
    (tmp_path / "eurusd").mkdir()
    (tmp_path / "eurusd" / "keep").write_text("mine")
    with pytest.raises(ex.ExportError, match="not empty"):
        run(tmp_path)


# --- the command line ------------------------------------------------------------------------------
def test_check_mode_shows_a_days_minutes_and_where_history_starts(capsys: pytest.CaptureFixture[str]) -> None:
    oanda = FakeOanda()
    assert ex.main(["--check"], opener=oanda, prompt=lambda _label: TOKEN) == 0
    out = capsys.readouterr().out
    assert len(oanda.urls) == 2 and TOKEN not in out
    assert "Thu 2020-01-02: 3 minutes" in out
    assert "first minute on or after 2008-01-01: 2008-01-01T00:00:00Z" in out
    assert dict(urllib.parse.parse_qsl(urllib.parse.urlparse(oanda.urls[1]).query))["count"] == "1"


@pytest.mark.parametrize("flag", ["--out", "--cache"])
def test_folders_inside_the_repo_are_refused_before_the_token_is_asked(
    flag: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def never(_label: str) -> str:
        raise AssertionError("asked for the token")

    assert ex.main([flag, str(ROOT / "eurusd-data")], opener=FakeOanda(), prompt=never) == 1
    assert "inside the repository" in capsys.readouterr().err


def test_no_terminal_for_the_prompt_fails_cleanly(capsys: pytest.CaptureFixture[str]) -> None:
    def no_terminal(_label: str) -> str:
        raise EOFError

    assert ex.main(["--check"], opener=FakeOanda(), prompt=no_terminal) == 1
    assert "export failed" in capsys.readouterr().err


def test_an_export_failure_is_one_line_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(url: str, headers: Mapping[str, str]) -> bytes:
        raise ex.ExportError("OANDA refused the token (HTTP 401): use a practice account's token")

    args = ["--out", str(tmp_path / "eurusd"), "--cache", str(tmp_path / "cache")]
    assert ex.main(args, opener=refuse, prompt=lambda _label: TOKEN) == 1
    assert "export failed: OANDA refused the token" in capsys.readouterr().err
    assert not (tmp_path / "eurusd").exists()
