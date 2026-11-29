# 2026-11-29 Rollback went to a week-old image

- **Severity**: medium (no orders or money affected; the incident tool itself was broken)
- **Duration**: since the first deploys (about 23 Nov) → found 29 Nov 10:25 → stabilised 10:40 (redeploy) → fixed in the PR that adds this file
- **Impact**: none on trading (paper, no run due on a Sunday). Prod's job ran a week-old image for about 15 minutes; its smoke check passed. The dashboard kept its revision. Any rollback in a real incident would have gone back a week, not one deploy

## Timeline (UTC)
- 10:24 Acceptance test D6: the agent ran `ops rollback` on prod (owner's go-ahead)
- 10:25 The job moved to `f5040822…` and its smoke passed; the dashboard's update to the same image failed to start (no `serve` command in that image), so it kept its revision. The workflow failed and opened issue #82
- 10:30 The agent redeployed `main` (`deploy`, workflow_dispatch): job and dashboard back on the current image in staging and prod, both dashboards still behind IAP
- 10:40 Every successful deploy since 23 Nov had logged `could not tag the previous image for rollback`, denied `artifactregistry.tags.delete` on `previous-prod`

## Root cause
The deploy recorded the replaced image by moving one fixed tag (`previous-<env>`). Moving a tag deletes it from the old image, which needs `artifactregistry.tags.delete`. The deployer has the registry's writer role, which can create tags but not delete them. So the tag was set once and never moved again, and rollback read a stale image.

The dashboard revision's logs confirm the start failure: the startup probe on port 8080 failed (`HealthCheckContainerError`), as expected from an image older than the dashboard.

## Why the gates didn't catch it
- The deploy treated a failed tag as a warning (a test asserted exactly that), so every deploy stayed green.
- The tests use a fake `gcloud`, which can't know IAM. The only real rollback (staging, 23 Nov) ran when the tag was still fresh.
- No check compared the rollback target with the image before the last deploy.

## What went well
- The rollback's own smoke check and the dashboard's start check stopped a broken image from serving.
- The acceptance plan's D6 found it before any real incident needed it.

## Actions (mechanical, with owners)
| Action | Type (test/check/alert/hook/doc) | PR |
|---|---|---|
| A new tag per deploy (`previous-<env>-<UTC time>`): create only, no deletion needed | check | this PR |
| A failed record fails the deploy (after the dashboard follows) instead of warning | check | this PR |
| Rollback uses the newest timestamped tag and never the stale fixed one | test | this PR |
| Re-run D6 on prod after this PR's deploy has recorded a fresh target | test (acceptance) | done 2026-11-29: passed (acceptance log) |
