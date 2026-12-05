# Experiment platform step 0: the data exports

- **Status**: active
- **Parent**: [experiment platform plan](2026-12-04-experiment-platform.md), Order of work step 0
- **Branch / PR**: ccr-682bed51-r0dw2c / one PR
- **Risk class**: high (`scripts/**`, `research/universe.toml`, `tests/scripts/**`)
- **Started**: 2026-12-05

## Goal
Collect, before EODHD's paid month lapses in late December, every daily series Specs A and B
need, and give the owner scripts for Spec C's SPY minute bars (Alpaca) and Spec D's EUR/USD
minute bars (Dukascopy). Nothing here reads, changes or runs a spec, the engine or the bot.

## Acceptance criteria
| # | Criterion (observable, pass/fail) | Evidence |
|---|---|---|
| AC1 | The catalogue holds all 15 Spec A buckets and Spec B's sleeve; new funds are `research`, and the trial 1 and 2 runner still sees exactly the seven traded funds | `test_the_catalogue_holds_every_spec_a_bucket_and_spec_bs_sleeve`, `test_the_old_runner_still_sees_exactly_the_seven_traded_funds` |
| AC2 | `--list` shows each fund's own line, chosen proxies and candidates (tagged), plus the Bank of England series' ranges, with no EODHD call; the export never fetches a candidate | `test_list_mode_tags_own_proxy_and_candidate_lines`, `test_list_mode_shows_the_bank_of_england_series_ranges`, `test_list_mode_spends_no_eodhd_calls`, `test_candidates_are_never_fetched_by_the_export` |
| AC3 | A USD proxy is converted to pounds or pence at the Bank of England GBP/USD rate on or before each day, and spliced on the first common day within 7 days of the fund's first | `test_a_usd_proxy_is_converted_to_pence_at_that_days_rate`, `test_a_day_without_a_bank_of_england_rate_uses_the_latest_earlier_one`, `test_a_us_proxy_is_scaled_on_the_first_day_both_trade_when_the_first_london_day_is_a_us_holiday`, `test_the_export_converts_a_usd_proxy_with_the_exported_rate` |
| AC4 | GBP/USD (checked against Yahoo) and Bank Rate (range-checked) are written to `dev/series/` and `holdout/series/`, outside the old runner's `dev/*.csv` | `test_the_export_writes_gbp_usd_and_bank_rate_split_at_the_hold_out`, `test_gbp_usd_disagreeing_with_yahoo_refuses_the_export`, `test_series_files_stay_out_of_the_old_runners_dev_glob` |
| AC5 | The SPY script takes the key only from the environment, sends it only as headers to data.alpaca.markets, and never prints or writes it | `test_the_key_travels_in_headers_never_in_the_url`, `test_the_key_is_never_written`, `test_an_auth_failure_names_the_variables_without_the_key` |
| AC6 | SPY minute and daily bars (dividend-adjusted, plus raw daily) are split by New York date at 2023-01-01, checked per session against daily closes, with hashes in a manifest | `tests/scripts/test_export_spy_minutes.py` (38 tests) |
| AC7 | EUR/USD day files decode as seconds, open, close, low, high, volume; a wrong field order, an out-of-range price or a broken file refuses; bid and ask join by minute; split by UTC year at 2023 | `tests/scripts/test_export_eurusd_minutes.py` (30 tests) |
| AC8 | Every script writes through a temporary folder: a refusal leaves nothing; output inside the repo is refused | the `refuse`, `not empty` and `inside the repository` tests in all three files |

## Non-goals
- Choosing proxies: the owner runs `--list`, and a follow-up PR moves chosen candidates to
  `proxies` (the existing first-dates-only rule).
- Reading the data: the loader, pools and the intraday harness are steps 1, 2 and 6.

## Decisions
- New funds get role `research`, not `trade`: `research/run_backtest.py` loads `trade` funds
  only, so trial 1 and 2 replays (AC1 of the parent plan) can't change.
- Candidate symbols sit in `candidates`, which only `--list` reads, so choosing a proxy stays a
  reviewed one-line move after the owner sees first dates. Unverified tickers (the commodity
  bucket's GBP line) are candidates too: a wrong symbol shows as `FAILED` in `--list`.
- USD proxies are converted in the export, not the loader as design §3 suggests: the export
  already splices, and splicing needs one currency. The rate is the Bank of England's 4pm
  London spot (XUDLUSS, from 1975). Yahoo's GBP/USD starts in 2003, after SPY (1993), so it
  is the cross-check, not the source; EODHD isn't needed for FX.
- `distributing = "irregular"` for funds that paid nothing in some years (QQQ before 2004,
  DBC): the yearly check would otherwise refuse them; the overall cap still applies.
- SPY: `adjustment=all` for minutes and daily bars in one run (Spec C needs dividend-adjusted
  previous closes), raw daily bars kept to show the adjustment; every minute kept, extended
  hours included; written a year at a time to bound memory in Cloud Shell.
- EUR/USD: the record layout (open, close, low, high) is guarded by the range check, which
  fails on nearly every bar if the order were open, high, low, close. Day files are cached so
  a two-hour run can resume.
- No network from the agent's sandbox to these hosts, so formats are tested against
  documented layouts; each script's `--check` is the owner's first live test.

## Plan
1. EODHD export changes and catalogue, tests first. Check: `make check`.
2. SPY script and tests. Check: `make check`.
3. EUR/USD script and tests. Check: `make check`.
4. Runbook `docs/runbooks/data-exports.md`; reviewer and security reviewer; PR; owner approval.
5. Owner runs `--list`; proxy-choice PR; owner runs the three exports.

## Progress log
- 2026-12-05: steps 1–3 built; `make check` green (1,637 tests, 12 contracts kept).
