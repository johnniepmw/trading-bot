# Strategy trial 2: trial 1's rule, acted on at quarter ends

Status: **approved and frozen 2026-11-29 (#92); run on the development data 2026-11-29: NO-GO** (see Results). Changing anything here
after results exist is a new trial and goes in `research/trial-log.md`.

## Why this trial, stated honestly
Trial 1 (`trend-long-or-cash.md`) failed its gate on the development data on 2026-11-29
(`results/2026-11-29-development.md`): the drawdown claim held (9.0% against 1/N's 15.9%),
but the return after costs didn't (Sharpe 0.49 at 2x costs, Deflated Sharpe 0.854), and the
5% volatility-target neighbour reached only 71% of the base Sharpe. It traded about 2.2 times
the account a year (£55.60 of costs on £1,000 over 7.4 years).

Trial 1's volatility cap only ever scales weights down, and only when the 60-day estimate is
above 10%; the portfolio ran at about 5.7%, so the cap rarely acted (the 15% neighbour scored
0.47 against the base's 0.49). Its trading came mostly from signals flipping and sleeves
drifting past the band at monthly signal dates. This trial keeps trial 1's rule exactly and
acts on it only at quarter ends, so signals and the band are checked four times a year, not
twelve. The cost is slower exits in a fall.

**Disclosures**
- The author chose this trial **after seeing trial 1's results**, including where its trading
  came from. It is not an independent test of an idea fixed in advance. Trial 1's base was
  not moved to its best neighbour (the 150-day average); the rule here is trial 1's base.
- The hold-out (2023 on) has **not** been opened, but recent prices of these funds (about 450
  days, back to late 2025) have been seen through the demo job and its dashboard.
- If this trial reaches the hold-out, the hold-out is **used up**: any later trial needs new
  data (paper trading, or the months after this export).
- The protections are this spec's approval before any run, a Deflated Sharpe counting every
  trial so far, and the unopened hold-out.

## Rule
Trial 1's rule table (`trend-long-or-cash.md`, "Rule") applies unchanged except:

| Item | Trial 2 | Trial 1 |
|---|---|---|
| Signal date | the last trading day of **March, June, September and December**, using that day's close | the last trading day of every month |

So: the 210-day average of daily adjusted closes, including the signal day; sleeves of
`min(1/N, 25%)`; the 10% volatility cap evaluated on the signal date; fills at the next
session's open plus 0.15% a side (doubled in the stress run); the 10%/2% rebalance band,
applied only on signal dates; cash earning nothing; the same seven funds and the risk layer's
ceilings.

## Validation and gate
Trial 1's steps, gate and gate interpretations apply, with these readings fixed now:
1. **Inputs pinned**: the same export (manifest SHA-256
   `0ccb09ff4b59279a0e52d4886007cdc4076ce5cadb4ed6e5b47dda7a4b0e6e2f`), series trimmed to start
   2014-06-09, and the **evaluation window fixed at 2015-07-31 to 2022-12-30** (replacing
   interpretation 1's "first month end with 270 closes", which gave this same date for trial
   1), exactly 1,878 return days as in trial 1. The runner refuses anything else. The default
   engine must be unchanged: `tests/backtest/regression.json` is not edited.
2. **Stability neighbours**: trial 1's six, at quarterly signal dates: averages of 150, 180,
   240 and 270 days, and volatility targets of 5% and 15%. Each must reach at least 75% of the
   base Sharpe at 2x costs.
3. **Runs**: the base and six neighbours, each at 1x and 2x costs: 14 runs, logged with a
   trial column.
4. **Deflated Sharpe**: the trial set is every distinct configuration so far at 2x costs:
   trial 1's seven (per-day Sharpes as logged in `research/trial-log.md`, not recomputed) plus
   this trial's seven, **14**; the all-runs figure counts **28**. Both must exceed 0.90; if the
   verdicts differ, criterion 1 fails. The runner refuses if trial 1's logged rows aren't
   exactly 7 at 2x and 14 in all.
5. The lookahead check uses this trial's base rule.
6. Everything else is unchanged (2x costs for the gate, two-thirds of 1/N's drawdown, a failed
   step stops the pipeline, the windows including one ending 2022-12-30, the losing-streak
   measures, the hold-out procedure, seed 20261129, £1,000, Trading 212's 0.001 step).
7. Reported for information, not gated: turnover and costs against trial 1's (224% a year;
   £55.60).

## If it passes
A go allows only the hold-out run (criterion 4). If that passes too, the live job switches to
quarterly signal dates in its own reviewed PR, with an ADR superseding ADR-0015's monthly
signal date, before Phase 3's paper period starts.

Runner: `PYTHONPATH=src uv run python -m research.run_backtest --trial 2 --data <folder> --report <file>`.

## Results: development data, 2026-11-29 — NO-GO
Full report: [results/2026-11-29-development-trial2.md](results/2026-11-29-development-trial2.md)
(runner commit a236bcf, the pinned export, seed 20261129). Window 2015-07-31 to 2022-12-30,
2x costs.

| Step | Trial 2 | Trial 1 |
|---|---|---|
| Lookahead check | pass | pass |
| Stability | pass (lowest: vol5 at 79%) | fail (vol5 at 71%) |
| 1. Sharpe above 0.5, Deflated Sharpe above 0.90 | **fail**: 0.46; 0.827 (14 configurations), 0.805 (28 runs) | fail: 0.49; 0.854 |
| 2. 95th-percentile simulated drawdown at most 20% | **fail**: 22.8% | pass: 18.8% |
| 3. Drawdown at most two-thirds of 1/N's | **fail**: 12.0% against 15.9% (limit 10.6%) | pass: 9.0% |
| Turnover; costs (information) | 106% a year; £27.44 | 224% a year; £55.60 |

What it says: acting quarterly halved the trading and its costs, as intended, but the return
didn't rise (2.7% a year at 2x costs, as in trial 1) and slower exits deepened the falls
(12.0% against 9.0%), so the drawdown criteria now fail as well. The return shortfall against
1/N (5.3%) is the rule's, not its costs'. The hold-out stays closed.
