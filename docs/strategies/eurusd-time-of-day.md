# Strategy: EUR/USD time-of-day (Spec D, ADR-0022)

Status: **approved by the owner 2026-12-04; run on the development data 2026-12-21: NO-GO** (see Results). Runs on the intraday research harness
(step 6 of the [plan](../exec-plans/active/2026-12-04-experiment-platform.md)). Changing
anything here after results exist is a new trial and goes in `research/trial-log.md`.

## Hypothesis
A currency tends to weaken during its own country's trading hours, because local participants
are net buyers of foreign currency then (Breedon and Ranaldo, "Intraday patterns in FX returns
and order flow", EBS quotes 1997–2007). For EUR/USD the paper's strategy was short in the
European session and long in the US session; it was profitable after costs, with Sharpe ratios
of about 1.3 for the morning short and 0.9 for the afternoon long. Our data starts in 2008,
after the paper's sample, so this is an honest out-of-sample test.

**Claim tested (criterion 3):** at 2x costs, both legs earn a positive return over the
development window (the mechanism predicts both), and the 2018–2022 part of the combined
strategy is positive at 1x costs (a check for decay).

## Rule (every choice below is a-priori, not fitted)
The paper converts each market's local futures hours to New York time: Europe 07:00–15:00
local is 02:00–10:00 New York, and the US is 08:00–16:00 New York. A position runs from its
session's open to its close or to the next session's open in the other location, whichever
comes first. The European leg therefore ends at 08:00 New York, which matches the paper's
worked example (2am to 8am New York time).

| Item | Value |
|---|---|
| Instrument | EUR/USD |
| Clock | New York local time, daylight saving handled; the rule stays fixed in New York time all year |
| Morning short | Short EUR/USD from 02:00 to 08:00 New York time (07:00–13:00 UK most of the year) |
| Afternoon long | At 08:00 reverse to long EUR/USD, and close at 16:00 New York time (21:00 UK most of the year) |
| Outside the sessions | Flat from 16:00 to 02:00, and at weekends. Always flat before IG's 22:00 UK funding time |
| Size | 100% of equity notional in research; live sizing follows [ADR-0023](../adr/0023-margin-and-short-safeguards.md) |
| Account | GBP: a position earns EUR/USD's percentage move over its leg on its GBP notional, as a GBP-per-point spread bet does; idle capital earns Bank Rate minus 0.25 points (0% run reported) |
| Fills | Mid-price (the average of bid and ask) at the first minute of each boundary |
| Costs | 1x = IG's published average spread, 0.85 points a round trip; 2x = 1.7 points (the gate's level). Two round trips a day (open, reverse, close) cost about 1.7 points a day at 1x, roughly 3.7% a year at 1x exposure, so the effect has to be worth more than that |
| Missing data | A session with no quote in its first minute is skipped for that leg |
| Leverage | None: at most 1x notional |

Live trading would be an IG EUR/USD spread bet. IG's minimum on its own platform is
£0.50 a point, about €5,000 of exposure, so at no more than 1x it needs roughly £4,300 or more
of ring-fenced capital (ADR-0023). Until then Spec D can be tested and paper-traded only.

## Data
EUR/USD 1-minute bid and ask candles from OANDA's v20 API (a free practice account),
downloaded by an owner-run script (`scripts/export_oanda_minutes.py`). The data stays outside
the repo. A minute without a tick is absent from OANDA's data and counts as no quote.

Amended 2026-12-19, before any run (owner): the source was Dukascopy's free historical feed,
which has refused the owner's address since 2026-12-14. No results existed, so this is not a
new trial. ([plan](../exec-plans/active/2026-12-19-oanda-eurusd-export.md))

- **Development**: 2008-01-02 to 2022-12-30. Neither the paper nor any earlier trial used it.
- **Hold-out**: 2023-01-02 onward, in separate files. One look, logged.

## Validation (in order; a failure stops the pipeline)
1. This spec, frozen before any run.
2. Data checks: UTC timestamps converted to New York time across daylight-saving changes;
   weekends and holidays; gaps; bid below ask.
3. Trial log: base and neighbours, at every cost level and cash setting.
4. Stability neighbours, each a logged trial: the whole schedule one hour earlier; the whole
   schedule one hour later. Each must reach at least 75% of the base Sharpe.
5. Each leg reported on its own (the claim), plus rolling 5-year windows (2008–12 stepped
   yearly to 2018–22).
6. Stationary block bootstrap (5,000 resamples, mean block about 20 days) of daily strategy
   returns.
7. On a pass: at least 3 months of paper trading on IG's demo account through its API, with
   real spreads recorded at each boundary.

## Gate
The `profit-first` gate in [ADR-0022](../adr/0022-profit-first-gate.md): criteria 1, 2 and 4
unchanged; criterion 3 is the claim above; criterion 5 (CAGR and Sharpe above 1/N-7 over the
same window) applies.

## Gate interpretations (fixed before any results exist)
1. **Evaluation window**: 2008-01-02 to 2022-12-30 for every trial and benchmark; Sharpe from
   daily returns, flat days included.
2. **Cost level**: criteria, stability, windows and bootstrap use 2x; 1x is reported.
3. **A failed step stops the pipeline**; the hold-out stays closed.
4. **Hold-out, once**: 2023-01-02 onward, compared with the worst development 5-year window.
5. **Deflated Sharpe**: as [Spec A](etf-rotation.md), counting every configuration of Specs A,
   B, C and D.
6. **Fixed inputs**: £1,000 starting capital, bootstrap seed 20261129.

## Results: development data, 2026-12-21 — NO-GO
Full report: [results/2026-12-21-spec-d.md](results/2026-12-21-spec-d.md) (summary statistics
only; runner commit 4a807be, OANDA minute export manifest `ce219805…86a8`, research export
manifest `ab5859c7…19c1`, seed 20261129, 5,000 bootstrap samples). Window 2008-01-02 to
2022-12-30 (15.0 years, 3,913 weekdays), 2x costs (1.7 points a round trip), cash at Bank Rate
minus 0.25 points.

| | Base (02:00 / 08:00 / 16:00) | 1/N-7 |
|---|---|---|
| Sharpe at 2x costs (1x) | 0.21 (0.61) | 0.63 |
| CAGR at 2x costs (1x) | 2.1% (5.8%) | 5.9% |
| Maximum drawdown at 2x | 23.7% | 18.3% |
| DD95 (bootstrap) | 40.0% | |

- **Claim (3a) fails on one leg**: the morning short earned +37.2% over the window (2x costs,
  no interest), as the paper found; the afternoon long lost 8.9%. The mechanism predicts both.
- **Claim (3b) passes**: 2018–2022 returned +5.9% in all over the five years at 1x costs with no interest.
- **The effect fades**: the base run's 5-year Sharpe at 2x costs peaked at 0.84 (2013–2017)
  and fell to −0.35 for 2018–2022.
- **Not stable**: an hour earlier the Sharpe is −0.41, an hour later −0.02 (both below 75% of
  the base's).
- **Below the bar even at 1x costs**: Sharpe 0.61 and CAGR 5.8%, under 1/N-7's 0.63 and 5.9%
  (its maximum drawdown, 17.1%, is shallower than 1/N-7's 18.3% only at 1x; at 2x it is 23.7%). The Deflated Sharpe is 0.000 over the 34 configurations.

The hold-out stays closed (gate interpretation 3). Twelve rows in `research/trial-log.md`
(176 in all).
