#!/usr/bin/env bash
# Put the bot's Cloud Run job (and its dashboard service, if any) back on the image it ran
# before the last deploy, then run a
# `smoke` execution (status only, never logs; ADR-0014). If the smoke fails, the job goes
# back to the image it had. A named digest skips the deploy's checks, so only the owner may
# name one (the ops workflow sets NAMED_ROLLBACK_ALLOWED from the actor).
# Usage: scripts/cloudrun-job-rollback.sh <staging|prod> [image@sha256:...]
# Env: GCP_PROJECT, GCP_REGION, APP_NAME; NAMED_ROLLBACK_ALLOWED=true for a named digest
set -euo pipefail
env="${1:?usage: cloudrun-job-rollback.sh <staging|prod> [image@sha256:...]}"
target="${2:-}"
project="${GCP_PROJECT:?}"; region="${GCP_REGION:?}"; app="${APP_NAME:?}"
job="${app}-${env}"
case "$env" in staging|prod) ;; *) echo "rollback: unknown env $env" >&2; exit 2 ;; esac
registry="${region}-docker.pkg.dev/${project}/${app}/${app}"

gc() { gcloud "$@" --project "$project" --quiet; }

if [ -n "$target" ] && [ "${NAMED_ROLLBACK_ALLOWED:-false}" != true ]; then
  echo "rollback: only the owner may name an image; leave it empty to use the one before the last deploy" >&2
  exit 2
fi
if [ -z "$target" ]; then
  # The newest previous-<env>-<UTC time> tag the deploy recorded. The old fixed previous-<env>
  # tag is never used: it stopped moving after the first deploy and names a stale image.
  tags="$(gc artifacts docker tags list "$registry" --format='value(tag)')"  # a failed read stops here
  recorded="$(sed 's|.*/||' <<<"$tags" | grep -E "^previous-${env}-[0-9]{14}$" | sort || true)"
  # A tag dated in the future would outrank every real deploy forever (the deployer can't delete
  # tags): skip it loudly, never let it choose the target (security review, 2026-11-29).
  latest_real="previous-${env}-$(date -u -d '+10 minutes' +%Y%m%d%H%M%S)"
  for planted in $(awk -v max="$latest_real" '$0 > max' <<<"$recorded"); do
    echo "::warning::rollback: ignoring ${planted}, dated in the future; report it to the owner" >&2
  done
  tag="$(awk -v max="$latest_real" '$0 <= max' <<<"$recorded" | tail -n 1)"
  [ -n "$tag" ] || { echo "rollback: no previous-${env}-<time> image recorded; the owner can name a digest" >&2; exit 1; }
  digest="$(gc artifacts docker images describe "${registry}:${tag}" --format='value(image_summary.digest)')"
  [ -n "$digest" ] || { echo "rollback: ${tag} names no image" >&2; exit 1; }
  echo "rollback: target recorded as ${tag}"
  target="${registry}@${digest}"
fi
[[ "$target" =~ ^${registry//./\\.}@sha256:[0-9a-f]{64}$ ]] \
  || { echo "rollback: expected ${registry}@sha256:<64 hex>, got $target" >&2; exit 2; }

current="$(gc run jobs describe "$job" --region "$region" \
  --format='value(spec.template.spec.template.spec.containers[0].image)')"
echo "rollback: $job ${current##*@} -> ${target##*@}"
gc run jobs update "$job" --region "$region" --image "$target"
if ! timeout "${CHECK_TIMEOUT:-900}" gcloud run jobs execute "$job" --region "$region" --args smoke --wait \
    --project "$project" --quiet; then
  echo "rollback: the smoke execution failed; going back to ${current##*@}" >&2
  gc run jobs update "$job" --region "$region" --image "$current"
  exit 1
fi
echo "rollback: done; $job runs ${target##*@}"

# The dashboard service follows (ADR-0020), only while it is behind IAP; a dashboard problem never
# touches the job, but a public dashboard is reported loudly.
service="${app}-dashboard-${env}"
code=0
bash "$(dirname "$0")/dashboard-check.sh" "$env" || code=$?
case "$code" in
  0) if grep -qx "$service" <<<"$(gc run services list --region "$region" --format='value(metadata.name)')"; then
       gc run services update "$service" --region "$region" --image "$target" \
         || { echo "rollback: DASHBOARD NOT ROLLED BACK: $service keeps its revision; the job is rolled back" >&2; exit 1; }
       echo "rollback: $service runs ${target##*@}"
       bash "$(dirname "$0")/dashboard-check.sh" "$env" || exit 1
     fi ;;
  2|3) echo "rollback: warning: $service not rolled back (see above); the job is rolled back" >&2 ;;
  *) echo "rollback: the job is rolled back; the dashboard needs attention (above)" >&2; exit 1 ;;
esac
