# Strategy research so far: a brief for planning (2026-12-21)

Every strategy specified so far has been run once on its development data, and every one is
**NO-GO** under the gate fixed before it ran. This page puts them side by side for the next
planning round. The detail is in each spec's Results section and its full report in
[results/](results/); the 176 logged runs are in [research/trial-log.md](../../research/trial-log.md).
All figures are backtests at the gate's 2x costs unless marked.

## The seven trial sets
| Spec (doc) | Idea | Window | Sharpe 2x (1x) | CAGR 2x | vs 1/N-7 (CAGR, Sharpe) | 95th-pct simulated drawdown | Turnover a year | What decided it |
|---|---|---|---|---|---|---|---|---|
| Trial 1 ([trend-long-or-cash](trend-long-or-cash.md)) | 210-day trend, long or cash, 7 UK ETFs, monthly | 2015–2022 | 0.49 | 2.7% | 1/N 5.3%, 0.65 | 18.8% (pass) | 224% | Return short of the bar (Sharpe 0.49 < 0.5; DSR 0.854 < 0.90); one neighbour unstable. Drawdown claim held (9.0% against 1/N's 15.9%) |
| Trial 2 ([trend-quarterly](trend-quarterly.md)) | The same, quarterly | 2015–2022 | 0.46 | 2.7% | 1/N 5.3%, 0.65 | 22.8% | 106% | Half the trading, same return, deeper falls (12.0%) |
| Spec A ([etf-rotation](etf-rotation.md)) | 12-month momentum, top 4 of 15 buckets | 2005–2022 | 0.63 | 8.2% | 8.3%, 0.75 | 34.2% | 393% | **Closest so far**: passed Sharpe, Deflated Sharpe (0.962) and stability; matched its own 1/N (8.2%) with a shallower drawdown. Failed on concentration (DD95 34%) and just behind 1/N-7 |
| Spec B ([turn-of-month](turn-of-month.md)) | Hold equities around month ends only | 2007–2022 | −0.04 (0.08) | 0.3% | 6.6%, 0.68 | 39.7% | 1,897% | No edge on these funds; costs £786 on £1,000 |
| Spec C1 ([spy-intraday-momentum](spy-intraday-momentum.md)) | SPY: morning's direction predicts the last half-hour, long-only | 2016–2022 | −2.26 (−1.51) | −7.6% | 5.7%, 0.68 | 51.1% | 27,256% | The effect ran the other way in 2016–2022, before costs |
| Spec C2 (same doc) | The same, long-short | 2016–2022 | −2.55 (−1.59) | −12.3% | 5.7%, 0.68 | 67.0% | 49,890% | As C1, and the shorts lost too |
| Spec D ([eurusd-time-of-day](eurusd-time-of-day.md)) | EUR/USD: short in Europe's hours, long in New York's | 2008–2022 | 0.21 (0.61) | 2.1% | 5.9%, 0.63 | 40.0% | 103,708% | Morning short worked (+37.2%), afternoon long lost (−8.9%); faded after 2017 (5-year Sharpe −0.35 for 2018–22); an hour either way breaks it |

1/N-7 is the seven-fund equal-weight benchmark, rebalanced each January with no costs; its
figures differ by row because each spec has its own window. Trials 1 and 2 were judged against
1/N over the seven funds.

## What the results say across specs
1. **Simple diversification is a hard bar.** No rule beat holding seven funds in equal weight
   on both return and Sharpe (CAGR 5.7–8.3%, Sharpe 0.63–0.75 depending on the window). Spec A
   matched its own equal-weight portfolio's return with a smaller historical fall; trial 1 cut
   the fall (9.0% against 15.9%) but earned half the return. Neither earned more.
2. **Costs decide anything that trades often at this size.** Turnover above a few times equity
   a year lost the edge, or more than the edge, to spreads: Spec B paid £786, C2 £470 and D
   £1,371 on £1,000. Only Spec D gets near the bar at 1x costs (Sharpe 0.61), and still trails
   1/N-7.
3. **Published short-horizon anomalies didn't survive out of sample.** Spec C reversed, Spec D
   faded after 2017, and Spec B showed no edge. That matches the later literature each spec
   cited (for example Rosa 2022 on intraday momentum).
4. **Concentration fails the drawdown test.** Spec A's 25%-a-fund rotation looked fine
   historically (19.3% drawdown) but resampled histories put its 95th percentile at 34%.
   Holding fewer, more volatile positions is what the 20% DD95 line punishes.
5. **Slower is not automatically safer.** Trial 2 halved trading against trial 1 but deepened
   the drawdown, because exits came later.

## What this means for the next spec
- **The multiple-testing bar rises with each test.** The Deflated Sharpe counts 34
  configurations (at 2x costs) and 176 logged runs. Spec A's Sharpe of 0.63 over 17.7 years
  cleared DSR 0.90 at N = 34 (0.962); each new configuration raises the bar a little, and a
  shorter history raises it more.
- **Every hold-out is still unopened.** Daily data from 2023-01-01, SPY minutes from 2023-01-03
  and EUR/USD minutes from 2023-01-02 have never been read by any run, so each is still a clean
  test for a spec that passes its development gate.
- **The rule for changes holds**: any variant of a failed rule (Spec A with a volatility cap or
  more holdings, a reversal version of Spec C, Spec D's morning leg alone) is a new trial with
  its own spec, frozen before it runs, and counts in N. The `optimize` skill may not tune on
  data it can see.
- **Short positions and intraday trading** (Specs C2 and D) still need ADR-0023 (proposed, not
  accepted) and IG's minimum stakes, which need roughly £5,000–7,000 of capital at no more than
  1x. Daily long-only rules on Trading 212 fit the £1,000 budget as they are.

## What exists to build on
- **Data** (in the owner's private bucket; only `dev/` is ever uploaded to a session):
  - `history-export-2026-12-06-6`: daily prices for the 15 Spec A buckets and Spec B's sleeve
    (with proxies back to 2005 or earlier), GBP/USD and Bank Rate; development to 2022-12-30.
    It came from EODHD's paid month, which lapses in late December 2026. New daily funds or
    history after that need another source or another paid month.
  - SPY minute and daily bars, Alpaca SIP, from 2016-01-04.
  - EUR/USD bid and ask minutes, OANDA, from 2008-01-01.
  - The three manifests are pinned in the experiment files (`experiments/`).
- **Platform** ([ADR-0021](../adr/0021-experiment-platform.md)): a new daily or intraday spec
  needs only a strategy module, its spec doc, an experiment file and a registry line. The daily
  engine, the intraday harness (SPY on the NYSE calendar, EUR/USD on weekdays), the profit-first
  gate ([ADR-0022](../adr/0022-profit-first-gate.md)), benchmarks, bootstrap, Deflated Sharpe,
  trial log and report are reused.
- **Live machinery**: the demo bot trades trial 1's trend rule on the Trading 212 demo account
  as an engineering test, not as a validated strategy (owner decision, 2026-11-29). The
  [paper-trading acceptance plan](../exec-plans/active/2026-11-23-paper-trading-acceptance.md)
  is under way.

## Decisions open for planning
- **What to test next**, if anything: a new hypothesis, a new asset class or data source, or a
  different objective (for example, a lower drawdown at some cost in return, which trial 1
  delivered but at half 1/N's return).
- **Step 3 of the [experiment platform plan](../exec-plans/active/2026-12-04-experiment-platform.md)**
  (live cycle and shadow mode, high risk): held by default until a spec passes its gate.
- **The demo bot**: keep trading trial 1's rule as the engineering test, or switch it to a
  plain 1/N-7 hold, the benchmark nothing has beaten.
- **ADR-0023** (shorts and margin): accept, keep proposed, or drop while no short strategy has
  passed.
