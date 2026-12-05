"""Offline tests for scripts/export_eurusd_minutes.py: fake Dukascopy day files, no network."""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
import lzma
import struct
import sys
import urllib.error
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "export_eurusd_minutes", ROOT / "scripts" / "export_eurusd_minutes.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


ex = load()
Record = tuple[int, int, int, int, int, float]  # seconds, open, close, low, high, volume


def bi5(records: list[Record]) -> bytes:
    return lzma.compress(b"".join(struct.pack(">IIIIIf", *r) for r in records), format=lzma.FORMAT_ALONE)


def minutes(count: int, price: int = 110_000, spread: int = 0) -> list[Record]:
    return [
        (60 * i, price + spread, price + spread, price + spread, price + spread, 1.5) for i in range(count)
    ]


class FakeDukascopy:
    """Serves one day file per URL; days not given are empty files (weekends) unless `missing`."""

    def __init__(self, files: dict[str, bytes] | None = None, missing: frozenset[str] = frozenset()) -> None:
        self.files = files or {}
        self.missing = missing
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes | None:
        self.urls.append(url)
        key = url.rsplit("/EURUSD/", 1)[1]
        if key in self.missing:
            return None
        if key in self.files:
            return self.files[key]
        y, m, d, _ = key.split("/")
        weekday = date(int(y), int(m) + 1, int(d)).weekday()
        side_spread = 2 if "ASK" in key else 0
        return b"" if weekday >= 5 else bi5(minutes(3, spread=side_spread))


def no_sleep(_: float) -> None:
    pass


@pytest.fixture
def short_history(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "FROM", date(2022, 12, 29))  # Thursday 29 Dec 2022 to Wednesday 4 Jan 2023


TODAY = date(2023, 1, 5)


def run(tmp_path: Path, duka: FakeDukascopy | None = None, **kwargs: Any) -> dict[str, Any]:
    return ex.export(
        tmp_path / "eurusd", tmp_path / "cache", duka or FakeDukascopy(), TODAY, sleep=no_sleep, **kwargs
    )  # type: ignore[no-any-return]


# --- the feed ---------------------------------------------------------------------------------
def test_day_urls_count_months_from_zero() -> None:
    assert (
        ex.day_url(date(2020, 1, 2), "BID")
        == "https://datafeed.dukascopy.com/datafeed/EURUSD/2020/00/02/BID_candles_min_1.bi5"
    )


@pytest.mark.parametrize(
    "url", ["http://datafeed.dukascopy.com/x", "https://www.dukascopy.com/x", "https://evil.example/x"]
)
def test_only_https_on_the_feed_host_is_fetched(url: str) -> None:
    with pytest.raises(ex.ExportError, match="refusing"):
        ex.check_url(url)


def test_a_404_is_a_day_without_a_file(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*_: object, **__: object) -> bytes:
        raise urllib.error.HTTPError(ex.day_url(date(2020, 1, 4), "BID"), 404, "Not Found", {}, None)  # type: ignore[arg-type]

    monkeypatch.setattr(ex._URLOPENER, "open", missing)
    assert ex.default_opener(ex.day_url(date(2020, 1, 4), "BID")) is None


def test_records_decode_as_seconds_open_close_low_high_volume() -> None:
    (c,) = ex.decode(date(2020, 1, 2), "BID", bi5([(120, 112_000, 112_010, 111_990, 112_020, 2.5)]))
    assert (c.seconds, c.open, c.close, c.low, c.high, c.volume) == (
        120,
        112_000,
        112_010,
        111_990,
        112_020,
        2.5,
    )


def test_an_empty_file_is_a_day_without_minutes() -> None:
    assert ex.decode(date(2020, 1, 4), "BID", b"") == []


@pytest.mark.parametrize(
    ("body", "match"),
    [
        (b"not lzma", "not a readable"),
        (lzma.compress(b"\x00" * 23, format=lzma.FORMAT_ALONE), "whole number"),
        (bi5([(60, 1, 1, 1, 1, 0.0)]), "outside"),
        (bi5([(86_400, 110_000, 110_000, 110_000, 110_000, 0.0)]), "into the day"),
        (
            bi5(
                [(60, 110_000, 110_000, 110_000, 110_000, 0.0), (60, 110_000, 110_000, 110_000, 110_000, 0.0)]
            ),
            "out of order",
        ),
        # open, high, low, close order read as open, close, low, high: the high slot holds the close
        (bi5([(60, 110_000, 110_050, 109_990, 110_010, 1.0)]), "field order"),
    ],
)
def test_unusable_files_refuse_the_export(body: bytes, match: str) -> None:
    with pytest.raises(ex.ExportError, match=match):
        ex.decode(date(2020, 1, 2), "BID", body)


# --- the cache -----------------------------------------------------------------------------------
def test_a_cached_day_is_not_fetched_again(tmp_path: Path) -> None:
    duka = FakeDukascopy()
    ex.fetch_day(date(2020, 1, 2), "BID", duka, tmp_path, no_sleep)
    ex.fetch_day(date(2020, 1, 2), "BID", duka, tmp_path, no_sleep)
    assert len(duka.urls) == 1 and sorted(p.name for p in tmp_path.iterdir()) == ["2020-01-02-BID.bi5"]


def test_a_missing_day_is_cached_empty(tmp_path: Path) -> None:
    day = date(2020, 1, 2)
    duka = FakeDukascopy(missing=frozenset({ex.day_url(day, "BID").rsplit("/EURUSD/", 1)[1]}))
    assert ex.fetch_day(day, "BID", duka, tmp_path, no_sleep) == b""
    assert (tmp_path / "2020-01-02-BID.bi5").read_bytes() == b""


def test_failed_requests_are_retried_then_given_up(tmp_path: Path) -> None:
    waits: list[float] = []

    def failing(url: str) -> bytes | None:
        raise ex.ExportError("HTTP 503")

    with pytest.raises(ex.ExportError, match="503"):
        ex.fetch_day(date(2020, 1, 2), "BID", failing, tmp_path, waits.append)
    assert waits == [10.0, 20.0, 30.0, 40.0] and list(tmp_path.iterdir()) == []


def test_a_flaky_request_succeeds_on_retry(tmp_path: Path) -> None:
    calls: list[str] = []
    duka = FakeDukascopy()

    def flaky(url: str) -> bytes | None:
        calls.append(url)
        if len(calls) == 1:
            raise ex.ExportError("HTTP 503")
        return duka(url)

    assert ex.decode(
        date(2020, 1, 2), "BID", ex.fetch_day(date(2020, 1, 2), "BID", flaky, tmp_path, no_sleep)
    )


# --- the export ---------------------------------------------------------------------------------------
@pytest.mark.usefixtures("short_history")
def test_minutes_split_by_utc_year_into_dev_and_hold_out(tmp_path: Path) -> None:
    manifest = run(tmp_path)
    assert sorted(manifest["files"]) == ["dev/eurusd-2022.csv.gz", "holdout/eurusd-2023.csv.gz"]
    assert manifest["files"]["dev/eurusd-2022.csv.gz"]["last"] == "2022-12-30T00:02:00Z"
    assert manifest["files"]["holdout/eurusd-2023.csv.gz"]["first"] == "2023-01-02T00:00:00Z"


@pytest.mark.usefixtures("short_history")
def test_rows_join_bid_and_ask_in_dollars_per_euro(tmp_path: Path) -> None:
    run(tmp_path)
    lines = (
        gzip.decompress((tmp_path / "eurusd" / "dev" / "eurusd-2022.csv.gz").read_bytes())
        .decode()
        .splitlines()
    )
    assert lines[0].split(",") == ex.HEADER
    assert (
        lines[1] == "2022-12-29T00:00:00Z,1.10000,1.10000,1.10000,1.10000,"
        "1.10002,1.10002,1.10002,1.10002,1.5000,1.5000"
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
def test_a_minute_with_one_side_is_kept_and_counted(tmp_path: Path) -> None:
    duka = FakeDukascopy({"2022/11/29/ASK_candles_min_1.bi5": bi5(minutes(2, spread=2))})
    manifest = run(tmp_path, duka)
    assert manifest["checks"]["one_sided_minutes"] == 1


@pytest.mark.usefixtures("short_history")
def test_closed_days_and_weekends_do_not_count_as_empty_weekdays(tmp_path: Path) -> None:
    manifest = run(tmp_path)
    # Thu 29, Fri 30 Dec, Mon 2, Tue 3, Wed 4 Jan; Sun 1 Jan is both a weekend and a closed day
    assert (manifest["checks"]["weekdays"], manifest["checks"]["empty_weekdays"]) == (5, [])


@pytest.mark.usefixtures("short_history")
def test_too_many_empty_weekdays_refuse_the_export(tmp_path: Path) -> None:
    duka = FakeDukascopy({"2022/11/30/BID_candles_min_1.bi5": b"", "2022/11/30/ASK_candles_min_1.bi5": b""})
    with pytest.raises(ex.ExportError, match=r"1 of 5 weekdays have no data \(first \['2022-12-30'\]\)"):
        run(tmp_path, duka)
    assert not (tmp_path / "eurusd").exists() and sorted(p.name for p in tmp_path.iterdir()) == ["cache"]


@pytest.mark.usefixtures("short_history")
def test_crossed_quotes_refuse_the_export(tmp_path: Path) -> None:
    duka = FakeDukascopy({"2022/11/29/ASK_candles_min_1.bi5": bi5(minutes(3, spread=-5))})
    with pytest.raises(ex.ExportError, match="bid close above the ask close"):
        run(tmp_path, duka)


@pytest.mark.usefixtures("short_history")
def test_an_override_writes_and_records_the_problems(tmp_path: Path) -> None:
    duka = FakeDukascopy({"2022/11/29/ASK_candles_min_1.bi5": bi5(minutes(3, spread=-5))})
    manifest = run(tmp_path, duka, accept_problems=True)
    assert manifest["accept_problems"] is True and manifest["checks"]["crossed_minutes"] == 3


@pytest.mark.usefixtures("short_history")
def test_a_resumed_run_fetches_nothing_already_cached(tmp_path: Path) -> None:
    run(tmp_path)
    duka = FakeDukascopy()
    ex.export(tmp_path / "again", tmp_path / "cache", duka, TODAY, sleep=no_sleep)
    assert duka.urls == []


def test_a_folder_with_files_is_refused(tmp_path: Path) -> None:
    (tmp_path / "eurusd").mkdir()
    (tmp_path / "eurusd" / "keep").write_text("mine")
    with pytest.raises(ex.ExportError, match="not empty"):
        run(tmp_path)


# --- the command line ------------------------------------------------------------------------------
def test_check_mode_reads_one_day_and_writes_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    duka = FakeDukascopy()
    assert ex.main(["--check"], opener=duka) == 0
    assert len(duka.urls) == 1 and "3 bid minutes on 2020-01-02" in capsys.readouterr().out


@pytest.mark.parametrize("flag", ["--out", "--cache"])
def test_folders_inside_the_repo_are_refused(flag: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert ex.main([flag, str(ROOT / "eurusd-data")], opener=FakeDukascopy()) == 1
    assert "inside the repository" in capsys.readouterr().err
