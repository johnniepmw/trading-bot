"""The job's deploy, rollback and flag-override scripts, against a fake `gcloud` (no network).

Phase 2 step 6 (AC13; ADR-0019): image-only updates, a check execution read by status
only, rollback to the previous image on failure, the prod deploy window, and flag writes
that never wipe an override after a read error.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BASH = shutil.which("bash") or "/bin/bash"
REPO = "europe-west2-docker.pkg.dev/p/trading-bot"  # <region>-docker.pkg.dev/<project>/<app>
OLD = f"{REPO}/trading-bot@sha256:{'a' * 64}"
NEW = f"{REPO}/trading-bot@sha256:{'b' * 64}"

# Answers from files in $FAKE_DIR; every call is appended to calls.log.
FAKE_GCLOUD = r"""#!/usr/bin/env python3
import os, sys
d = os.environ["FAKE_DIR"]
a = sys.argv[1:]
def path(name): return os.path.join(d, name)
def read(name, default=""):
    return open(path(name)).read() if os.path.exists(path(name)) else default
with open(path("calls.log"), "a") as log:
    log.write(" ".join(a) + "\n")
cmd = " ".join(a[:3])
if cmd == "run jobs executions" and a[3] == "cancel":
    pass
elif cmd == "run jobs executions":
    if os.path.exists(path("list_fails")):
        sys.exit(1)
    if any(x.startswith("--filter") for x in a):  # as gcloud 2026-11: `:*` is refused
        sys.stderr.write("ERROR: Unknown string format: *\n"); sys.exit(1)
    for name in read("running").split():
        print(name + "\t")  # no completion time: still running
    print("trading-bot-x-done\t2026-11-23T07:16:02.123Z")  # a finished one is never "running"
elif cmd == "run services list":
    if os.path.exists(path("services_list_fails")):
        sys.exit(1)
    print(read("services"))
elif cmd == "run services get-iam-policy":
    print(read("service_policy", "{}"))
elif cmd == "run services describe":
    print(read("service_described", "{}"))
elif cmd == "run services update":
    if os.path.exists(path("service_fails")):
        sys.exit(1)
    open(path("service_image"), "w").write(a[a.index("--image") + 1])
elif cmd == "scheduler jobs describe":
    print(read("scheduler", "PAUSED\t"))
elif cmd == "run jobs describe":
    print(read("image"))
elif cmd == "run jobs update":
    open(path("image"), "w").write(a[a.index("--image") + 1])
elif cmd == "run jobs execute":
    results = read("executions", "ok").split()
    open(path("executions"), "w").write(" ".join(results[1:]) or "ok")
    if results[0] == "hang":
        import time; time.sleep(30)
    sys.exit(0 if results[0] == "ok" else 1)
elif cmd == "artifacts docker tags" and a[3] == "list":
    if os.path.exists(path("tags_list_fails")):
        sys.stderr.write("ERROR: PERMISSION_DENIED\n"); sys.exit(1)
    print(read("tags"))
elif cmd == "artifacts docker tags" and os.path.exists(path("tag_fails")):
    sys.exit(1)
elif cmd == "artifacts docker images":
    print(read("previous_digest"))
elif cmd == "storage objects describe":
    if os.path.exists(path("flags_error")):
        sys.stderr.write(read("flags_error")); sys.exit(1)
    if not os.path.exists(path("flags")):
        sys.stderr.write("ERROR: gs://x/flags.json not found: 404\n"); sys.exit(1)
    print(read("generation", "7"))
elif cmd.startswith("storage cat"):
    print(read("flags"))
elif cmd.startswith("storage rm"):
    if os.path.exists(path("pause_rm_error")):
        sys.stderr.write(read("pause_rm_error")); sys.exit(1)
elif cmd.startswith("storage cp"):
    open(path("written"), "w").write(sys.stdin.read())
"""


@pytest.fixture
def fake(tmp_path: Path) -> Path:
    d = tmp_path / "fake"
    d.mkdir()
    (d / "image").write_text(OLD)
    b = tmp_path / "bin"
    b.mkdir()
    gcloud = b / "gcloud"
    gcloud.write_text(FAKE_GCLOUD)
    gcloud.chmod(0o755)
    return d


def run(fake: Path, script: str, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": f"{fake.parent / 'bin'}:{os.environ['PATH']}",
        "FAKE_DIR": str(fake),
        "GCP_PROJECT": "p",
        "GCP_REGION": "europe-west2",
        "APP_NAME": "trading-bot",
        "AR_REPO": REPO,
        "GITHUB_ACTOR": "owner",
        "CHECK_TIMEOUT": "2",
        **extra,
    }
    return subprocess.run(
        [BASH, str(ROOT / "scripts" / script), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def calls(fake: Path) -> list[str]:
    log = fake / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


def executions(fake: Path) -> list[str]:
    return [c for c in calls(fake) if c.startswith("run jobs execute")]


# --- deploy ---------------------------------------------------------------------------
def test_a_staging_deploy_changes_only_the_image_and_runs_smoke(fake: Path) -> None:
    result = run(fake, "cloudrun-job-deploy.sh", "staging", NEW)
    assert result.returncode == 0, result.stderr
    assert (fake / "image").read_text() == NEW
    updates = [c for c in calls(fake) if c.startswith("run jobs update")]
    assert updates == [
        f"run jobs update trading-bot-staging --region europe-west2 --image {NEW} --project p --quiet"
    ]
    [execution] = executions(fake)
    assert "--args smoke --wait" in execution


def test_a_deploy_records_the_replaced_image_for_rollback_under_a_new_tag(fake: Path) -> None:
    run(fake, "cloudrun-job-deploy.sh", "staging", NEW)
    tag = rf"{re.escape(REPO)}/trading-bot:previous-staging-\d{{14}}"
    pattern = rf"artifacts docker tags add {re.escape(OLD)} {tag} --project p --quiet"
    assert [c for c in calls(fake) if re.fullmatch(pattern, c)]


def test_a_failed_check_rolls_the_job_back(fake: Path) -> None:
    (fake / "executions").write_text("fail")
    result = run(fake, "cloudrun-job-deploy.sh", "staging", NEW)
    assert result.returncode == 1
    assert (fake / "image").read_text() == OLD
    assert not [c for c in calls(fake) if "tags add" in c]


def test_the_placeholder_image_is_not_recorded_as_a_rollback_target(fake: Path) -> None:
    (fake / "image").write_text("us-docker.pkg.dev/cloudrun/container/job:latest")
    assert run(fake, "cloudrun-job-deploy.sh", "staging", NEW).returncode == 0
    assert not [c for c in calls(fake) if "tags add" in c]


@pytest.mark.parametrize("image", [f"{REPO}/trading-bot:latest", "elsewhere/trading-bot@sha256:" + "c" * 64])
def test_only_a_digest_from_our_registry_is_deployed(fake: Path, image: str) -> None:
    assert run(fake, "cloudrun-job-deploy.sh", "staging", image).returncode == 2
    assert calls(fake) == []


def test_a_prod_deploy_runs_a_dry_run_against_prod(fake: Path) -> None:
    assert run(fake, "cloudrun-job-deploy.sh", "prod", NEW).returncode == 0
    [execution] = executions(fake)
    assert (
        execution.startswith("run jobs execute trading-bot-prod")
        and "--args run,--dry-run,--deploy-check --wait" in execution
    )


def test_a_prod_deploy_waits_while_an_execution_runs(fake: Path) -> None:
    (fake / "running").write_text("trading-bot-prod-abc12")
    result = run(fake, "cloudrun-job-deploy.sh", "prod", NEW)
    assert result.returncode == 75
    assert (fake / "image").read_text() == OLD
    assert "is running" in result.stderr


def test_a_prod_deploy_waits_when_the_next_run_is_close(fake: Path) -> None:
    soon = (datetime.now(UTC) + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (fake / "scheduler").write_text(f"ENABLED\t{soon}")
    result = run(fake, "cloudrun-job-deploy.sh", "prod", NEW)
    assert result.returncode == 75
    assert (fake / "image").read_text() == OLD


def test_a_prod_deploy_goes_ahead_when_the_next_run_is_far(fake: Path) -> None:
    later = (datetime.now(UTC) + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (fake / "scheduler").write_text(f"ENABLED\t{later}")
    assert run(fake, "cloudrun-job-deploy.sh", "prod", NEW).returncode == 0
    assert (fake / "image").read_text() == NEW


def test_staging_has_no_deploy_window(fake: Path) -> None:
    (fake / "running").write_text("trading-bot-staging-x")
    assert run(fake, "cloudrun-job-deploy.sh", "staging", NEW).returncode == 0


# --- rollback ---------------------------------------------------------------------------
TAGS = "projects/p/locations/europe-west2/repositories/trading-bot/packages/trading-bot/tags/"


def recorded(fake: Path, *tags: str) -> None:
    """The deploy's recorded rollback tags, and the digest any described tag resolves to."""
    (fake / "tags").write_text("\n".join(TAGS + t for t in tags))
    (fake / "previous_digest").write_text("sha256:" + "a" * 64)


def test_rollback_uses_the_newest_recorded_tag_for_its_env(fake: Path) -> None:
    (fake / "image").write_text(NEW)
    recorded(
        fake,
        "previous-prod-20261129102500",
        "previous-prod-20261128070000",
        "previous-staging-20261130000000",
        "previous-prod",
    )
    assert run(fake, "cloudrun-job-rollback.sh", "prod").returncode == 0
    assert [c for c in calls(fake) if "images describe" in c and ":previous-prod-20261129102500 " in c]


def test_a_failed_tag_listing_stops_the_rollback_as_a_failure_not_as_nothing_recorded(fake: Path) -> None:
    (fake / "image").write_text(NEW)
    (fake / "tags_list_fails").write_text("")
    result = run(fake, "cloudrun-job-rollback.sh", "prod")
    assert result.returncode != 0 and "PERMISSION_DENIED" in result.stderr
    assert "no previous-prod" not in result.stderr
    assert (fake / "image").read_text() == NEW


def test_rollback_skips_a_tag_dated_in_the_future_and_says_so(fake: Path) -> None:
    (fake / "image").write_text(NEW)
    recorded(fake, "previous-prod-99991231235959", "previous-prod-20261129102500")
    result = run(fake, "cloudrun-job-rollback.sh", "prod")
    assert result.returncode == 0, result.stderr
    assert "ignoring previous-prod-99991231235959" in result.stderr
    assert [c for c in calls(fake) if "images describe" in c and ":previous-prod-20261129102500 " in c]


def test_rollback_never_uses_the_stale_fixed_tag(fake: Path) -> None:
    (fake / "image").write_text(NEW)
    recorded(fake, "previous-prod")
    result = run(fake, "cloudrun-job-rollback.sh", "prod")
    assert result.returncode == 1 and "no previous-prod-<time> image recorded" in result.stderr
    assert (fake / "image").read_text() == NEW


def test_rollback_returns_to_the_recorded_previous_image(fake: Path) -> None:
    (fake / "image").write_text(NEW)
    recorded(fake, "previous-prod-20261129102500")
    result = run(fake, "cloudrun-job-rollback.sh", "prod")
    assert result.returncode == 0, result.stderr
    assert (fake / "image").read_text() == OLD
    [execution] = executions(fake)
    assert "--args smoke --wait" in execution


def test_rollback_without_a_recorded_image_changes_nothing(fake: Path) -> None:
    (fake / "image").write_text(NEW)
    assert run(fake, "cloudrun-job-rollback.sh", "prod").returncode == 1
    assert (fake / "image").read_text() == NEW


def test_rollback_to_a_named_digest(fake: Path) -> None:
    (fake / "image").write_text(NEW)
    assert (
        run(fake, "cloudrun-job-rollback.sh", "staging", OLD, NAMED_ROLLBACK_ALLOWED="true").returncode == 0
    )
    assert (fake / "image").read_text() == OLD


# --- flag overrides -----------------------------------------------------------------------
def test_kill_keeps_other_overrides_and_writes_with_a_generation_match(fake: Path) -> None:
    (fake / "flags").write_text('{"overrides": {"other": true}}')
    result = run(fake, "flag-override.sh", "prod", "kill", "new-orders")
    assert result.returncode == 0, result.stderr
    assert json.loads((fake / "written").read_text())["overrides"] == {"other": True, "new-orders": False}
    assert next(c for c in calls(fake) if c.startswith("storage cp")).endswith("--if-generation-match=7")


def test_a_read_error_never_wipes_existing_overrides(fake: Path) -> None:
    (fake / "flags").write_text('{"overrides": {"new-orders": false}}')
    (fake / "flags_error").write_text(
        "ERROR: (gcloud.storage.objects.describe) HTTPError 503: backend error\n"
    )
    result = run(fake, "flag-override.sh", "prod", "restore", "new-orders")
    assert result.returncode == 1
    assert not (fake / "written").exists()
    assert "nothing changed" in result.stderr


def test_a_missing_object_starts_from_no_overrides_and_must_still_be_missing(fake: Path) -> None:
    result = run(fake, "flag-override.sh", "staging", "kill", "new-orders")
    assert result.returncode == 0, result.stderr
    assert json.loads((fake / "written").read_text())["overrides"] == {"new-orders": False}
    assert next(c for c in calls(fake) if c.startswith("storage cp")).endswith("--if-generation-match=0")


def test_a_malformed_object_is_left_alone(fake: Path) -> None:
    (fake / "flags").write_text('{"overrides": "on"}')
    assert run(fake, "flag-override.sh", "prod", "kill", "new-orders").returncode == 1
    assert not (fake / "written").exists()


# --- from step 6's security review ----------------------------------------------------------
def test_a_hung_check_execution_is_cancelled_and_rolled_back(fake: Path) -> None:
    (fake / "executions").write_text("hang")
    (fake / "running").write_text("trading-bot-staging-hung1")  # what the hung check leaves behind
    result = run(fake, "cloudrun-job-deploy.sh", "staging", NEW)
    assert result.returncode != 0
    assert (fake / "image").read_text() == OLD
    assert (
        "run jobs executions cancel trading-bot-staging-hung1 --region europe-west2 --project p --quiet"
        in calls(fake)
    )


def test_the_registry_comes_from_the_project_not_a_variable(fake: Path) -> None:
    foreign = "docker.io/x/trading-bot@sha256:" + "d" * 64
    assert run(fake, "cloudrun-job-deploy.sh", "staging", foreign, AR_REPO="docker.io/x").returncode == 2
    assert (fake / "image").read_text() == OLD


def test_a_short_digest_is_refused(fake: Path) -> None:
    assert run(fake, "cloudrun-job-deploy.sh", "staging", f"{REPO}/trading-bot@sha256:abc").returncode == 2


@pytest.mark.parametrize("state", ["UPDATE_FAILED", "", "ENABLING"])
def test_a_scheduler_that_isnt_plainly_paused_needs_a_known_next_run(fake: Path, state: str) -> None:
    (fake / "scheduler").write_text(f"{state}\t")
    assert run(fake, "cloudrun-job-deploy.sh", "prod", NEW).returncode != 0
    assert (fake / "image").read_text() == OLD


def test_a_failed_read_of_running_executions_refuses_the_deploy(fake: Path) -> None:
    (fake / "list_fails").write_text("")
    assert run(fake, "cloudrun-job-deploy.sh", "prod", NEW).returncode != 0
    assert (fake / "image").read_text() == OLD


def test_redeploying_the_same_image_keeps_the_rollback_target(fake: Path) -> None:
    (fake / "image").write_text(NEW)
    assert run(fake, "cloudrun-job-deploy.sh", "staging", NEW).returncode == 0
    assert not [c for c in calls(fake) if "tags add" in c]


def test_a_failed_rollback_record_fails_the_deploy_after_the_dashboard_follows(fake: Path) -> None:
    dashboard(fake)
    (fake / "tag_fails").write_text("")
    result = run(fake, "cloudrun-job-deploy.sh", "staging", NEW)
    assert result.returncode == 1
    assert "ROLLBACK TARGET NOT RECORDED" in result.stderr
    assert (fake / "image").read_text() == NEW  # the checked image stays
    assert (fake / "service_image").read_text() == NEW


def test_a_rollback_whose_smoke_fails_goes_back(fake: Path) -> None:
    (fake / "image").write_text(NEW)
    recorded(fake, "previous-prod-20261129102500")
    (fake / "executions").write_text("fail")
    assert run(fake, "cloudrun-job-rollback.sh", "prod").returncode == 1
    assert (fake / "image").read_text() == NEW


def test_a_named_rollback_digest_needs_the_owner(fake: Path) -> None:
    (fake / "image").write_text(NEW)
    result = run(fake, "cloudrun-job-rollback.sh", "prod", OLD, NAMED_ROLLBACK_ALLOWED="false")
    assert result.returncode == 2
    assert (fake / "image").read_text() == NEW


# --- clearing pause requests (owner only; step 7b) ------------------------------------------
def test_the_owner_clears_every_pause_request(fake: Path) -> None:
    result = run(fake, "pause-clear.sh", "prod", OWNER="true")
    assert result.returncode == 0, result.stderr
    assert "storage rm gs://p-pause-prod/** --project p --quiet" in calls(fake)


def test_nobody_else_can_clear_a_pause(fake: Path) -> None:
    result = run(fake, "pause-clear.sh", "prod", OWNER="false")
    assert result.returncode == 2
    assert calls(fake) == []


def test_clearing_when_nothing_is_paused_is_fine(fake: Path) -> None:
    (fake / "pause_rm_error").write_text(
        "ERROR: (gcloud.storage.rm) The following URLs matched no objects or files:\n"
    )
    assert run(fake, "pause-clear.sh", "staging", OWNER="true").returncode == 0


def test_a_failed_clear_is_reported(fake: Path) -> None:
    (fake / "pause_rm_error").write_text("ERROR: (gcloud.storage.rm) HTTPError 403: denied\n")
    result = run(fake, "pause-clear.sh", "staging", OWNER="true")
    assert result.returncode == 1
    assert "still paused" in result.stderr


# --- the dashboard service follows the job (ADR-0020) ----------------------------------
BEHIND_IAP = '{"metadata": {"annotations": {"run.googleapis.com/iap-enabled": "true"}}}'


def dashboard(fake: Path, env: str = "staging", *, iap: bool = True) -> None:
    (fake / "services").write_text(f"other-service\ntrading-bot-dashboard-{env}\n")
    if iap:
        (fake / "service_described").write_text(BEHIND_IAP)


def test_without_a_dashboard_service_a_deploy_only_moves_the_job(fake: Path) -> None:
    result = run(fake, "cloudrun-job-deploy.sh", "staging", NEW)
    assert result.returncode == 0
    assert "no trading-bot-dashboard-staging yet" in result.stdout
    assert not (fake / "service_image").exists()


def test_the_dashboard_follows_the_job_after_its_check_passes(fake: Path) -> None:
    dashboard(fake)
    assert run(fake, "cloudrun-job-deploy.sh", "staging", NEW).returncode == 0
    assert (fake / "service_image").read_text() == NEW
    assert (fake / "image").read_text() == NEW


def test_a_failed_job_check_never_moves_the_dashboard(fake: Path) -> None:
    dashboard(fake)
    (fake / "executions").write_text("fail")
    assert run(fake, "cloudrun-job-deploy.sh", "staging", NEW).returncode == 1
    assert not (fake / "service_image").exists()
    assert (fake / "image").read_text() == OLD


@pytest.mark.parametrize("failure", ["service_fails"])
def test_a_dashboard_failure_fails_the_deploy_but_leaves_the_job_on_its_new_image(
    fake: Path, failure: str
) -> None:
    dashboard(fake)
    (fake / failure).write_text("")
    result = run(fake, "cloudrun-job-deploy.sh", "staging", NEW)
    assert result.returncode == 1
    assert "DASHBOARD NOT UPDATED" in result.stderr
    assert (fake / "image").read_text() == NEW  # the checked job is never reverted for it


def test_a_rollback_moves_the_dashboard_too(fake: Path) -> None:
    (fake / "image").write_text(NEW)
    recorded(fake, "previous-prod-20261129102500")
    dashboard(fake, "prod")
    assert run(fake, "cloudrun-job-rollback.sh", "prod").returncode == 0
    assert (fake / "service_image").read_text() == OLD


def test_a_failed_dashboard_rollback_leaves_the_job_rolled_back(fake: Path) -> None:
    (fake / "image").write_text(NEW)
    recorded(fake, "previous-prod-20261129102500")
    dashboard(fake, "prod")
    (fake / "service_fails").write_text("")
    result = run(fake, "cloudrun-job-rollback.sh", "prod")
    assert result.returncode == 1
    assert "DASHBOARD NOT ROLLED BACK" in result.stderr
    assert (fake / "image").read_text() == OLD


def test_a_failed_check_skips_the_dashboard_with_a_warning_and_never_blocks_the_job(fake: Path) -> None:
    (fake / "services_list_fails").write_text("")
    result = run(fake, "cloudrun-job-deploy.sh", "staging", NEW)
    assert result.returncode == 0
    assert "couldn't check it" in result.stderr
    assert (fake / "image").read_text() == NEW


def test_a_dashboard_without_iap_keeps_its_placeholder(fake: Path) -> None:
    dashboard(fake, iap=False)
    result = run(fake, "cloudrun-job-deploy.sh", "staging", NEW)
    assert result.returncode == 0
    assert "IAP is off" in result.stderr
    assert not (fake / "service_image").exists()


def test_a_rollback_skips_a_dashboard_it_cant_check(fake: Path) -> None:
    (fake / "image").write_text(NEW)
    recorded(fake, "previous-prod-20261129102500")
    (fake / "services_list_fails").write_text("")
    result = run(fake, "cloudrun-job-rollback.sh", "prod")
    assert result.returncode == 0
    assert (fake / "image").read_text() == OLD


@pytest.mark.parametrize(
    ("file", "content"),
    [
        ("service_policy", '{"bindings": [{"members": ["allUsers"], "role": "roles/run.invoker"}]}'),
        (
            "service_policy",
            '{"bindings": [{"members": ["allAuthenticatedUsers"], "role": "roles/run.invoker"}]}',
        ),
        (
            "service_described",
            '{"metadata": {"annotations": {"run.googleapis.com/invoker-iam-disabled": "true"}}}',
        ),
    ],
)
def test_a_public_dashboard_fails_the_deploy_loudly(fake: Path, file: str, content: str) -> None:
    dashboard(fake)
    (fake / file).write_text(content)
    result = run(fake, "cloudrun-job-deploy.sh", "staging", NEW)
    assert result.returncode == 1
    assert "DASHBOARD IS PUBLIC" in result.stderr
    assert (fake / "image").read_text() == NEW  # the job is unaffected


def test_a_public_dashboard_fails_a_rollback_loudly(fake: Path) -> None:
    (fake / "image").write_text(NEW)
    recorded(fake, "previous-prod-20261129102500")
    dashboard(fake, "prod")
    (fake / "service_policy").write_text('{"bindings": [{"members": ["allUsers"]}]}')
    result = run(fake, "cloudrun-job-rollback.sh", "prod")
    assert result.returncode == 1
    assert "DASHBOARD IS PUBLIC" in result.stderr
    assert (fake / "image").read_text() == OLD


# --- the read-only dashboard check (deploys, rollbacks, after infra applies, nightly) -----------
@pytest.mark.parametrize(
    ("setup", "code"),
    [
        ({}, 0),  # no dashboard yet
        ({"services": "trading-bot-dashboard-prod\n", "service_described": BEHIND_IAP}, 0),
        ({"services": "trading-bot-dashboard-prod\n"}, 3),  # private, IAP off
        ({"services_list_fails": ""}, 2),
        (
            {
                "services": "trading-bot-dashboard-prod\n",
                "service_described": BEHIND_IAP,
                "service_policy": '{"bindings": [{"members": ["allUsers"]}]}',
            },
            1,
        ),
        (
            {
                "services": "trading-bot-dashboard-prod\n",
                "service_described": '{"spec": {"invokerIamDisabled": true}, ' + BEHIND_IAP[1:],
            },
            1,
        ),
    ],
    ids=["no-service", "behind-iap", "iap-off", "cant-list", "public-member", "invoker-iam-off"],
)
def test_the_dashboard_check(fake: Path, setup: dict[str, str], code: int) -> None:
    for name, content in setup.items():
        (fake / name).write_text(content)
    assert run(fake, "dashboard-check.sh", "prod").returncode == code
    assert not any("update" in c or "set-iam" in c or "remove" in c for c in calls(fake))  # read-only
