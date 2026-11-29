# Phase 1 step 8b: the backtest on real data, validation and the gate

- **Status**: active (plan; architect review pending)
- **Branch / PR**: ccr-d0003009-0e03lt / runner PR, then results PR
- **Risk class**: standard for `research/` and docs; high if the circuit-breaker levels change (`risk/**`)
- **Started**: 2026-11-29

## Goal
Run the frozen strategy (`docs/strategies/trend-long-or-cash.md`) on the development data
exported on 2026-11-29, carry out validation steps 2–6, and bring the owner a results table
with a gate recommendation. The hold-out is opened only after the owner's go-ahead, once.

## Inputs
- Development data: `dev/*.csv` and `manifest.json` from the owner's export (8 series,
  2006-12-04 to 2022-12-30; four accepted problems in the manifest). Verified on arrival:
  every SHA-256, row count and first date matches the manifest; no hold-out file present.
- **The data never enters the repo**: EODHD's terms don't allow redistributing it, and the
  repo is public (ADR-0014). The runner takes a folder path; only derived statistics are
  committed. The owner keeps `history-dev.tgz`; a new session needs it uploaded again.

## Acceptance criteria
| # | Criterion (observable, pass/fail) | Evidence |
|---|---|---|
| AC1 | `research/run_backtest.py --data <dir>` refuses a folder whose files don't match the manifest's hashes, or that contains a `holdout/` folder or any date on or after `hold_out_start` | tests on fake data |
| AC2 | It runs the base trial (spec parameters, 1x costs) and the 2x-cost run on the evaluation window (Decision 1), with the 1/N buy-and-hold benchmark over the same dates | tests on fake data; the results table |
| AC3 | Every trial is appended to `research/trial-log.md` (name, parameters, per-day Sharpe, days): base, 2x costs, and the six stability neighbours (averages of 150, 180, 240, 270 days; volatility targets 5% and 15%), each also at 2x costs | the log |
| AC4 | The report gives, for the base and 2x-cost runs: CAGR, volatility, Sharpe, Deflated Sharpe (for the logged trial count), maximum drawdown, the strategy's drawdown against 1/N's, 5-year rolling windows (worst window's Sharpe and drawdown), turnover and costs; and the bootstrap (5,000 resamples, mean block 20 days, fixed seed) 95th-percentile maximum drawdown and losing-streak distribution | report, reproducible from the seed |
| AC5 | The stability rule: each neighbour reaches at least 75% of the base Sharpe, or the report says the choice looks curve-fit | report |
| AC6 | The gate table: criteria 1–3 pass or fail with the numbers; criterion 4 marked "needs the hold-out" | `docs/strategies/trend-long-or-cash.md` results section |
| AC7 | The circuit-breaker comparison: the bootstrap's drawdown percentiles against the risk layer's 10% (halve) and 20% (no new buys) levels, with a recommendation. Any change to `risk/` is a separate high-risk PR for the owner | report |
| AC8 | No account data anywhere; market-data statistics only | review |

## Decisions (defaults; the owner can overrule)
1. **Evaluation window: from mid-2014, all seven funds.** All seven have data from
   2014-06-09 (EMIM). The runner trims every series to start there, so the first month end
   with 210 closes for every fund (about March 2015) is the first signal, and statistics run
   from that day to 2022-12-30 (about 7¾ years). Reason: before 2014 most sleeves would sit
   in cash for lack of data, so those years would measure a different, mostly-cash portfolio,
   and 1/N can't be compared over them. Alternative (logged as an extra trial, not the gate
   run): full history from 2006 with the sleeves that existed. Consequence: only about three
   5-year windows, and fewer independent years for the statistics; the report says so.
2. **Cash earns nothing in the gate run**, as the spec's base case. The spec's second run
   credits Trading 212's interest rate, but Trading 212 paid none before 2023, so there is no
   published history for this window. It's skipped, and the report states it.
3. **Starting capital £1,000**, the real account size, with Trading 212's 0.001 quantity
   step, so rounding and costs are at the real scale.
4. **Bootstrap seed fixed** and recorded, so the numbers reproduce.

## Non-goals
- Opening the hold-out (gate criterion 4): only after the owner's go-ahead on these results.
- Tuning anything: the parameters are frozen; neighbours are logged trials, never adopted.
- Changing risk limits in this PR.

## Plan
1. Runner: `research/run_backtest.py` (load and verify the folder, trim, run trials, write
   the report and trial log), test-first on synthetic data. Check: `make check`.
2. Reviewer, PR (standard risk), merge.
3. Run it here on the verified data; write the results into the strategy spec and the
   trial log. Results PR with the gate table and the circuit-breaker comparison.
4. Owner: gate decision on the development results; if go, the hold-out run (a new upload
   of `holdout/` only then; it needs the development file too, for the 210-day warm-up).

## Progress log
- 2026-11-29 development data received and verified (hashes, rows, dates; no hold-out).

## Outcome
