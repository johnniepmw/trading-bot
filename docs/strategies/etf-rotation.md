# Strategy: broad ETF rotation (Spec A, ADR-0022)

Status: **approved by the owner 2026-12-04; not run.** Runs after the experiment platform
([plan](../exec-plans/active/2026-12-04-experiment-platform.md)). Changing anything here after
results exist is a new trial and goes in `research/trial-log.md`.

## Hypothesis
Asset classes that outperformed over the past 3 to 12 months tend to keep outperforming for a
few more months (cross-asset momentum; Asness, Moskowitz and Pedersen 2013). Holding the
strongest few of a broad set, and cash when even those trail cash, should beat a balanced 1/N
on return, because it picks assets rather than sitting out. The prior is modest: well-known
versions looked strong before about 2010 and have mostly kept pace with balanced portfolios
since.

**Claim tested (criterion 3):** at 2x costs, CAGR above the 1/N of its own universe (equal
weights in the eligible buckets, rebalanced each January at no cost), with a maximum drawdown
no deeper than that 1/N's.

## Rule (every choice below is a-priori, not fitted)
| Item | Value |
|---|---|
| Universe | The 15 buckets below. A bucket is eligible once it or its proxy has 252 adjusted closes. The strategy starts at the first month end with at least 8 eligible buckets |
| Signal date | Last trading day of each month, using that day's adjusted close |
| Score | Average of the total returns over the last 63, 126 and 252 trading days |
| Selection | The 4 highest scores; ties go to the longer history |
| Cash filter | A selected bucket whose score is below cash's score over the same three windows is held as cash instead |
| Weights | 25% each, matching the risk cap. Empty slots stay in cash and are never redistributed |
| Volatility cap | None; the risk layer's drawdown rules apply as usual |
| Backtest fills | Next session's open, at ADR-0022's costs (UK ETFs: 0.05% per side at 1x, 0.10% at 2x) |
| Rebalance band | As in the trend spec: trade only if a position differs from target by more than 10% of target or 2% of equity, whichever is larger |
| Cash | Uninvested, earning Bank Rate minus 0.25 points in the base case; 0% run reported |
| Leverage, shorting | None |

## Universe and history
Candidates, each to be verified as tradable on Trading 212 in GBP or GBX (the same check as the
v1 list); a bucket with no tradable GBP line is dropped before any run and the drop recorded.
Proxies follow the existing rule: an older fund on the same index, chosen from first dates only
before any prices are examined. UK-listed proxies come first; failing that, a US-listed fund
converted to GBP at the daily GBP/USD close. A bucket with no proxy joins when its own history
allows.

| Bucket | Trade (candidate) | Proxy (candidate) |
|---|---|---|
| US large cap | VUSA | IUSA, then SPY in GBP |
| US technology (Nasdaq-100) | EQQQ | QQQ in GBP |
| Europe ex-UK | VERX | Closest older Europe fund by first date |
| UK large cap | VUKE | ISF |
| UK mid cap | VMID | MIDD |
| Japan | VJPN | EWJ in GBP |
| Asia Pacific ex-Japan | VAPX | EPP in GBP |
| Emerging markets | EMIM | EEM in GBP |
| Global property | IWDP | Closest older global property fund |
| UK gilts | IGLT | Own history |
| Index-linked gilts | INXG | Own history |
| Sterling corporate bonds | SLXX | Own history |
| Global bonds, GBP-hedged | VAGP | Existing proxy (from 2014) |
| Gold | SGLN | PHAU, then GLD in GBP |
| Broad commodities | A GBP line of a broad commodity ETF | DBC in GBP |

## Data split
- **Development**: from the start of the proxy history to 2022-12-30. The part before
  2014-06-09 has never been used by any trial; 2014-06-09 to 2022-12-30 was used by the trend
  trials.
- **Hold-out**: 2023-01-01 onward, in separate files. Not blind: about a year of recent prices
  was seen on the dashboard. One look, logged.

## Validation (in order; a failure stops the pipeline)
1. This spec, frozen before any run.
2. Trial log: the base and every neighbour, at every cost level and cash setting.
3. Stability neighbours, each a logged trial: score on 126 days only; score on 252 days only;
   the three-window score skipping the latest 21 days; top 5 at 20% each. Each must reach at
   least 75% of the base Sharpe.
4. Rolling 5-year windows, costs at 1x and 2x (plus the old 0.15% and 0.30% for
   information), lookahead and corporate-action checks; survivorship stated (the universe was
   chosen in 2026 from live funds).
5. Stationary block bootstrap (5,000 resamples, mean block about 20 days) for drawdowns and
   losing streaks.
6. Shadow-run from the day the platform's live step lands; then at least 3 months of paper
   trading on the demo account if the gate passes.

## Gate
The `profit-first` gate in [ADR-0022](../adr/0022-profit-first-gate.md): criteria 1, 2 and 4
unchanged; criterion 3 is the claim above; criterion 5 (CAGR and Sharpe above 1/N-7) applies.

## Gate interpretations (fixed before any results exist)
1. **Evaluation window**: from the first month end with at least 8 eligible buckets to
   2022-12-30, the same start for every trial and benchmark.
2. **Cost level**: criteria, stability, windows and bootstrap use 2x; the rest is reported.
3. **Untouched period**: the part before 2014-06-09 must clear Sharpe 0.5 on its own at 2x.
4. **A failed step stops the pipeline**; the hold-out stays closed.
5. **Hold-out, once**: one continuous run over development plus hold-out, statistics from the
   first session of 2023, compared with the worst development 5-year window.
6. **5-year windows** overlap, stepped yearly from the evaluation start, plus one ending on
   2022-12-30.
7. **Deflated Sharpe**: the trial set is the 14 earlier configurations plus every
   configuration of Specs A, B, C and D, at 2x costs, whatever order the specs run in.
8. **Fixed inputs**: £1,000 starting capital, Trading 212's 0.001 quantity step, bootstrap
   seed 20261129.
