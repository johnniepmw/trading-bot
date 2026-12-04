# 0022. A profit-first gate for new strategies

- **Status**: accepted
- **Date**: 2026-12-04
- **Deciders**: owner (approved with Specs A and B, 2026-12-04)
- **Enforcement**: the experiment runner's gate profile `profit-first`; each spec in `docs/strategies/` names it; changing it after any result exists is a new trial

## Context
The owner's goal is now profit first, and a Trading 212 Pie of the same funds is free. The
original gate never asked whether a strategy beats that. Trial 1 ran at 5.7% volatility
against 1/N's 8.5%. A static mix of 1/N and cash at that volatility would have earned about
3.5% a year at 1/N's Sharpe of 0.65; Trial 1 earned 2.7% at 0.49, so the timing cost money.
The gate's 0.30% per side at 2x is 12 times the measured cost of a round trip (about 0.05%),
and Bank Rate is 4%, so cash is no longer dead money.

## Options considered
1. **Keep the original gate**: no change; it can pass strategies that earn less than a Pie.
2. **Amend it as below**: adds a return test and realistic costs and cash.
3. **Benchmark against a global equity tracker (SSAC)**: the toughest return bar, but a
   different risk level from the v1 funds; SSAC stays a dashboard benchmark.

## Decision
Option 2, for Specs A, B and C and every later strategy (the trend spec keeps its gate for
its existing results):
1. **New criterion 5:** at 2x costs, CAGR **and** Sharpe both above 1/N-7's over the same
   window. 1/N-7 is equal weights in the seven v1 funds (VWRP, VUKE, EMIM, IGLT, VAGP, INXG,
   SGLN), with proxies before each fund's own history; a fund joins when its history starts;
   rebalanced each January at no cost.
2. **Criterion 3 is each spec's own claim**, stated in its hypothesis, in place of
   "drawdown at most two-thirds of 1/N's". The maximum drawdown must still be no deeper than
   1/N-7's.
3. **Costs:** for UK ETFs on Trading 212, 1x = 0.05% per side (twice the measured 0.025%) and
   2x = 0.10%, and the gate uses 2x. Each spec states its own cost basis for other venues.
   The old 0.15% and 0.30% runs are reported for information. Once 20 live fills exist, 1x =
   the larger of the spec's figure and the median measured cost per side; a higher figure
   means re-running before any money moves. Cash moves cost nothing.
4. **Cash earns interest:** the base case credits uninvested cash at Bank Rate minus 0.25
   points; the 0% run is reported. Sharpe is measured over the rate used.
5. **Window and trial count:** daily specs use the full history, from the first month end
   at which the spec's minimum universe has 252 closes, to 2022-12-30. The part before
   2014-06-09, which no earlier trial touched, must also clear Sharpe 0.5 on its own. The
   Deflated Sharpe counts the 14 earlier configurations plus every configuration of Specs A,
   B and C, whatever order they run in.

Unchanged: criterion 1 (Sharpe above 0.5, Deflated Sharpe above 0.90), criterion 2
(95th-percentile simulated drawdown at most 20%), criterion 4 (hold-out once, no worse than
the worst development 5-year window), the stability rule (each neighbour at least 75% of the
base Sharpe), the bootstrap settings, £1,000 and seed 20261129.

## Consequences
- Good: a pass means beating the free alternative, not just holding less of it; costs and
  cash match what the account actually pays and earns.
- Bad / costs: a high bar; strategies that are in the market a small part of the time (Specs
  B and C) pass criterion 5 only if their effect is strong. Costs are looser than before,
  justified by measurement and re-checked automatically from live fills.
- Revisit when: 20 live fills are measured, or capital grows enough to change the cost basis.
