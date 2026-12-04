# Strategy: SPY intraday momentum (Spec C, ADR-0022)

Status: **approved by the owner 2026-12-04; not run.** Runs on the intraday research harness
(step 6 of the [plan](../exec-plans/active/2026-12-04-experiment-platform.md)). Changing
anything here after results exist is a new trial and goes in `research/trial-log.md`.

## Hypothesis
The S&P 500's return over the first half-hour of a session predicts its return over the last
half-hour (Gao, Han, Li and Zhou, "Market intraday momentum", SPY 1993–2013). Baltussen and
co-authors found the same pattern across more than 60 futures markets from 1974 to 2020 and
linked it to hedging flows near the close (options dealers and leveraged ETFs). Rosa (2022)
found the predictability weak out of sample except on strong-signal days. None of our data
from 2016 on overlaps Gao's sample, so this is an honest out-of-sample test.

**Claim tested (criterion 3):** at 2x costs, Sharpe above the unconditional version (holding
SPY over every last half-hour). That shows the morning signal adds value.

## Rule (every choice below is a-priori, not fitted)
| Item | Value |
|---|---|
| Research instrument | SPY, 1-minute and daily bars, adjusted for dividends so ex-dividend gaps don't create false signals |
| Live instrument (only after a pass and paper trading) | IG US 500 daily funded spread bet in GBP per point: UK retail accounts generally can't buy SPY. IG's minimum is £1 a point, about £7,000 of exposure at an index level of 7,000, so live trading at no more than 1x needs about that much ring-fenced capital (ADR-0023); until then Spec C is tested and paper-traded only |
| Calendar | New York Stock Exchange sessions (XNYS), in New York time; early-close days are skipped |
| Signal | r1 = SPY's price at 10:00 (close of the 09:59 bar) ÷ the previous session's official close − 1 |
| C1 (base, long-only) | If r1 > 0, buy at the open of the 15:30 bar; otherwise stay flat |
| C2 (long-short variant) | As C1, plus: if r1 < 0, sell short at the open of the 15:30 bar |
| Exit | At the official close (16:00) |
| Size | 100% of equity notional in research; live sizing follows [ADR-0023](../adr/0023-margin-and-short-safeguards.md) |
| Account | GBP: a position earns SPY's percentage move over the window on its GBP notional (as a GBP-per-point bet does), with no FX exposure; idle capital earns Bank Rate minus 0.25 points (0% run reported) |
| Costs | 1x = 0.01% per side, 2x = 0.02% per side (the gate's level). IG quotes the S&P 500 from a 0.4-point spread, about 0.3 bp per side at 7,000. ADR-0022's ETF costs (0.05% and 0.10% per side) are reported for information. Recalibrated from demo fills |
| Missing data | A session without the 09:59 or 15:30 bar, or without a previous close, is flat |
| Leverage | None: at most 1x notional |

C1 and C2 are separate trial sets with their own neighbours and gates. C2 may go to paper
trading only after ADR-0023 is accepted and its safeguards are built and tested.

## Data
SPY 1-minute and daily bars from Alpaca's market-data API (consolidated SIP feed; free once
data is 15 minutes old), January 2016 onward, exported by an owner-run script with the key
from the environment. The data stays outside the repo, like the EODHD export.

- **Development**: 2016-01-04 to 2022-12-30. No earlier trial has used any of it.
- **Hold-out**: 2023-01-03 onward, in separate files. One look, logged.

## Validation (in order; a failure stops the pipeline)
1. This spec, frozen before any run.
2. Data checks: UTC timestamps converted to New York time across daylight-saving changes;
   early closes; dividend adjustment; bar counts per session.
3. Trial log: base and neighbours for C1 and C2, at every cost level and cash setting.
4. Stability neighbours (for C1 and for C2), each a logged trial: signal from the 09:30 open
   to 10:00 (no overnight gap); signal from the previous close to 10:30; entry at 15:45. Each
   must reach at least 75% of its base Sharpe.
5. Rolling 5-year windows (2016–20, 2017–21, 2018–22); costs at 1x and 2x.
6. Stationary block bootstrap (5,000 resamples, mean block about 20 days) of daily strategy
   returns, flat days included.
7. On a pass: at least 3 months of paper trading on IG's demo account through its API, with
   the signal from IG's own US 500 prices, compared with the backtest.

## Gate
The `profit-first` gate in [ADR-0022](../adr/0022-profit-first-gate.md): criteria 1, 2 and 4
unchanged; criterion 3 is the claim above; criterion 5 (CAGR and Sharpe above 1/N-7 over the
same window) applies. With idle cash earning little before 2022, this is a high bar for a
strategy in the market half an hour on about half the days: it passes only if the effect is
strong.

## Gate interpretations (fixed before any results exist)
1. **Evaluation window**: 2016-01-04 to 2022-12-30 for every trial and benchmark; Sharpe from
   daily returns, flat days included.
2. **Cost level**: criteria, stability, windows and bootstrap use 2x.
3. **A failed step stops the pipeline**; the hold-out stays closed.
4. **Hold-out, once**: 2023-01-03 onward, compared with the worst development 5-year window.
5. **Deflated Sharpe**: as [Spec A](etf-rotation.md), counting every configuration of Specs A,
   B, C (C1 and C2) and D.
6. **Fixed inputs**: £1,000 starting capital, bootstrap seed 20261129.
