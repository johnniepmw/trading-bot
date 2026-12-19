# Strategy: turn-of-the-month (Spec B, ADR-0022)

Status: **approved by the owner 2026-12-04; run on the development data 2026-12-19: NO-GO** (see Results). Runs after the experiment platform
([plan](../exec-plans/active/2026-12-04-experiment-platform.md)). Changing anything here after
results exist is a new trial and goes in `research/trial-log.md`.

## Hypothesis
Equity returns cluster around the turn of the month, plausibly because salary, pension and fund
flows arrive then. McConnell and Xu (2008) found that over 1926–2005, US investors were paid
for market risk only in the four days from a month's last trading day to the third trading day
of the next. Later work found the effect continuing to about 2014, possibly shifting earlier; a
2000–2019 study of four indices found it negative. Holding equities only in that window, with
interest-earning cash otherwise, should earn most of the equity premium while in the market
about a quarter of the time.

**Claim tested (criterion 3):** at 2x costs, Sharpe above the equity sleeve's own buy-and-hold
Sharpe, and CAGR above a static mix of the sleeve and cash with the same average exposure.
Together these show the timing adds value. To pass criterion 5 as well, the effect has to be
close to its full historical strength. It is worth testing anyway: one fixed rule with three
neighbours, so the Deflated Sharpe barely penalises it.

## Rule (every choice below is a-priori, not fitted)
| Item | Value |
|---|---|
| Equity sleeve | Four regional ETFs at 25% each: US (VUSA), Europe ex-UK (VERX), UK (VUKE), emerging markets (EMIM). Four because the risk layer caps a position at 25%. Proxies as in [Spec A](etf-rotation.md) |
| Calendar | London Stock Exchange trading days. Day −1 is the month's last trading day; days +1 to +3 are the first three trading days of the next month |
| Entry | Buy the sleeve at the open of day −1 (decided on day −2's close; placed by the 07:15 run that morning) |
| Exit | Sell the sleeve at the open of day +4 (decided on day +3's close) |
| Outside the window | Uninvested cash earning Bank Rate minus 0.25 points in the base case (0% run reported); no fund trades |
| Weights | Equal 25% at each entry; no trades inside the window |
| Costs | ADR-0022's UK ETF costs. The sleeve is bought and sold 12 times a year, 24 sides, so about 2.4% a year at 2x (0.10% per side) |
| Leverage, shorting | None |

**Backtest note:** US-listed proxies trade on New York's clock, so their opens are New York
opens, still numbered by the London calendar. Their returns are converted to GBP at the daily
GBP/USD close.

## Data split
As [Spec A](etf-rotation.md#data-split): development to 2022-12-30 (before 2014-06-09
untouched), hold-out from 2023-01-01 in separate files, one look.

## Validation (in order; a failure stops the pipeline)
As Spec A, with these stability neighbours, each a logged trial: enter at day −2; exit at the
open of day +3; exit at the open of day +5.

## Gate
The `profit-first` gate in [ADR-0022](../adr/0022-profit-first-gate.md): criteria 1, 2 and 4
unchanged; criterion 3 is the claim above; criterion 5 (CAGR and Sharpe above 1/N-7) applies.

## Gate interpretations (fixed before any results exist)
As Spec A's, except the evaluation window starts at the first month end on which all four
sleeve funds (or their proxies) have 252 closes.

## Results: development data, 2026-12-19 — NO-GO
Full report: [results/2026-12-19-spec-b.md](results/2026-12-19-spec-b.md) (summary statistics
only; runner commit 6e9ada7, research export manifest `ab5859c7…19c1`, seed 20261129, 5,000
bootstrap samples). Window 2007-06-29 to 2022-12-30 (15.5 years), 2x costs, cash at Bank Rate
minus 0.25 points; days numbered on London sessions (VUKE and VERX).

| Step | Result |
|---|---|
| Lookahead check on the data | pass |
| Stability (every neighbour at least 75% of the base Sharpe) | **fail**: the base Sharpe is below zero, so no neighbour can reach it |
| 1. Sharpe above 0.5 and Deflated Sharpe above 0.90 | **fail**: Sharpe −0.04; DSR 0.018 (N = 34), 0.000 (100 runs) |
| 2. 95th-percentile simulated maximum drawdown at most 20% | **fail**: 39.7% |
| 3. The claim: Sharpe above the sleeve held; CAGR above the static mix | **fail**: Sharpe −0.04 against 0.42; CAGR 0.3% against 1.9% (15% exposure) |
| 3. Maximum drawdown no deeper than 1/N-7's | pass: 17.8% against 18.3% |
| 5. CAGR and Sharpe above 1/N-7's | **fail**: CAGR 0.3% against 6.6%; Sharpe −0.04 against 0.68 |
| Untouched period (before 2014-06-09) on its own: Sharpe above 0.5 | **fail**: −0.12 |
| 4. Hold-out | not run: a failed step stops the pipeline (gate interpretation 4) |

What it says: the turn-of-the-month window didn't pay for its trading on these funds. Holding
the sleeve about 15% of the time earned less than a static 15% in the sleeve with no timing
(0.3% a year against 1.9%), and well under its own buy-and-hold's Sharpe. The rule trades the
whole sleeve twice a month: turnover was about 19 times equity a year and costs £786 on £1,000.
At 1x costs the Sharpe is still only 0.08, so the shortfall isn't the cost level alone, which
fits the later studies the hypothesis cites. The risk layer's halved position cap (after a 10%
drawdown) shrank 324 orders, so part of the run held less than 25% a fund. The 20% buy block
never bound (the deepest drawdown was 17.8%). By the rules fixed beforehand it does not go to
paper trading; the hold-out stays closed. Any change to the rule is a new trial
(`research/trial-log.md` holds these 32).

