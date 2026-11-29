# Backtest results: development data, strategy trial 2

Series start 2014-06-09 (all seven funds); evaluation window 2015-07-31 to 2022-12-30 (7.4 years); 1/N from 2015-07-31.
Runner commit a236bcf; manifest SHA-256 0ccb09ff4b59279a0e52d4886007cdc4076ce5cadb4ed6e5b47dda7a4b0e6e2f; bootstrap seed 20261129, 5000 samples,
mean block 20 days. Starting capital £1000; cash earns nothing.
Deflated Sharpe counts trial 1's logged runs and this run's (14 configurations at 2x costs, 28 runs); the trial log holds 28 rows.

## Gate: NO-GO
| Criterion | Figures | Result |
|---|---|---|
| Lookahead: a run on data cut after a mid-window month end decides the same (catches peeks of 2+ trading days; one-day peeks and corporate actions: tests/backtest/test_engine.py) | same decisions and fills | pass |
| Stability: every neighbour at least 75% of the base Sharpe (2x costs) | t2-sma150 99%, t2-sma180 113%, t2-sma240 103%, t2-sma270 94%, t2-vol5 79%, t2-vol15 100% | pass |
| 1. Net Sharpe above 0.5 and Deflated Sharpe above 0.90 (2x costs) | Sharpe 0.46; DSR 0.827 (14 configurations), 0.805 (28 runs) | fail |
| 2. 95th-percentile simulated maximum drawdown at most 20% | 22.8% over 7.4 years | fail |
| 3. Maximum drawdown at most two-thirds of 1/N's | 12.0% against 1/N 15.9% (limit 10.6%) | fail |
| 4. Hold-out no worse than the worst development 5-year window | needs the hold-out | — |

## Runs
| Trial | Costs | CAGR | Volatility | Sharpe | Max drawdown |
|---|---|---|---|---|---|
| base (sma210-vol10-q) | 2x | 2.7% | 6.3% | 0.46 | 12.0% |
| base (sma210-vol10-q) | 1x | 2.9% | 6.3% | 0.49 | 11.9% |
| sma150 (sma150-vol10-q) | 2x | 2.6% | 6.0% | 0.46 | 13.7% |
| sma150 (sma150-vol10-q) | 1x | 2.8% | 6.0% | 0.48 | 13.7% |
| sma180 (sma180-vol10-q) | 2x | 3.1% | 6.2% | 0.52 | 11.8% |
| sma180 (sma180-vol10-q) | 1x | 3.3% | 6.2% | 0.55 | 11.7% |
| sma240 (sma240-vol10-q) | 2x | 2.8% | 6.3% | 0.48 | 12.0% |
| sma240 (sma240-vol10-q) | 1x | 3.0% | 6.3% | 0.50 | 11.9% |
| sma270 (sma270-vol10-q) | 2x | 2.6% | 6.3% | 0.43 | 12.0% |
| sma270 (sma270-vol10-q) | 1x | 2.7% | 6.3% | 0.46 | 11.9% |
| vol5 (sma210-vol5-q) | 2x | 1.8% | 5.3% | 0.36 | 10.9% |
| vol5 (sma210-vol5-q) | 1x | 2.0% | 5.3% | 0.40 | 10.9% |
| vol15 (sma210-vol15-q) | 2x | 2.7% | 6.3% | 0.46 | 12.0% |
| vol15 (sma210-vol15-q) | 1x | 2.9% | 6.3% | 0.49 | 11.9% |
| 1/N buy-and-hold (no costs, never rebalanced) | — | 5.3% | 8.5% | 0.65 | 15.9% |

## Base run at 2x costs
| 5-year window | Sharpe | Max drawdown |
|---|---|---|
| 2015-07-31 to 2020-07-31 | 0.50 | 12.0% |
| 2016-08-01 to 2021-08-02 | 0.34 | 12.0% |
| 2017-07-31 to 2022-08-01 | 0.16 | 12.0% |
| 2017-12-29 to 2022-12-30 | 0.09 | 12.0% |

- Longest losing streak: 7 calendar months; longest under water: 550 trading days.
- Bootstrap (21-day months): losing months median 4, 95th percentile 7; days under water median 672, 95th percentile 1661.
- Turnover 106% of equity a year; costs £27.44 in all. For comparison, trial 1 (monthly): turnover 224% of equity a year; costs £55.60 in all.

| Risk layer's reason | Orders |
|---|---|
| passed | 60 |
| shrunk: to available cash | 3 |

Conditions: the universe was chosen in 2026 from funds still trading (survivorship); 1/N pays
no costs and never rebalances; the VAGP proxy is a once-a-day fund price (open equals close);
the bootstrap's horizon is the evaluation window's length. Lookahead and corporate actions are
also covered by the engine's tests (tests/backtest/test_engine.py). Each trial runs from the series
start, so shorter averages may hold positions (and have paid for them) on the evaluation start,
while the 270-day average starts in cash; the statistics all start there.
