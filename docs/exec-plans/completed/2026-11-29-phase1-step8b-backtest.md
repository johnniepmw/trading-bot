# Phase 1 step 8b: the backtest on real data, validation and the gate

- **Status**: done: trials 1 and 2 NO-GO (2026-11-29); the owner chose the experiment platform next (2026-12-04); closed 2026-12-20
- **Branch / PR**: ccr-d0003009-0e03lt / runner PR, then results PR
- **Risk class**: standard for `research/` and docs; high if the circuit-breaker levels change (`risk/**`)
- **Started**: 2026-11-29

## Goal
Run the frozen strategy (`docs/strategies/trend-long-or-cash.md`) on the development data
exported on 2026-11-29, carry out validation steps 2–6, and bring the owner a results table
with a gate recommendation. The hold-out is opened only after the owner's go-ahead, once.

## Inputs
- Development data: `dev/*.csv` and `manifest.json` from the owner's export (8 series,
  2006-12-04 to 2022-12-30; four accepted problems in the manifest). Verified on arrival:
  every SHA-256, row count and first date matches the manifest; no hold-out file present.
- **The data never enters the repo**: EODHD's terms don't allow redistributing it, and the
  repo is public (ADR-0014). The runner takes a folder path; only derived statistics are
  committed. The owner keeps `history-dev.tgz`; a new session needs it uploaded again.

## Gate interpretations (owner, 2026-11-29, before any results; written into the spec in the runner PR)
1. **"Full history" is the evaluation window**: every series trimmed to start 2014-06-09
   (EMIM's first day, so all seven funds exist); statistics from the **evaluation start**, the
   first month end on which every traded fund has 270 closes (the longest neighbour's
   average), to 2022-12-30, for all trials and for 1/N alike. Earlier history is not used
   (this also drops three of the four accepted manifest problems: VWRL 2013, IGLT and INXG
   2009). Final; not revisited after results.
2. **"Clearly below"**: the strategy's maximum drawdown is at most two-thirds of 1/N's.
3. **Cost level**: gate criteria 1–3, the stability rule, the windows and the bootstrap all
   use the **2x-cost** run; the 1x run is reported for information.
4. **A failed step stops the pipeline**: a failed stability rule (any neighbour under 75% of
   the base Sharpe, or a base Sharpe at or below zero) or any failed gate criterion means a
   no-go recommendation and the hold-out stays closed.
5. **Hold-out (criterion 4), later, once**: one continuous run over development plus hold-out,
   statistics from the first session of 2023, cash at 0% as in the base case, compared with
   the worst development 5-year window. One look, logged as a trial.
6. **5-year windows** overlap, stepped yearly from the evaluation start (about 2015–20,
   2016–21, 2017–22), so 2022 is inside at least one.
7. **Deflated Sharpe trial set**: the seven distinct configurations (base and six
   neighbours) at 2x costs. The 14-row figure (with 1x) is reported too; if the two verdicts
   differ, the gate fails.
8. **Losing streaks**: the longest run of losing calendar months and the longest time under
   water (trading days), each as median and 95th percentile across bootstrap paths.

## Acceptance criteria
| # | Criterion (observable, pass/fail) | Evidence |
|---|---|---|
| AC1 | The runner refuses: files that don't match the manifest's hashes, CSVs not in the manifest, a `holdout/` folder, any date on or after `hold_out_start`, or a manifest whose `hold_out_start` differs from `research/universe.toml`'s | tests on fake data |
| AC2 | Only `role = "trade"` funds (seven) enter the engine and the 1/N benchmark; SSAC never does | test: seven instruments, no SSAC fills |
| AC3 | All 14 runs (base and six neighbours, at 1x and 2x) and 1/N are measured from the same evaluation start; warm-up days never enter statistics or the bootstrap | tests |
| AC4 | Every run appends a row to `research/trial-log.md` with config and cost columns; a rerun after a fix is a new row with its reason | test; the log |
| AC5 | The report gives, per gate run: CAGR, volatility, Sharpe, Deflated Sharpe (both counts), maximum drawdown and the ratio to 1/N's, the overlapping 5-year windows, turnover and costs; the bootstrap (5,000 resamples, mean block 20 days, fixed seed) 95th-percentile drawdown and the losing-streak statistics; how often the risk layer cut or refused orders; reproducibility (runner commit, manifest SHA-256, seed) | report |
| AC6 | Step 5's checks: lookahead and corporate actions cite the engine tests, plus one real-data check that a run on data cut at a mid-window month end makes the same decisions and fills up to that day; survivorship stated (universe chosen in 2026 from live funds) | report |
| AC7 | The gate table: criteria 1–3 pass or fail by the rules above; criterion 4 "needs the hold-out"; the circuit-breaker comparison with the 10% and 20% levels, noting whether the stops bound in history (any `risk/` change is a separate high-risk PR) | spec results section |
| AC8 | Only summary statistics are committed: no daily equity or price series (EODHD's terms; ADR-0014) and no account data | review |

## Decisions
- The data never enters the repo (EODHD's terms; public repo). The runner takes a folder.
- Cash earns nothing: Trading 212 paid no interest before 2023, so the spec's interest run
  equals the base run over this window. Sharpe over Bank Rate may be shown for information.
- £1,000 starting capital, Trading 212's 0.001 quantity step.
- Conditions stated in the report: the bootstrap horizon is the evaluation length; 1/N pays
  no costs and never rebalances; the VAGP proxy is a once-a-day fund price (open = close);
  the quantity step and currencies come from the API check and the manifest.

## Non-goals
- Opening the hold-out: only after the owner's go-ahead on these results.
- Tuning: parameters are frozen; neighbours are logged trials, never adopted.
- Changing risk limits here.

## Plan
1. Runner PR, test-first: `research/run_backtest.py`; `rolling_windows` gains a step;
   losing-streak statistics in `research/validation.py`; trial-log columns; the gate
   interpretations above written into `docs/strategies/trend-long-or-cash.md`. Tests per AC
   (AC1–AC6). Check: `make check`; reviewer.
2. Merge, then run here on the verified data; results PR (spec results section, trial log).
3. Owner: gate decision; if go, the hold-out run per interpretation 5.

## Review
- Architect, round 1: revise, 6 blocking, all taken: overlapping windows (the non-overlapping
  ones gave one window and missed 2022); one evaluation start for every run and 1/N; gate
  interpretations fixed before results (owner answered four, 2026-11-29); the Deflated
  Sharpe trial set; SSAC kept out; step 5's checks and the losing-streak definition.
  Suggestions taken: report whether the stops bound, state the conditions, record
  reproducibility, commit summaries only. Later: protect `research/trial-log.md` (append-only
  check or a risk path).

## Progress log
- 2026-11-29 runner built (step 1): `research/run_backtest.py`; `research/validation.py` gains
  stepped windows, calendar-month returns, losing runs, time under water, bootstrap streak
  quantiles and trial-log config/cost/note columns; the gate interpretations are in the spec.
  Evidence: `tests/research/test_run_backtest.py` (19, on a synthetic export: AC1 refusals,
  AC2 traded funds only and SSAC never filled, AC3 one evaluation start, AC4 fourteen logged
  runs and no silent rerun, the gate rows, two-thirds of 1/N, a non-positive Sharpe failing
  stability, seeded repeats, the lookahead check, and that it catches signals peeking five days
  ahead), `tests/research/test_validation.py` (27). Process slip: the runner was written before
  its tests; each test was then checked against the behaviour it names. Contract 7 exempts
  the one edge `research.run_backtest -> tradingbot.backtest.engine` (owner decision).
- 2026-11-29 development data received and verified (hashes, rows, dates; no hold-out).

- Reviewer, round 1 on the runner: changes required, 1 blocking, fixed: the real-data
  lookahead check is now a gate row (a failure is NO-GO). Taken: the runner refuses local
  edits to `src/` or `research/` (so the report's commit names the code); no `--samples` flag
  (the real run always uses 5,000); the report is written before the trial log; the report
  states the series start, 1/N's first day, the logged row count and every risk reason;
  stability, criterion 1 and criterion 3 are small functions with boundary tests (75%
  exactly passes, Sharpe 0.5 fails, disagreeing DSR verdicts fail, two-thirds exactly
  passes); the engine tests are cited for one-day lookahead. Owner decision (2026-11-29):
  a final 5-year window ending on the last day, so all of 2022 is in a window (interpretation
  6 amended). Not taken: sharing `per_day_sharpe` with `validation._moments` (they match).

- 2026-11-29 run on the verified development data (runner #89, commit fbe1461): NO-GO.
  Stability failed (vol5 at 71% of the base Sharpe), criterion 1 failed (Sharpe 0.49, DSR
  0.854/0.834); criteria 2 and 3 passed (bootstrap 95th-percentile drawdown 18.8%; maximum
  drawdown 9.0% against 1/N's 15.9%). Lookahead check passed. Report in
  `docs/strategies/results/2026-11-29-development.md`; 14 rows in `research/trial-log.md`.

- 2026-11-29 trial 2 (owner-approved spec `docs/strategies/trend-quarterly.md`, #92): the engine
  gains `signal_months` (default every month: the live job and `tests/backtest/regression.json`
  are unchanged); the runner gains `--trial 1|2` (required), trial 2's names (`t2-…`, configs
  `…-q`), its pinned export, series start, evaluation start and 1,878 return days, trial 1's
  logged Sharpes in the Deflated Sharpe (refused unless exactly 14 rows, 7 at 2x), the
  lookahead check on its own rule, and a per-trial rerun guard. Evidence: `tests/backtest/
  test_engine.py` (4 new), `tests/research/test_run_backtest.py` (8 new); 102 pass.

- Trial 2 review round 1 (reviewer): changes required, 1 blocking, fixed: the return-days and
  export pins now have tests that fail without them, and the trial set's constants are pinned
  to the spec's values by a test. Taken: the seven traded funds are pinned; trial 2's report
  shows trial 1's turnover and costs beside its own; a malformed trial log is refused with a
  clean message; the spec's status says approved and frozen. Decision: "logged with a trial
  column" is met by the `trial` column's `t2-` prefix (configs end `-q`), which keeps trial 1's
  rows as they are. Noted, not changed: a trial 2 rerun would still count only trial 1's rows
  in the Deflated Sharpe (it needs `--rerun-reason`, and the spec allows one run).

- 2026-11-29 trial 2 run on the pinned data (runner #93, commit a236bcf): NO-GO. Stability
  passed; criterion 1 failed (Sharpe 0.46, DSR 0.827/0.805), criterion 2 failed (22.8%),
  criterion 3 failed (12.0% against 1/N's 15.9%). Turnover halved (106% against 224%; costs
  £27.44 against £55.60) without raising the return. Report in `docs/strategies/results/
  2026-11-29-development-trial2.md`; 28 rows in `research/trial-log.md`.

## Outcome
Trials 1 and 2 were NO-GO on the development data (#90, #94), and the hold-out stays unread. The owner's decision on what next (2026-12-04) was "re-architect first, then run the specs": the [experiment platform](../active/2026-12-04-experiment-platform.md). Its runner replays both trials exactly, and the old `run_backtest.py` was deleted on 2026-12-19 (#124). No circuit-breaker level changed, because no strategy passed.
