"""Offline tests for scripts/export_spy_minutes.py: a fake Alpaca, no network, no real key."""

from __future__ import annotations

import gzip
import hashlib
import http.client
import importlib.util
import json
import sys
import urllib.error
import urllib.parse
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "export_spy_minutes", ROOT / "scripts" / "export_spy_minutes.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


ex = load()
KEY_ID, SECRET = "PKTESTID123", "secret-not-real-456"
ENV = {"APCA_API_KEY_ID": KEY_ID, "APCA_API_SECRET_KEY": SECRET}
HEADERS = ex.read_key(ENV)
TODAY = date(2023, 1, 5)
SESSIONS = [date(2015, 12, 31), date(2016, 1, 4), date(2022, 12, 30), date(2023, 1, 3)]


def no_sleep(_: float) -> None:
    pass


def minute_rows(
    day: date, *, price: float = 100.0, minutes: int = 390, last_close: float | None = None
) -> list[dict[str, Any]]:
    start = datetime(day.year, day.month, day.day, 9, 30, tzinfo=ex.NEW_YORK)
    rows = [
        {
            "t": (start + timedelta(minutes=i)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "o": price,
            "h": price,
            "l": price,
            "c": price,
            "v": 10,
            "n": 2,
            "vw": price,
        }
        for i in range(minutes)
    ]
    if last_close is not None:
        rows[-1] |= {"c": last_close, "h": max(price, last_close), "l": min(price, last_close)}
    return rows


def daily_row(day: date, close: float = 100.0) -> dict[str, Any]:
    t = datetime(day.year, day.month, day.day, tzinfo=ex.NEW_YORK).astimezone(UTC)
    return {
        "t": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "o": close,
        "h": close,
        "l": close,
        "c": close,
        "v": 1000,
        "n": 50,
        "vw": close,
    }


class FakeAlpaca:
    """Serves bars inside each request's [start, end), split into pages of `page` rows."""

    def __init__(
        self, minutes: list[dict[str, Any]], daily: list[dict[str, Any]], page: int = 10_000
    ) -> None:
        self.minutes, self.daily, self.page = minutes, daily, page
        self.urls: list[str] = []
        self.headers: list[Mapping[str, str]] = []

    def __call__(self, url: str, headers: Mapping[str, str]) -> bytes:
        self.urls.append(url)
        self.headers.append(headers)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
        start, end = datetime.fromisoformat(q["start"]), datetime.fromisoformat(q["end"])
        rows = [
            r
            for r in (self.minutes if q["timeframe"] == "1Min" else self.daily)
            if start <= datetime.fromisoformat(r["t"].replace("Z", "+00:00")) < end
        ]
        offset = int(q.get("page_token", "0"))
        chunk = rows[offset : offset + self.page]
        more = offset + self.page < len(rows)
        return json.dumps(
            {"bars": chunk, "symbol": "SPY", "next_page_token": str(offset + self.page) if more else None}
        ).encode()


def fake(**changes: Any) -> FakeAlpaca:
    minutes = [r for d in SESSIONS[1:] for r in minute_rows(d)]
    daily = [daily_row(d) for d in SESSIONS]
    return FakeAlpaca(
        changes.get("minutes", minutes), changes.get("daily", daily), changes.get("page", 10_000)
    )


def run(tmp_path: Path, alpaca: FakeAlpaca | None = None, **kwargs: Any) -> dict[str, Any]:
    return ex.export(tmp_path / "spy", HEADERS, alpaca or fake(), TODAY, sleep=no_sleep, **kwargs)  # type: ignore[no-any-return]


# --- the key -------------------------------------------------------------------------------
def test_the_key_pair_comes_from_the_environment_as_alpaca_headers() -> None:
    assert HEADERS == {"APCA-API-KEY-ID": KEY_ID, "APCA-API-SECRET-KEY": SECRET}


def test_without_the_environment_the_key_pair_is_asked_for_hidden() -> None:
    asked: list[str] = []

    def prompt(label: str) -> str:
        asked.append(label)
        return {"Alpaca Key ID (hidden): ": KEY_ID, "Alpaca Secret Key (hidden): ": SECRET}[label]

    assert ex.read_key({}, prompt) == HEADERS and len(asked) == 2


def test_a_blank_answer_names_what_is_missing_but_shows_no_values() -> None:
    with pytest.raises(ex.ExportError, match="APCA_API_SECRET_KEY missing") as raised:
        ex.read_key({"APCA_API_KEY_ID": KEY_ID}, lambda _label: "  ")
    assert KEY_ID not in str(raised.value)


def test_the_key_travels_in_headers_never_in_the_url(tmp_path: Path) -> None:
    alpaca = fake()
    run(tmp_path, alpaca)
    assert all(KEY_ID not in u and SECRET not in u for u in alpaca.urls) and all(
        h == HEADERS for h in alpaca.headers
    )


def test_the_key_is_never_written(tmp_path: Path) -> None:
    run(tmp_path)
    assert not [
        p
        for p in (tmp_path / "spy").rglob("*")
        if p.is_file() and (KEY_ID.encode() in p.read_bytes() or SECRET.encode() in p.read_bytes())
    ]


def test_an_auth_failure_names_the_variables_without_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object, **__: object) -> bytes:
        raise urllib.error.HTTPError(
            "https://data.alpaca.markets/v2/stocks/SPY/bars",
            403,
            "Forbidden",
            {},  # type: ignore[arg-type]
            None,
        )

    monkeypatch.setattr(ex._URLOPENER, "open", refuse)
    with pytest.raises(ex.ExportError, match="refused the key") as raised:
        ex.default_opener("https://data.alpaca.markets/v2/stocks/SPY/bars", HEADERS)
    assert SECRET not in str(raised.value)


@pytest.mark.parametrize(
    "url", ["http://data.alpaca.markets/x", "https://api.alpaca.markets/x", "https://evil.example/x"]
)
def test_only_https_on_the_market_data_host_is_fetched(url: str) -> None:
    with pytest.raises(ex.ExportError, match="refusing"):
        ex.check_url(url)


# --- requests --------------------------------------------------------------------------------
def test_requests_ask_for_sip_adjusted_bars_in_new_york_days(tmp_path: Path) -> None:
    alpaca = fake()
    run(tmp_path, alpaca)
    first = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(alpaca.urls[0]).query).items()}
    assert (first["feed"], first["adjustment"], first["timeframe"], first["start"]) == (
        "sip",
        "all",
        "1Day",
        "2015-12-01T00:00:00-05:00",
    )


def test_raw_daily_bars_are_fetched_too(tmp_path: Path) -> None:
    alpaca = fake()
    run(tmp_path, alpaca)
    assert any("adjustment=raw" in u and "timeframe=1Day" in u for u in alpaca.urls)


def test_minute_bars_are_asked_for_a_year_at_a_time_from_2016_01_04(tmp_path: Path) -> None:
    alpaca = fake()
    run(tmp_path, alpaca)
    starts = [
        urllib.parse.parse_qs(urllib.parse.urlparse(u).query)["start"][0][:10]
        for u in alpaca.urls
        if "1Min" in u
    ]
    assert starts == ["2016-01-04", *(f"{y}-01-01" for y in range(2017, 2024))]


def test_pages_are_followed_to_the_end() -> None:
    bars = ex.fetch_bars("1Min", date(2016, 1, 4), date(2016, 1, 5), "all", HEADERS, fake(page=100), no_sleep)
    assert len(bars) == 390


def test_rate_limits_are_waited_out() -> None:
    calls: list[int] = []
    alpaca = fake()

    def flaky(url: str, headers: Mapping[str, str]) -> bytes:
        calls.append(1)
        if len(calls) < 3:
            raise ex.TransientError("429")
        return alpaca(url, headers)

    waits: list[float] = []
    ex.fetch_bars("1Day", date(2016, 1, 4), date(2016, 1, 5), "all", HEADERS, flaky, waits.append)
    assert waits[:2] == [15.0, 30.0]


def test_endless_rate_limits_give_up() -> None:
    def always(url: str, headers: Mapping[str, str]) -> bytes:
        raise ex.TransientError("429")

    with pytest.raises(ex.ExportError, match="still failing after 5 attempts"):
        ex.fetch_bars("1Day", date(2016, 1, 4), date(2016, 1, 5), "all", HEADERS, always, no_sleep)


@pytest.mark.parametrize(
    "row",
    [
        {"t": "2016-01-04T14:30:00Z", "o": 100, "h": 99, "l": 98, "c": 100},  # high below the open
        {"t": "2016-01-04T14:30:00Z", "o": 100, "h": 101, "l": 100.5, "c": 101},  # low above the open
        {"t": "2016-01-04T14:30:00Z", "o": 0, "h": 1, "l": 0, "c": 1},
        {"t": "2016-01-04T14:30:00Z", "o": True, "h": 1, "l": 1, "c": 1},
        {"t": "2016-01-04T14:30:00", "o": 1, "h": 1, "l": 1, "c": 1},  # no zone
        {"t": "2016-01-04T14:30:00Z", "o": 1, "h": 1, "l": 1},
    ],
)
def test_unusable_bars_are_an_export_error(row: dict[str, Any]) -> None:
    with pytest.raises(ex.ExportError, match="unexpected Alpaca response"):
        ex.fetch_bars(
            "1Min",
            date(2016, 1, 4),
            date(2016, 1, 5),
            "all",
            HEADERS,
            lambda u, h: json.dumps({"bars": [row]}).encode(),
            no_sleep,
        )


@pytest.mark.parametrize("body", [b"<html>", b"[]", b'{"bars": 5}', b"[" * 100_000])
def test_an_unexpected_response_is_an_export_error(body: bytes) -> None:
    with pytest.raises(ex.ExportError, match="unexpected Alpaca response"):
        ex.fetch_bars("1Day", date(2016, 1, 4), date(2016, 1, 5), "all", HEADERS, lambda u, h: body, no_sleep)


# --- checks ------------------------------------------------------------------------------------
def test_repeated_timestamps_refuse_the_export(tmp_path: Path) -> None:
    rows = minute_rows(date(2016, 1, 4))
    with pytest.raises(ex.ExportError, match="not strictly increasing"):
        run(
            tmp_path,
            fake(minutes=[*rows, rows[-1], *minute_rows(date(2022, 12, 30)), *minute_rows(date(2023, 1, 3))]),
        )
    assert not (tmp_path / "spy").exists() and list(tmp_path.iterdir()) == []


def test_a_session_without_minute_bars_refuses_the_export(tmp_path: Path) -> None:
    with pytest.raises(ex.ExportError, match="2022-12-30: a daily bar but no regular-hours minute bars"):
        run(tmp_path, fake(minutes=[*minute_rows(date(2016, 1, 4)), *minute_rows(date(2023, 1, 3))]))


def test_a_1559_close_far_from_the_daily_close_refuses_the_export(tmp_path: Path) -> None:
    minutes = [
        *minute_rows(date(2016, 1, 4), last_close=102.0),
        *minute_rows(date(2022, 12, 30)),
        *minute_rows(date(2023, 1, 3)),
    ]
    with pytest.raises(ex.ExportError, match=r"2016-01-04: the 15:59 bar closes 2\.00% from the daily close"):
        run(tmp_path, fake(minutes=minutes))


def test_an_override_writes_and_records_the_problems(tmp_path: Path) -> None:
    minutes = [
        *minute_rows(date(2016, 1, 4), last_close=102.0),
        *minute_rows(date(2022, 12, 30)),
        *minute_rows(date(2023, 1, 3)),
    ]
    manifest = run(tmp_path, fake(minutes=minutes), accept_problems=True)
    assert manifest["accept_problems"] is True and len(manifest["problems"]) == 1


def test_an_early_close_is_recorded_not_refused(tmp_path: Path) -> None:
    minutes = [
        *minute_rows(date(2016, 1, 4)),
        *minute_rows(date(2022, 12, 30)),
        *minute_rows(date(2023, 1, 3), minutes=210),
    ]
    manifest = run(tmp_path, fake(minutes=minutes))
    assert manifest["checks"]["short_sessions"] == {"2023-01-03": 210}


def test_regular_hours_follow_new_york_daylight_saving() -> None:
    summer = ex.parse_bar({"t": "2022-07-01T13:30:00Z", "o": 1, "h": 1, "l": 1, "c": 1})  # 09:30 EDT
    winter = ex.parse_bar({"t": "2022-12-01T13:30:00Z", "o": 1, "h": 1, "l": 1, "c": 1})  # 08:30 EST
    assert (ex._regular(summer), ex._regular(winter)) == (True, False)


# --- the files -----------------------------------------------------------------------------------
def test_minute_bars_split_into_yearly_dev_and_hold_out_files(tmp_path: Path) -> None:
    manifest = run(tmp_path)
    assert sorted(manifest["files"]) == [
        "dev/daily-raw.csv",
        "dev/daily.csv",
        "dev/minute-2016.csv.gz",
        "dev/minute-2022.csv.gz",
        "holdout/daily-raw.csv",
        "holdout/daily.csv",
        "holdout/minute-2023.csv.gz",
    ]


def test_the_split_is_by_new_york_date_not_utc(tmp_path: Path) -> None:
    late = {"t": "2022-12-31T03:00:00Z", "o": 1, "h": 1, "l": 1, "c": 1}  # 22:00 on 30 Dec in New York
    minutes = [
        *minute_rows(date(2016, 1, 4)),
        *minute_rows(date(2022, 12, 30)),
        late,
        *minute_rows(date(2023, 1, 3)),
    ]
    manifest = run(tmp_path, fake(minutes=minutes))
    assert manifest["files"]["dev/minute-2022.csv.gz"]["last"] == "2022-12-31T03:00:00+00:00"


def test_files_match_their_manifest_hashes_and_hold_utc_rows(tmp_path: Path) -> None:
    manifest = run(tmp_path)
    out = tmp_path / "spy"
    assert all(
        hashlib.sha256((out / f).read_bytes()).hexdigest() == info["sha256"]
        for f, info in manifest["files"].items()
    )
    lines = gzip.decompress((out / "dev" / "minute-2016.csv.gz").read_bytes()).decode().splitlines()
    assert lines[:2] == [
        "t_utc,open,high,low,close,volume,trades,vwap",
        "2016-01-04T14:30:00Z,100.000000,100.000000,100.000000,100.000000,10,2,100.000000",
    ]
    assert json.loads((out / "manifest.json").read_text())["files"] == manifest["files"]


def test_the_previous_close_for_the_first_session_is_in_dev(tmp_path: Path) -> None:
    run(tmp_path)
    assert (
        (tmp_path / "spy" / "dev" / "daily.csv")
        .read_text()
        .splitlines()[1]
        .startswith("2015-12-31T05:00:00Z")
    )


def test_a_folder_with_files_is_refused(tmp_path: Path) -> None:
    (tmp_path / "spy").mkdir()
    (tmp_path / "spy" / "keep").write_text("mine")
    with pytest.raises(ex.ExportError, match="not empty"):
        run(tmp_path)


# --- the command line ---------------------------------------------------------------------------
def test_check_mode_makes_one_small_request_and_writes_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    alpaca = fake(daily=[daily_row(date(2016, 1, d)) for d in (4, 5, 6, 7, 8)])
    assert ex.main(["--check"], opener=alpaca, environ=ENV) == 0
    assert len(alpaca.urls) == 1 and "5 SPY daily bars" in capsys.readouterr().out


def test_without_the_key_the_command_fails_cleanly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ex.getpass, "getpass", lambda _label: "")
    assert ex.main(["--check"], opener=fake(), environ={}) == 1
    assert "APCA_API_KEY_ID" in capsys.readouterr().err


def test_an_output_folder_inside_the_repo_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    assert ex.main(["--out", str(ROOT / "spy-export")], opener=fake(), environ=ENV) == 1
    assert "inside the repository" in capsys.readouterr().err


@pytest.mark.parametrize("code", [500, 503])
def test_server_errors_are_retried(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    def fail(*_: object, **__: object) -> bytes:
        raise urllib.error.HTTPError(
            "https://data.alpaca.markets/v2/stocks/SPY/bars",
            code,
            "Server error",
            {},  # type: ignore[arg-type]
            None,
        )

    monkeypatch.setattr(ex._URLOPENER, "open", fail)
    with pytest.raises(ex.TransientError):
        ex.default_opener("https://data.alpaca.markets/v2/stocks/SPY/bars", HEADERS)


def test_a_dropped_connection_is_retried_without_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    def drop(*_: object, **__: object) -> bytes:
        raise http.client.IncompleteRead(b"")

    monkeypatch.setattr(ex._URLOPENER, "open", drop)
    with pytest.raises(ex.TransientError, match="IncompleteRead") as raised:
        ex.default_opener("https://data.alpaca.markets/v2/stocks/SPY/bars", HEADERS)
    assert SECRET not in str(raised.value)


def test_a_huge_number_is_an_export_error_not_a_crash() -> None:
    body = b'{"bars": [{"t": "2016-01-04T14:30:00Z", "o": 1e999999, "h": 1, "l": 1, "c": 1}]}'
    with pytest.raises(ex.ExportError, match="unexpected Alpaca response"):
        ex.fetch_bars("1Min", date(2016, 1, 4), date(2016, 1, 5), "all", HEADERS, lambda u, h: body, no_sleep)


def test_the_same_data_always_hashes_the_same(tmp_path: Path) -> None:
    first = run(tmp_path)
    second = ex.export(tmp_path / "again", HEADERS, fake(), TODAY, sleep=no_sleep)
    assert {k: v["sha256"] for k, v in first["files"].items()} == {
        k: v["sha256"] for k, v in second["files"].items()
    }


def test_no_terminal_for_the_prompt_fails_cleanly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_terminal(_label: str) -> str:
        raise EOFError

    monkeypatch.setattr(ex.getpass, "getpass", no_terminal)
    assert ex.main(["--check"], opener=fake(), environ={}) == 1
    assert "export failed" in capsys.readouterr().err
