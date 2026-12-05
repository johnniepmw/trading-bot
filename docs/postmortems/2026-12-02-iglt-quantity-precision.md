# 2026-12-02 First rebalance refused: IGLT takes only two decimal places

- **Severity**: medium (demo account; nothing placed; the month end's trades delayed)
- **Duration**: 1 Dec 07:15 (first month-end run) → found 4 Dec (owner's logs) → fixed in the PR that adds this file
- **Impact**: the November month-end rebalance never happened on the demo account. Each run
  from 1 Dec stopped at its order with a `cycle_stopped` alert, sent nothing, and tried again
  the next morning. Acceptance test B3 failed. No money, no live account

## Timeline (UTC)
- 2026-11-23 The owner's probe measured the quantity step on SGLN only (0.001); the config gave every fund 0.001, and the plan noted "a fund with a coarser step would be refused, nothing placed, alert"
- 2026-12-01 07:15 First month-end run: Trading 212 refused a buy as `quantity-precision-mismatch`
- 2026-12-02 07:15 Run trading-bot-prod-f4nbc: the same refusal, logged as `cycle stopped: broker error: POST /equity/orders/market: HTTP 400 (quantity-precision-mismatch)`
- 2026-12-04 The owner sent the logs; the probe on the other six funds showed IGLT refuses 3 decimals, VWRP takes 4, the rest 3

## Root cause
Trading 212's quantity precision differs by fund. The config set 0.001 for every fund from
one measurement on SGLN, and the adapter repeated the same 0.001 as a constant. IGLT accepts
only 0.01, so any IGLT order sized to three decimals was refused.

## Why the gates didn't catch it
- The step was an assumption for six of seven funds, written down but not tested before the
  first real orders. Acceptance A2 checked currencies for every fund but the step for one.
- The fakes accept any quantity and the simulator enforces 0.001 for every fund, so no test could see the broker's per-fund rule.
- The failure was safe by design (refused, nothing placed, alert), which is why it cost only
  a delayed rebalance.

## What went well
- A refused order stopped the run cleanly, alerted, and left nothing half-done.
- The plan had predicted this exact failure; the probe script measured the fix in minutes.

## Actions (mechanical, with owners)
| Action | Type (test/check/alert/hook/doc) | PR |
|---|---|---|
| IGLT's step is 0.01 in the config; every fund's measured step is pinned by a test | test | this PR |
| The adapter takes each fund's step from the config (no separate constant) and refuses a finer quantity before sending | test | this PR |
| A full run sends every order on its fund's step (guards future wiring; the synthetic run buys no IGLT, so it does not reproduce the incident) | test | this PR |
| Acceptance A2: measure the step of every fund, not one; add a fund only after measuring it | doc | this PR |
