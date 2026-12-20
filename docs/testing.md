# Testing strategy

Tests are how the agent knows it is done and how the owner trusts changes they never
read. The suite is the specification; treat it that way.

## Layers
| Layer | What it proves | Where | Runs |
|---|---|---|---|
| Unit | Pure logic, edge cases, invariants | next to code (`*.test.ts`, `tests/unit/`) | `check-fast`, every commit |
| Property-based | Invariants over generated inputs (money maths, parsers, limits) | unit folders | `check-fast` |
| Integration | Our code against real local dependencies or faithful fakes behind our interfaces (DB in a container, recorded HTTP) | `tests/integration/` | `make check`, CI |
| Architecture | Module boundaries and dependency direction | config + `make arch` | `make check`, CI |
| Contract | Our assumptions about third-party APIs (recorded responses replayed; nightly live check against sandbox) | `tests/contract/` | CI (replay), nightly (live) |
| End-to-end | A user-visible flow through the deployed shape of the app (browser or HTTP) | `e2e/` | CI on every PR (app started locally), staging on every deploy, nightly against staging |
| End-to-end (job) | `setup`, a month-end `run` and a dry run as subprocesses on fakes, on fixed dates (`FAKE_NOW`, accepted for local and test only; staging and prod refuse it) | `tests/e2e/test_job.py` | `make e2e`, CI |
| Smoke | The deployed image starts, reads its config and flags | the `smoke` command, run as a job execution | every deploy and rollback |
| Backtest regression | The strategy's output on a frozen, seeded synthetic market is unchanged | `tests/backtest/regression.json` | `check-fast`; updating the numbers needs a stated reason in the PR |

## Rules
1. **Test first for bugs.** Reproduce with a failing test, then fix. The test stays.
2. **Every behaviour change has a test that fails without it.** Coverage percentage is a
   smoke alarm, not a goal; critical modules (money, risk, auth) aim for full branch
   coverage and are mutation-tested nightly where the stack supports it. `src/tradingbot/risk`
   is held to 100% branch coverage by `make test-unit` (`--cov-fail-under=100` in `stack.mk`),
   so CI fails on any untested risk branch.
3. **Every user-visible flow has an end-to-end test.** New page, endpoint, CLI command or
   job → new or extended e2e test in the same PR.
4. **E2E tests target a URL.** `E2E_BASE_URL` selects local or staging, so the same tests
   run everywhere. They create their own data and clean up after themselves.
   This repo's bot is a job with no URL: its e2e tests run the entry point as a
   subprocess and skip when `E2E_BASE_URL` is set, until Phase 2 (ADR-0011).
5. **Mock at our boundaries, not inside.** Fake the broker, not our own order service.
   Never mock the code under test.
6. **Deterministic by construction.** Inject the clock and randomness; no sleeps (wait for
   a condition with a timeout); no reliance on test order; no real network in unit or
   integration tests.
7. **Fast feedback.** `make check-fast` under 60 seconds. The `garden` skill watches this. Unit
   tests run in parallel (`pytest -n auto`, pytest-xdist), so a test must not depend on another
   test's files, environment or order; use `tmp_path` and `monkeypatch`.
8. **Never weaken a test to make it pass.** Changing an assertion requires the reason in
   the commit message; deleting or skipping a test is a high-risk change.

## Flaky tests
A test that passes and fails on the same commit is a bug.
1. Don't retry until green. Find the cause (timing, shared state, order, network, clock).
2. If it can't be fixed in the current change: quarantine it (tag `@flaky` /
   `pytest.mark.flaky` so it runs in nightly but not in required checks), open an issue
   labelled `flaky`, add it to `docs/exec-plans/tech-debt.md`. Fix within seven days or
   delete it with an ADR-lite note in the PR explaining what coverage was lost.
3. CI never auto-retries tests.

## Test data
Factories or builders, not shared fixtures that many tests mutate. Each e2e test creates
uniquely named data (prefix with the run ID) so tests can run in parallel against
shared environments.

## Equivalent mutants (mutation testing, `risk/` and `domain/`)
Mutants that no input can tell apart from the code; they survive by design. Listed so a
triage doesn't redo the analysis (2026-11-29: 578 mutants, 568 killed, these 10 left).
- `domain.market.base_ticker` (×5): in `ticker.split("_", maxsplit=1)[0].split(".", maxsplit=1)[0]`,
  dropping either `maxsplit` or raising it to 2 (×4) keeps the first segment; in
  `len(code) > 1`, `>= 1` (×1) only adds a lone `l`, which fails `code[:-1].isupper()`.
- `risk.review._price_and_step` (×3): in `if problem or quote is None or step is None:`, the
  second `or` → `and`; and the literal in `return problem or "no quote"` (×2). Unreachable:
  a missing quote or step always sets `problem` first.
- `risk.review._floor` (×2): `if quantity <= 0:` → `< 0` (zero floors to zero), and
  `rounding=ROUND_FLOOR` → `rounding=None` (review runs in a context that rounds down).
A new survivor outside this list is a missing test: add one (risk-layer gaps start with a
failing test), or add it here with the reason and the exact expression. (Corrected
2026-11-29: `_buy`'s `order.quantity <= limit` was listed here wrongly; an order exactly at
its cash limit but off the step tells them apart, and a test now kills it.)
