"""The EUR/USD minute export reduced to New York hour boundaries (research/intraday/fx.py)."""

from __future__ import annotations

import gzip
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from research.intraday.bars import IntradayDataError

from research.intraday import fx
from tests.research.intraday.fx_export import SPREAD, row, utc, write_fx_export

HOLD_OUT = date(2023, 1, 1)
MONDAY_WINTER, MONDAY_SUMMER = date(2020, 1, 6), date(2020, 7, 6)
GOOD = row(utc(MONDAY_WINTER, 2), 1.1, 1.1)


def ny(day: date, hour: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour)


def test_a_boundary_is_the_mid_of_the_open_of_the_minute_starting_at_it() -> None:
    out = fx.reduce([row(utc(MONDAY_WINTER, 2), 1.10000, 1.10100)], HOLD_OUT)
    assert out.opens == {ny(MONDAY_WINTER, 2): pytest.approx(1.10000 + SPREAD / 2)}


@pytest.mark.parametrize(
    ("utc_hour", "day"),
    [
        (7, date(2020, 1, 6)),  # both on winter time: New York is UTC-5
        (6, date(2020, 3, 10)),  # US on summer time, UK not yet: New York is UTC-4
        (6, date(2020, 7, 6)),  # both on summer time
        (6, date(2020, 10, 27)),  # UK back on winter time, US not yet: New York is UTC-4
        (7, date(2020, 11, 2)),  # both on winter time again
    ],
)
def test_the_02_00_boundary_stays_on_new_yorks_clock_through_daylight_saving(
    utc_hour: int, day: date
) -> None:
    moment = datetime(day.year, day.month, day.day, utc_hour, tzinfo=UTC)
    assert set(fx.reduce([row(moment, 1.1, 1.1)], HOLD_OUT).opens) == {ny(day, 2)}


def test_a_boundary_without_a_minute_keeps_the_last_close_before_it() -> None:
    rows = [row(utc(MONDAY_WINTER, 15, 30), 1.1, 1.2), row(utc(MONDAY_WINTER, 17, 5), 1.3, 1.3)]
    out = fx.reduce(rows, HOLD_OUT)
    assert ny(MONDAY_WINTER, 16) not in out.opens
    assert out.before[ny(MONDAY_WINTER, 16)] == pytest.approx(1.2 + SPREAD / 2)
    assert out.before[ny(MONDAY_WINTER, 17)] == pytest.approx(1.2 + SPREAD / 2)


def test_weekend_boundaries_are_not_kept() -> None:
    saturday = date(2020, 1, 11)
    rows = [row(utc(saturday, 2), 1.1, 1.1), row(utc(saturday, 4), 1.1, 1.1)]
    out = fx.reduce(rows, HOLD_OUT)
    assert (out.opens, out.before) == ({}, {})


def test_it_counts_minutes_crossed_quotes_and_the_new_york_dates() -> None:
    rows = [row(utc(MONDAY_WINTER, 2), 1.1, 1.1), row(utc(MONDAY_WINTER, 23), 1.1, 1.1, spread=-0.0002)]
    out = fx.reduce(rows, HOLD_OUT)
    assert (out.minutes, out.crossed, out.first_day, out.last_day) == (2, 1, MONDAY_WINTER, MONDAY_WINTER)


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ([row(utc(MONDAY_WINTER, 3), 1.1, 1.1), row(utc(MONDAY_WINTER, 2), 1.1, 1.1)], "out of order"),
        ([row(utc(MONDAY_WINTER, 2), 1.1, 1.1), row(utc(MONDAY_WINTER, 2), 1.1, 1.1)], "out of order"),
        ([row(datetime(2023, 1, 2, 7, tzinfo=UTC), 1.1, 1.1)], "hold-out start"),
        ([["2020-01-06T07:00:30Z", *row(utc(MONDAY_WINTER, 2), 1.1, 1.1)[1:]]], "on the minute"),
        ([["2020-01-06T07:00:00+01:00", *row(utc(MONDAY_WINTER, 2), 1.1, 1.1)[1:]]], "not a UTC"),
        ([row(utc(MONDAY_WINTER, 2), 1.1, 1.1)[:5]], "fields"),
        ([["2020-01-06 7am", *row(utc(MONDAY_WINTER, 2), 1.1, 1.1)[1:]]], "not a timestamp"),
        (
            [[*row(utc(MONDAY_WINTER, 2), 1.1, 1.1)[:4], "n/a", *row(utc(MONDAY_WINTER, 2), 1.1, 1.1)[5:]]],
            "number",
        ),
        ([], "no minutes"),
    ],
)
def test_unusable_rows_are_refused(rows: list[list[str]], message: str) -> None:
    with pytest.raises(IntradayDataError, match=message):
        fx.reduce(rows, HOLD_OUT)


def test_an_export_loads_through_its_manifest(tmp_path: Path) -> None:
    minutes = [(utc(date(2019, 12, 31), 2), 1.1, 1.1), (utc(MONDAY_WINTER, 2), 1.2, 1.2)]
    out = fx.load(write_fx_export(tmp_path / "x", minutes, problems=["a gap"]), HOLD_OUT)
    assert (len(out.manifest_sha256), out.minutes, out.problems) == (64, 2, ("a gap",))
    assert set(out.opens) == {ny(date(2019, 12, 31), 2), ny(MONDAY_WINTER, 2)}


def test_an_export_holding_the_hold_out_is_refused(tmp_path: Path) -> None:
    folder = write_fx_export(tmp_path / "x", [(utc(MONDAY_WINTER, 2), 1.1, 1.1)])
    (folder / "holdout").mkdir()
    with pytest.raises(IntradayDataError, match="hold-out data"):
        fx.load(folder, HOLD_OUT)


def test_a_file_with_another_header_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "eurusd-2020.csv.gz"
    path.write_bytes(gzip.compress(b"t_utc,open,close\n", mtime=0))
    with pytest.raises(IntradayDataError, match="header"):
        list(fx._rows([path]))


def test_an_export_without_eurusd_files_is_refused(tmp_path: Path) -> None:
    folder = write_fx_export(tmp_path / "x", [])
    with pytest.raises(IntradayDataError, match="eurusd"):
        fx.load(folder, HOLD_OUT)
