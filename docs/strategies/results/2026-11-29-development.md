# Backtest results: development data (Phase 1 step 8b)

Series start 2014-06-09 (all seven funds); evaluation window 2015-07-31 to 2022-12-30 (7.4 years); 1/N from 2015-07-31.
Runner commit fbe1461; manifest SHA-256 0ccb09ff4b59279a0e52d4886007cdc4076ce5cadb4ed6e5b47dda7a4b0e6e2f; bootstrap seed 20261129, 5000 samples,
mean block 20 days. Starting capital £1000; cash earns nothing.
Deflated Sharpe uses this run's 7 configurations and 14 runs; the trial log holds 14 rows.

## Gate: NO-GO
| Criterion | Figures | Result |
|---|---|---|
| Lookahead: a run on data cut after a mid-window month end decides the same (catches peeks of 2+ trading days; one-day peeks and corporate actions: tests/backtest/test_engine.py) | same decisions and fills | pass |
| Stability: every neighbour at least 75% of the base Sharpe (2x costs) | sma150 121%, sma180 108%, sma240 111%, sma270 98%, vol5 71%, vol15 97% | fail |
| 1. Net Sharpe above 0.5 and Deflated Sharpe above 0.90 (2x costs) | Sharpe 0.49; DSR 0.854 (7 configurations), 0.834 (14 runs) | fail |
| 2. 95th-percentile simulated maximum drawdown at most 20% | 18.8% over 7.4 years | pass |
| 3. Maximum drawdown at most two-thirds of 1/N's | 9.0% against 1/N 15.9% (limit 10.6%) | pass |
| 4. Hold-out no worse than the worst development 5-year window | needs the hold-out | — |

## Runs
| Trial | Costs | CAGR | Volatility | Sharpe | Max drawdown |
|---|---|---|---|---|---|
| base (sma210-vol10) | 2x | 2.7% | 5.7% | 0.49 | 9.0% |
| base (sma210-vol10) | 1x | 3.0% | 5.7% | 0.54 | 8.1% |
| sma150 (sma150-vol10) | 2x | 3.2% | 5.6% | 0.59 | 7.9% |
| sma150 (sma150-vol10) | 1x | 3.6% | 5.6% | 0.66 | 7.2% |
| sma180 (sma180-vol10) | 2x | 2.9% | 5.6% | 0.53 | 8.1% |
| sma180 (sma180-vol10) | 1x | 3.2% | 5.6% | 0.59 | 7.6% |
| sma240 (sma240-vol10) | 2x | 3.0% | 5.8% | 0.54 | 8.5% |
| sma240 (sma240-vol10) | 1x | 3.3% | 5.8% | 0.60 | 8.0% |
| sma270 (sma270-vol10) | 2x | 2.6% | 5.7% | 0.48 | 8.8% |
| sma270 (sma270-vol10) | 1x | 3.0% | 5.7% | 0.54 | 8.0% |
| vol5 (sma210-vol5) | 2x | 1.6% | 4.9% | 0.35 | 8.5% |
| vol5 (sma210-vol5) | 1x | 2.0% | 4.9% | 0.42 | 7.8% |
| vol15 (sma210-vol15) | 2x | 2.6% | 5.7% | 0.47 | 8.9% |
| vol15 (sma210-vol15) | 1x | 3.0% | 5.7% | 0.54 | 8.1% |
| 1/N buy-and-hold (no costs, never rebalanced) | — | 5.3% | 8.5% | 0.65 | 15.9% |

## Base run at 2x costs
| 5-year window | Sharpe | Max drawdown |
|---|---|---|
| 2015-07-31 to 2020-07-31 | 0.62 | 9.0% |
| 2016-08-01 to 2021-08-02 | 0.50 | 9.0% |
| 2017-07-31 to 2022-08-01 | 0.29 | 9.0% |
| 2017-12-29 to 2022-12-30 | 0.15 | 9.0% |

- Longest losing streak: 6 calendar months; longest under water: 413 trading days.
- Bootstrap (21-day months): losing months median 5, 95th percentile 8; days under water median 687, 95th percentile 1651.
- Turnover 224% of equity a year; costs £55.60 in all.

| Risk layer's reason | Orders |
|---|---|
| passed | 127 |
| shrunk: to available cash | 4 |

Conditions: the universe was chosen in 2026 from funds still trading (survivorship); 1/N pays
no costs and never rebalances; the VAGP proxy is a once-a-day fund price (open equals close);
the bootstrap's horizon is the evaluation window's length. Lookahead and corporate actions are
also covered by the engine's tests (tests/backtest/test_engine.py). Each trial runs from the series
start, so shorter averages may hold positions (and have paid for them) on the evaluation start,
while the 270-day average starts in cash; the statistics all start there.
