# 0023. Margin products and short selling only behind hard, tested safeguards

- **Status**: proposed (the owner accepts it before any live margin or short position; it is built and tested before any such position, demo included)
- **Date**: 2026-12-04
- **Deciders**: owner (short selling allowed only with "extremely robust downside protection", 2026-12-04); agent (the safeguards below)
- **Enforcement**: `risk/` ceilings as constants with 100% branch coverage; property tests that no order path opens a position without a guaranteed stop; a watchdog job; the paper-trading gate in Spec C

## Context
Spec C's long-short variant, Spec D (which is short EUR/USD every morning), and any UK-retail
intraday trading of US indices need spread bets: margin products that also allow short
selling. A short has no natural floor on its loss
and a margin account can lose more than a cash account if nothing stops it. The owner allows
shorting only with extremely robust downside protection. IG offers
[guaranteed stops](https://www.ig.com/uk/help-and-support/spread-betting-and-cfds/fees-and-charges/what-is-a-guaranteed-stop):
they close at the exact level even through gaps, and their premium is charged only if they
trigger. IG's minimum guaranteed-stop distance on the US 500 is
[2% on its product page](https://www.ig.com/uk/indices/markets-indices/us-spx-500), and it can
widen in volatile markets. Retail spread-bet accounts have
[negative balance protection](https://www.ig.com/uk/lp/c/spread-betting/).

## Options considered
1. **No margin or shorts**: safest; rules out Spec C2 and US index exposure in US hours.
2. **Ordinary stops plus monitoring**: cheap; gaps and outages can blow straight through.
3. **Layered, broker-enforced limits (below)**: the loss on every trade is capped at the
   broker before the trade opens, and the account's total loss is capped by what is in it.

## Decision
Option 3, all of these together:
1. **Ring-fenced capital**: margin trading happens only in a separate IG spread-bet account
   holding only the capital the owner allocates to it. Negative balance protection means it
   can't go below zero. Because of rule 3, the account must hold at least the exposure of
   IG's minimum bet: [£1 a point on the US 500](https://ig.com/uk/help-and-support/spread-betting-and-cfds/fees-and-charges/what-are-igs-indices-spread-bet-product-details)
   (about £7,000 at a level of 7,000), £0.50 a point on the FTSE 100 (about £5,000 at
   10,000) and [£0.50 a point on EUR/USD](https://www.ig.com/uk/forex-bet-product-details)
   (about €5,000). That is more than the bot's current £1,000, so until the owner allocates
   it, Specs C and D are tested and paper-traded only. IG's MT4 bets go smaller, but need a
   Windows server (a separate decision).
2. **Broad instruments only**: shorts on broad indices (US 500, FTSE 100) and major FX pairs
   only; no single-stock shorts (squeezes, borrow recalls).
3. **No leverage**: gross notional at most 1x the account's equity, long or short.
4. **A guaranteed stop on every position**, sent with the opening order. The risk layer
   rejects any opening order without one. The worst loss per trade (stop distance × size +
   premium) is at most 2% of the account's equity, so size = min(1x, 2% ÷ (stop distance +
   premium)).
5. **Flat every night**: the job closes positions by 15:58 New York time. An independent
   watchdog job at 16:05 closes anything still open and alerts. No overnight or weekend
   positions.
6. **Existing breakers apply per account**: the 2% daily-loss pause, halving at a 10%
   drawdown, no new positions at 20%.
7. **The kill switch flattens**: for a margin account, the kill switch and the pause close
   open positions as well as blocking new ones.
8. **Tests before any position**: property tests (no order path without a guaranteed stop;
   notional never above 1x), gap and flash-crash scenarios on fake data, and a chaos test
   where the job dies mid-trade and the watchdog closes the position.
9. **Demo first**: at least 3 months on IG's demo account; live starts only after the
   owner accepts this ADR and allocates the ring-fenced amount.

## Consequences
- Good: the maximum loss on any trade is known before it opens and enforced by the broker;
  the maximum total loss is the ring-fenced deposit.
- Bad / costs: a 2% minimum stop distance means short-lived trades are stopped rarely but
  sized at most 1x; the premium is a cost when stops trigger; a second broker adapter (IG)
  and a watchdog job; IG's minimum bets need several thousand pounds of ring-fenced capital
  before any live trade at no more than 1x.
- Revisit when: a guaranteed-stop minimum distance or premium changes materially, or the
  owner wants single-stock shorts (which would need its own ADR).
