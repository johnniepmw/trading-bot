"""Offline tests for scripts/export_history.py: fake Yahoo and EODHD responses, no network."""

from __future__ import annotations

import importlib.util
import json
import math
import sys
import urllib.error
import urllib.parse
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("export_history", ROOT / "scripts" / "export_history.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


ex = load()
TODAY = date(2024, 6, 1)
DAYS = [date(2022, 12, 29), date(2022, 12, 30), date(2023, 1, 1), date(2023, 1, 3), date(2023, 1, 4)]


def stamp(d: date, hour: int = 8, minute: int = 0) -> int:
    return int(datetime(d.year, d.month, d.day, hour, minute, tzinfo=UTC).timestamp())


def yahoo(  # noqa: PLR0913 - a test builder with defaults
    days: list[date],
    closes: list[float],
    *,
    adj: list[float] | None = None,
    currency: str = "GBP",
    opens: list[float] | None = None,
    stamps: list[int] | None = None,
) -> bytes:
    return json.dumps(
        {
            "chart": {
                "result": [
                    {
                        "meta": {"currency": currency},
                        "timestamp": stamps or [stamp(d) for d in days],
                        "indicators": {
                            "quote": [{"open": opens or closes, "close": closes}],
                            "adjclose": [{"adjclose": adj or closes}],
                        },
                    }
                ]
            }
        }
    ).encode()


def eodhd(days: list[date], closes: list[float], *, adj: list[float] | None = None) -> bytes:
    rows = [
        {"date": d.isoformat(), "open": c, "close": c, "adjusted_close": a}
        for d, c, a in zip(days, closes, adj or closes, strict=True)
    ]
    return json.dumps(rows).encode()


KEY = "test-key-123"


def opener(pages: dict[str, bytes], fetched: list[str] | None = None):  # type: ignore[no-untyped-def]
    """Serves pages by the URL's last path part: Yahoo's AAA.L, EODHD's AAA.LSE."""

    def fetch(url: str) -> bytes:
        if fetched is not None:
            fetched.append(url)
        path = urllib.parse.urlparse(url).path
        symbol = urllib.parse.unquote(path.rsplit("/", 1)[-1])
        if "/api/div/" in path:
            symbol = f"div:{symbol}"  # EODHD's dividends, beside its prices
        if symbol in pages:
            return pages[symbol]
        raise ex.ExportError(f"unexpected symbol {symbol}")

    return fetch


ORIGINAL_MIN_CHECKED_DAYS = ex.MIN_CHECKED_DAYS


@pytest.fixture(autouse=True)
def few_days_suffice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "MIN_CHECKED_DAYS", 1)  # the fakes are a few days long; one test sets it back


SRC = ex.Source("AAA.L", "AAA.LSE", distributing=False)
FUND = ex.Fund("AAA", "trade", SRC, [])
CLOSES = [100.0, 101.0, 102.0, 103.0, 104.0]


def series(bars: list[tuple[date, float]], currency: str = "GBP", symbol: str = "X.L") -> object:
    return ex.Series(symbol, currency, [ex.Bar(d, c, c) for d, c in bars])


# --- universe ------------------------------------------------------------------------
def test_the_repo_universe_has_seven_trading_funds_and_ssac_as_benchmark_only() -> None:
    funds, hold_out = ex.load_universe()
    assert hold_out == date(2023, 1, 1)
    assert sorted(f.ticker for f in funds if f.role == "trade") == [
        "EMIM",
        "IGLT",
        "INXG",
        "SGLN",
        "VAGP",
        "VUKE",
        "VWRP",
    ]
    assert [f.ticker for f in funds if f.role == "benchmark"] == ["SSAC"]


def test_vagp_is_spliced_onto_the_vanguard_fund_on_the_same_index() -> None:
    vagp = next(f for f in ex.load_universe()[0] if f.ticker == "VAGP")
    assert [(p.yahoo, p.eodhd, p.distributing) for p in vagp.proxies] == [("0P0000KM24.L", None, False)]


def test_vwrps_proxy_comes_from_eodhd_too() -> None:
    vwrp = next(f for f in ex.load_universe()[0] if f.ticker == "VWRP")
    assert [(p.yahoo, p.eodhd, p.distributing) for p in vwrp.proxies] == [("VWRL.L", "VWRL.LSE", True)]


def test_every_fund_takes_its_own_prices_from_eodhd() -> None:
    assert [f.ticker for f in ex.load_universe()[0] if f.primary.eodhd != f"{f.ticker}.LSE"] == []


def test_vagp_is_the_distributing_class() -> None:
    vagp = next(f for f in ex.load_universe()[0] if f.ticker == "VAGP")
    # Vanguard factsheet: GBP Hedged Distributing, monthly; Yahoo's adjustment implies 2.24% a year
    assert vagp.primary.distributing is True


@pytest.mark.parametrize(
    ("field", "value"),
    [("ticker", "../../x"), ("ticker", "/home/u/x"), ("yahoo", "A.L/../.."), ("eodhd", "A.LSE?x=1")],
)
def test_unsafe_tickers_or_symbols_are_refused(tmp_path: Path, field: str, value: str) -> None:
    entry = {
        "ticker": "AAA",
        "role": "trade",
        "yahoo": "AAA.L",
        "eodhd": "AAA.LSE",
        "distributing": False,
    } | {field: value}
    body = (
        'hold_out_start = "2023-01-01"\n[[fund]]\n'
        + "".join(f"{k} = {json.dumps(v)}\n" for k, v in entry.items())
        + "proxies = []\n"
    )
    path = tmp_path / "u.toml"
    path.write_text(body)
    with pytest.raises(ex.ExportError, match="invalid"):
        ex.load_universe(path)


# --- Yahoo parsing ---------------------------------------------------------------------
def test_adjusted_closes_are_used_and_opens_adjusted_by_the_same_factor() -> None:
    s = ex.fetch_yahoo(
        "AAA.L",
        opener({"AAA.L": yahoo(DAYS[:2], [100.0, 110.0], adj=[50.0, 55.0], opens=[98.0, 108.0])}),
        TODAY,
    )
    assert [(b.open, b.close) for b in s.bars] == [(49.0, 50.0), (54.0, 55.0)]


def test_yahoo_pence_is_gbx_and_bad_rows_are_skipped_and_counted() -> None:
    body = json.loads(yahoo(DAYS[:4], [100.0, 101.0, 102.0, 103.0], currency="GBp"))
    quote = body["chart"]["result"][0]["indicators"]["quote"][0]
    quote["close"][1] = None
    quote["open"][2] = 0
    s = ex.fetch_yahoo("AAA.L", opener({"AAA.L": json.dumps(body).encode()}), TODAY)
    assert s.currency == "GBX" and [b.day for b in s.bars] == [DAYS[0], DAYS[3]] and s.skipped == 2


def test_non_finite_values_are_skipped_never_kept() -> None:
    body = yahoo(DAYS[:3], [100.0, 101.0, 102.0]).replace(b"101.0", b"NaN")
    s = ex.fetch_yahoo("AAA.L", opener({"AAA.L": body}), TODAY)
    assert all(math.isfinite(b.close) for b in s.bars) and s.skipped == 1


def test_dates_are_london_dates() -> None:
    late = stamp(date(2024, 5, 1), 23, 30)  # 23:30 UTC in summer is 00:30 next day in London
    s = ex.fetch_yahoo("AAA.L", opener({"AAA.L": yahoo([date(2024, 5, 1)], [1.0], stamps=[late])}), TODAY)
    assert s.bars[0].day == date(2024, 5, 2)


def test_todays_partial_bar_and_duplicate_rows_are_dropped() -> None:
    days = [date(2024, 5, 30), date(2024, 5, 31), date(2024, 5, 31), TODAY]
    s = ex.fetch_yahoo("AAA.L", opener({"AAA.L": yahoo(days, [1.0, 2.0, 2.1, 3.0])}), TODAY)
    assert [(b.day, b.close) for b in s.bars] == [(date(2024, 5, 30), 1.0), (date(2024, 5, 31), 2.1)]


@pytest.mark.parametrize(
    ("closes", "opens", "why"),
    [([100.0, 10_000.0], None, "jump"), ([100.0, 100.0], [100.0, 150.0], "open")],
)
def test_bad_series_are_refused_at_export_time(
    closes: list[float], opens: list[float] | None, why: str
) -> None:
    with pytest.raises(ex.ExportError, match=why):
        ex.fetch_yahoo("AAA.L", opener({"AAA.L": yahoo(DAYS[:2], closes, opens=opens)}), TODAY)


@pytest.mark.parametrize(
    "body",
    [
        b"{}",
        b'{"chart": {"result": []}}',
        b"not json",
        json.dumps({"chart": {"result": [{"meta": {"currency": "USD"}}]}}).encode(),
    ],
)
def test_an_unexpected_yahoo_response_is_an_export_error(body: bytes) -> None:
    with pytest.raises(ex.ExportError):
        ex.fetch_yahoo("AAA.L", opener({"AAA.L": body}), TODAY)


def test_mismatched_yahoo_arrays_are_an_export_error() -> None:
    body = json.loads(yahoo(DAYS[:2], [1.0, 2.0]))
    body["chart"]["result"][0]["indicators"]["quote"][0]["open"] = [1.0]
    with pytest.raises(ex.ExportError):
        ex.fetch_yahoo("AAA.L", opener({"AAA.L": json.dumps(body).encode()}), TODAY)


def test_implied_dividend_yield_is_measured() -> None:
    days = [date(2020, 1, 1), date(2021, 1, 1)]
    s = ex.fetch_yahoo("AAA.L", opener({"AAA.L": yahoo(days, [100.0, 100.0], adj=[97.0, 100.0])}), TODAY)
    assert s.yield_ == pytest.approx(100 / 97 - 1, abs=1e-3)


@pytest.mark.parametrize(
    ("distributing", "yield_", "bad"),
    [(False, 0.0, False), (False, 0.02, True), (True, 0.03, False), (True, 0.0, True), (True, 0.5, True)],
)
def test_dividend_yield_must_match_whether_the_series_distributes(
    distributing: bool, yield_: float, bad: bool
) -> None:
    s = ex.Series("A.L", "GBP", [ex.Bar(DAYS[0], 1.0, 1.0)], yield_=yield_)
    assert (ex.yield_problem(ex.Source("A.L", "a.uk", distributing), s) is not None) is bad


# --- splicing --------------------------------------------------------------------------
def test_a_proxy_is_spliced_under_the_fund_scaled_at_the_first_common_day() -> None:
    primary = series([(DAYS[1], 20.0), (DAYS[3], 21.0)], symbol="NEW.L")
    proxy = series([(DAYS[0], 900.0), (DAYS[1], 1000.0)], currency="GBX", symbol="OLD.L")
    bars, splices = ex.splice(primary, [proxy])
    assert [b.close for b in bars] == pytest.approx([18.0, 20.0, 21.0])  # 1000p = £10, scaled x2
    assert splices == [
        {
            "proxy": "OLD.L",
            "currency": "GBX",
            "until": "2022-12-30",
            "scaled_on": "2022-12-30",
            "ratio": "2.000000",
        }
    ]


def test_two_proxies_splice_newest_first_and_pounds_convert_to_pence() -> None:
    primary = series([(DAYS[3], 2000.0), (DAYS[4], 2100.0)], currency="GBX", symbol="NEW.L")
    middle = series([(DAYS[1], 9.0), (DAYS[3], 10.0)], currency="GBP", symbol="MID.L")  # £10 = 1000p, x2
    oldest = series([(DAYS[0], 4.0), (DAYS[1], 4.5)], currency="GBP", symbol="OLD.L")  # 450p vs 1800p, x4
    bars, splices = ex.splice(primary, [oldest, middle])
    assert [b.close for b in bars] == pytest.approx([1600.0, 1800.0, 2000.0, 2100.0])
    assert [s["proxy"] for s in splices] == ["MID.L", "OLD.L"]


def test_a_proxy_without_the_splice_day_is_an_error() -> None:
    with pytest.raises(ex.ExportError, match="no bar on"):
        ex.splice(series([(DAYS[3], 20.0)]), [series([(DAYS[0], 10.0)])])


# --- second source -----------------------------------------------------------------------
BARS = [ex.Bar(d, c, c) for d, c in zip(DAYS, CLOSES, strict=True)]


def test_the_comparison_ignores_scale_and_counts_disagreeing_days() -> None:
    same = ex.compare(BARS, {b.day: b.close * 2 for b in BARS})
    off = ex.compare(BARS, dict(zip(DAYS, [100.0, 101.0, 106.0, 103.0, 104.0], strict=True)))
    assert (same["disagreeing_days"], same["common_days"], same["coverage"]) == (0, 4, 1.0)
    assert off["disagreeing_days"] == 2 and off["worst"] == pytest.approx(0.0396, abs=1e-3)


def test_one_large_disagreement_in_a_long_history_is_a_problem() -> None:
    days = [date(2020, 1, 1).fromordinal(date(2020, 1, 1).toordinal() + i) for i in range(200)]
    bars = [ex.Bar(d, 100.0, 100.0) for d in days]
    second = {d: (50.0 if i == 100 else 100.0) for i, d in enumerate(days)}  # an unadjusted 2:1 split, say
    problems = ex.check_problems("AAA.L", ex.compare(bars, second))
    assert any("single day" in p for p in problems)


def test_a_second_source_covering_too_little_of_its_window_is_a_problem() -> None:
    problems = ex.check_problems("AAA.L", ex.compare(BARS, {b.day: b.close for b in [BARS[0], BARS[-1]]}))
    assert any("covers" in p for p in problems)


def test_only_the_second_sources_window_is_compared() -> None:
    check = ex.compare(BARS, {b.day: b.close for b in BARS[-3:]})  # a second source starting later
    assert (check["common_days"], check["coverage"]) == (2, 1.0)


def test_too_few_compared_days_is_a_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "MIN_CHECKED_DAYS", 200)
    problems = ex.check_problems("AAA.L", ex.compare(BARS, {b.day: b.close for b in BARS}))
    assert any("only 4 days compared" in p for p in problems)


def test_eodhd_bars_use_the_adjusted_close_with_the_open_scaled_alike() -> None:
    rows = [
        {"date": "2022-12-29", "open": 210.0, "close": 200.0, "adjusted_close": 100.0},
        {"date": TODAY.isoformat(), "open": 1.0, "close": 1.0, "adjusted_close": 1.0},  # today: dropped
    ]
    s = ex.fetch_eodhd("AAA.LSE", KEY, opener({"AAA.LSE": json.dumps(rows).encode()}), TODAY, "GBX")
    assert (s.currency, s.bars, s.skipped) == ("GBX", [ex.Bar(DAYS[0], 105.0, 100.0)], 0)


def test_an_eodhd_10x_jump_is_refused() -> None:
    with pytest.raises(ex.ExportError, match="jump"):
        ex.fetch_eodhd("AAA.LSE", KEY, opener({"AAA.LSE": eodhd(DAYS[:2], [100.0, 10_000.0])}), TODAY, "GBP")


def test_an_eodhd_open_far_from_its_close_is_replaced_by_the_close_and_recorded() -> None:
    # ISF.LSE 2002-07-12 in the owner's run: older LSE opens can be wrong, as they can be missing
    rows = [{"date": "2022-12-29", "open": 150.0, "close": 200.0, "adjusted_close": 100.0}]
    s = ex.fetch_eodhd("AAA.LSE", KEY, opener({"AAA.LSE": json.dumps(rows).encode()}), TODAY, "GBP")
    assert (s.bars, s.opens_filled, s.bad_opens) == ([ex.Bar(DAYS[0], 100.0, 100.0)], 0, [DAYS[0]])


def test_an_eodhd_row_without_an_open_keeps_its_close_and_is_counted() -> None:
    rows = [{"date": "2022-12-29", "open": 0, "close": 200.0, "adjusted_close": 100.0}]
    s = ex.fetch_eodhd("AAA.LSE", KEY, opener({"AAA.LSE": json.dumps(rows).encode()}), TODAY, "GBP")
    assert (s.bars, s.skipped, s.opens_filled) == ([ex.Bar(DAYS[0], 100.0, 100.0)], 0, 1)


def test_eodhd_measures_dividend_yields_like_yahoo() -> None:
    days = [date(2020, 12, 31), date(2021, 6, 30), date(2021, 12, 31), date(2022, 12, 30)]
    body = eodhd(days, [100.0] * 4, adj=[90.0, 92.0, 94.5, 94.5])
    s = ex.fetch_eodhd("AAA.LSE", KEY, opener({"AAA.LSE": body}), TODAY, "GBP")
    assert s.yearly == pytest.approx({2021: 94.5 / 90 - 1, 2022: 0.0})


def test_unusable_eodhd_rows_are_skipped_and_counted() -> None:
    rows = json.loads(eodhd(DAYS, CLOSES))
    rows[1]["adjusted_close"], rows[2]["close"] = None, True
    s = ex.fetch_eodhd("AAA.LSE", KEY, opener({"AAA.LSE": json.dumps(rows).encode()}), TODAY, "GBP")
    assert (len(s.bars), s.skipped) == (3, 2)


def test_eodhd_is_asked_for_its_full_history_up_to_yesterday() -> None:
    fetched: list[str] = []
    ex.fetch_eodhd("AAA.LSE", KEY, opener({"AAA.LSE": eodhd(DAYS, CLOSES)}, fetched), TODAY, "GBP")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(fetched[0]).query)
    assert (query["from"], query["to"], query["api_token"]) == (["1990-01-01"], ["2024-05-31"], [KEY])


@pytest.mark.parametrize("body", [b"<html>", b'{"error": "x"}', b'[{"date": "2024-01-02"}]', b"[]"])
def test_an_unexpected_eodhd_response_is_an_export_error_without_the_body(body: bytes) -> None:
    with pytest.raises(ex.ExportError, match="EODHD") as raised:
        ex.fetch_eodhd("AAA.LSE", KEY, opener({"AAA.LSE": body}), TODAY, "GBP")
    assert "html" not in str(raised.value) and "error" not in str(raised.value)


def test_a_failed_fetch_never_shows_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object, **__: object) -> bytes:  # the error type that holds the full URL
        raise urllib.error.HTTPError(
            f"https://eodhd.com/api/eod/AAA.LSE?api_token={KEY}", 401, "No", {}, None
        )  # type: ignore[arg-type]

    monkeypatch.setattr(ex._URLOPENER, "open", refuse)
    with pytest.raises(ex.ExportError, match=r"eodhd\.com/api/eod/AAA\.LSE") as raised:
        ex.default_opener(f"https://eodhd.com/api/eod/AAA.LSE?api_token={KEY}")
    assert KEY not in str(raised.value) and raised.value.__cause__ is None


def test_a_refused_redirect_never_shows_the_key() -> None:
    with pytest.raises(ex.ExportError, match="refusing") as raised:
        ex.check_url(f"https://evil.example/x?api_token={KEY}")
    assert KEY not in str(raised.value)


# --- export --------------------------------------------------------------------------------
def pages(eodhd_closes: list[float] | None = None) -> dict[str, bytes]:
    return {"AAA.L": yahoo(DAYS, CLOSES), "AAA.LSE": eodhd(DAYS, eodhd_closes or CLOSES)}


def test_export_splits_dev_and_hold_out_at_the_boundary_with_a_manifest(tmp_path: Path) -> None:
    out = tmp_path / "export"
    manifest = ex.export([FUND], date(2023, 1, 1), out, opener(pages()), TODAY, eodhd_key=KEY)
    dev = (out / "dev" / "AAA.csv").read_text().splitlines()
    held = (out / "holdout" / "AAA.csv").read_text().splitlines()
    assert dev[0] == "date,open,close,currency"
    assert [line[:10] for line in dev[1:]] == ["2022-12-29", "2022-12-30"]
    assert [line[:10] for line in held[1:]] == [
        "2023-01-01",
        "2023-01-03",
        "2023-01-04",
    ]  # the start day is hold-out
    assert (
        json.loads((out / "manifest.json").read_text())["funds"]["AAA"]["dev_sha256"]
        == manifest["funds"]["AAA"]["dev_sha256"]
    )


def test_export_refuses_a_folder_that_already_has_files(tmp_path: Path) -> None:
    (tmp_path / "keep.csv").write_text("mine")
    with pytest.raises(ex.ExportError, match="not empty"):
        ex.export([FUND], date(2023, 1, 1), tmp_path, opener(pages()), TODAY, eodhd_key=KEY)
    assert (tmp_path / "keep.csv").read_text() == "mine"


def test_a_disagreement_writes_nothing_and_touches_nothing_else(tmp_path: Path) -> None:
    (tmp_path / "other.csv").write_text("someone else's")
    out = tmp_path / "export"
    with pytest.raises(ex.ExportError, match="disagree"):
        ex.export(
            [FUND],
            date(2023, 1, 1),
            out,
            opener(pages([100.0, 120.0, 90.0, 103.0, 104.0])),
            TODAY,
            eodhd_key=KEY,
        )
    assert not out.exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["other.csv"]  # no temp folder left either


def test_a_failure_part_way_leaves_no_partial_export(tmp_path: Path) -> None:
    second = ex.Fund("BBB", "trade", ex.Source("BBB.L", "BBB.LSE", distributing=False), [])
    out = tmp_path / "export"
    with pytest.raises(ex.ExportError):
        ex.export(
            [FUND, second], date(2023, 1, 1), out, opener(pages()), TODAY, eodhd_key=KEY
        )  # BBB has no pages
    assert not out.exists() and list(tmp_path.iterdir()) == []


def test_an_override_writes_and_records_the_problems(tmp_path: Path) -> None:
    out = tmp_path / "export"
    manifest = ex.export(
        [FUND],
        date(2023, 1, 1),
        out,
        opener(pages([100.0, 120.0, 90.0, 103.0, 104.0])),
        TODAY,
        eodhd_key=KEY,
        accept_problems=True,
    )
    assert manifest["accept_problems"] is True and manifest["problems"]


def test_eodhds_prices_are_written_and_yahoo_only_checks_them(tmp_path: Path) -> None:
    out = tmp_path / "export"
    p = {
        "AAA.L": yahoo(DAYS, CLOSES),
        "AAA.LSE": eodhd(DAYS, [c * 1.01 for c in CLOSES]),
    }  # 1%: within the level check
    manifest = ex.export([FUND], date(2023, 1, 1), out, opener(p), TODAY, eodhd_key=KEY)
    assert (out / "dev" / "AAA.csv").read_text().splitlines()[1] == "2022-12-29,101.000000,101.000000,GBP"
    check = manifest["funds"]["AAA"]["sources"]["AAA.LSE"]
    assert (check["used"], check["cross_check"], check["disagreeing_days"]) == (
        "EODHD AAA.LSE",
        "Yahoo AAA.L",
        0,
    )


def test_a_series_without_an_eodhd_symbol_is_yahoos_alone_and_never_sent_to_eodhd(tmp_path: Path) -> None:
    fund = ex.Fund("AAA", "trade", SRC, [ex.Source("OLD.L", None, distributing=False)])
    fetched: list[str] = []
    p = pages() | {"OLD.L": yahoo(DAYS[:3], [50.0, 51.0, 51.5])}
    manifest = ex.export(
        [fund], date(2023, 1, 1), tmp_path / "export", opener(p, fetched), TODAY, eodhd_key=KEY
    )
    sources = manifest["funds"]["AAA"]["sources"]
    assert (sources["OLD.L"]["used"], sources["OLD.L"]["cross_check"]) == (
        "Yahoo OLD.L",
        "none (Yahoo alone)",
    )
    assert "Yahoo's alone" in manifest["cross_check"]
    assert [u for u in fetched if "eodhd.com" in u and "OLD" in u] == []


def test_a_yahoo_only_series_still_has_its_dividends_checked(tmp_path: Path) -> None:
    days = [date(2021, 1, 4), date(2022, 1, 4), date(2023, 1, 4)]
    old = ex.Source("OLD.L", None, distributing=False)
    p = {
        "AAA.L": yahoo(days, [100.0] * 3),
        "AAA.LSE": eodhd(days, [100.0] * 3),
        "OLD.L": yahoo(days, [100.0] * 3, adj=[90.0, 95.0, 100.0]),
    }
    with pytest.raises(ex.ExportError, match=r"OLD\.L: marked accumulating"):
        ex.export(
            [ex.Fund("AAA", "trade", SRC, [old])],
            date(2023, 1, 1),
            tmp_path / "x",
            opener(p),
            TODAY,
            eodhd_key=KEY,
        )


def test_eodhd_history_before_yahoos_is_named_as_unchecked() -> None:
    early = ex.Bar(date(2022, 10, 3), 99.0, 99.0)
    _, problems = ex._cross_check(
        ex.Series("AAA.LSE", "GBP", [early, *BARS]), ex.Series("AAA.L", "GBP", BARS), TODAY
    )
    assert any("no Yahoo data to check it" in p for p in problems)


@pytest.mark.parametrize(
    "body",
    [b"[" * 5000, b'[{"date": "2022-12-29", "open": 1, "close": 1' + b"0" * 400 + b', "adjusted_close": 1}]'],
)
def test_hostile_eodhd_json_is_an_export_error_not_a_crash(body: bytes) -> None:
    with pytest.raises(ex.ExportError):
        ex.fetch_eodhd("AAA.LSE", KEY, opener({"AAA.LSE": body}), TODAY, "GBP")


def test_a_level_gap_from_yahoo_is_a_problem() -> None:
    used = ex.Series(
        "AAA.LSE", "GBP", [ex.Bar(b.day, b.open * 100, b.close * 100) for b in BARS]
    )  # pence as pounds
    _, problems = ex._cross_check(used, ex.Series("AAA.L", "GBP", BARS), TODAY)
    assert any("different units" in p for p in problems)


def start_problems(yahoo_first: date, today: date) -> list[str]:
    early = ex.Bar(yahoo_first, 99.0, 99.0)
    _, problems = ex._cross_check(
        ex.Series("AAA.LSE", "GBP", BARS), ex.Series("AAA.L", "GBP", [early, *BARS]), today
    )
    return problems


def test_eodhd_history_starting_within_a_year_of_today_and_after_yahoos_looks_like_a_free_plan() -> None:
    assert any("free-plan key" in p for p in start_problems(date(2022, 10, 3), today=date(2023, 6, 1)))


def test_eodhd_history_starting_a_month_after_yahoos_years_ago_is_no_problem() -> None:
    # VJPN.LSE in the owner's run: EODHD from 2013-06-24, Yahoo from 2013-05-21
    assert start_problems(date(2022, 11, 25), today=date(2026, 12, 5)) == []


def test_eodhd_history_starting_over_a_year_after_yahoos_is_a_problem() -> None:
    problems = start_problems(date(2021, 6, 1), today=date(2026, 12, 5))
    assert problems == ["AAA.LSE: EODHD starts 2022-12-29, 576 days after Yahoo's 2021-06-01"]


def test_the_key_is_never_written(tmp_path: Path) -> None:
    out = tmp_path / "export"
    ex.export([FUND], date(2023, 1, 1), out, opener(pages()), TODAY, eodhd_key=KEY)
    assert [f for f in out.rglob("*") if f.is_file() and KEY in f.read_text()] == []


def test_the_export_needs_an_eodhd_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ex.getpass, "getpass", lambda _prompt: "  ")
    assert ex.main(["--out", str(tmp_path / "export")], opener=opener({})) == 1
    assert "EODHD key missing" in capsys.readouterr().err


@pytest.mark.parametrize("inside", ["history", "research/data"])
def test_the_export_refuses_any_folder_inside_the_repo(
    capsys: pytest.CaptureFixture[str], inside: str
) -> None:
    assert ex.main(["--out", str(ROOT / inside)], opener=opener({})) == 1
    assert "inside the repository" in capsys.readouterr().err


def test_the_key_typed_at_the_prompt_reaches_eodhd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(ex.getpass, "getpass", lambda _prompt: f" {KEY}\n")
    monkeypatch.setattr(ex, "load_universe", lambda: ([FUND], date(2023, 1, 1)))
    fetched: list[str] = []
    assert ex.main(["--out", str(tmp_path / "export")], opener=boe_opener(series_pages(), fetched)) == 0
    eodhd_urls = [u for u in fetched if "eodhd.com" in u]
    assert [urllib.parse.parse_qs(urllib.parse.urlparse(u).query)["api_token"] for u in eodhd_urls] == [[KEY]]


def test_the_real_minimum_of_compared_days_is_200() -> None:
    assert ORIGINAL_MIN_CHECKED_DAYS == 200  # read before the fixture lowers it


def test_list_mode_reports_yahoo_ranges_and_failures() -> None:
    funds = [ex.Fund("AAA", "trade", SRC, [ex.Source("OLD.L", None, distributing=True)])]
    lines = ex.list_symbols(funds, opener({"AAA.L": yahoo(DAYS[:2], [1.0, 2.0])}), TODAY)
    assert any("OLD.L" in line and "FAILED" in line for line in lines)
    assert any("AAA.L" in line and "2022-12-29 .. 2022-12-30" in line for line in lines)


def test_list_mode_spends_no_eodhd_calls() -> None:
    fetched: list[str] = []
    ex.list_symbols([FUND], opener({"AAA.L": yahoo(DAYS[:2], [1.0, 2.0])}, fetched), TODAY)
    assert [u for u in fetched if "eodhd.com" in u] == []


@pytest.mark.parametrize(
    "url", ["http://eodhd.com/x", "https://stooq.com/x", "https://evil.example/x", "file:///etc/passwd"]
)
def test_only_https_on_the_two_data_hosts_is_fetched_including_redirects(url: str) -> None:
    with pytest.raises(ex.ExportError, match="refusing"):
        ex.check_url(url)


def test_a_dividend_adjustment_on_a_fund_marked_accumulating_refuses_the_export(tmp_path: Path) -> None:
    # e.g. a dividend recorded in pounds against a pence price: the adjustment is wrong
    days = [date(2021, 1, 4), date(2022, 1, 4), date(2023, 1, 4)]
    p = {
        "AAA.L": yahoo(days, [100.0, 100.0, 100.0]),
        "AAA.LSE": eodhd(days, [100.0, 100.0, 100.0], adj=[90.0, 95.0, 100.0]),
    }
    with pytest.raises(ex.ExportError, match="accumulating"):
        ex.export([FUND], date(2023, 1, 1), tmp_path / "export", opener(p), TODAY, eodhd_key=KEY)


def test_a_distributing_series_with_a_year_of_no_dividends_is_a_problem() -> None:
    # the average looks plausible, but 2022's dividends are missing (e.g. recorded in the wrong unit)
    s = ex.Series("A.L", "GBP", [ex.Bar(DAYS[0], 1.0, 1.0)], yield_=0.02, yearly={2021: 0.04, 2022: 0.0})
    problem = ex.yield_problem(ex.Source("A.L", "A.LSE", distributing=True), s)
    assert problem is not None and "2022" in problem


def test_yearly_yields_are_measured_from_year_end_to_year_end() -> None:
    days = [date(2020, 12, 31), date(2021, 6, 30), date(2021, 12, 31), date(2022, 12, 30)]
    body = yahoo(days, [100.0] * 4, adj=[90.0, 92.0, 94.5, 94.5])
    s = ex.fetch_yahoo("AAA.L", opener({"AAA.L": body}), TODAY)
    assert s.yearly == pytest.approx({2021: 94.5 / 90 - 1, 2022: 0.0})


def test_too_many_skipped_rows_refuse_the_export(tmp_path: Path) -> None:
    rows = json.loads(eodhd(DAYS, CLOSES))
    rows[1]["adjusted_close"] = None  # 1 of 5 rows: 20%
    p = {"AAA.L": yahoo(DAYS, CLOSES), "AAA.LSE": json.dumps(rows).encode()}
    with pytest.raises(ex.ExportError, match="skipped"):
        ex.export([FUND], date(2023, 1, 1), tmp_path / "export", opener(p), TODAY, eodhd_key=KEY)


def test_the_redirect_guard_is_wired_into_the_opener() -> None:
    assert any(isinstance(h, ex._SafeRedirect) for h in ex._URLOPENER.handlers)


def test_a_symbol_with_a_trailing_newline_is_refused(tmp_path: Path) -> None:
    body = (
        'hold_out_start = "2023-01-01"\n[[fund]]\nticker = "AAA\\n"\nrole = "trade"\n'
        'yahoo = "AAA.L"\neodhd = "AAA.LSE"\ndistributing = false\nproxies = []\n'
    )
    path = tmp_path / "u.toml"
    path.write_text(body)
    with pytest.raises(ex.ExportError, match="invalid"):
        ex.load_universe(path)


def test_a_bad_timestamp_is_an_export_error() -> None:
    body = json.loads(yahoo(DAYS[:1], [1.0]))
    body["chart"]["result"][0]["timestamp"] = ["soon"]
    with pytest.raises(ex.ExportError):
        ex.fetch_yahoo("AAA.L", opener({"AAA.L": json.dumps(body).encode()}), TODAY)


# --- step 0 of the experiment platform: catalogue, USD proxies, GBP/USD and Bank Rate ------
SPEC_A_BUCKETS = [
    "VUSA",
    "EQQQ",
    "VERX",
    "VUKE",
    "VMID",
    "VJPN",
    "VAPX",
    "EMIM",
    "IWDP",
    "IGLT",
    "INXG",
    "SLXX",
    "VAGP",
    "SGLN",
    "CMOP",
]


def test_the_catalogue_holds_every_spec_a_bucket_and_spec_bs_sleeve() -> None:
    tickers = {f.ticker for f in ex.load_universe()[0] if f.role in {"trade", "research"}}
    assert set(SPEC_A_BUCKETS) <= tickers and {"VUSA", "VERX", "VUKE", "EMIM"} <= tickers


def test_research_funds_never_join_the_traded_seven() -> None:
    roles = {f.ticker: f.role for f in ex.load_universe()[0]}
    assert {t for t in SPEC_A_BUCKETS if roles[t] == "trade"} == {
        "VUKE",
        "EMIM",
        "IGLT",
        "INXG",
        "VAGP",
        "SGLN",
    }


def test_the_catalogue_still_has_exactly_the_seven_traded_funds() -> None:
    from research import catalogue  # noqa: PLC0415 - the research catalogue, beside the export script

    roles = catalogue.load().roles
    assert sorted(t for t, r in roles.items() if r == "trade") == [
        "EMIM",
        "IGLT",
        "INXG",
        "SGLN",
        "VAGP",
        "VUKE",
        "VWRP",
    ]


def test_a_chosen_proxy_is_no_longer_a_candidate() -> None:
    funds = ex.load_universe()[0]
    assert all({p.yahoo for p in f.proxies}.isdisjoint(c.yahoo for c in f.candidates) for f in funds)


def test_us_symbols_are_bare_on_yahoo_and_dot_us_on_eodhd() -> None:
    sources = [s for f in ex.load_universe()[0] for s in (*f.proxies, *f.candidates)]
    us = [c for c in sources if c.eodhd and c.eodhd.endswith(".US")]
    assert us and all(c.eodhd == f"{c.yahoo}.US" for c in us)


def universe_file(tmp_path: Path, distributing: str) -> Path:
    path = tmp_path / "u.toml"
    path.write_text(
        'hold_out_start = "2023-01-01"\n[[fund]]\nticker = "AAA"\nrole = "research"\nyahoo = "AAA.L"\n'
        f"distributing = {distributing}\nproxies = []\n"
        'candidates = [{ yahoo = "SPY", eodhd = "SPY.US", distributing = "irregular" }]\n'
    )
    return path


def test_a_research_fund_with_candidates_loads(tmp_path: Path) -> None:
    (fund,), _ = ex.load_universe(universe_file(tmp_path, "true"))
    assert (fund.role, fund.candidates) == ("research", [ex.Source("SPY", "SPY.US", "irregular")])


def test_an_unknown_distributing_value_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ex.ExportError, match="distributing"):
        ex.load_universe(universe_file(tmp_path, '"sometimes"'))


def test_candidates_are_never_fetched_by_the_export(tmp_path: Path) -> None:
    fund = ex.Fund("AAA", "research", SRC, [], [ex.Source("CAND.L", "CAND.LSE", distributing=False)])
    fetched: list[str] = []
    ex.export([fund], date(2023, 1, 1), tmp_path / "export", opener(pages(), fetched), TODAY, eodhd_key=KEY)
    assert [u for u in fetched if "CAND" in u] == []


def test_list_mode_tags_own_proxy_and_candidate_lines() -> None:
    fund = ex.Fund("AAA", "research", SRC, [], [ex.Source("CAND.L", None, distributing=False)])
    lines = ex.list_symbols(
        [fund], opener({"AAA.L": yahoo(DAYS[:2], [1.0, 2.0]), "CAND.L": yahoo(DAYS[:2], [1.0, 2.0])}), TODAY
    )
    assert [line.split()[1] for line in lines] == ["own/research", "candidate"]


def test_an_irregular_payer_skips_the_yearly_check() -> None:
    s = ex.Series("QQQ", "USD", [], yield_=0.005, yearly={2001: 0.0, 2010: 0.01})
    assert ex.yield_problem(ex.Source("QQQ", "QQQ.US", "irregular"), s) is None


def test_an_irregular_payer_still_has_its_overall_yield_capped() -> None:
    s = ex.Series("QQQ", "USD", [], yield_=0.2)
    assert "irregular" in (ex.yield_problem(ex.Source("QQQ", "QQQ.US", "irregular"), s) or "")


FX = {date(2022, 12, 29): 1.25, date(2022, 12, 30): 1.20}  # US dollars per pound


def test_a_usd_proxy_is_converted_to_pence_at_that_days_rate() -> None:
    primary = series([(DAYS[1], 1000.0), (DAYS[3], 1010.0)], currency="GBX", symbol="NEW.L")
    proxy = series([(DAYS[0], 25.0), (DAYS[1], 24.0)], currency="USD", symbol="SPY")
    bars, splices = ex.splice(primary, [proxy], FX)
    # $25 / 1.25 = £20 = 2000p; $24 / 1.20 = 2000p, scaled to 1000p: x0.5
    assert [b.close for b in bars] == pytest.approx([1000.0, 1000.0, 1010.0])
    assert splices[0]["currency"] == "USD" and splices[0]["ratio"] == "0.500000"


def test_a_day_without_a_bank_of_england_rate_uses_the_latest_earlier_one() -> None:
    proxy = series([(DAYS[3], 12.0)], currency="USD", symbol="SPY")  # 2023-01-03: last rate 1.20
    assert ex._in_currency(proxy, "GBP", FX)[0].close == pytest.approx(10.0)


def test_a_usd_proxy_before_the_first_rate_is_an_error() -> None:
    proxy = series([(date(2022, 1, 4), 12.0)], currency="USD", symbol="SPY")
    with pytest.raises(ex.ExportError, match="no GBP/USD rate"):
        ex._in_currency(proxy, "GBP", FX)


def test_a_usd_proxy_without_a_gbp_usd_series_is_an_error() -> None:
    with pytest.raises(ex.ExportError, match="no GBP/USD series"):
        ex.splice(series([(DAYS[1], 10.0)]), [series([(DAYS[0], 9.0), (DAYS[1], 9.0)], currency="USD")])


def test_a_us_proxy_is_scaled_on_the_first_day_both_trade_when_the_first_london_day_is_a_us_holiday() -> None:
    primary = series([(DAYS[1], 20.0), (DAYS[3], 22.0)], symbol="NEW.L")  # 30 Dec, 3 Jan
    proxy = series([(DAYS[0], 10.0), (DAYS[3], 11.0)], symbol="OLD.L")  # no bar on 30 Dec
    bars, splices = ex.splice(primary, [proxy])
    assert [(b.day, b.close) for b in bars] == [(DAYS[0], 20.0), (DAYS[1], 20.0), (DAYS[3], 22.0)]
    assert (splices[0]["until"], splices[0]["scaled_on"]) == ("2022-12-30", "2023-01-03")


def test_a_proxy_whose_first_common_day_is_over_a_week_late_is_an_error() -> None:
    primary = series([(date(2023, 1, 3), 20.0), (date(2023, 1, 11), 21.0)])
    proxy = series([(date(2023, 1, 2), 9.0), (date(2023, 1, 11), 10.0)])
    with pytest.raises(ex.ExportError, match="no bar on 2023-01-03 or the 7 days"):
        ex.splice(primary, [proxy])


def boe(code: str, rows: list[tuple[str, float]]) -> bytes:
    return ("\ufeffDATE," + code + "\r\n" + "".join(f"{d},{v}\r\n" for d, v in rows)).encode()


GBPUSD = ex.RateSeries("GBPUSD", "XUDLUSS", "USD per GBP", (0.5, 3.5), "GBPUSD=X")
BANKRATE = ex.RateSeries("BANKRATE", "IUDBEDR", "percent", (0.0, 20.0), None)
FX_ROWS = [("29 Dec 2022", 1.2), ("30 Dec 2022", 1.21), ("03 Jan 2023", 1.2), ("04 Jan 2023", 1.19)]


def boe_opener(pages_: dict[str, bytes], fetched: list[str] | None = None):  # type: ignore[no-untyped-def]
    """Yahoo and EODHD by the URL's last path part; the Bank of England by its series code."""
    plain: Callable[[str], bytes] = opener(pages_, fetched)

    def fetch(url: str) -> bytes:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if "SeriesCodes" in query:
            if fetched is not None:
                fetched.append(url)
            code = query["SeriesCodes"][0]
            if code in pages_:
                return pages_[code]
            raise ex.ExportError(f"unexpected series {code}")
        return plain(url)

    return fetch


def test_bank_of_england_csv_is_parsed_and_todays_value_dropped() -> None:
    body = boe("XUDLUSS", [*FX_ROWS, ("01 Jun 2024", 1.3)])
    values = ex.fetch_boe(GBPUSD, boe_opener({"XUDLUSS": body}), TODAY)
    assert values == {
        date(2022, 12, 29): 1.2,
        date(2022, 12, 30): 1.21,
        date(2023, 1, 3): 1.2,
        date(2023, 1, 4): 1.19,
    }


def test_the_bank_of_england_url_asks_for_the_series_since_1975_without_a_key() -> None:
    fetched: list[str] = []
    ex.fetch_boe(BANKRATE, boe_opener({"IUDBEDR": boe("IUDBEDR", [("02 Jan 1975", 11.5)])}, fetched), TODAY)
    assert fetched == [
        "https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp?csv.x=yes"
        "&Datefrom=01/Jan/1975&Dateto=now&SeriesCodes=IUDBEDR&CSVF=TN&UsingCodes=Y&VPD=Y&VFD=N"
    ]


@pytest.mark.parametrize(
    "body",
    [b"<html>error</html>", b"DATE,OTHER\n02 Jan 1975,1.0\n", b"DATE,IUDBEDR\n1975-01-02,x\n", b"\xff\xfe"],
)
def test_an_unexpected_bank_of_england_response_is_an_export_error(body: bytes) -> None:
    with pytest.raises(ex.ExportError, match="unexpected Bank of England response"):
        ex.fetch_boe(BANKRATE, boe_opener({"IUDBEDR": body}), TODAY)


@pytest.mark.parametrize("value", [-0.5, 25.0, float("nan")])
def test_a_bank_rate_outside_its_bounds_is_refused(value: float) -> None:
    with pytest.raises(ex.ExportError, match="outside"):
        ex.fetch_boe(BANKRATE, boe_opener({"IUDBEDR": boe("IUDBEDR", [("02 Jan 1975", value)])}), TODAY)


def test_an_empty_bank_of_england_series_is_refused() -> None:
    with pytest.raises(ex.ExportError, match="no values"):
        ex.fetch_boe(BANKRATE, boe_opener({"IUDBEDR": boe("IUDBEDR", [("01 Jun 2024", 4.0)])}), TODAY)


def series_pages(yahoo_fx: list[float] | None = None) -> dict[str, bytes]:
    fx_days = [date(2022, 12, 29), date(2022, 12, 30), date(2023, 1, 3), date(2023, 1, 4)]
    return pages() | {
        "XUDLUSS": boe("XUDLUSS", FX_ROWS),
        "IUDBEDR": boe("IUDBEDR", [("29 Dec 2022", 3.5), ("03 Jan 2023", 3.5)]),
        "GBPUSD=X": yahoo(fx_days, yahoo_fx or [1.2, 1.21, 1.2, 1.19], currency="USD"),
    }


def test_the_export_writes_gbp_usd_and_bank_rate_split_at_the_hold_out(tmp_path: Path) -> None:
    out = tmp_path / "export"
    manifest = ex.export(
        [FUND],
        date(2023, 1, 1),
        out,
        boe_opener(series_pages()),
        TODAY,
        eodhd_key=KEY,
        series=(GBPUSD, BANKRATE),
    )
    assert (out / "dev" / "series" / "BANKRATE.csv").read_text().splitlines() == [
        "date,value",
        "2022-12-29,3.500000",
    ]
    assert (out / "holdout" / "series" / "GBPUSD.csv").read_text().splitlines()[1:] == [
        "2023-01-03,1.200000",
        "2023-01-04,1.190000",
    ]
    assert (manifest["series"]["GBPUSD"]["cross_check"], manifest["series"]["BANKRATE"]["cross_check"]) == (
        "Yahoo GBPUSD=X",
        "none (the official source)",
    )


def test_series_files_stay_out_of_the_old_runners_dev_glob(tmp_path: Path) -> None:
    out = tmp_path / "export"
    ex.export(
        [FUND],
        date(2023, 1, 1),
        out,
        boe_opener(series_pages()),
        TODAY,
        eodhd_key=KEY,
        series=(GBPUSD, BANKRATE),
    )
    assert sorted(p.name for p in (out / "dev").glob("*.csv")) == ["AAA.csv"]


def test_gbp_usd_disagreeing_with_yahoo_refuses_the_export(tmp_path: Path) -> None:
    with pytest.raises(ex.ExportError, match="XUDLUSS"):
        ex.export(
            [FUND],
            date(2023, 1, 1),
            tmp_path / "e",
            boe_opener(series_pages([1.2, 1.5, 1.2, 1.19])),
            TODAY,
            eodhd_key=KEY,
            series=(GBPUSD,),
        )


def test_gbp_usd_at_a_different_level_from_yahoo_is_a_problem(tmp_path: Path) -> None:
    manifest = ex.export(
        [FUND],
        date(2023, 1, 1),
        tmp_path / "e",
        boe_opener(series_pages([1.32, 1.331, 1.32, 1.309])),
        TODAY,
        eodhd_key=KEY,
        series=(GBPUSD,),
        accept_problems=True,
    )
    assert any("from Yahoo's" in p for p in manifest["problems"])


def test_the_export_converts_a_usd_proxy_with_the_exported_rate(tmp_path: Path) -> None:
    fund = ex.Fund("AAA", "research", SRC, [ex.Source("SPY", "SPY.US", distributing=False)])
    usd = [24.0, 24.2, 24.0, 23.8, 24.4]  # $24.0 / 1.2 on 29 Dec = £20
    p = series_pages() | {
        "SPY": yahoo([date(2022, 12, 28), *DAYS[:2], *DAYS[3:]], usd, currency="USD"),
        "SPY.US": eodhd([date(2022, 12, 28), *DAYS[:2], *DAYS[3:]], usd),
    }
    p["XUDLUSS"] = boe("XUDLUSS", [("28 Dec 2022", 1.2), *FX_ROWS])
    manifest = ex.export(
        [fund], date(2023, 1, 1), tmp_path / "e", boe_opener(p), TODAY, eodhd_key=KEY, series=(GBPUSD,)
    )
    assert (
        manifest["funds"]["AAA"]["splices"][0]["currency"] == "USD"
        and manifest["funds"]["AAA"]["first"] == "2022-12-28"
    )


def test_list_mode_shows_the_bank_of_england_series_ranges() -> None:
    lines = ex.list_symbols(
        [],
        boe_opener({"IUDBEDR": boe("IUDBEDR", [("02 Jan 1975", 11.5), ("04 Jan 2023", 3.5)])}),
        TODAY,
        (BANKRATE, GBPUSD),
    )
    assert lines[0].split()[:5] == ["BANKRATE", "BoE", "IUDBEDR", "1975-01-02", ".."] and "FAILED" in lines[1]


def test_the_bank_of_england_host_is_allowed() -> None:
    ex.check_url("https://www.bankofengland.co.uk/boeapps/database/x")


def test_a_free_plan_key_stops_the_export_before_any_further_eodhd_call(tmp_path: Path) -> None:
    second = ex.Fund("BBB", "research", ex.Source("BBB.L", "BBB.LSE", distributing=False), [])
    p = {"AAA.L": yahoo(DAYS, CLOSES), "AAA.LSE": eodhd(DAYS[3:], CLOSES[3:])} | {
        "BBB.L": yahoo(DAYS, CLOSES),
        "BBB.LSE": eodhd(DAYS, CLOSES),
    }
    p["AAA.L"] = yahoo([date(2022, 10, 3), *DAYS], [99.0, *CLOSES])  # Yahoo three months earlier
    fetched: list[str] = []
    soon = date(2023, 6, 1)  # EODHD's history starts within a year of the run: a free-plan key
    with pytest.raises(ex.ExportError, match="stopped before any further EODHD call"):
        ex.export([FUND, second], date(2023, 1, 1), tmp_path / "e", opener(p, fetched), soon, eodhd_key=KEY)
    assert [u for u in fetched if "BBB.LSE" in u] == []


def test_a_paid_key_with_a_series_starting_a_month_after_yahoos_carries_on(tmp_path: Path) -> None:
    # VJPN.LSE in the owner's run (2026-12-05) stopped the export as if the key had lapsed
    p = {"AAA.L": yahoo([date(2022, 11, 25), *DAYS], [99.0, *CLOSES]), "AAA.LSE": eodhd(DAYS, CLOSES)}
    manifest = ex.export([FUND], date(2023, 1, 1), tmp_path / "e", opener(p), TODAY, eodhd_key=KEY)
    assert manifest["problems"] == []
    assert manifest["funds"]["AAA"]["sources"]["AAA.LSE"]["eodhd_from"] == "2022-12-29"


def test_a_trade_line_priced_in_dollars_is_a_problem(tmp_path: Path) -> None:
    p = {"AAA.L": yahoo(DAYS, CLOSES, currency="USD"), "AAA.LSE": eodhd(DAYS, CLOSES)}
    with pytest.raises(ex.ExportError, match="priced in USD, not pounds or pence"):
        ex.export([FUND], date(2023, 1, 1), tmp_path / "e", opener(p), TODAY, eodhd_key=KEY)


# --- the owner's --list run, 2026-12-05: proxy choice and Yahoo-only faults ------------------
def bad_open_yahoo() -> bytes:
    """Yahoo with one open 30% from its close (VMID.L on 2016-06-24 in the owner's --list)."""
    opens = [*CLOSES[:2], CLOSES[2] * 0.7, *CLOSES[3:]]
    return yahoo(DAYS, CLOSES, opens=opens)


def test_a_bad_yahoo_open_doesnt_stop_an_export_that_uses_eodhd(tmp_path: Path) -> None:
    # Yahoo only cross-checks closes there: its opens are never used
    pages_ = {"AAA.L": bad_open_yahoo(), "AAA.LSE": eodhd(DAYS, CLOSES)}
    manifest = ex.export([FUND], date(2023, 1, 1), tmp_path / "out", opener(pages_), TODAY, eodhd_key=KEY)
    assert manifest["problems"] == []
    assert (tmp_path / "out" / "dev" / "AAA.csv").exists()


def test_a_bad_yahoo_open_still_refuses_a_series_taken_from_yahoo(tmp_path: Path) -> None:
    fund = ex.Fund("AAA", "trade", ex.Source("AAA.L", None, distributing=False), [])
    with pytest.raises(ex.ExportError, match="far from close"):
        ex.export(
            [fund],
            date(2023, 1, 1),
            tmp_path / "out",
            opener({"AAA.L": bad_open_yahoo()}),
            TODAY,
            eodhd_key=KEY,
        )
    assert not (tmp_path / "out").exists()


def test_a_bad_eodhd_open_still_refuses_the_export(tmp_path: Path) -> None:
    rows = json.loads(eodhd(DAYS, CLOSES))
    rows[2]["open"] = CLOSES[2] * 0.7
    pages_ = {"AAA.L": yahoo(DAYS, CLOSES), "AAA.LSE": json.dumps(rows).encode()}
    with pytest.raises(ex.ExportError, match="far from their closes"):
        ex.export([FUND], date(2023, 1, 1), tmp_path / "out", opener(pages_), TODAY, eodhd_key=KEY)


def test_list_still_shows_a_bad_yahoo_open() -> None:
    lines = ex.list_symbols([FUND], opener({"AAA.L": bad_open_yahoo()}), TODAY)
    assert "FAILED" in lines[0] and "far from close" in lines[0]


SPEC_A_PROXIES = {  # docs/strategies/etf-rotation.md's table, literally, oldest first
    "VUSA": ["SPY", "IUSA.L"],
    "EQQQ": ["QQQ"],
    "VERX": ["IEUX.L"],
    "VUKE": ["ISF.L"],
    "VMID": ["MIDD.L"],
    "VJPN": ["EWJ"],
    "VAPX": ["EPP"],
    "EMIM": ["EEM"],
    "IWDP": [],
    "IGLT": [],
    "INXG": [],
    "SLXX": [],
    "VAGP": ["0P0000KM24.L"],
    "SGLN": ["GLD", "PHAU.L"],
    "CMOP": ["DBC"],
}


def test_the_chosen_proxies_follow_spec_as_table() -> None:
    funds = {f.ticker: f for f in ex.load_universe()[0]}
    assert {t: [p.yahoo for p in funds[t].proxies] for t in SPEC_A_PROXIES} == SPEC_A_PROXIES


def test_every_proxy_except_vagps_oeic_comes_from_eodhd_with_a_yahoo_cross_check() -> None:
    proxies = [p for f in ex.load_universe()[0] for p in f.proxies if p.yahoo != "0P0000KM24.L"]
    assert proxies and all(p.eodhd for p in proxies)


def test_the_commodity_bucket_trades_its_gbp_line() -> None:
    cmop = next(f for f in ex.load_universe()[0] if f.ticker == "CMOP")
    assert (cmop.primary.yahoo, cmop.primary.eodhd, cmop.role) == ("CMOP.L", "CMOP.LSE", "research")
    assert [c.yahoo for c in cmop.candidates] == []


def test_a_bad_yahoo_open_on_gbp_usd_doesnt_stop_the_export(tmp_path: Path) -> None:
    # the Bank of England's rate is used; Yahoo's GBPUSD=X only cross-checks its closes
    fx_days = [date(2022, 12, 29), date(2022, 12, 30), date(2023, 1, 3), date(2023, 1, 4)]
    fx = [1.2, 1.21, 1.2, 1.19]
    bad = yahoo(fx_days, fx, opens=[1.2, 1.21 * 0.7, 1.2, 1.19], currency="USD")
    manifest = ex.export(
        [FUND],
        date(2023, 1, 1),
        tmp_path / "out",
        boe_opener(series_pages() | {"GBPUSD=X": bad}),
        TODAY,
        eodhd_key=KEY,
        series=(GBPUSD, BANKRATE),
    )
    assert manifest["problems"] == []
    assert (tmp_path / "out" / "holdout" / "series" / "GBPUSD.csv").exists()


# --- the owner's export run, 2026-12-05: a bad EODHD open (ISF.LSE 2002-07-12) ----------------
def eodhd_with_bad_opens(count: int) -> bytes:
    rows = json.loads(eodhd(DAYS, CLOSES))
    for row in rows[:count]:
        row["open"] = row["close"] * 1.5
    return json.dumps(rows).encode()


def test_a_rare_bad_eodhd_open_doesnt_stop_the_export_and_is_in_the_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ex, "MAX_SKIPPED_SHARE", 0.25)  # one bad open in five rows is "rare" here
    pages_ = {"AAA.L": yahoo(DAYS, CLOSES), "AAA.LSE": eodhd_with_bad_opens(1)}
    manifest = ex.export([FUND], date(2023, 1, 1), tmp_path / "out", opener(pages_), TODAY, eodhd_key=KEY)
    assert manifest["problems"] == []
    assert manifest["funds"]["AAA"]["sources"]["AAA.LSE"]["bad_opens"] == [DAYS[0].isoformat()]
    first = (tmp_path / "out" / "dev" / "AAA.csv").read_text().splitlines()[1]
    assert first == f"{DAYS[0].isoformat()},{CLOSES[0]:.6f},{CLOSES[0]:.6f},GBP"


def test_many_bad_eodhd_opens_are_a_problem(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "MAX_SKIPPED_SHARE", 0.25)
    pages_ = {"AAA.L": yahoo(DAYS, CLOSES), "AAA.LSE": eodhd_with_bad_opens(2)}
    with pytest.raises(ex.ExportError, match=r"AAA\.LSE: 2 of 5 opens are far from their closes"):
        ex.export([FUND], date(2023, 1, 1), tmp_path / "out", opener(pages_), TODAY, eodhd_key=KEY)
    assert not (tmp_path / "out").exists()


def test_a_bad_eodhd_open_on_a_day_the_close_also_jumped_is_a_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # either print may be the wrong one: the close can't simply stand in
    monkeypatch.setattr(ex, "MAX_SKIPPED_SHARE", 0.25)
    rows = json.loads(eodhd(DAYS, CLOSES))
    rows[2] |= {"open": CLOSES[1], "close": CLOSES[1] * 1.5, "adjusted_close": CLOSES[1] * 1.5}
    pages_ = {"AAA.L": yahoo(DAYS, CLOSES), "AAA.LSE": json.dumps(rows).encode()}
    with pytest.raises(
        ex.ExportError, match=r"open far from close, and the close is \+50% on the day before"
    ):
        ex.export([FUND], date(2023, 1, 1), tmp_path / "out", opener(pages_), TODAY, eodhd_key=KEY)


@pytest.mark.parametrize(("eodhd_first_days_ago", "free"), [(400, True), (401, False)])
def test_a_late_eodhd_start_reads_as_a_free_plan_only_within_400_days_of_today(
    eodhd_first_days_ago: int, free: bool
) -> None:
    today = DAYS[0] + timedelta(days=eodhd_first_days_ago)
    used, yahoo_ = (
        ex.Series("AAA.LSE", "GBP", BARS),
        ex.Series("AAA.L", "GBP", [ex.Bar(date(2022, 10, 3), 99.0, 99.0), *BARS]),
    )
    assert ex._free_plan(used, yahoo_, today) is free


@pytest.mark.parametrize(("late_days", "problem"), [(366, False), (367, True)])
def test_a_paid_series_over_a_year_late_is_a_problem(late_days: int, problem: bool) -> None:
    yahoo_first = DAYS[0] - timedelta(days=late_days)
    assert bool(start_problems(yahoo_first, today=date(2026, 12, 5))) is problem


def test_a_series_over_a_year_late_stops_the_export_before_any_further_eodhd_call(tmp_path: Path) -> None:
    second = ex.Fund("BBB", "research", ex.Source("BBB.L", "BBB.LSE", distributing=False), [])
    p = {
        "AAA.L": yahoo([date(2021, 6, 1), *DAYS], [99.0, *CLOSES]),
        "AAA.LSE": eodhd(DAYS, CLOSES),
        "BBB.L": yahoo(DAYS, CLOSES),
        "BBB.LSE": eodhd(DAYS, CLOSES),
    }
    fetched: list[str] = []
    with pytest.raises(ex.ExportError, match=r"over a year of history missing\), so the export stopped"):
        ex.export(
            [FUND, second],
            date(2023, 1, 1),
            tmp_path / "e",
            opener(p, fetched),
            date(2026, 12, 5),
            eodhd_key=KEY,
        )
    assert [u for u in fetched if "BBB.LSE" in u] == []


def test_a_proxy_is_spliced_at_a_late_primarys_first_eodhd_day(tmp_path: Path) -> None:
    # VJPN: EODHD from 2013-06-24, a month after Yahoo; EWJ covers the month
    old = ex.Source("OLD.L", "OLD.LSE", distributing=False)
    fund = ex.Fund("AAA", "research", SRC, [old])
    early = [date(2022, 11, 25), date(2022, 11, 28)]
    p = {
        "AAA.L": yahoo([early[0], *DAYS], [99.0, *CLOSES]),
        "AAA.LSE": eodhd(DAYS, CLOSES),
        "OLD.L": yahoo([*early, *DAYS], [49.0, 49.5, *[c / 2 for c in CLOSES]]),
        "OLD.LSE": eodhd([*early, *DAYS], [49.0, 49.5, *[c / 2 for c in CLOSES]]),
    }
    manifest = ex.export([fund], date(2023, 1, 1), tmp_path / "e", opener(p), TODAY, eodhd_key=KEY)
    assert manifest["problems"] == []
    assert manifest["funds"]["AAA"]["splices"][0]["until"] == DAYS[0].isoformat()
    assert manifest["funds"]["AAA"]["first"] == early[0].isoformat()


def test_a_lapsed_key_is_named_even_when_yahoos_history_is_years_longer(tmp_path: Path) -> None:
    # the usual case: Yahoo's history goes back years, a free-plan key returns about a year
    p = {"AAA.L": yahoo([date(2015, 1, 5), *DAYS], [50.0, *CLOSES]), "AAA.LSE": eodhd(DAYS, CLOSES)}
    with pytest.raises(ex.ExportError, match=r"\(a free-plan key returns only a year\)"):
        ex.export([FUND], date(2023, 1, 1), tmp_path / "e", opener(p), date(2023, 6, 1), eodhd_key=KEY)


# --- IWDP's dividends (the owner's export, 2026-12-06): EODHD's adjustment is 1/100 of them --
DIV_SRC = ex.Source("AAA.L", "AAA.LSE", distributing=True, dividends="eodhd")
DIV_FUND = ex.Fund("AAA", "research", DIV_SRC, [])


def divs(rows: list[tuple[date, float, str]]) -> bytes:
    return json.dumps([{"date": d.isoformat(), "value": v, "currency": c} for d, v, c in rows]).encode()


def gbx_pages(dividends: bytes) -> dict[str, bytes]:
    return {
        "AAA.L": yahoo(DAYS, CLOSES, currency="GBp"),
        "AAA.LSE": eodhd(DAYS, CLOSES),
        "div:AAA.LSE": dividends,
    }


def test_a_pound_dividend_on_a_pence_price_rebuilds_the_total_return() -> None:
    # a 1% dividend: £0.0101 = 1.01p, ex on the third day, on a 101p close the day before
    s = ex.with_dividends(
        ex.Series("AAA.LSE", "GBX", [ex.Bar(d, c, c) for d, c in zip(DAYS, CLOSES, strict=True)]),
        [(DAYS[2], 0.0101, "GBP")],
        fx=None,
    )
    step = 1 - 1.01 / 101.0  # 1.01p on a 101p close the day before
    assert [round(b.close, 9) for b in s.bars] == [
        round(100.0 * step, 9),
        round(101.0 * step, 9),
        102.0,
        103.0,
        104.0,
    ]


def test_a_dollar_dividend_is_converted_at_the_bank_of_englands_rate_on_or_before_the_ex_date() -> None:
    fx = {DAYS[0]: 1.25, DAYS[1]: 1.25}  # no rate on the ex-date: the day before's
    s = ex.with_dividends(
        ex.Series("AAA.LSE", "GBX", [ex.Bar(d, c, c) for d, c in zip(DAYS, CLOSES, strict=True)]),
        [(DAYS[2], 0.0125, "USD")],
        fx=fx,
    )
    assert round(s.bars[1].close, 9) == round(101.0 * (1 - 1.0 / 101.0), 9)  # $0.0125 = 1p


def test_the_rebuilt_series_reports_its_dividend_yield() -> None:
    s = ex.with_dividends(
        ex.Series("AAA.LSE", "GBX", [ex.Bar(d, c, c) for d, c in zip(DAYS, CLOSES, strict=True)]),
        [(DAYS[2], 0.0101, "GBP")],
        fx=None,
    )
    assert round(s.yearly[2023], 6) == round(1 / (1 - 1.01 / 101.0) - 1, 6)


@pytest.mark.parametrize(
    ("value", "currency", "why"),
    [(5.0, "GBP", "of the close"), (0.01, "EUR", "currency"), (-0.01, "GBP", "of the close")],
)
def test_an_implausible_dividend_refuses(value: float, currency: str, why: str) -> None:
    with pytest.raises(ex.ExportError, match=why):
        ex.with_dividends(
            ex.Series("AAA.LSE", "GBX", [ex.Bar(d, c, c) for d, c in zip(DAYS, CLOSES, strict=True)]),
            [(DAYS[2], value, currency)],
            fx=None,
        )


def test_a_dollar_dividend_without_a_rate_refuses() -> None:
    with pytest.raises(ex.ExportError, match="GBP/USD"):
        ex.with_dividends(
            ex.Series("AAA.LSE", "GBX", [ex.Bar(d, c, c) for d, c in zip(DAYS, CLOSES, strict=True)]),
            [(DAYS[2], 0.01, "USD")],
            fx=None,
        )


def test_dividends_outside_the_series_are_ignored() -> None:
    bars = [ex.Bar(d, c, c) for d, c in zip(DAYS, CLOSES, strict=True)]
    s = ex.with_dividends(
        ex.Series("AAA.LSE", "GBX", bars), [(date(2020, 1, 2), 0.01, "GBP"), (DAYS[0], 0.01, "GBP")], fx=None
    )
    assert s.bars == bars  # before the first bar, or on it (no close the day before)


def test_the_export_rebuilds_a_marked_series_from_eodhds_dividends(tmp_path: Path) -> None:
    fetched: list[str] = []
    manifest = ex.export(
        [DIV_FUND],
        date(2023, 1, 1),
        tmp_path / "out",
        opener(gbx_pages(divs([(DAYS[2], 0.0101, "GBP")])), fetched),
        TODAY,
        eodhd_key=KEY,
        accept_problems=True,  # five fake days can't satisfy the yearly dividend check
    )
    source = manifest["funds"]["AAA"]["sources"]["AAA.LSE"]
    assert {k: v for k, v in source["dividends"].items() if k != "eodhd_implied_yield"} == {
        "source": "EODHD",
        "count": 1,
        "currencies": ["GBP"],
    }
    assert any("/api/div/AAA.LSE" in u for u in fetched)
    first = (tmp_path / "out" / "dev" / "AAA.csv").read_text().splitlines()[1].split(",")
    assert round(float(first[2]), 6) == round(100.0 * (1 - 1.01 / 101.0), 6)


def test_an_unmarked_series_never_asks_for_dividends(tmp_path: Path) -> None:
    fetched: list[str] = []
    ex.export([FUND], date(2023, 1, 1), tmp_path / "out", opener(pages(), fetched), TODAY, eodhd_key=KEY)
    assert not any("/api/div/" in u for u in fetched)


def test_a_dividend_request_never_shows_the_key() -> None:
    with pytest.raises(ex.ExportError) as raised:
        ex.fetch_eodhd_dividends("AAA.LSE", KEY, opener({"div:AAA.LSE": b"not json"}), TODAY)
    assert KEY not in str(raised.value)


def test_iwdp_is_rebuilt_from_eodhds_dividends_and_nothing_else_is() -> None:
    marked = {f.ticker for f in ex.load_universe()[0] if f.primary.dividends}
    marked |= {p.yahoo for f in ex.load_universe()[0] for p in f.proxies if p.dividends}
    assert marked == {"IWDP"}


def test_the_yield_checks_read_the_rebuilt_series_not_eodhds(tmp_path: Path) -> None:
    # EODHD's own adjustment: 0.01% in 2023, under the distributing floor (0.05%); the rebuilt
    # series adds a 1% dividend, so only a check on EODHD's series would say "no dividends"
    adj = [c * 0.9999 for c in CLOSES[:2]] + CLOSES[2:]
    p = gbx_pages(divs([(DAYS[2], 0.0101, "GBP")])) | {"AAA.LSE": eodhd(DAYS, CLOSES, adj=adj)}
    manifest = ex.export(
        [DIV_FUND], date(2023, 1, 1), tmp_path / "out", opener(p), TODAY, eodhd_key=KEY, accept_problems=True
    )
    assert not [x for x in manifest["problems"] if "shows no dividends" in x]
    source = manifest["funds"]["AAA"]["sources"]["AAA.LSE"]
    step = 1.01 / (CLOSES[1] * 0.9999)  # on EODHD's adjusted close the day before
    assert source["yearly_yield"][2023] == pytest.approx((1 / 0.9999) / (1 - step) - 1)
    years = (DAYS[-1] - DAYS[0]).days / 365.25
    assert source["implied_yield"] == pytest.approx((1 / (0.9999 * (1 - step))) ** (1 / years) - 1)
    assert source["dividends"]["eodhd_implied_yield"] == pytest.approx((1 / 0.9999) ** (1 / years) - 1)


def series_with_opens() -> object:
    return ex.Series("AAA.LSE", "GBX", [ex.Bar(d, c - 1, c) for d, c in zip(DAYS, CLOSES, strict=True)])


def test_opens_are_scaled_with_their_closes() -> None:
    s = ex.with_dividends(series_with_opens(), [(DAYS[2], 0.0101, "GBP")], fx=None)
    assert round(s.bars[0].open, 9) == round(99.0 * (1 - 1.01 / 101.0), 9)
    assert s.bars[2].open == 101.0


def test_an_ex_date_on_a_non_session_day_scales_the_sessions_before_it() -> None:
    s = ex.with_dividends(series_with_opens(), [(date(2023, 1, 2), 0.0102, "GBP")], fx=None)
    # 2023-01-02 has no bar: the base is 2023-01-01's close (102p); 2023-01-03 is untouched
    assert round(s.bars[2].close, 9) == round(102.0 * (1 - 1.02 / 102.0), 9)
    assert s.bars[3].close == 103.0


def test_the_latest_rate_on_or_before_the_ex_date_converts_a_dollar_dividend() -> None:
    fx = {DAYS[0]: 2.0, DAYS[1]: 1.25, DAYS[3]: 3.0}
    s = ex.with_dividends(series_with_opens(), [(DAYS[2], 0.0125, "USD")], fx=fx)
    assert round(s.bars[1].close, 9) == round(101.0 * (1 - 1.0 / 101.0), 9)  # 1.25 on 2022-12-30


def _pay(pence: float) -> object:
    bars = [ex.Bar(d, 100.0, 100.0) for d in DAYS[:3]]
    return ex.with_dividends(ex.Series("AAA.LSE", "GBX", bars), [(DAYS[2], pence / 100, "GBP")], fx=None)


def test_a_payment_of_exactly_5_percent_of_the_close_before_it_is_accepted() -> None:
    assert _pay(5.0).bars[0].close == pytest.approx(95.0)


def test_a_payment_over_5_percent_of_the_close_before_it_is_refused() -> None:
    with pytest.raises(ex.ExportError, match="unit error"):
        _pay(5.06)


def test_duplicate_dividends_refuse_and_zero_ones_are_skipped() -> None:
    twice = divs([(DAYS[2], 0.01, "GBP"), (DAYS[2], 0.01, "GBP")])
    with pytest.raises(ex.ExportError, match="two dividends on 2023-01-01"):
        ex.fetch_eodhd_dividends("AAA.LSE", KEY, opener({"div:AAA.LSE": twice}), TODAY)
    zero = divs([(DAYS[2], 0.0, "GBP"), (DAYS[3], 0.01, "GBP")])
    assert ex.fetch_eodhd_dividends("AAA.LSE", KEY, opener({"div:AAA.LSE": zero}), TODAY) == [
        (DAYS[3], 0.01, "GBP")
    ]


def test_a_huge_dividend_number_is_an_export_error_without_the_key() -> None:
    body = b'[{"date": "2023-01-01", "value": 1' + b"0" * 400 + b', "currency": "GBP"}]'
    with pytest.raises(ex.ExportError) as raised:
        ex.fetch_eodhd_dividends("AAA.LSE", KEY, opener({"div:AAA.LSE": body}), TODAY)
    assert KEY not in str(raised.value)


@pytest.mark.parametrize("raw", [{"dividends": "yahoo", "eodhd": "AAA.LSE"}, {"dividends": "eodhd"}])
def test_the_universe_refuses_a_bad_dividends_value(raw: dict[str, str]) -> None:
    with pytest.raises(ex.ExportError, match="dividends"):
        ex._source({"yahoo": "AAA.L", "distributing": True} | raw)
