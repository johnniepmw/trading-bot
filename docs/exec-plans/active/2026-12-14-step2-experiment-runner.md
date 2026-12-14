# Experiment platform step 2: experiment files, the runner and the criteria library

- **Status**: active
- **Parent**: [experiment platform plan](2026-12-04-experiment-platform.md), Order of work step 2
- **Branch / PR**: claude/platform-step2-* / (this PR)
- **Risk class**: high: `research/universe.toml` gains the named universes and pools (a
  risk path); everything else is standard (`research/`, `experiments/`, tests, docs)
- **Started**: 2026-12-14

## Goal
An experiment is a TOML file: the spec it tests, the strategy and its params, neighbours,
universe, pool, cost levels, cash setting, benchmarks and a gate profile. One runner,
`research/run_experiment.py`, runs any such file and writes the trial log and a report. Trials 1
and 2, written as experiment files, replay with every figure of their 2026-11-29 reports.

## Acceptance criteria (the parent's AC1 second half and AC5, plus this step's own)
| # | Criterion (observable, pass/fail) | Evidence |
|---|---|---|
| S1 | `experiments/trial-1.toml` and `trial-2.toml` replayed by `run_experiment.py --replay` on the owner's 2026-11 export reproduce every figure of `docs/strategies/results/2026-11-29-development.md` and `…-trial2.md`; a replay adds no trial-log row (parent AC1, second half) | replay on the pinned export; `diff` of the reports; trial log unchanged |
| S2 | The runner refuses: a spec whose text above its first `## Results` heading differs from the experiment's `frozen_at` commit (a new run; a replay states it instead); a run of an experiment id that already has logged runs without `--rerun-reason`; hold-out data without `--holdout-look`; a second hold-out look for the same experiment (parent AC5) | tests on synthetic exports |
| S3 | The data check: files that don't match the manifest, a pinned manifest hash, series start, fund set or return-day count that differs, a data folder inside the repo, uncommitted edits to `src/`, `research/` or `experiments/` | tests (ported from the old runner's) |
| S4 | The criteria library holds the plan's criteria; each passes and fails at its boundary; profile `trend-v1` gives the old gate's rows and `profit-first` gives ADR-0022's | `tests/research/test_criteria.py` |
| S5 | Named universes (`v1-seven`, `rotation-15`, `tom-four`) and daily pools (`untouched`, `seen`, `holdout`) live in `research/universe.toml`; an experiment names a universe and a pool; a universe naming an unknown fund or a pool outside the data refuses | tests |
| S6 | Every non-replay run appends one trial-log row per run with experiment id, pool, cash setting and a config hash; rows are never edited | tests |

## Non-goals
- Spec A and B plug-ins and experiment files (steps 4 and 5); the intraday harness (step 6).
- The live cycle, ledger and dashboard (step 3).
- Deleting `research/run_backtest.py`: it stays until this replay has passed in a merged PR,
  then goes in a follow-up (tech-debt entry), with its tests.

## Decisions
- **Benchmarks are pure research functions, not engine strategies.** They pay no costs, so a
  frictionless float calculation is exact, and the old 1/N figure must replay exactly; running
  them through the engine would add quantity steps and next-open fills. Two now: `1/n-held`
  (trial 1's: bought at the first common close, never rebalanced) and `1/n-7-yearly`
  (ADR-0022: equal weights, a fund joins when its history starts, rebalanced each January).
  The plan's "benchmarks are strategies too" is met in spirit (named, selected by the
  experiment file); a benchmark that must trade live can still become a plug-in.
- **Frozen check**: the spec's text above its first `## Results` heading must equal that text
  at the experiment's `frozen_at` commit. Results sections and later status lines below it
  don't count. A replay checks it too but only reports a difference, because a replay tests
  the code, not the spec.
- **Trial ids**: each experiment has `id` and `log_prefix` (trial 1 keeps the empty prefix its
  rows already use; trial 2 `t2-`). The Deflated Sharpe's earlier trials are named by
  experiment id (`deflated_sharpe.prior`), and the counts it expects are pinned in the file.
- **Trial log**: four columns are added to the header (`experiment`, `pool`, `cash`, `hash`);
  old rows keep seven cells. The old runner's parser reads only the first six cells.
- **Evaluation start**: a date, or the first month end on which every fund has `closes`
  closes. Trial 1: 270 closes (its longest neighbour); trial 2: 2015-07-31 (pinned).
- **Report**: one writer for every profile; trial 1 and 2's experiment files carry their own
  conditions paragraph and comparison line, so the replayed reports match line for line apart
  from the title, the replay note, the commit and the runner's name.

## Plan
1. `research/experiment.py`: load and check an experiment file (strategy known to the
   registry, params accepted, universe and pool known, cost levels, gate profile known); the
   frozen-spec check. Tests first.
2. `research/universe.toml`: `[universes]` and `[pools]`; loader in `research/catalogue.py`.
   Tests.
3. `research/criteria.py`: criteria and profiles; the 1/N benchmarks. Boundary tests.
4. `research/run_experiment.py`: data check (manifest, pins, pool, hold-out flag), runs, trial
   log, report, refusals. Tests on synthetic exports.
5. `experiments/trial-1.toml`, `trial-2.toml`; replay on the pinned export; diff the reports.
6. Docs: ARCHITECTURE.md, the parent plan's progress log, `research/README`-level usage in
   the runner's docstring; tech-debt line for deleting the old runner.

## Progress log
