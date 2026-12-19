"""The minute export's loader: manifest checks, New York time, sessions and early closes (AC9)."""

from __future__ import annotations

import json
import shutil
from datetime import date, time
from pathlib import Path

import pytest
from research.intraday.bars import IntradayDataError, Minute

from research.intraday import bars
from tests.research.intraday.export import Day, synthetic_days, utc, write_minute_export

HOLD_OUT = date(2023, 1, 1)


def full_day(day: date, close: float = 101.0) -> Day:
    return Day(day, close, {time(9, 59): (100.0, 100.5, 1000.0), time(15, 30): (100.6, 100.7, 1000.0)})


@pytest.fixture(scope="module")
def export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    days = synthetic_days(date(2015, 12, 1), date(2016, 12, 30))
    return write_minute_export(tmp_path_factory.mktemp("spy"), days, minute_days=date(2016, 1, 4))


def test_the_export_loads_every_daily_session_with_its_regular_minutes(export: Path) -> None:
    loaded = bars.load(export, HOLD_OUT)
    first, january = loaded.sessions[0], next(s for s in loaded.sessions if s.day == date(2016, 1, 4))
    assert (first.day, first.minutes) == (date(2015, 12, 1), {})
    assert sorted(january.minutes) == [time(9, 30), time(9, 59), time(10, 29), time(12, 59), time(13, 0),
                                       time(15, 30), time(15, 45), time(15, 59)]  # fmt: skip


def test_a_listed_early_close_is_flagged(export: Path) -> None:
    flagged = [s.day for s in bars.load(export, HOLD_OUT).sessions if s.early_close]
    assert flagged == [date(2016, 11, 25)]


def test_new_york_time_follows_us_daylight_saving_in_the_weeks_uk_clocks_differ() -> None:
    # 2016-03-14: US clocks moved on 13 March, UK clocks on 27 March; 09:59 New York is 13:59 UTC
    assert bars.new_york("2016-03-14T13:59:00Z").time() == time(9, 59)
    assert bars.new_york("2016-03-11T14:59:00Z").time() == time(9, 59)  # winter: UTC-5


def test_new_york_time_follows_the_autumn_change_in_the_week_only_uk_clocks_moved() -> None:
    # 2016-11-01: UK clocks went back on 30 October, US clocks on 6 November
    assert bars.new_york("2016-11-01T13:59:00Z").time() == time(9, 59)
    assert bars.new_york("2016-11-07T14:59:00Z").time() == time(9, 59)


def test_a_timestamp_without_utc_is_refused() -> None:
    with pytest.raises(IntradayDataError, match="UTC"):
        bars.new_york("2016-03-14T13:59:00")


def test_extended_hours_minutes_are_dropped() -> None:
    rows = [
        {"t_utc": utc(date(2016, 3, 14), t), "open": "1", "close": "1", "volume": "1"}
        for t in (time(9, 29), time(9, 30), time(15, 59), time(16, 0))
    ]
    daily = [{"t_utc": utc(date(2016, 3, 14), time(0, 0)), "close": "1"}]
    (session,) = bars.sessions_from(daily, rows, HOLD_OUT, frozenset())
    assert sorted(session.minutes) == [time(9, 30), time(15, 59)]


def test_a_minute_bar_on_or_after_the_hold_out_start_is_refused() -> None:
    rows = [{"t_utc": utc(date(2023, 1, 3), time(10, 0)), "open": "1", "close": "1", "volume": "1"}]
    with pytest.raises(IntradayDataError, match="hold-out"):
        bars.sessions_from([], rows, HOLD_OUT, frozenset())


def test_a_daily_bar_on_or_after_the_hold_out_start_is_refused() -> None:
    with pytest.raises(IntradayDataError, match="hold-out"):
        bars.sessions_from([{"t_utc": utc(date(2023, 1, 3), time(0, 0)), "close": "1"}], [], HOLD_OUT)


def test_minutes_without_a_daily_bar_are_refused() -> None:
    rows = [{"t_utc": utc(date(2016, 3, 14), time(10, 0)), "open": "1", "close": "1", "volume": "1"}]
    with pytest.raises(IntradayDataError, match="without a daily bar"):
        bars.sessions_from([], rows, HOLD_OUT, frozenset())


def _volume_rows(day: date, afternoon: float) -> list[dict[str, str]]:
    return [
        {"t_utc": utc(day, time(10, 0)), "open": "1", "close": "1", "volume": "1000"},
        {"t_utc": utc(day, time(14, 0)), "open": "1", "close": "1", "volume": str(afternoon)},
    ]


def test_an_early_closes_closing_prints_in_its_1300_half_hour_do_not_count_as_trading() -> None:
    # 2016-11-25 in the real export: the 13:00 minute carries the 13:00 close's prints
    day = date(2016, 11, 25)
    daily = [{"t_utc": utc(day, time(0, 0)), "close": "1"}]
    rows = [
        {"t_utc": utc(day, time(10, 0)), "open": "1", "close": "1", "volume": "1000"},
        {"t_utc": utc(day, time(13, 0)), "open": "1", "close": "1", "volume": "400"},
        {"t_utc": utc(day, time(14, 0)), "open": "1", "close": "1", "volume": "30"},
    ]
    (session,) = bars.sessions_from(daily, rows, HOLD_OUT, frozenset({day}))
    assert session.early_close


def test_an_unlisted_session_with_a_quiet_afternoon_is_refused() -> None:
    daily = [{"t_utc": utc(date(2016, 3, 14), time(0, 0)), "close": "1"}]
    with pytest.raises(IntradayDataError, match="early close that isn't listed"):
        bars.sessions_from(daily, _volume_rows(date(2016, 3, 14), 100), HOLD_OUT, frozenset())


def test_a_listed_early_close_with_a_full_afternoon_is_refused() -> None:
    daily = [{"t_utc": utc(date(2016, 3, 14), time(0, 0)), "close": "1"}]
    with pytest.raises(IntradayDataError, match="full afternoon"):
        bars.sessions_from(
            daily, _volume_rows(date(2016, 3, 14), 900), HOLD_OUT, frozenset({date(2016, 3, 14)})
        )


def test_a_listed_early_close_that_is_no_session_in_the_data_is_refused() -> None:
    days = [date(2016, 3, 14), date(2016, 3, 16)]
    daily = [{"t_utc": utc(d, time(0, 0)), "close": "1"} for d in days]
    rows = [r for d in days for r in _volume_rows(d, 900)]
    with pytest.raises(IntradayDataError, match="not sessions"):
        bars.sessions_from(daily, rows, HOLD_OUT, frozenset({date(2016, 3, 15)}))


def test_the_early_close_list_covers_the_development_years_thanksgiving_fridays() -> None:
    fridays = {d for d in bars.EARLY_CLOSES if d.month == 11}
    assert len(fridays) == 10
    assert all(d.weekday() == 4 and 23 <= d.day <= 29 for d in fridays)


def test_a_holdout_folder_is_refused(export: Path, tmp_path: Path) -> None:
    copy = Path(shutil.copytree(export, tmp_path / "copy"))
    (copy / "holdout").mkdir()
    with pytest.raises(IntradayDataError, match="hold-out data"):
        bars.verify(copy, HOLD_OUT)


def test_a_changed_file_is_refused(export: Path, tmp_path: Path) -> None:
    copy = Path(shutil.copytree(export, tmp_path / "copy"))
    with (copy / "dev" / "daily.csv").open("a") as f:
        f.write("x\n")
    with pytest.raises(IntradayDataError, match="manifest hash"):
        bars.verify(copy, HOLD_OUT)


def test_a_file_the_manifest_does_not_list_is_refused(export: Path, tmp_path: Path) -> None:
    copy = Path(shutil.copytree(export, tmp_path / "copy"))
    (copy / "dev" / "extra.csv").write_text("t_utc\n")
    with pytest.raises(IntradayDataError, match="differs from its manifest"):
        bars.verify(copy, HOLD_OUT)


def test_another_hold_out_start_is_refused(export: Path, tmp_path: Path) -> None:
    copy = Path(shutil.copytree(export, tmp_path / "copy"))
    manifest = json.loads((copy / "manifest.json").read_text())
    (copy / "manifest.json").write_text(json.dumps({**manifest, "hold_out_start": "2024-01-01"}))
    with pytest.raises(IntradayDataError, match="hold_out_start"):
        bars.verify(copy, HOLD_OUT)


def test_the_official_close_is_the_adjusted_daily_bars_not_the_raw_ones(tmp_path: Path) -> None:
    write_minute_export(tmp_path / "x", [full_day(date(2016, 3, 14), close=123.0)])
    (session,) = bars.load(tmp_path / "x", HOLD_OUT, frozenset()).sessions
    assert (session.close, session.minutes[time(9, 59)]) == (123.0, Minute(100.0, 100.5, 1000.0))


def _with_manifest(export: Path, tmp_path: Path, **fields: object) -> Path:
    copy = Path(shutil.copytree(export, tmp_path / "copy"))
    manifest = json.loads((copy / "manifest.json").read_text())
    (copy / "manifest.json").write_text(json.dumps({**manifest, **fields}))
    return copy


def test_problems_the_export_did_not_accept_are_refused(export: Path, tmp_path: Path) -> None:
    copy = _with_manifest(export, tmp_path, problems=["2016-03-14: gap"], accept_problems=False)
    with pytest.raises(IntradayDataError, match="did not accept"):
        bars.verify(copy, HOLD_OUT)


def test_accepted_problems_are_carried_for_the_report(export: Path, tmp_path: Path) -> None:
    copy = _with_manifest(export, tmp_path, problems=["2016-03-14: gap"], accept_problems=True)
    assert bars.load(copy, HOLD_OUT).problems == ("2016-03-14: gap",)


def test_the_close_gap_is_the_median_over_full_sessions_with_a_1559_bar() -> None:
    def s(day: int, last: float, *, early: bool = False) -> bars.Session:
        return bars.Session(date(2016, 3, day), 100.0, {time(15, 59): Minute(1, last, 1)}, early)

    gap = bars.close_gap([s(14, 100.1), s(15, 99.8), s(16, 100.3), s(17, 50.0, early=True)])
    assert gap == pytest.approx(0.002)
