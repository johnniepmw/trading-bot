# Experiment platform step 2: experiment files, the runner and the criteria library

- **Status**: shipped (thin slice; #111 merged 2026-12-14)
- **Parent**: [experiment platform plan](../active/2026-12-04-experiment-platform.md), Order of work step 2
- **Branch / PR**: claude/platform-step2-1797233594 / #111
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
| S2 | The runner refuses: a spec whose text above its first `## Results` heading differs from the experiment's `frozen_at` commit (a new run; a replay states it instead); a run of an experiment id that already has logged runs without `--rerun-reason`; any hold-out data at all (a `holdout/` folder, or a date on or after the hold-out start), since the hold-out look is a later slice (parent AC5, first half) | tests on synthetic exports |
| S3 | The data check: files that don't match the manifest, a pinned manifest hash, series start, fund set or return-day count that differs, a data folder inside the repo, uncommitted edits to `src/`, `research/` or `experiments/` | tests (ported from the old runner's) |
| S4 | The criteria library holds the plan's criteria; each passes and fails at its boundary; profile `trend-v1` gives the old gate's rows (`profit-first` is a later slice) | `tests/research/test_experiment.py` (criteria section) |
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
  (ADR-0022: equal weights, a fund joins when its history starts, rebalanced each January; a later slice).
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
  conditions paragraph and comparison line, so a replay differs from the old reports only in
  wording lines (listed in the progress log), never in a figure.
- **Slices** (architect review, 2026-12-14, REVISE): this PR is the thin slice that
  replays trials 1 and 2 under profile `trend-v1`. Later slices, each with its own tests:
  `profit-first` criteria and the yearly 1/N of the experiment's own universe (funds join
  when their history starts); static-mix benchmarks; an evaluation start keyed on a
  minimum fund count; Bank Rate on cash (floored at 0) and the excess-Sharpe choice;
  windows at both cost levels; the hold-out look, keyed per spec, with its log row written
  before any hold-out data is read and a passing development gate required first; a spec
  column in the trial log. The loader refuses settings those slices will add (cash other
  than `none`, rebalance other than `never`, unknown profiles), so no file can ask for them early.
- **Import exemption**: the runner drives `tradingbot.backtest.engine`, as the old runner
  does under the owner's 2026-11-29 exemption; contract 7 needs a second exemption,
  `research.run_experiment -> tradingbot.backtest.engine`. `.importlinter` is high risk, so
  the owner decides; both exemptions go when the old runner is deleted and the engine stops
  reaching `ApprovedOrder` (tech debt).

- **Frozen text** is from the spec's first `## ` heading to its first `## Results`: the title and
  status lines above the first heading change as a spec moves along, so they don't count.
- **Criterion 3's tolerance** is now `dd <= fraction * bench + 1e-9` (was `3dd <= 2b + 1e-9`);
  the difference is far below any reported precision and changed no figure in the replay.
- **Fund order** decides cash-limited fills, so trial files pin `funds` in order (S3).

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
- 2026-12-14: steps 1–5 built (commits 0374753, 11b06d6). `make check-fast` (1809 tests),
  integration and `make e2e` (8) pass; `make check` fails only at contract 7 pending the
  owner's exemption.
- 2026-12-14: step 6, docs: ARCHITECTURE.md, ADR-0021 amendment (benchmarks), tech debt,
  parent progress line.
- 2026-12-14: reviewer (changes required, 8 blocking) fixed: the engine's `Result` is out of
  `criteria`, so `make arch` breaks only on the planned edge
  `research.run_experiment -> tradingbot.backtest.engine`; rerun reasons with `|` or a newline,
  files outside `experiments/`, ids other than the file name, non-hash `frozen_at` and
  `[[claim]]` are refused; `pins.funds` pins the fund order; legacy rows belong only to trials
  1 and 2; the trial log's header has the four new columns; boundary tests for every
  criterion; tests for the series-start, fund-order, file-set, missing-fund and empty-pool
  refusals. `make check-fast`: 1829 passed.
- 2026-12-14: S1 evidence, replay of both trials on the pinned export (manifest
  `0ccb09ff…6e2f`) at 3462f15: both NO-GO as before; the trial log is byte-identical (`cmp`).
  `diff` against the 2026-11-29 reports changes only wording lines: the title (trial 1), the
  replay note, the new "Experiment … frozen at …" line, "all seven funds" → "all 7 funds", the runner commit, the Deflated
  Sharpe sentence ("this run's 7 configurations and 14 runs" → "this run's (7 configurations at
  2x costs, 14 runs)"; trial 2 "trial 1's" → "trial-1's"), the lookahead label ("month end" →
  "decision day") and trial 2's run names gaining `t2-`. No figure, verdict or row result changed.
- 2026-12-14: review round 2: the frozen check compared one trailing blank line (the one
  before a results heading added later), so both replays wrongly said the spec had changed and
  a legitimate rerun would have been refused. Now compared without trailing whitespace; test
  `test_results_appended_to_a_spec_frozen_without_any_leave_it_unchanged`. Checked: both specs'
  text above their results is unchanged since fbe1461 and a236bcf. The unreachable claim branch
  is gone until `profit-first` needs it.
- 2026-12-14: the owner approved the PR's decision (`/approve-risk` on #111), so contract 7
  now exempts `research.run_experiment -> tradingbot.backtest.engine` too; `make arch` keeps all
  12 contracts. Agent-review's minor points fixed: reruns count their own runs, export-field and
  missing-spec errors refuse cleanly, a log without a final newline gets rows on their own lines.

## Outcome
Trials 1 and 2 run as experiment files through `research/run_experiment.py` and replay with
every figure of their 2026-11-29 reports; the trial log is unchanged. S1–S6 met (evidence
above and in #111). The owner approved the second contract-7 exemption on #111. Later slices
(profit-first, cash interest, the hold-out look) are in the parent plan's order of work.

## Learnings
- A frozen-text check must ignore trailing whitespace: appending results adds a blank line
  above the new heading, which made every replay report a "changed" spec.
- A free-text CLI argument that lands in a Markdown table cell must be refused if it holds
  `|` or a newline; otherwise later parsing shifts columns and can fail open.
