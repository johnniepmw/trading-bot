# Experiment platform step 2, second slice: the profit-first gate

- **Status**: shipped (#114 merged 2026-12-15)
- **Parent**: [experiment platform plan](../active/2026-12-04-experiment-platform.md), Order of work step 2
- **Branch / PR**: claude/platform-step2b-* / #114
- **Risk class**: standard (`research/`, `tests/research/`, docs); no `universe.toml`,
  `.importlinter` or `src/` change
- **Started**: 2026-12-15

## Goal
The experiment runner can run a spec under ADR-0022's `profit-first` gate: cash earns Bank
Rate minus 0.25 points, Sharpe is measured over that rate, 1/N benchmarks rebalance each
January with funds joining as their history starts, the evaluation window starts at the first
month end with enough eligible funds, each spec's own claim is criterion 3, and the part of
the window before 2014-06-09 must clear Sharpe 0.5 on its own. Specs A and B's experiment
files and plug-ins are steps 4 and 5; this slice gives them the gate.

## Acceptance criteria
| # | Criterion (observable, pass/fail) | Evidence |
|---|---|---|
| P1 | Cash setting `bankrate-0.25` credits uninvested cash at the export's Bank Rate minus 0.25 points, floored at 0 (`dev/series/BANKRATE.csv`, hash-checked); a missing series refuses; `none` is unchanged | tests |
| P2 | Sharpe-based criteria and the per-day Sharpe in the trial log use returns in excess of the base cash rate; with `none` every figure is as before (trials 1 and 2 replay unchanged) | tests; replay of both trials on the pinned export |
| P3 | Benchmark rebalance `january`: equal weights in the funds that have joined, every January's first session and whenever a fund joins (no cost); `join_closes` (0 or 252) sets when a fund joins | tests against a hand-computed case |
| P4 | `evaluation_start = { closes = N, min_funds = M }`: the first month end at which M funds have N closes | tests |
| P5 | Profile `profit-first` gives, in order: lookahead, stability, 1, 2, the experiment's `[[claim]]` rows (3), maximum drawdown no deeper than 1/N-7's, 5 (CAGR and Sharpe above 1/N-7's), the untouched part's Sharpe above 0.5, and 4; each new criterion passes and fails at its boundary | tests |
| P6 | The loader refuses a `profit-first` experiment without a `1n7` benchmark, without the `untouched` pool, or without a claim; `[[claim]]` stays refused under `trend-v1` | tests |
| P7 | The report shows each cost level's 5-year windows and states the cash rate | tests |

## Non-goals
- The hold-out look (a later slice, before any spec could pass).
- The static-mix benchmark of Spec B's claim (with Spec B, step 5), Spec A and B plug-ins.
- Deleting `research/run_backtest.py` (high risk: `.importlinter`; a separate PR).

## Decisions
- **Excess Sharpe**: ADR-0022 says "Sharpe is measured over the rate used". Each run's daily
  cash return at the base cash setting is subtracted from its daily returns before every
  Sharpe (base, neighbours, windows, benchmarks, the untouched part) and before the per-day
  Sharpe logged for the Deflated Sharpe. With `none` the cash return is 0, so trend-v1 is
  unchanged.
- **The cash return** of a day is the engine's own accrual on £1: the rate on the previous
  session times the calendar days between sessions over 365.
- **Floor at 0**: Bank Rate was 0.1% in 2020–21, so minus 0.25 would charge interest on cash;
  the base case floors at 0 (a savings account doesn't charge).
- **A fund joins** a `january` benchmark at its first close once it has `join_closes` closes
  (0 for 1/N-7: "a fund joins when its history starts"; 252 for Spec A's own 1/N: "equal
  weights in the eligible buckets"); that day every holding is reset to equal weights, as in
  January. Missing closes (a US proxy on a London holiday) carry the last close forward.
- **Benchmark Sharpes** are over the same cash rate as the base, and a benchmark's CAGR is
  timed on its own days (a 1/N held from its first common close may start later than the
  window); in trials 1 and 2 they are the same days, so their figures don't move.
- **Windows at every cost level** are reported (Spec A's validation step 4); the gate still
  reads the gate-cost windows. Trials 1 and 2's replayed reports gain a 1x table.
- **Earlier logged Sharpes** (trials 1 and 2) are over no interest, which is what those runs
  earned; later experiments' rows are over their base cash rate. The Deflated Sharpe uses them
  as logged.
- **ADR-0022's fixed inputs are enforced** for `profit-first` (review): the `1n7` benchmark must
  be v1-seven, January, joining at the first close; the base cash case must be `bankrate-0.25`
  with `none` also run; claims can't use criteria that return no verdict, and their parameters
  are checked at load. Left to Spec A's file and its review (not code): the cost levels, the
  `seen` pool, and `common_start` (false for specs whose funds join over time).
- **To check on the real export** (review, unconfirmed): whether 1/N-7's day list (spliced US
  proxies) has more sessions a year than the base's, which would understate its annualised Sharpe.
- **The untouched part** is the base run's days in the `untouched` pool (before 2014-06-09);
  with no such days the row fails, because the ADR requires that part to clear on its own.

## Plan
1. Cash: `bankrate-0.25` in the loader, data and `run_one`; cash returns on each run. Tests.
2. Excess Sharpe through `criteria` and the trial log. Tests; trend-v1 tests unchanged.
3. `january` benchmarks with `join_closes`. Tests.
4. `min_funds` evaluation start. Tests.
5. Criteria `beats_benchmark`, `pool_sharpe_above`; profile `profit-first`; claim rows. Tests.
6. Report: windows per cost level, cash line. Replay trials 1 and 2 on the pinned export.
7. Docs: ARCHITECTURE.md line, parent progress line.

## Progress log
- 2026-12-15: steps 1–6 built (commit be9c1ae): `bankrate-0.25` cash, excess Sharpe, `january`
  benchmarks with `join_closes`, `min_funds`, `beats_benchmark`, `pool_sharpe_above`, claim
  rows and the `profit-first` profile, windows per cost level. `tests/research/test_profit_first.py`
  (28 tests) covers P1–P7. `make check-fast`: 1862 passed. Replay of trials 1 and 2 on the
  pinned export: both NO-GO, every figure as in the 2026-12-14 replay; the only additions are
  the 1x windows tables; trial log unchanged (`cmp`).
- 2026-12-15: reviewer (changes required, 3 blocking) fixed: the Deflated Sharpe is over cash
  too; `profit-first` refuses a 1/N-7 other than ADR-0022's and a base case other than
  `bankrate-0.25` (with `none` reported); claims are checked at load and can't be the hold-out
  row; an unservable cash setting refuses before any run; the runs table names each run's cash
  setting; GO's heading follows the profile. 40 tests in `test_profit_first.py`; `make
  check-fast`: 1874 passed.

## Outcome
The experiment runner runs ADR-0022's `profit-first` gate; P1–P7 met (#114). Trials 1 and 2
replay unchanged. Specs A and B can be written as experiment files once their data is uploaded.

## Learnings
- A new risk-free adjustment must reach every Sharpe, including the ones inside derived
  statistics (the Deflated Sharpe); the reviewer caught the one place it didn't.
- Where an ADR fixes an input (the benchmark, the base cash case), the loader should enforce
  it, or an experiment file can quietly loosen the gate.
