# Experiment platform step 1: the strategy contract and a generic engine

- **Status**: done (merged in #99; AC1's real-data replay passed 2026-12-08)
- **Parent**: [experiment platform plan](../active/2026-12-04-experiment-platform.md), Order of work step 1
- **Branch / PR**: ccr-682bed51-r0dw2c / (this PR)
- **Risk class**: standard (`strategy/`, `backtest/`, `research/run_backtest.py`, tests, docs;
  nothing in `app/`, `risk/`, `scripts/` or `tests/backtest/regression.json`)
- **Started**: 2026-12-05

## Goal
Make the backtest engine run any strategy plug-in (ADR-0021) instead of the trend rule wired
into it, with trend as the first plug-in, a cost model and optional cash interest, while every
trend result stays exactly the same. Specs A and B then arrive as plug-ins (steps 4 and 5).

## Acceptance criteria (the parent plan's, as far as step 1 reaches)
| # | Criterion | Evidence |
|---|---|---|
| AC1 (synthetic half) | The ported engine reproduces the old engine's full results (every equity and cash value, fill and risk decision) on ten synthetic cases: base, both SMA and both volatility neighbours, quarterly, 2x costs, a gappy market and a small account | `tests/backtest/test_golden.py` against `golden_trend.json`, written by the old engine in commit 945dcc0; `regression.json` unchanged |
| AC1 (real data, old runner) | **Met 2026-12-08** (deferred from #99). `run_backtest.py --trial 1/2 --replay` on the owner's 2026-11 development export reproduces the 2026-11-29 reports apart from the replay note and commit line | Replay on the owner's `history-dev.tgz`: manifest SHA-256 `0ccb09ff…6e2f` (the pin), all 8 files' SHA-256, rows and first dates as in the manifest, none after 2022-12-30, no `holdout/`. Both reports match the 2026-11-29 ones (`docs/strategies/results/2026-11-29-development.md`, `…-trial2.md`) in every figure; `diff` shows only the title, one sentence's wording, a blank line, the replay note and the commit line; trial log unchanged. Built here and tested on synthetic exports: `--replay` itself (`test_a_replay_reproduces_the_report_and_logs_nothing`, `test_a_replay_of_trial_2_counts_the_rows_logged_when_it_ran`). Gate: no new spec runs, and the old runner is not deleted, until this replay passes |
| AC3 | Strategies stay pure, and a strategy can't see bars after `as_of` | `make arch` (12 contracts kept); `test_a_poisoned_future_bar_never_changes_the_targets` (Hypothesis); `test_a_view_holds_only_bars_on_or_before_its_day`; the runner's planted-peek test now patches the view |
| AC4 (step 1 part) | The cost model and cash accrual match hand-computed fixtures | `tests/backtest/test_costs_and_interest.py` |
| AC8 | ARCHITECTURE.md describes the new structure | this PR |

## Non-goals
- The experiment runner, experiment files, criteria library and pools (step 2).
- The live cycle, ledger and dashboard (step 3): `app` is untouched and still calls
  `trend.signals` and `portfolio.weights`.
- AC4's GBP conversion of USD proxies (done and tested in the step 0 export) and the day −2/+3
  decision days (Spec B's plug-in, step 5).

## Decisions
- The shared sizing helpers go to `strategy/sizing.py`, not `portfolio/` as the plan's step 1
  line says: contract 2b keeps `strategy` and `portfolio` independent, and a strategy plug-in
  computes its own target weights. `portfolio/weights.py` keeps identical copies for the live
  cycle until step 3; `tests/strategy/test_sizing.py` holds the two equal (tech-debt entry).
  Changing contract 2b would be a high-risk change for no gain.
- `Strategy.targets(view)` takes the decision day from `view.as_of` instead of a separate
  argument, so the two can't disagree.
- `MarketView` copies only bars on or before `as_of` when it is built, so peeking is impossible
  rather than merely detected.
- `warmup_closes()` is part of the contract but the engine doesn't use it yet: the trend rule
  already holds cash until it has enough closes, which the golden cases pin. Step 2's runner
  uses it for evaluation starts.
- Cash interest accrues on the previous day's cash at the previous day's rate, for the calendar
  days between sessions (a weekend earns three), credited before the open's fills. Without a
  rate series cash earns nothing, as in trials 1 and 2.
- Cash interest uses the rate on the previous session for the whole gap, so a rate dated on a
  weekend or holiday applies from the next session (Bank Rate changes on Thursdays; the error
  is a day's interest at most).
- The rerun guard now matches any `<prefix>base` row (`startswith`), which also covers a rerun
  whose base row carries a suffix; stricter than `==`, same result on today's log.
- `--replay` on the old runner counts the trial-log rows as they stood when the trial first
  ran, so its report matches the original line for line; it refuses a trial with no logged runs
  and can't be combined with `--rerun-reason`.

## Owner input needed
- Done 2026-12-08. AC1 on real data: the 2026-11 development export (the `dev/` folder and `manifest.json`, no
  `holdout/`), uploaded to this session. The runner checks the pinned manifest hash, so only that
  export can replay trials 1 and 2. Default if not provided: step 2's runner does the replay
  when the export is available, and no new spec runs before it passes.

## Progress log
- 2026-12-05: golden fingerprints written from the old engine (945dcc0); contract, registry,
  sizing, trend plug-in and generic engine built; golden cases identical; `make check` green
  (1,709 tests, 12 contracts kept).
- 2026-12-08: AC1 on real data met. The owner uploaded `history-dev.tgz` (2026-11-29); its
  manifest is the pinned one and every file matches it. `--replay` of trials 1 and 2 at
  0cf4ae5 reproduces every figure of both 2026-11-29 reports (both NO-GO, as logged).
