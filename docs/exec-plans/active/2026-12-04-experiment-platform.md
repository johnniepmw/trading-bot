# Experiment platform: strategies as plug-ins, experiments as config files

- **Status**: active (2026-12-21): steps 0–2 shipped; Specs A, B, C and D were run, all NO-GO; step 3 (live cycle and shadow mode, high risk) not started, owner decision pending (see the 2026-12-20 progress line)
- **Branch / PR**: one PR per step in "Order of work"
- **Risk class**: standard for `strategy/`, `portfolio/`, `backtest/`, `research/` and docs;
  **high** for `research/universe.toml`, `scripts/`, `config/`, the ledger, `app/`, `brokers/`
  and `risk/` (owner `/approve-risk`)
- **Started**: 2026-12-05

## Goal
After this work, a new strategy experiment should need only a strategy module, its spec in
`docs/strategies/`, an experiment file and a registry line. Nothing in the engines, the
experiment runner, the live cycle, the ledger or the dashboard should change. The proof: port
the trend rule with identical results, then run the four approved specs as the platform's
first users. These are [Spec A, ETF rotation](../../strategies/etf-rotation.md) and
[Spec B, turn-of-the-month](../../strategies/turn-of-month.md), both daily, and two intraday
specs: [Spec C, SPY intraday momentum](../../strategies/spy-intraday-momentum.md) and
[Spec D, EUR/USD time-of-day](../../strategies/eurusd-time-of-day.md). All four use
the [profit-first gate](../../adr/0022-profit-first-gate.md); the design is
[ADR-0021](../../adr/0021-experiment-platform.md).

## Why: what is hard-wired today
| Place | Trend-specific today |
|---|---|
| `backtest/engine.py` `_decide` | calls `trend.signals`, `sleeve_weights` and `vol_scaled` directly; decision days are month ends only; `BacktestConfig` carries `sma_days`, `vol_target`, `signal_months`; one cost rate for every instrument; cash earns nothing |
| `app/cycle.py` | `_decide`, `_preview`, `_level` and `_signal_records` compute the 210-day average and sleeve weights; `HISTORY_CALENDAR_DAYS = 450` is sized for trend |
| `ledger/store.py` | `signal_records` (`sma`, `in_trend`, `scale`), `previews` (`in_trend`) and `levels` (`average`) are trend columns; the dashboard and glance read them |
| `research/run_backtest.py` | a trial is an `(sma_days, vol_target)` pair; neighbours, the 1/N benchmark, the gate criteria and the evaluation start are code; one universe of seven funds |
| `scripts/export_history.py`, `research/universe.toml` | one universe; proxies convert only GBP and GBX, so no USD proxies; no GBP/USD or cash-rate series; no minute bars |

## Design
### 1. A strategy contract (`strategy/`, pure)
```python
class Strategy(Protocol):
    name: str                       # registry key: "trend", "etf-rotation", "turn-of-month", ...
    params: StrategyParams          # a frozen dataclass, built from the experiment file
    def warmup_closes(self) -> int
    def decision_days(self, sessions: Sequence[date]) -> set[date]  # closes that decide the next open's orders
    def targets(self, view: MarketView, as_of: date) -> Targets      # weights in [0, 1], sum <= 1; the rest is cash
```
- `MarketView` gives read-only adjusted daily bars, the cash-rate series and the trading
  calendar, cut at `as_of` by construction, so a strategy cannot see the future.
- `Targets` holds the weight per instrument plus `details` per instrument: JSON-able facts such
  as trend's close and 210-day average, or rotation's score and rank. The ledger, dashboard and
  reports read these.
- Shared pure helpers move to `portfolio/`: sleeves and the cap, volatility scaling, top-N
  selection, the cash filter and equal weights. `orders_for` (weights to orders, band and
  quantity steps) is already strategy-agnostic and stays as it is.
- A registry (`strategy/registry.py`) maps each name to its class and params class. Only `app`
  and `research` resolve names.
- Benchmarks are strategies too: `buy-and-hold` (fixed weights, optional yearly rebalance,
  optional zero cost) and `static-mix` (fixed weights plus cash).

### 2. Daily backtest engine (`backtest/engine.py`)
- It runs any `Strategy`, taking decision days from the strategy. Fills stay as today: next
  open, sells first, same-run proceeds never fund buys, and an order with no session waits.
- A `CostModel` sets the cost per side for each instrument: a default plus overrides by asset
  class, such as money-market at 0.02%. Cash moves are free. Cost levels (1x, 2x, legacy) are
  multipliers set by the experiment.
- Cash accrues daily at the experiment's cash-rate series (by default Bank Rate minus 0.25
  points); a 0% run is available.
- `risk.review` stays unchanged and runs with each decision day's state.
- Runs are deterministic: the same inputs give an identical `Result`.

### 3. Data
- `research/universe.toml` becomes a catalogue of instruments plus named universes
  (`v1-seven`, `rotation-15`, `tom-four`, `spy`, `eurusd`). Each instrument carries its symbols,
  currency, asset class, exchange calendar (XLON or XNYS), venue and proxies. Experiments
  refer to a universe by name. This lets the platform run UK and US experiments side by side.
- Proxies may be in USD; the loader converts them to GBP at the daily GBP/USD close. As now,
  the proxy and splice date are chosen from first dates only and recorded in the manifest.
- Extra daily series: GBP/USD, Bank Rate (Bank of England series IUDBEDR) and exchange
  calendars (for example `exchange_calendars`), checked against the sessions in the data.
- Minute bars: an owner-run, standard-library-only script exports SPY 1-minute and daily bars
  from Alpaca (key from the environment), with development and hold-out in separate files and
  a manifest of hashes, as `export_history.py` does. A second owner-run script does the same
  for EUR/USD 1-minute bid and ask bars from Dukascopy's free historical feed (OANDA from
  2026-12-19: Dukascopy blocks the owner). The data never
  enters the repo.
- Data pools: for daily data, `untouched` (before 2014-06-09), `seen` (2014-06-09 to
  2022-12-30) and `holdout` (2023 on); for minute data, development to 2022-12-30 (SPY from
  2016-01-04, EUR/USD from 2008-01-02) and hold-out 2023 on. The hold-out is read only with the one-look flag.

### 4. Experiment runner (`research/run_experiment.py experiments/<name>.toml`)
An experiment file names:
- the spec doc and the commit it was frozen at;
- the strategy, its base params, and neighbours as param overrides;
- the universe, cost levels, cash series, window and sub-periods;
- the benchmarks and the gate profile (a list of criteria with thresholds).

The runner then:
1. verifies the data manifest, and refuses hold-out data unless the one-look flag is given
   (once per spec, and logged);
2. refuses to run if the spec doc has changed since its frozen commit, because a changed spec
   is a new trial id;
3. runs the base config and every neighbour at every cost level and cash setting, plus the
   benchmarks;
4. appends every run to `research/trial-log.md` with spec id, pool, config hash and costs
   (rows are never edited);
5. evaluates the gate profile and writes `docs/strategies/results/<date>-<spec>.md`, with
   summary statistics only, as now.

The criteria library: `sharpe_above`, `deflated_sharpe_above` (the trial set is set by the
spec's gate interpretations), `bootstrap_dd95_at_most`, `max_dd_at_most(benchmark, fraction)`,
`cagr_above(benchmark)`, `sharpe_above_benchmark`, `subperiod_sharpe_above(window)`,
`stability(min_fraction)` and `holdout_no_worse_than_worst_window`. Trend's existing gate
becomes one profile and `profit-first` (ADR-0022) another.

### 5. Live cycle, ledger and dashboard (high risk)
- `bot.toml` names `live_strategy` (its name and params, frozen to an experiment that passed)
  and `shadow_strategies`.
- `cycle._decide` calls `strategy.targets`, and the history length comes from
  `warmup_closes`.
- In the ledger, generic `decisions` rows (run, strategy, as-of date, instrument, target
  weight, details JSON) replace the trend columns. A migration keeps old rows readable. A new
  `shadow_fills` table holds each shadow strategy's hypothetical fills, at the next open from
  EODHD with the cost model applied.
- Shadow strategies never reach `execution`. An import-linter contract and a test that
  `broker.place` is never called for them enforce this.
- The dashboard and glance show targets per strategy, and a shadow equity line for each
  shadow strategy. Trend's chart keeps working from `details`.

### 6. Intraday research harness (`research/intraday/`)
- It runs minute-bar strategies with their own small contract: a signal from bars up to a
  timestamp, plus entry and exit times. It sits beside the daily engine and does not change the
  daily `Bar`, the live job or the risk layer.
- It works in New York time, on the XNYS calendar for SPY and a weekday FX calendar for
  EUR/USD, skips early closes, and handles daylight-saving changes and dividend adjustments.
- It reuses the cost model, the cash series, the trial log, the criteria library and the
  report writer from steps 2 and 4.
- Its first users are Spec C, as two trial sets (C1 long-only, C2 long-short), and Spec D.

### 7. Margin products and short selling (only if Spec C or D passes)
- An IG adapter behind the existing broker interface, demo first: spread bets, guaranteed
  stops, closing positions.
- The safeguards in [ADR-0023](../../adr/0023-margin-and-short-safeguards.md) are built and
  tested before any margin or short position, demo included: a ring-fenced account, broad
  indices and major FX pairs only, at most 1x notional, a guaranteed stop on every position with at most 2%
  worst-case loss per trade, flat every night with a watchdog job, a kill switch that flattens,
  and chaos tests.
- Then scheduled triggers at the specs' fixed times (two a day for Spec C, three for Spec D)
  and paper trading on IG's demo account. Live trading needs the owner to accept ADR-0023
  and allocate its ring-fenced capital first: IG's minimum bets mean roughly £5,000–7,000 at
  no more than 1x, more than the bot's current £1,000.

## Acceptance criteria
| # | Criterion (observable, pass/fail) | Evidence |
|---|---|---|
| AC1 | Trials 1 and 2, replayed through the new engine and runner from experiment files, reproduce every figure in the 2026-11-29 results files exactly. Replays are marked as replays and add no trials | regression run on the owner's development export; report diff |
| AC2 | Adding Specs A and B changes only a strategy module and its params, a registry line, an experiment file and tests (their spec docs already exist) | the PRs' file lists |
| AC3 | Strategy modules stay pure (contract 2), and a strategy cannot see bars after `as_of` (a property test with a poisoned future bar) | `make arch`; tests |
| AC4 | The cost model, cash accrual, GBP conversion of USD proxies, and decision days for the month-end and day −2/day +3 rules pass unit tests against hand-computed fixtures | tests |
| AC5 | The runner refuses a changed spec without a new trial id, hold-out data without the one-look flag, and a second hold-out look | tests |
| AC6 | On recorded fixtures, the live cycle makes the same orders for trend as before the change (golden test), and a shadow strategy never calls `broker.place` | tests |
| AC7 | The ledger migration keeps every existing record readable, and the trend pages of the dashboard are unchanged | migration test; snapshot test |
| AC8 | `ARCHITECTURE.md` is updated in the PRs that change structure; ADRs 0021 and 0022 (merged with this plan) stay accurate | docs-check; review |
| AC9 | The intraday harness passes hand-computed fixtures for Specs C and D: signal and fill times across a daylight-saving change (including the weeks when US and UK clocks differ) and an early close, dividend-adjusted previous closes, a missing-bar day staying flat, the 08:00 reversal in Spec D | tests |
| AC10 | Step 7 only: no order path can open a margin position without a guaranteed stop, notional never exceeds 1x, and the watchdog closes a position left open by a killed job | property tests; chaos test on the demo account |

## Order of work
0. **Urgent: the data exports.**
   - Before EODHD's paid plan lapses in late December: a small PR adds the Spec A and B funds
     and candidate proxies to the catalogue, and lets the export fetch USD proxies, GBP/USD
     and Bank Rate. The owner runs `--list`, picks proxies from first dates only, runs the
     export and keeps the archive.
   - Alongside it, the Alpaca minute-bar export script (the owner creates a free Alpaca
     account, then runs it) and the Dukascopy EUR/USD export script (no account needed).
   - Neither depends on steps 1 to 3.
1. Strategy contract, registry, helpers moved to `portfolio/`, engine generalised, trend
   ported (AC1 checked through the old runner first, AC3, AC4). As built (2026-12-05): the
   helpers are in `strategy/sizing.py`, and the old runner's `--replay` on real data waits for
   the owner's 2026-11 export; the old runner stays until that replay passes, and no new spec
   runs before it.
2. Experiment runner, criteria library, catalogue and pools, with trials 1 and 2 as
   experiment files (AC1, AC5).
3. Live cycle, ledger migration, shadow mode and dashboard. This step is high risk (AC6,
   AC7).
4. Spec A: module and experiment file; run; results PR.
5. Spec B: the same.
6. Intraday harness, then Spec C (C1 and C2) and Spec D: run; results PRs (AC9).
7. Only if C1, C2 or D passes: step 7 of the design (AC10), then paper trading on IG's demo
   account. Any short position (C2, D) needs ADR-0023's safeguards built and tested first.

Shadow runs of Specs A and B start when step 3 lands, whatever the backtests show.

## Decisions
- 2026-12-04, owner: re-architect before running new specs; Specs A and B approved, with the
  profit-first gate (ADR-0022).
- 2026-12-04, owner: run the SPY intraday test (Spec C) after the platform work.
- 2026-12-04, owner: "US or UK: whichever is likely to give the best returns, or allow both".
  The platform supports both through per-instrument calendars and venues. Daily strategies stay
  on UK-listed ETFs at Trading 212. Intraday starts in the US, which has free deep minute data,
  the deepest liquidity, the most documented effects and the cheapest instruments. UK intraday
  (FTSE 100 shares via IG spread bets) waits until a UK minute-data source is found.
- 2026-12-04, owner: short selling is allowed only with extremely robust downside protection.
  The safeguards are written as ADR-0023 (proposed). Spec C's long-short variant runs in
  research now, and may trade on paper or live only after ADR-0023 is accepted and built.
- 2026-12-04, owner: add the EUR/USD time-of-day test as Spec D. The paper gives two readings
  of the European session; the spec uses its own "whichever comes first" rule, which gives
  02:00–08:00 New York time and matches its worked example.
- IG's minimum spread bets (£1 a point on the US 500, £0.50 on the FTSE 100 and EUR/USD) need
  roughly £5,000–7,000 at no more than 1x, so Specs C and D can go no further than paper
  trading until the owner allocates ring-fenced capital (ADR-0023).
- 2026-12-05, step 1: the shared sizing helpers live in `strategy/sizing.py` rather than
  `portfolio/`, because contract 2b keeps the two independent; `portfolio` keeps copies for
  the live cycle until step 3. `Strategy.targets` takes only the view (its `as_of` is the
  decision day).
- 2026-12-05, step 1: AC1 on real data is deferred until the owner uploads the 2026-11
  development export (no network or bucket access from the agent's session). AC1 is checked
  twice: through the old runner's `--replay`, then through step 2's experiment files.
  `research/run_backtest.py` is kept until both pass.
- 2026-12-06, owner (option A): IWDP's research history starts at its first EODHD dividend
  in 2014. EODHD lists no IWDP dividends before then, so 2007–2013 would understate property
  by about 2–3% a year, and no proxy covers those years (RWO failed in `--list`). Step 2's
  catalogue starts IWDP there (built instead as Spec A's experiment-file `[fund_starts]`, 2026-12-19), and the property bucket has no history before it. A data
  choice, not a change to Spec A or ADR-0022.
- 2026-12-15, owner (the default): the Deflated Sharpe trial count for Specs A–D. Each spec's
  experiment file pins N as trials 1 and 2's 14 configurations plus every configuration of
  Specs A, B, C (C1 and C2) and D, each counted once at 2x costs, whatever order the specs
  run in (as the specs' gate interpretations say). The spread of Sharpes comes from the
  configurations already in the trial log, each counted once at 2x; configurations of specs
  not yet run count in N but not in the spread. A spec that adds configurations after an
  earlier spec ran changes nothing already logged; later files pin the larger N.
- 2026-12-19, owner: Spec D's EUR/USD minutes come from OANDA (practice account), not Dukascopy,
  which blocks the owner's address. Not a new trial: no Spec D results existed.
- Each new strategy goes in through the plug-in contract. The `optimize` skill rules in
  AGENTS.md still apply.

## Out of scope
Live intraday trading before paper trading passes; single-stock shorts; any change to risk
ceilings beyond what an accepted ADR-0023 adds; ML; running two strategies live at once.

## Open questions (defaults in brackets)
- Which candidate tickers are tradable on Trading 212 in GBP? Commodities, property and Europe
  ex-UK are the least certain. [Drop a bucket with no tradable GBP line before any run, and
  record the drop.]
- Keep `research/run_backtest.py` once AC1 passes? [Delete it, and replay trials through the
  new runner.]
- IG's minimum guaranteed-stop distances for the US 500 and EUR/USD spread bets. [Check on
  the demo in step 7; ADR-0023's sizing rule adapts.]
- ADR-0023 rule 5 closes positions by 15:58 New York time, but Specs C and D exit at 16:00.
  The specs are frozen, so paper trading couldn't match them as written. [Before ADR-0023 is
  accepted, amend rule 5 to "close at the spec's exit time, no later than 16:00 New York",
  keeping the 16:05 watchdog; the research runs use the specs' 16:00 as written.]
- Spec D's live-capital note (£0.50 a point, "about €5,000, roughly £4,300") understates the
  GBP notional of a GBP-per-point bet: about £5,750 at EUR/USD 1.15. Research is unaffected.
  [Confirm against IG in step 7 and correct ADR-0023's figure then; Spec D stays frozen.]

## Progress log
- 2026-12-04: plan, specs A–D and ADRs 0021–0023 written in the planning chat and committed
  for review in PR #96; work not started.
- 2026-12-05: #96 merged. Step 0 built ([sub-plan](../completed/2026-12-05-step0-data-exports.md)): EODHD
  catalogue and export changes, SPY (Alpaca) and EUR/USD (Dukascopy) scripts, runbook
  `docs/runbooks/data-exports.md`.
- 2026-12-05: #98 merged after the owner's `/approve-risk`; the owner-run exports are next.
- 2026-12-06: step 1 merged (#99); proxies chosen (#100) and export fixes (#101, #103, #104).
  The owner's export `history-export-2026-12-06-6` is the research data set (IWDP rebuilt
  from 2014; the problems accepted are in `../completed/2026-12-05-proxy-choice.md`). Waiting
  on the owner: the 2026-11 export for AC1, the Alpaca and Dukascopy exports (AC1 and Alpaca
  done 2026-12-08; Dukascopy below).
- 2026-12-08: AC1 through the old runner met: `--replay` of trials 1 and 2 on the owner's
  2026-11 export (pinned manifest, every file verified) reproduces every figure of both
  reports. The second half of AC1, through step 2's experiment files, comes with step 2.
  Step 1 built ([sub-plan](../completed/2026-12-05-step1-strategy-contract.md)): strategy contract,
  registry, trend plug-in, strategy-driven engine with a cost model and cash interest; the old
  engine's full results reproduced on ten synthetic cases.
- 2026-12-08: the owner's SPY export `spy-export-2026-12-08-accepted` (Alpaca, SIP feed) is
  Spec C's data set: 2,748 sessions with minute bars, as many daily bars (development
  2016-01-04 to 2022-12-30, hold-out from 2023-01-03). Owner decision, with `--accept-problems`:
  2020-03-12 and 2020-03-18, whose 15:59 bar closes 2.80% and 2.26% from the official close,
  are kept. Both are circuit-breaker days of the March 2020 crash (with 2020-03-09 and
  2020-03-16, each 376 regular minutes, the 15-minute halts), and Spec C exits at the official
  close, which the daily bar holds. The other short sessions are known early closes. The
  manifest's hashes are the pin for Spec C's runs.
- 2026-12-14: Dukascopy refuses the owner's address (HTTP 503 from the script and from Chrome,
  after `--check` passed on 2026-12-08 with the VPN off; 4 day files cached). The `--check`
  confirmed the feed's shape: every minute of a day is returned, quiet minutes and closed days
  as zero-volume filler, which the export keeps and the harness treats as no quote. The owner
  retries in a few days; Spec D is last in the order of work, so nothing waits on it. If the
  block stays, a different source changes frozen Spec D's data section, so the owner decides
  (candidate: OANDA's v20 candles API, 1-minute bid and ask, free practice account).
- 2026-12-14: step 2's thin slice built ([sub-plan](../completed/2026-12-14-step2-experiment-runner.md)):
  experiment files, catalogue, criteria (`trend-v1`) and `run_experiment.py`; trials 1 and 2
  replay with every figure identical. Profit-first, cash interest and the hold-out look follow.
- 2026-12-14: step 2's thin slice merged (#111); its sub-plan moved to completed.
- 2026-12-15: step 2's profit-first slice built ([sub-plan](../completed/2026-12-15-step2b-profit-first.md)):
  ADR-0022's gate, cash interest and yearly 1/N in the experiment runner; the hold-out look follows.
- 2026-12-15: the profit-first slice merged (#114). Next: Spec A's plug-in and experiment file
  (step 4), once the owner uploads the research export `history-export-2026-12-06-6`.
- 2026-12-19: the owner uploaded the research export (`rx.verify` passed; the hold-out folder
  left unextracted). Step 4 built ([sub-plan](../completed/2026-12-19-spec-a.md)): the `rotation` plug-in,
  a pinned Deflated Sharpe N, `[fund_starts]` for IWDP and `experiments/spec-a.toml`. The run
  waits for the owner's Trading 212 tradability check of the 15 buckets.
- 2026-12-19: Spec A built (#116) and run once on the research export: **NO-GO** (criterion 2:
  95th-percentile simulated drawdown 34.2%; behind 1/N-7 on CAGR, Sharpe and drawdown). Results in
  `docs/strategies/etf-rotation.md`; 40 rows in the trial log (68 in all). Next: Spec B (step 5).
- 2026-12-19: step 5 built ([sub-plan](../completed/2026-12-19-spec-b.md)): the `turn-of-month` plug-in, the
  engine's `calendar` (what `decision_days` sees, as the contract says), a `calendar` fund for
  London days, the `static-mix` benchmark and `experiments/spec-b.toml`.
- 2026-12-19: Spec B built (#118) and run once on the research export: **NO-GO** (Sharpe −0.04 at
  2x costs; below the static mix and the sleeve held). Results in `docs/strategies/turn-of-month.md`;
  32 rows in the trial log (100 in all). Next: Specs C and D need the intraday harness (step 6);
  Spec D waits on the EUR/USD data (Dukascopy or OANDA).
- 2026-12-19: step 6 built for Spec C ([sub-plan](../completed/2026-12-19-spec-c.md)): `research/intraday/`
  (minute-export loader in New York time with XNYS early closes, the momentum rule, a daily
  equity curve), `engine = "intraday"` experiments under `profit-first-intraday`, and
  `experiments/spec-c1.toml` and `spec-c2.toml`. The runs wait for the owner's SPY export
  (`manifest.json` and `dev/` only). Spec D's weekday FX calendar comes with Spec D.
- 2026-12-19: Spec C built (#120) and run once per trial set on the owner's SPY export: C1 and C2
  **NO-GO** (Sharpe −2.26 and −2.55 at 2x costs; the morning's sign was followed by a slightly
  opposite last half-hour). Results in `docs/strategies/spy-intraday-momentum.md`; 64 rows in the
  trial log (164 in all). Next: Spec D waits on the EUR/USD data (Dukascopy or OANDA).
- 2026-12-19: Dukascopy still refuses the owner's address; owner decision: Spec D's data comes
  from OANDA's v20 candles API (practice account). Spec D's data section amended before any run
  ([sub-plan](2026-12-19-oanda-eurusd-export.md)); `scripts/export_oanda_minutes.py` built.
- 2026-12-19: the old runner `research/run_backtest.py` deleted with its tests and its
  import-linter edge (owner: "delete the old backtest runner if it is redundant now"). Its trial-1
  figures on the synthetic export are kept in `tests/research/old_runner_trial_1.json`, which the
  experiment runner's equivalence tests now check. The trend specs' frozen text still names it
  as the runner trials 1 and 2 first ran on.
- 2026-12-20 (garden follow-up): step 3 (live cycle, ledger migration, shadow mode, dashboard;
  high risk) hasn't started. The plan says shadow runs of Specs A and B start when it lands
  "whatever the backtests show", but A and B were NO-GO, so building it now would only shadow
  two failed rules. Default unless the owner says otherwise: hold step 3 until a spec passes
  its gate (step 7 needs the same live plumbing), and close this plan after Spec D.
- 2026-12-20: step 6 extended for Spec D: `research/intraday/fx.py` (the OANDA export, verified
  as the SPY one is, reduced to New York hour boundaries on weekdays: the boundary minute's open
  mid and the last close before it), `research/intraday/time_of_day.py` (the schedule, its legs,
  the curve with costs as a spread a round trip, the lookahead check), two claim criteria
  (`legs_return_positive`, `period_return_positive`) and `experiments/spec-d.toml` (frozen at
  551d37a; prior 31 configurations and 164 runs; N 34). Tests on synthetic exports, including
  the US/UK clock-mismatch weeks and the 08:00 reversal (AC9). Next: pin the owner's OANDA
  manifest and run Spec D once.
  Review (pass) applied: the lookahead check now guards each leg's entry fill (a test shows it
  catches a fill from a later minute); an intraday file pinning its research export but not its
  minute export is refused, so Spec D can't run before the OANDA pin; the 252-day Sharpe
  convention is recorded in spec-d.toml's conditions. Decided: when the export arrives, pin
  `return_days` with its manifest (catches a window short of 2022-12-30); per-leg Sharpe is not
  added to the report: each leg's own return is in the claim row.
- 2026-12-21: the owner's OANDA export (manifest `ce219805…`, `dev/` only) verified and pinned;
  Spec D run once: **NO-GO** (Sharpe 0.21 at 2x costs, 0.61 at 1x; the morning short earned
  +37.2%, the afternoon long −8.9%; 2018–2022's 5-year Sharpe −0.35 at 2x; neighbours unstable).
  Results in `docs/strategies/eurusd-time-of-day.md`; 12 rows in the trial log (176 in all).
  Every planned spec (A–D) is now NO-GO on its development data.
- 2026-12-21: planning brief for the next round: [docs/strategies/README.md](../../strategies/README.md)
  (all seven trial sets side by side, lessons, data held, open decisions).
