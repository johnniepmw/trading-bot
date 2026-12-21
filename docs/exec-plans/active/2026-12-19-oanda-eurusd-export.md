# Spec D's EUR/USD minute bars from OANDA instead of Dukascopy

- **Status**: done (2026-12-21): the owner's export is pinned and was used for Spec D's run (NO-GO); the Dukascopy script is deleted. Kept in `active/` because frozen Spec D's data section links here, and moving it would change the frozen text
- **Parent**: [experiment platform plan](2026-12-04-experiment-platform.md), Order of work step 0
  (data) for Spec D
- **Spec**: [docs/strategies/eurusd-time-of-day.md](../../strategies/eurusd-time-of-day.md) (data section amended)
- **Branch / PR**: claude/blissful-einstein-qnfvsr / #123; progress lines: claude/oanda-progress-1797769682
- **Risk class**: high (`scripts/**`, `tests/scripts/**`)
- **Started**: 2026-12-19

## Goal
Dukascopy still refuses the owner's address (since 2026-12-14). On 2026-12-19 the owner chose
OANDA's v20 candles API, from a free practice account, as Spec D's data source. Give the owner
an export script for EUR/USD 1-minute bid and ask candles in the same shape as the other
exports, and amend Spec D's data section to name the new source. No results for Spec D exist,
so this is not a new trial.

## Acceptance criteria
| # | Criterion (observable, pass/fail) | Evidence |
|---|---|---|
| O1 | The token is asked for at a hidden prompt, sent only as an `Authorization: Bearer` header to `api-fxpractice.oanda.com` over https, and never printed, written or put in a URL; an auth failure names no token | `test_the_request_carries_the_token_in_its_authorization_header`, `test_the_token_travels_in_a_header_never_in_the_url`, `test_the_token_is_never_written`, `test_an_auth_failure_does_not_show_the_token`, `test_only_https_on_the_practice_host_is_fetched` |
| O2 | One request per UTC day for `EUR_USD`, `M1`, `price=BA`, from that midnight to the next; a candle at or after the next midnight is left to the next day | `test_each_day_is_one_request_for_bid_and_ask_minutes`, `test_a_candle_at_the_next_midnight_is_left_to_the_next_day` |
| O3 | Unusable data refuses: incomplete candles, times off the minute, before the day or out of order, prices outside 0.5..2.5, more than 5 decimals, a low above the open or close or a high below them, or an unexpected response shape | `test_unusable_responses_refuse_the_export` |
| O4 | Rate limits, server errors and dropped connections are retried with longer waits, then given up | `test_transient_failures_are_retried_then_given_up`, `test_server_errors_and_rate_limits_are_transient` |
| O5 | Settled days are cached (gzipped) so an interrupted run resumes; a weekday without minutes and the newest two days are fetched again | `test_a_cached_day_is_not_fetched_again`, `test_a_weekday_without_minutes_is_asked_for_again`, `test_a_closed_day_without_minutes_is_cached`, `test_a_resumed_run_fetches_only_the_unsettled_days` |
| O6 | Minutes split by UTC year into `dev/` (before 2023) and `holdout/` (from 2023) as gzipped CSV with a manifest of hashes; written through a temporary folder; a non-empty or in-repo folder is refused | the `split`, `hashes`, `refuse`, `not empty` and `inside the repository` tests |
| O7 | Crossed quotes over 0.1% of minutes, weekdays without minutes over 2% (which catches history starting after 2008), or no minutes at all refuse unless `--accept-problems`, which the manifest records | `test_crossed_quotes_refuse_the_export`, `test_too_many_empty_weekdays_refuse_the_export`, `test_an_override_writes_and_records_the_problems` |
| O8 | `--check` makes two requests: a Thursday's minute count and the first minute on or after 2008-01-01, so the owner sees whether OANDA's history covers the development window | `test_check_mode_shows_a_days_minutes_and_where_history_starts` |
| O9 | Spec D's data row names OANDA and its fills row no longer names a source; the runbook's section 3 covers the account, token and export | docs diff |
| O10 | Progress (owner, 2026-12-20): a first line with the days to read and how many the cache already holds, then a line a month (the last partial one included) with days done, from the cache or downloaded, time so far and time left from the run's own download rate, timed from its first download | `test_a_fresh_run_says_how_much_it_will_download`, `test_each_month_shows_days_done_cache_use_and_time`, `test_a_resumed_run_shows_the_days_it_already_has`, `test_the_time_left_comes_from_the_runs_own_download_rate`, `test_a_resumed_runs_time_left_ignores_the_time_spent_reading_the_cache` |

## Non-goals
- The intraday harness (parent step 6) and reading the export.
- Deleting the Dukascopy script: kept until the OANDA export is uploaded (see Decisions).
- Any order placement or account endpoint: the script calls the candles endpoint only.

## Decisions
- One request per UTC day (at most 1,440 candles, under OANDA's 5,000 a request): about
  6,900 requests, each day a cache file, so the cache and the split work as Dukascopy's did.
  A 0.5 s pause keeps under OANDA's two new connections a second (urllib opens one a request):
  about an hour and a half.
- The practice host only. A live token would not be accepted there, and no live host is
  allowed by `check_url`, so the script can never reach a live account (ADR-0009 in spirit).
- The token is asked for at a hidden prompt only, with no environment-variable route:
  `docs/security.md` keeps secrets out of the environment, and unlike Alpaca the owner never
  asked for one.
- OANDA leaves out minutes without ticks, while Dukascopy filled them with zero-volume candles.
  Both mean "no quote in that minute"; Spec D's "a session with no quote in its first minute
  is skipped" reads the same on either. The CSV keeps one `volume` column (OANDA gives one
  tick count for both sides).
- Spec D's fills row said "Dukascopy mid-price"; it now says "mid-price". The rule is the
  same: the average of bid and ask at the first minute of each boundary.
- History depth: confirmed by the owner's `--check` (2026-12-19): minutes from 2008-01-01. Had
  they started after 2008-01-02, the export would refuse (empty weekdays).
- The Dukascopy script stays until the OANDA export is in the bucket, in case the owner wants
  to compare; remove it in Spec D's harness PR. Logged in tech-debt.

## Progress log
- 2026-12-19: owner decision (Dukascopy still blocked): use OANDA. Plan written; script,
  tests, spec amendment and runbook built.
- 2026-12-19: reviews done (reviewer: one blocking doc fix; security-reviewer: pass); fixes
  applied. PR #123.
- 2026-12-19: the owner's `--check` on the real API: token accepted; Thu 2020-01-02 has 1,269
  minutes (OANDA leaves out minutes without a tick); the first minute on or after 2008-01-01 is
  2008-01-01T09:54:00Z, so the history covers Spec D's development start (2008-01-02).
- 2026-12-20: owner request: progress lines for the 90-minute run. The export prints how many
  days the cache already holds, then a line a month (days done, from the cache or downloaded,
  time so far, time left from the run's own rate); tests `test_a_fresh_run_says_*`,
  `test_each_month_shows_*`, `test_a_resumed_run_shows_the_days_it_already_has`,
  `test_the_time_left_comes_from_the_runs_own_download_rate`. A simulated full run, cut off
  after 100 days and rerun, showed `resuming: 100 already in …` and April 2008 as 9 from the
  cache, 21 downloaded.
- 2026-12-20: Spec D built up to its run (parent plan, step 6): the loader reads this export's
  layout (`dev/eurusd-<year>.csv.gz`, the manifest's hashes, no `holdout/`). Left: the owner's
  export, its manifest pinned in `experiments/spec-d.toml`, one run; then delete the Dukascopy
  script (tech-debt).
- 2026-12-21: the owner's export (2026-12-20; 6,902,721 minutes, no problems; `dev/`
  5,433,340 minutes) uploaded as `manifest.json` and `dev/` only, in five parts; every file
  matched its manifest hash. Pinned in `experiments/spec-d.toml`; Spec D run once: NO-GO.
- 2026-12-21: the Dukascopy script and its tests deleted (owner: "go ahead and remove the Dukascopy script"); its runbook line and tech-debt entry removed. Plan done.
