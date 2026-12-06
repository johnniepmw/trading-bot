# Experiment platform step 0b: proxy choice from the owner's `--list`

- **Status**: shipped with its PR (high risk: the owner's `/approve-risk`)
- **Parent**: [step 0](2026-12-05-step0-data-exports.md), Plan step 5;
  [experiment platform](../active/2026-12-04-experiment-platform.md)
- **Branch**: ccr-682bed51-r0dw2c
- **Risk class**: high (`research/universe.toml`, `scripts/**`, `tests/scripts/**`)
- **Started**: 2026-12-05

## Goal
Move the chosen candidates to `proxies`, using the owner's 2026-12-05 `--list` run (first dates only,
no prices examined), so that the owner's EODHD export runs once and cleanly before the paid plan
lapses.

## Acceptance criteria
| # | Criterion | Evidence |
|---|---|---|
| AC1 | Every Spec A bucket's proxies are exactly those its table names, oldest first (the table is literal: EWJ alone for Japan, EEM alone for emerging markets) | `test_the_chosen_proxies_follow_spec_as_table` |
| AC2 | The commodity bucket uses its GBX line (CMOP.L), with DBC under it | `test_the_commodity_bucket_trades_its_gbp_line` |
| AC3 | A bad Yahoo open no longer stops a series taken from EODHD or the Bank of England's GBP/USD (Yahoo only cross-checks closes there); EODHD opens and Yahoo-only series are still refused; `--list` still shows the fault | `test_a_bad_yahoo_open_doesnt_stop_an_export_that_uses_eodhd`, `test_a_bad_yahoo_open_on_gbp_usd_doesnt_stop_the_export`, `test_a_bad_eodhd_open_still_refuses_the_export`, `test_a_bad_yahoo_open_still_refuses_a_series_taken_from_yahoo`, `test_list_still_shows_a_bad_yahoo_open` |
| AC4 | Trials 1 and 2 can't change: the runner sees the same seven traded funds, and both trials are pinned to the 2026-11 export (trial 1 was pinned only by accident, through EMIM's 2014-06-09 start, which EEM now extends) | `test_the_old_runner_still_sees_exactly_the_seven_traded_funds`, `test_trial_1_is_pinned_to_the_2026_11_export_like_trial_2`, `test_trial_1_refuses_another_export` |
| AC5 | (Follow-up, 2026-12-06) IWDP's total return is rebuilt from EODHD's dividends in pence (dollars at the BoE rate on or before the ex-date), a payment over 5% of the prior close refuses, and the yield checks read the rebuilt series; no other fund asks for dividends | `test_the_yield_checks_read_the_rebuilt_series_not_eodhds`, `test_opens_are_scaled_with_their_closes`, `test_an_ex_date_on_a_non_session_day_scales_the_sessions_before_it`, `test_the_latest_rate_on_or_before_the_ex_date_converts_a_dollar_dividend`, `test_a_payment_over_5_percent_of_the_close_before_it_is_refused`, `test_duplicate_dividends_refuse_and_zero_ones_are_skipped`, `test_the_universe_refuses_a_bad_dividends_value`, `test_iwdp_is_rebuilt_from_eodhds_dividends_and_nothing_else_is` |

## Choices (from `--list` first dates; Yahoo's dates, EODHD's may be earlier)
| Bucket | Own line from | Proxies, oldest first |
|---|---|---|
| VUSA | 2012-05-22 | SPY (USD, 1993), IUSA.L (2009) |
| EQQQ | 2009-01-02 | QQQ (USD, 1999) |
| VERX | 2014-09-30 | IEUX.L (2009), the only older Europe ex-UK candidate |
| VUKE | 2012-05-22 | ISF.L (2009) |
| VMID | own line fails Yahoo's open check (2016-06-24) | MIDD.L (2009) |
| VJPN | 2013-05-21 | EWJ (USD, 1996) |
| VAPX | 2013-05-21 | EPP (USD, 2001) |
| EMIM | 2014-06-09 | EEM (USD, 2003) |
| IWDP | 2009-01-02 | none (below) |
| SGLN | 2011-04-08 | GLD (USD, 2004), PHAU.L (USD line in London, 2008) |
| CMOP | 2017-01-09 | DBC (USD, 2006) |
| IGLT, INXG, SLXX | 2008 | own history (the spec's table) |
| VAGP, VWRP | | unchanged |

## Decisions
- The spec's table is followed literally. Its general rule ("UK-listed proxies come first") would
  also put IJPN.L and IEEM.L between Japan's and emerging markets' funds and the US proxies the
  table names; the table and rule conflict there, the specs are frozen, and the table is the
  more specific text, so the US funds stand alone (review, 2026-12-05). IJPN.L and IEEM.L stay
  as candidates.
- IWDP has no proxy, on first dates alone: RWO starts in 2008, months before IWDP's 2009 Yahoo
  start, and possibly after IWDP's EODHD start (it listed in 2006), which would make the splice
  impossible and stop the export. The bucket joins on its own history, as the spec allows.
- The commodity bucket's ticker becomes CMOP, the GBX line of the same fund (CMOD.L is its USD
  line, which the export refuses as a primary). Whether CMOP is tradable on Trading 212 is still
  the open question; the default (drop a bucket with no tradable GBP line, and record it) stands.
- Yahoo's opens are not checked when Yahoo only cross-checks EODHD's closes (VMID.L's
  2016-06-24 open is 27% from its close, a misprint on the day of the EU referendum result). The
  check still applies to every series the export uses, so nothing used is checked less.
- Yahoo's implied yields for pence-quoted distributing funds (ISF, IEEM, IUSA, IEUX, MIDD, IJPN,
  IWDP, EQQQ) are about a hundredth of their real yields, which is Yahoo's known dividend-unit fault. The
  export checks yields on EODHD's series, so the `distributing` flags stay; if EODHD shares the
  fault, the export reports it as a problem.
- ADR-0018's call budget: 30 series come from EODHD (17 funds, 13 proxies).
- Trial 1 is now pinned like trial 2 (manifest, series start, funds, return days): both results
  files name the 2026-11 export, and EEM's history would otherwise move trial 1's series start.
- Likely on the owner's run: Yahoo's London history starts in 2009, so an EODHD history that
  starts earlier (ISF, IUSA, IEUX, MIDD, PHAU, IWDP, EQQQ) is reported as "has no Yahoo data to
  check it", and the export writes nothing. Whether to rerun with `--accept-problems` then is
  the owner's call (asked in the PR); the manifest would record each problem.

## Follow-up: the owner's first export run (2026-12-05)
- The run stopped at `ISF.LSE 2002-07-12: open 234.63 far from close 162.99`. EODHD's ISF history
  starts in 2002, before Yahoo's, and older LSE opens can be wrong as they can be missing.
- Fix (follow-up PR): an EODHD open more than 20% from its close is treated like a missing open,
  as the export already treats missing ones: the close stands in, the day is listed under
  `bad_opens` in the manifest, and more than 1% of a series' rows is a problem, as is a bad-open
  day whose close is also over 20% from the day before (the close may be the bad print). This
  applies in every year, not only before 2009: EODHD's opens were never cross-checked anyway. Yahoo-only
  series and 10x close jumps still refuse. A close-for-open on a rare day moves a backtest fill
  to that day's close; the alternative was no history before Yahoo's 2009 start.
- The owner agreed on PR #100: rerun with `--accept-problems` if every problem is "has no Yahoo
  data to check it" (runbook step 6).
- The second run stopped at `VJPN.LSE: EODHD starts 2013-06-24, Yahoo 2013-05-21; a free-plan
  key ...`: the free-plan check took any EODHD start over 31 days after Yahoo's for an expired
  key. Fix (follow-up PR): only a start about a year before today (within 400 days) is read as a
  free-plan key and stops the export; a paid series starting up to a year after Yahoo's is
  recorded (`eodhd_from`, `yahoo_from`), and over a year is a problem. VJPN's missing month is
  covered by EWJ, spliced at EODHD's first VJPN day.

## Follow-up: the owner's export of 2026-12-06 (`--accept-problems`)
Problems the owner accepted beyond the agreed "no Yahoo data to check it", reviewed on the
development data only (the hold-out was not opened):
- IWDP: EODHD's adjusted close implies a 0.02% yearly yield for a fund paying about 3% (no
  dividends before 2014, about 1/100 of them after: dollar or pound dividends on a pence
  price). A real error that would understate property's return by about 3% a year. Fix
  (follow-up PR): `dividends = "eodhd"` on IWDP rebuilds its total return from EODHD's dividend
  list, converted to pence (dollars at the Bank of England rate on or before the ex-date); a
  payment over 5% of the close before it refuses as a unit error, and the yearly dividend check
  runs on the rebuilt series. EODHD's own 1/100 adjustment stays in (about 0.03% a year). The
  owner reruns the export once.
- SGLN, EQQQ, CMOP, IUSA: one day each differs from Yahoo by 31-67%. No development day in the
  exported series moves that much (the largest are real: gold in pounds +13% on 2016-06-24,
  EEM in October 2008), so the day is a Yahoo misprint or in the hold-out; IUSA's could also
  fall after 2012-05-22, past its splice. The step 2 runner checks the hold-out for spikes at
  its one look and refuses one.
- IUSA's 23% level gap with Yahoo on 2026-12-04: the one disagreeing day shifts every later
  level; its returns move against GBP/USD (correlation -0.18, VUSA's own -0.26, SPY in pounds
  -0.47), so it is a sterling series, not a dollar one.
- EEM (11.8%) and EWJ (-3%) implied yields: their share splits (2008, 2016) in EODHD's factor;
  the adjusted prices run smoothly through both.
- INXG no dividend in 2021, IEUX in 2007, EQQQ in 2006: plausible (index-linked gilts paid
  almost nothing in 2021) or small.
- Rerun as `history-export-2026-12-06-6` after #104: only IWDP's files changed. EODHD lists 52
  IWDP dividends, all from 2014; yearly yields are now 1.8–2.9% from 2014 but still none for
  2007–2013. Owner's choice (A): IWDP's research history starts at its first dividend in 2014
  (recorded in the experiment-platform plan's Decisions).
