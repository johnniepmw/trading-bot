# Strategy trial 2: Faber's original rule (long-or-cash trend, monthly average, no volatility cap)

Status: **draft for the owner's approval; not run.** Frozen on merge. Changing anything here
after results exist is a new trial and goes in `research/trial-log.md`.

## Why this trial, stated honestly
Trial 1 (`trend-long-or-cash.md`) failed its gate on the development data on 2026-11-29:
the drawdown claim held (9.0% against 1/N's 15.9%) but the return after costs didn't (Sharpe
0.49 at 2x costs; Deflated Sharpe 0.854), and the 5% volatility-target neighbour fell below
the stability line. It traded about 2.2 times the account a year.

This trial tests the published rule trial 1 was adapted from (Faber, "A Quantitative
Approach to Tactical Asset Allocation", 2007): a 10-month average of month-end closes, equal
sleeves, no volatility scaling. Trial 1's additions (a daily 210-day average and a 10%
volatility cap that rescales every sleeve each month) are removed. **The author chose to
test it after seeing trial 1's results**, so this is not an independent test of an idea
fixed in advance: the protections are that this spec is approved before any run, that the
Deflated Sharpe counts every trial so far, and that the hold-out has never been seen.

## Hypothesis
As trial 1's: holding an asset only while it is above its long-run average, and cash
otherwise, cuts deep drawdowns at a modest cost in return, against 1/N buy-and-hold of the
same assets. Added: without monthly volatility rescaling, trading falls to signal flips and
drift past the band, so less return is lost to costs.

## Rule (every choice below is a-priori, not fitted)
| Item | Value | Change from trial 1 |
|---|---|---|
| Universe | the same seven funds (`research/universe.toml`, role `trade`); SSAC benchmark only | none |
| Sleeves | each a fixed `min(1/N, 25%)` of equity (1/7 for seven funds); a sleeve that fails the filter stays cash, not redistributed | none |
| Signal date | last trading day of each month, using that day's close | none |
| Trend filter | the month-end close is above the simple average of the last **10 month-end closes**, this one included; fewer than 10 month-ends of history means not held | was 210 daily closes |
| Volatility cap | **none** | was a 10% cap, rescaling all weights monthly |
| Price series | adjusted (total-return) closes; execution and sizing use the broker's live quote | none |
| Backtest fills | next trading session's open, plus 0.15% of traded value per side, doubled in the stress run | none |
| Rebalance band | trade only if a position differs from target by more than 10% of the target or 2% of equity, whichever is larger | none |
| Cash | earns nothing | none |
| Leverage, shorting | none | none |

Risk-layer ceilings (ADR-0009) sit after the rule and can only shrink or veto its orders, as
in trial 1.

## Validation and gate
The same steps and gate as trial 1 (`trend-long-or-cash.md`, "Validation", "Gate" and "Gate
interpretations"), with these trial-specific readings, fixed now:
1. **Window**: the same evaluation window as trial 1, 2015-07-31 to 2022-12-30, from series
   trimmed to 2014-06-09, so the two trials are measured on the same days.
2. **Stability neighbours**: averages of **8, 9, 11 and 12 month-ends** (no volatility
   variants, as there is no cap). Each must reach at least 75% of the base Sharpe at 2x costs.
3. **Runs**: the base and the four neighbours, each at 1x and 2x costs: 10 runs, logged.
4. **Deflated Sharpe**: the trial set is every distinct configuration tested so far at 2x
   costs: trial 1's seven plus this trial's five, **12**. The all-runs figure counts **24**.
   Both must exceed 0.90; if the two verdicts differ, criterion 1 fails.
5. Every other interpretation (2x costs for the gate, two-thirds of 1/N's drawdown, a failed
   step stops the pipeline, the windows including one ending 2022-12-30, the losing-streak
   measures, the hold-out procedure, seed 20261129, £1,000, Trading 212's 0.001 step) is
   unchanged.

## If it passes
The gate's go only allows the hold-out run (criterion 4). If that passes too, the live job's
strategy changes to this rule in its own reviewed PR before Phase 3's paper period starts.
