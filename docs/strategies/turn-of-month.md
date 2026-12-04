# Strategy: turn-of-the-month (Spec B, ADR-0022)

Status: **approved by the owner 2026-12-04; not run.** Runs after the experiment platform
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
