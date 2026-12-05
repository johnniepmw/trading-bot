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
| AC1 | Every Spec A bucket's proxies follow the spec's table, oldest first, UK-listed lines nearest the fund | `test_the_chosen_proxies_follow_spec_as_table` |
| AC2 | The commodity bucket uses its GBX line (CMOP.L), with DBC under it | `test_the_commodity_bucket_trades_its_gbp_line` |
| AC3 | A bad Yahoo open no longer stops a series taken from EODHD (Yahoo only cross-checks closes there); EODHD opens and Yahoo-only series are still refused; `--list` still shows the fault | `test_a_bad_yahoo_open_doesnt_stop_an_export_that_uses_eodhd`, `test_a_bad_eodhd_open_still_refuses_the_export`, `test_a_bad_yahoo_open_still_refuses_a_series_taken_from_yahoo`, `test_list_still_shows_a_bad_yahoo_open` |
| AC4 | The trial 1 and 2 runner still sees the same seven traded funds | `test_the_old_runner_still_sees_exactly_the_seven_traded_funds` |

## Choices (from `--list` first dates; Yahoo's dates, EODHD's may be earlier)
| Bucket | Own line from | Proxies, oldest first |
|---|---|---|
| VUSA | 2012-05-22 | SPY (USD, 1993), IUSA.L (2009) |
| EQQQ | 2009-01-02 | QQQ (USD, 1999) |
| VERX | 2014-09-30 | IEUX.L (2009), the only older Europe ex-UK candidate |
| VUKE | 2012-05-22 | ISF.L (2009) |
| VMID | own line fails Yahoo's open check (2016-06-24) | MIDD.L (2009) |
| VJPN | 2013-05-21 | EWJ (USD, 1996), IJPN.L (2009) |
| VAPX | 2013-05-21 | EPP (USD, 2001) |
| EMIM | 2014-06-09 | EEM (USD, 2003), IEEM.L (2009) |
| IWDP | 2009-01-02 | none (below) |
| SGLN | 2011-04-08 | GLD (USD, 2004), PHAU.L (USD line in London, 2008) |
| CMOP | 2017-01-09 | DBC (USD, 2006) |
| IGLT, INXG, SLXX | 2008 | own history (the spec's table) |
| VAGP, VWRP | | unchanged |

## Decisions
- Where Spec A names a US proxy and `--list` also shows an older UK-listed line (Japan, emerging
  markets), both are used: the UK line nearest the fund, the US one beneath it. This follows the
  spec's general rule ("UK-listed proxies come first; failing that, a US-listed fund") and its
  table, as VUSA's "IUSA, then SPY" does.
- IWDP has no proxy. RWO, the only candidate, fails Yahoo's own open check on 2008-12-01 and
  starts in 2008, months before IWDP's 2009 Yahoo start, and possibly after IWDP's EODHD start,
  which would make the splice impossible. The bucket joins on its own history, as the spec allows.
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
- ADR-0018's call budget: 32 series come from EODHD (17 funds, 15 proxies).
