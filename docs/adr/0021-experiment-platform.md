# 0021. Strategies are plug-ins and experiments are config files

- **Status**: accepted
- **Date**: 2026-12-04
- **Deciders**: owner (re-architect before running new specs); agent (design, within the plan)
- **Enforcement**: import-linter contract 2 keeps strategy modules pure; the experiment runner refuses a spec changed since it was frozen and a second hold-out look; acceptance criteria AC1–AC9 in [the plan](../exec-plans/active/2026-12-04-experiment-platform.md)

## Context
Trials 1 and 2 were no-go. The owner wants experiments to be cheap and asked for the core to
be re-architected first if needed. Today the trend rule is wired into the backtest engine,
the live cycle, the ledger's columns, the backtest runner and the data export. Specs A to D
need different decision days, universes, cost models, benchmarks and gate criteria, and
Specs C and D need minute bars. Adding them one by one would multiply special cases.

## Options considered
1. **Bolt each spec onto the current code**: fastest for the first spec; every later
   experiment pays again, and the live cycle grows a branch per strategy.
2. **Adopt a third-party backtesting framework** (vectorbt, backtrader, Lean): mature
   tooling; it splits the backtest from the live core that ADR-0007 keeps shared, and its
   fill and lookahead rules differ from ours.
3. **Our own plug-in contract and a config-driven experiment runner**: one-off refactor
   cost; afterwards an experiment is a strategy module, a spec and a config file.

## Decision
Option 3. A pure `Strategy` contract (decision days, warm-up, target weights with details)
with a registry; a generic daily engine with a per-instrument cost model and interest on
cash; a fund catalogue with named universes and data pools; an experiment runner with a
library of gate criteria that refuses changed specs; a live cycle and ledger that run any
registered strategy and can shadow others without orders; and a separate intraday research
harness that reuses the costs, trial log, gate and reports. Benchmarks are strategies too
(amended 2026-12-14: benchmarks are pure research functions, named and chosen by the
experiment file; they pay no costs, so a frictionless calculation is exact and the old 1/N
figure replays; one that must trade live can still become a plug-in).
Details and acceptance criteria are in the plan.

## Consequences
- Good: new ideas cost a module, a spec and a config file; one gate library for every
  experiment; shadow mode builds hindsight-free records for free.
- Bad / costs: a high-risk migration of the ledger and the live cycle; trend must replay
  with identical figures before anything else moves; intraday live trading, if ever needed,
  is a second runtime.
- Revisit when: an intraday spec passes and needs live trading, or the daily engine can't
  express a new spec without special cases.
