"""Dry run of the release workflow before the tag push (Refs #3121).

``release.yml`` starts on a tag push ``v*`` (job ``build-and-push``: build,
scan, sign, promote to the release tags, verify public pullability) and by hand
with the target version (job ``dry-run``: build and scan only). The dry run
must not sign, write registry tags or check public pullability, and it refuses
to start in a public repository, because the image it pushes by digest is
unsigned. Its scan report carries an own artifact name and the scanned commit.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.architecture

WORKFLOW_PATH = Path(".github/workflows/release.yml")
RELEASE_JOB = "build-and-push"
DRY_RUN_JOB = "dry-run"
REFUSE_STEP = "Refuse the dry run outside the private Stage repository"
VERSION_STEP = "Validate the dry-run version"
CANDIDATE_STEP = "Check that the candidate is the release commit"
GIVEN_STATE_STEP = "Check the recorded database state"
DRY_RUN_STATE_STEP = "Read the database state of the green dry run"
SCAN_STEP = "Scan the image and the third-party images"


def _workflow() -> dict:
    if not WORKFLOW_PATH.exists():
        pytest.skip(".github/workflows/release.yml is excluded from this release tree")
    return yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))


def _triggers(workflow: dict) -> dict:
    # PyYAML reads the bare key ``on`` as the boolean True.
    return workflow.get(True) or workflow.get("on") or {}


def _job(name: str) -> dict:
    return _workflow()["jobs"][name]


def _step(job: dict, name: str) -> dict:
    return next(step for step in job["steps"] if step.get("name") == name)


def _build(job: dict) -> dict:
    return next(step for step in job["steps"] if step.get("id") == "build")


def _scan(job: dict) -> dict:
    return next(step for step in job["steps"] if "scan_images.py" in str(step.get("run", "")))


def _upload(job: dict) -> dict:
    return next(step for step in job["steps"] if "upload-artifact" in str(step.get("uses", "")))


def _run_step(step: dict, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        # GitHub Actions runs `run:` blocks with `bash -e -o pipefail`.
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", str(step["run"])],
        cwd=cwd,
        env={**os.environ, **env},
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )


class TestTriggers:
    def test_tag_push_trigger_is_unchanged(self):
        assert _triggers(_workflow())["push"] == {"tags": ["v*"]}

    def test_manual_start_requires_the_target_version_and_the_recorded_verdict(self):
        inputs = _triggers(_workflow())["workflow_dispatch"]["inputs"]
        assert set(inputs) == {"version", "database", "judged_at"}
        for name, value in inputs.items():
            assert (value["required"], value["type"]) == (True, "string"), name
            assert "default" not in value, name

    def test_each_job_is_bound_to_its_event(self):
        jobs = _workflow()["jobs"]
        assert set(jobs) == {RELEASE_JOB, DRY_RUN_JOB}
        assert jobs[RELEASE_JOB]["if"] == "github.event_name == 'push'"
        assert jobs[DRY_RUN_JOB]["if"] == "github.event_name == 'workflow_dispatch'"


class TestDryRunPublishesNothing:
    def test_no_signature_no_registry_tags_no_pullability_check(self):
        text = yaml.safe_dump(_job(DRY_RUN_JOB))
        assert "cosign" not in text
        assert "imagetools create" not in text
        assert "--tag" not in text
        assert "publicly pullable" not in text
        assert "ghcr.io/token" not in text

    def test_signature_promotion_and_pullability_check_stay_in_the_tag_push_job(self):
        steps = _job(RELEASE_JOB)["steps"]
        runs = [str(step.get("run", "")) for step in steps]
        assert any("cosign sign" in run for run in runs)
        assert any("imagetools create" in run for run in runs)
        assert any(step.get("name") == "Verify the image is publicly pullable" for step in steps)

    def test_dry_run_has_no_oidc_token_to_sign_with(self):
        assert _job(DRY_RUN_JOB)["permissions"] == {"contents": "read", "packages": "write"}

    def test_dry_run_pushes_by_digest_only(self):
        build = _build(_job(DRY_RUN_JOB))
        assert "tags" not in build["with"]
        assert "push-by-digest=true" in build["with"]["outputs"]


class TestDryRunMatchesTheRelease:
    """The dry run is only worth something while it builds and scans like the release."""

    def test_build_inputs_differ_only_in_the_version(self):
        release = dict(_build(_job(RELEASE_JOB))["with"])
        dry_run = dict(_build(_job(DRY_RUN_JOB))["with"])
        release_args = release.pop("build-args").splitlines()
        dry_run_args = dry_run.pop("build-args").splitlines()
        assert dry_run == release
        assert [a for a in release_args if not a.startswith("APP_VERSION=")] == [
            a for a in dry_run_args if not a.startswith("APP_VERSION=")
        ]
        assert "APP_VERSION=${{ github.ref_name }}" in release_args
        assert "APP_VERSION=v${{ inputs.version }}" in dry_run_args

    def test_actions_are_pinned_like_in_the_release_job(self):
        release = {str(step["uses"]) for step in _job(RELEASE_JOB)["steps"] if "uses" in step}
        dry_run = {str(step["uses"]) for step in _job(DRY_RUN_JOB)["steps"] if "uses" in step}
        assert dry_run <= release, sorted(dry_run - release)

    def test_runner_and_timeout_match(self):
        release, dry_run = _job(RELEASE_JOB), _job(DRY_RUN_JOB)
        assert dry_run["runs-on"] == release["runs-on"]
        assert dry_run["timeout-minutes"] == release["timeout-minutes"]

    def test_scan_runs_the_release_gate_and_names_kind_and_commit(self):
        release_scan, dry_run_scan = _scan(_job(RELEASE_JOB)), _scan(_job(DRY_RUN_JOB))
        gate = '--require-app-image --app-image "${IMAGE}@${DIGEST}" --out-dir image-scan'
        assert gate in release_scan["run"] and gate in dry_run_scan["run"]
        assert dry_run_scan["env"] == release_scan["env"]
        assert '--run-kind release --source-commit "${GITHUB_SHA}"' in release_scan["run"]
        assert '--run-kind dry-run --source-commit "${GITHUB_SHA}"' in dry_run_scan["run"]
        assert dry_run_scan.get("continue-on-error", False) is False

    def test_order_guards_build_scan_upload(self):
        steps = _job(DRY_RUN_JOB)["steps"]
        names = [step.get("name") for step in steps]
        checkout = next(i for i, step in enumerate(steps) if str(step.get("uses", "")).startswith("actions/checkout@"))
        assert names[:2] == [REFUSE_STEP, VERSION_STEP]
        assert checkout < names.index(CANDIDATE_STEP) < names.index(GIVEN_STATE_STEP)
        build = steps.index(_build(_job(DRY_RUN_JOB)))
        assert names.index(GIVEN_STATE_STEP) < build
        assert build < steps.index(_scan(_job(DRY_RUN_JOB))) < steps.index(_upload(_job(DRY_RUN_JOB)))
        assert steps[-1] == _upload(_job(DRY_RUN_JOB))


#: The steps of the dry run in their fixed order: a name for its own steps, the action for shared ones.
UPLOAD_STEP = "actions/upload-artifact"
DRY_RUN_STEPS = (
    REFUSE_STEP,
    VERSION_STEP,
    "actions/checkout",
    CANDIDATE_STEP,
    GIVEN_STATE_STEP,
    "docker/setup-qemu-action",
    "docker/setup-buildx-action",
    "docker/login-action",
    "docker/build-push-action",
    SCAN_STEP,
    UPLOAD_STEP,
)
#: Steps the dry run shares with the release job; they must be the same as whole values.
SHARED_ACTIONS = ("actions/checkout", "docker/setup-qemu-action", "docker/setup-buildx-action", "docker/login-action")
#: Job keys of the dry run; anything else (env, defaults, container, continue-on-error, ...) is a drift.
DRY_RUN_JOB_KEYS = {"if", "runs-on", "timeout-minutes", "permissions", "steps"}
#: Keys of each dry-run step as they are today; anything else (shell, working-directory, ...) is a drift.
DRY_RUN_STEP_KEYS = {
    REFUSE_STEP: {"name", "env", "run"},
    VERSION_STEP: {"name", "env", "run"},
    "actions/checkout": {"uses"},
    CANDIDATE_STEP: {"name", "env", "run"},
    GIVEN_STATE_STEP: {"id", "name", "env", "run"},
    "docker/setup-qemu-action": {"name", "uses"},
    "docker/setup-buildx-action": {"name", "uses"},
    "docker/login-action": {"uses", "with"},
    "docker/build-push-action": {"id", "uses", "with"},
    SCAN_STEP: {"name", "env", "run"},
    UPLOAD_STEP: {"if", "name", "uses", "with"},
}
#: Variable names in the env of each dry-run step as they are today; another one (BASH_ENV, ...) is a drift.
DRY_RUN_STEP_ENV = {
    REFUSE_STEP: {"REPOSITORY_PRIVATE", "REPOSITORY"},
    VERSION_STEP: {"VERSION"},
    CANDIDATE_STEP: {"VERSION"},
    GIVEN_STATE_STEP: {"DATABASE", "JUDGED_AT"},
    SCAN_STEP: {"DIGEST", "IMAGE", "DATABASE", "JUDGED_AT"},
}
#: The scan step of the release job takes the same names: the job signs only after this step.
RELEASE_SCAN_ENV = {"DIGEST", "IMAGE", "DATABASE", "JUDGED_AT"}
#: Top-level keys of release.yml; defaults or env there would change every step of both jobs.
WORKFLOW_KEYS = {"name", "on", "jobs"}


def _step_key(step: dict) -> str:
    return str(step["uses"]).split("@", 1)[0] if "uses" in step else str(step.get("name"))


def _without_app_version(build: dict) -> dict:
    step = {**build, "with": dict(build["with"])}
    step["with"]["build-args"] = [
        a for a in build["with"]["build-args"].splitlines() if not a.startswith("APP_VERSION=")
    ]
    return step


def drift(workflow: dict) -> list[str]:
    """Where the dry run builds or scans differently from the release (Refs #3121).

    The dry run has exactly the steps of ``DRY_RUN_STEPS`` in that order, each with exactly the keys of
    ``DRY_RUN_STEP_KEYS`` (no ``shell``, no ``working-directory``) and exactly the env names of
    ``DRY_RUN_STEP_ENV`` (no ``BASH_ENV``), and no further job settings; the scan step of the release job
    has exactly the env names of ``RELEASE_SCAN_ENV``; the
    workflow has exactly the top-level keys of ``WORKFLOW_KEYS`` (no ``defaults``, no ``env``).
    Shared steps are compared as whole values: the checkout, QEMU, Buildx and login steps without any
    difference, the build only up to ``APP_VERSION``, the single scan step only up to its run kind, the
    upload only up to the artifact name. No step of the dry run may be allowed to fail or be conditional,
    except the report upload with exactly ``always()``; build and scan are held to that in both jobs. No
    step of the dry run writes to ``$GITHUB_ENV`` or ``$GITHUB_PATH``.
    """
    release, dry_run = workflow["jobs"][RELEASE_JOB], workflow["jobs"][DRY_RUN_JOB]
    problems = []
    # PyYAML reads the bare key ``on`` as the boolean True.
    top_level = {"on" if key is True else key for key in workflow}
    if top_level != WORKFLOW_KEYS:
        problems.append(f"workflow top-level keys differ: {sorted(map(str, top_level ^ WORKFLOW_KEYS))}")
    if set(dry_run) != DRY_RUN_JOB_KEYS:
        problems.append(f"dry-run job settings differ: {sorted(set(dry_run) ^ DRY_RUN_JOB_KEYS)}")
    if dry_run.get("if") != "github.event_name == 'workflow_dispatch'":
        problems.append(f"dry-run job condition is {dry_run.get('if')!r}")
    for key in ("runs-on", "timeout-minutes"):
        if dry_run.get(key) != release.get(key):
            problems.append(f"dry-run {key} differs")
    keys = [_step_key(step) for step in dry_run["steps"]]
    if tuple(keys) != DRY_RUN_STEPS:
        problems.append(f"dry-run steps differ from the fixed list: {keys}")
    for step in dry_run["steps"]:
        key = _step_key(step)
        if key in DRY_RUN_STEP_KEYS and set(step) != DRY_RUN_STEP_KEYS[key]:
            problems.append(f"dry-run step {key!r} keys differ: {sorted(set(step) ^ DRY_RUN_STEP_KEYS[key])}")
        names = set(step.get("env") or {})
        if key in DRY_RUN_STEP_ENV and names != DRY_RUN_STEP_ENV[key]:
            problems.append(f"dry-run step {key!r} env names differ: {sorted(names ^ DRY_RUN_STEP_ENV[key])}")
    release_scan_names = set(_scan(release).get("env") or {})
    if release_scan_names != RELEASE_SCAN_ENV:
        problems.append(f"{RELEASE_JOB}: scan step env names differ: {sorted(release_scan_names ^ RELEASE_SCAN_ENV)}")
    scans = [step for step in dry_run["steps"] if "scan_images.py" in str(step.get("run", ""))]
    if len(scans) != 1:
        problems.append(f"dry-run has {len(scans)} scan steps")
    for step in dry_run["steps"]:
        if any(name in str(step.get("run", "")) for name in ("GITHUB_ENV", "GITHUB_PATH")):
            problems.append(f"dry-run step {_step_key(step)!r} writes to the job environment")
    # Only the report upload needs a condition (``always()``, so a red scan still leaves its report);
    # on any other step a condition or an allowed failure would lift a check, the binding to Stage first.
    for step in dry_run["steps"]:
        key = _step_key(step)
        if key == UPLOAD_STEP and step.get("if") != "always()":
            problems.append(f"dry-run step {key!r} has if: {step.get('if')!r}, not always()")
        for setting in ("continue-on-error",) if key == UPLOAD_STEP else ("if", "continue-on-error"):
            if setting in step:
                problems.append(f"dry-run step {key!r} has {setting}: {step[setting]!r}")
    for job_name, job in ((RELEASE_JOB, release), (DRY_RUN_JOB, dry_run)):
        for kind, step in (("build", _build(job)), ("scan", _scan(job))):
            for key in ("if", "continue-on-error"):
                if key in step:
                    problems.append(f"{job_name}: {kind} step has {key}: {step[key]!r}")
    release_by_key = {_step_key(step): step for step in release["steps"]}
    for step in dry_run["steps"]:
        key = _step_key(step)
        if key in SHARED_ACTIONS and step != release_by_key.get(key):
            problems.append(f"{key} differs from the release job: {step!r}")
    release_scan, dry_run_scan = _scan(release), _scan(dry_run)
    if "--run-kind release " not in release_scan["run"]:
        problems.append("release scan does not name its run kind")
    expected_scan = {**release_scan, "run": release_scan["run"].replace("--run-kind release ", "--run-kind dry-run ")}
    if dry_run_scan != expected_scan:
        problems.append(f"scan step differs beyond the run kind: {dry_run_scan!r}")
    release_build, dry_run_build = _without_app_version(_build(release)), _without_app_version(_build(dry_run))
    if dry_run_build != release_build:
        problems.append(f"build step differs beyond APP_VERSION: {dry_run_build!r}")
    release_upload, dry_run_upload = _upload(release), _upload(dry_run)
    strip_name = lambda step: {**step, "with": {k: v for k, v in step["with"].items() if k != "name"}}  # noqa: E731
    if strip_name(dry_run_upload) != strip_name(release_upload):
        problems.append("upload step differs beyond the artifact name")
    return problems


def _mutate(edit) -> dict:
    """Apply ``edit`` to the dry-run job, or to the whole workflow when it is marked ``_on_workflow``."""
    workflow = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8")) if WORKFLOW_PATH.exists() else _workflow()
    edit(workflow if getattr(edit, "on_workflow", False) else workflow["jobs"][DRY_RUN_JOB])
    return workflow


def _on_workflow(edit):
    edit.on_workflow = True
    return edit


def _append_to_scan(text: str):
    def edit(job):
        _scan(job)["run"] = _scan(job)["run"].rstrip() + text

    return edit


def _set(step_of, key, value):
    def edit(job):
        step_of(job)[key] = value

    return edit


def _build_with(key, value):
    def edit(job):
        _build(job)["with"][key] = value

    return edit


def _extra_build_arg(job):
    _build(job)["with"]["build-args"] += "\nEXTRA=1"


def _job_env(job):
    job["env"] = {"IMAGE_SCAN_TRIVY_IMAGE": "ghcr.io/example/trivy@sha256:" + "0" * 64}


def _github_env_step(job):
    scan = job["steps"].index(_scan(job))
    job["steps"].insert(scan, {"run": 'echo "IMAGE_SCAN_TRIVY_IMAGE=other" >> "$GITHUB_ENV"'})


def _second_scan(job):
    scan = dict(_scan(job))
    scan["run"] = scan["run"].replace("--require-app-image ", "")
    job["steps"].insert(job["steps"].index(_scan(job)) + 1, scan)


def _replace_exceptions(job):
    job["steps"].insert(
        job["steps"].index(_scan(job)), {"run": "echo '{\"exceptions\": []}' > scripts/image_scan_exceptions.json"}
    )


def _strip_compose(job):
    job["steps"].insert(job["steps"].index(_scan(job)), {"run": "sed -i '/image:/d' docker-compose.prod.yml"})


def _job_continue_on_error(job):
    job["continue-on-error"] = True


def _container(job):
    job["container"] = "ubuntu:24.04"


def _drop_qemu(job):
    job["steps"] = [step for step in job["steps"] if "setup-qemu-action" not in str(step.get("uses", ""))]


def _build_env(job):
    _build(job)["env"] = {"DOCKER_BUILDKIT": "0"}


def _refusal_shell(job):
    """M18: GitHub would run the refusal through ``true`` instead of bash."""
    _step(job, REFUSE_STEP)["shell"] = "true {0}"


def _refusal_working_directory(job):
    _step(job, REFUSE_STEP)["working-directory"] = "elsewhere"


@_on_workflow
def _workflow_default_shell(workflow):
    """M19: every ``run`` step of both jobs would go through ``true``."""
    workflow["defaults"] = {"run": {"shell": "true {0}"}}


def _candidate_bash_env(job):
    """M20: bash reads BASH_ENV before the script, so a file ending in ``exit 0`` would skip the check."""
    _step(job, CANDIDATE_STEP)["env"]["BASH_ENV"] = ".github/skip.sh"


@_on_workflow
def _both_scans_bash_env(workflow):
    """M23: the same change on both scan steps keeps them equal; the release job would sign unscanned."""
    for job in workflow["jobs"].values():
        _scan(job)["env"]["BASH_ENV"] = ".github/skip.sh"


@_on_workflow
def _workflow_env(workflow):
    workflow["env"] = {"IMAGE_SCAN_TRIVY_IMAGE": "ghcr.io/example/trivy@sha256:" + "0" * 64}


def _checkout_ref(job):
    step = next(step for step in job["steps"] if str(step.get("uses", "")).startswith("actions/checkout@"))
    step["with"] = {"ref": "main"}


class TestDriftGuard:
    def test_the_dry_run_builds_and_scans_like_the_release(self):
        assert drift(_workflow()) == []

    @pytest.mark.parametrize("step_name", [step for step in DRY_RUN_STEPS if step != UPLOAD_STEP])
    @pytest.mark.parametrize(("key", "value"), [("if", "false"), ("continue-on-error", True)])
    def test_no_step_of_the_dry_run_may_be_conditional_or_allowed_to_fail(self, step_name, key, value):
        """A condition or an allowed failure on, say, the refusal step would lift the binding to Stage."""

        def edit(job):
            next(step for step in job["steps"] if _step_key(step) == step_name)[key] = value

        problems = drift(_mutate(edit))
        assert f"dry-run step {step_name!r} has {key}: {value!r}" in problems, problems

    @pytest.mark.parametrize("step_name", DRY_RUN_STEPS)
    @pytest.mark.parametrize("key", ["shell", "working-directory", "timeout-minutes"])
    def test_no_step_of_the_dry_run_takes_a_key_beyond_its_fixed_list(self, step_name, key):
        """A ``shell: "true {0}"`` on the refusal step would let the dry run start anywhere."""

        def edit(job):
            next(step for step in job["steps"] if _step_key(step) == step_name)[key] = "x"

        problems = drift(_mutate(edit))
        assert f"dry-run step {step_name!r} keys differ: [{key!r}]" in problems, problems

    @pytest.mark.parametrize("step_name", sorted(DRY_RUN_STEP_ENV))
    def test_no_step_of_the_dry_run_takes_another_env_name(self, step_name):
        """BASH_ENV names a file bash runs before the script; it could end the step green at once."""

        def edit(job):
            _step(job, step_name)["env"]["BASH_ENV"] = ".github/skip.sh"

        problems = drift(_mutate(edit))
        assert f"dry-run step {step_name!r} env names differ: ['BASH_ENV']" in problems, problems

    def test_the_scan_step_of_the_release_job_takes_no_other_env_name(self):
        @_on_workflow
        def edit(workflow):
            _scan(workflow["jobs"][RELEASE_JOB])["env"]["BASH_ENV"] = ".github/skip.sh"

        problems = drift(_mutate(edit))
        assert f"{RELEASE_JOB}: scan step env names differ: ['BASH_ENV']" in problems, problems

    def test_every_step_of_the_dry_run_has_a_fixed_key_list(self):
        assert set(DRY_RUN_STEP_KEYS) == set(DRY_RUN_STEPS)

    @pytest.mark.parametrize("key", ["defaults", "env", "permissions", "concurrency"])
    def test_the_workflow_takes_no_top_level_key_beyond_name_on_jobs(self, key):
        problems = drift(_mutate(_on_workflow(lambda workflow: workflow.__setitem__(key, {}))))
        assert f"workflow top-level keys differ: [{key!r}]" in problems, problems

    @pytest.mark.parametrize(("key", "value"), [("if", "success()"), ("continue-on-error", True)])
    def test_the_report_upload_keeps_exactly_its_always_condition(self, key, value):
        problems = drift(_mutate(lambda job: _upload(job).__setitem__(key, value)))
        assert any(problem.startswith(f"dry-run step {UPLOAD_STEP!r}") for problem in problems), problems

    @pytest.mark.parametrize(
        "edit",
        [
            _append_to_scan(" --level critical"),
            _append_to_scan(" --platform linux/amd64"),
            _append_to_scan(" --exceptions /tmp/x.json"),
            _set(_scan, "if", False),
            _set(_scan, "continue-on-error", True),
            _set(_build, "if", False),
            _set(_build, "continue-on-error", True),
            _checkout_ref,
            _job_env,
            _github_env_step,
            _second_scan,
            _replace_exceptions,
            _strip_compose,
            _job_continue_on_error,
            _container,
            _drop_qemu,
            _build_env,
            _build_with("platforms", "linux/amd64"),
            _extra_build_arg,
            _refusal_shell,
            _refusal_working_directory,
            _workflow_default_shell,
            _workflow_env,
            _candidate_bash_env,
            _both_scans_bash_env,
        ],
        ids=[
            "scan-level",
            "scan-platform",
            "scan-exceptions",
            "scan-if",
            "scan-continue-on-error",
            "build-if",
            "build-continue-on-error",
            "checkout-ref",
            "job-env",
            "github-env-step",
            "second-scan",
            "replace-exceptions",
            "strip-compose",
            "job-continue-on-error",
            "container",
            "drop-qemu",
            "build-env",
            "build-platforms",
            "build-args",
            "refusal-shell",
            "refusal-working-directory",
            "workflow-defaults-shell",
            "workflow-env",
            "candidate-bash-env",
            "both-scans-bash-env",
        ],
    )
    def test_every_weakening_of_the_dry_run_is_found(self, edit):
        _workflow()  # skips in a tree without release.yml
        assert drift(_mutate(edit)) != []

    def test_another_app_version_is_the_one_allowed_difference(self):
        def edit(job):
            args = _build(job)["with"]["build-args"].splitlines()
            _build(job)["with"]["build-args"] = "\n".join(
                "APP_VERSION=v0.0.0" if a.startswith("APP_VERSION=") else a for a in args
            )

        assert drift(_mutate(edit)) == []


class TestRecordedDatabaseState:
    """Both scans judge with the database state of the scan before the fast-forward (Refs #3121)."""

    @pytest.mark.parametrize(
        ("job", "name", "env", "mode"),
        [
            (RELEASE_JOB, DRY_RUN_STATE_STEP, {"GITHUB_TOKEN": "${{ github.token }}"}, "recorded"),
            (
                DRY_RUN_JOB,
                GIVEN_STATE_STEP,
                {"DATABASE": "${{ inputs.database }}", "JUDGED_AT": "${{ inputs.judged_at }}"},
                "given",
            ),
        ],
    )
    def test_the_state_is_settled_between_checkout_and_build(self, job, name, env, mode):
        """Nothing is built or pushed without a usable state; no input or token gets into the shell text."""
        steps = _job(job)["steps"]
        state = _step(_job(job), name)
        assert state == {
            "name": name,
            "id": "database",
            "env": env,
            "run": f"python3 scripts/ci/release_database.py {mode}",
        }
        checkout = next(i for i, step in enumerate(steps) if str(step.get("uses", "")).startswith("actions/checkout@"))
        assert checkout < steps.index(state) < steps.index(_build(_job(job)))

    @pytest.mark.parametrize("job", [RELEASE_JOB, DRY_RUN_JOB])
    def test_the_scan_takes_the_settled_state(self, job):
        scan = _scan(_job(job))
        assert scan["env"]["DATABASE"] == "${{ steps.database.outputs.database }}"
        assert scan["env"]["JUDGED_AT"] == "${{ steps.database.outputs.judged_at }}"
        assert '--database "${DATABASE}" --judged-at "${JUDGED_AT}"' in scan["run"]

    def test_the_release_job_may_read_runs_and_nothing_else_is_new(self):
        assert _job(RELEASE_JOB)["permissions"] == {
            "actions": "read",
            "contents": "read",
            "id-token": "write",
            "packages": "write",
        }

    @pytest.mark.parametrize("job", [RELEASE_JOB, DRY_RUN_JOB])
    def test_no_expression_is_expanded_inside_a_shell_text(self, job):
        assert [step.get("name") for step in _job(job)["steps"] if "${{" in str(step.get("run", ""))] == []


class TestDryRunReport:
    def test_report_has_its_own_name_with_version_and_commit(self):
        dry_run, release = _upload(_job(DRY_RUN_JOB)), _upload(_job(RELEASE_JOB))
        assert dry_run["with"]["name"] == "image-scan-dry-run-v${{ inputs.version }}-${{ github.sha }}"
        assert release["with"]["name"] == "image-scan-${{ github.ref_name }}"
        assert dry_run["if"] == "always()"
        assert dry_run["with"]["path"] == release["with"]["path"]


class TestRefusalOutsideStage:
    """The dry run pushes an unsigned image by digest: only the private Stage repository may run it."""

    STAGE = "anlaufstelle/stage"
    # A neutral name, not a real repository: the release sanitizer rewrites or stops on the
    # private dev repository name, and the test must read the same in the dev and the export tree.
    OTHER_PRIVATE = "example-org/private-fork"

    def _refuse(self, tmp_path, private: str, repository: str):
        env = {"REPOSITORY_PRIVATE": private, "REPOSITORY": repository}
        return _run_step(_step(_job(DRY_RUN_JOB), REFUSE_STEP), env, tmp_path)

    def test_the_private_stage_repository_may_run_it(self, tmp_path):
        result = self._refuse(tmp_path, "true", self.STAGE)
        assert result.returncode == 0, result.stdout + result.stderr

    def test_another_private_repository_is_refused_with_the_reason(self, tmp_path):
        result = self._refuse(tmp_path, "true", self.OTHER_PRIVATE)
        assert result.returncode != 0
        assert "::error::" in result.stdout
        assert f"{self.OTHER_PRIVATE} is not {self.STAGE}" in result.stdout

    @pytest.mark.parametrize("private", ["false", ""])
    def test_a_public_or_unknown_visibility_is_refused_even_on_stage(self, tmp_path, private):
        result = self._refuse(tmp_path, private, self.STAGE)
        assert result.returncode != 0
        assert "::error::" in result.stdout
        assert "not private" in result.stdout and "unsigned" in result.stdout

    def test_empty_values_are_refused_with_both_reasons(self, tmp_path):
        result = self._refuse(tmp_path, "", "")
        assert result.returncode != 0
        assert "not private" in result.stdout and "is not anlaufstelle/stage" in result.stdout

    def test_visibility_and_repository_come_from_the_event(self):
        env = _step(_job(DRY_RUN_JOB), REFUSE_STEP)["env"]
        assert env == {
            "REPOSITORY_PRIVATE": "${{ github.event.repository.private }}",
            "REPOSITORY": "${{ github.repository }}",
        }


class TestVersionInput:
    def test_input_reaches_the_shell_only_through_the_environment(self):
        step = _step(_job(DRY_RUN_JOB), VERSION_STEP)
        assert step["env"] == {"VERSION": "${{ inputs.version }}"}
        assert "${{" not in step["run"]

    @pytest.mark.parametrize("version", ["0.99.13", "1.0.0", "10.20.30"])
    def test_plain_version_passes(self, tmp_path, version):
        result = _run_step(_step(_job(DRY_RUN_JOB), VERSION_STEP), {"VERSION": version}, tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr

    @pytest.mark.parametrize(
        "version", ["v0.99.13", "0.99", "0.99.13.1", "0.99.13-rc1", "", "0.99.13\n0.99.14", " 0.99.13"]
    )
    def test_anything_else_is_rejected(self, tmp_path, version):
        result = _run_step(_step(_job(DRY_RUN_JOB), VERSION_STEP), {"VERSION": version}, tmp_path)
        assert result.returncode != 0
        assert "::error::" in result.stdout


class TestCandidateIsTheReleaseCommit:
    """The dry run is meant for the SHA that gets the tag: the release commit."""

    def _repo(self, tmp_path: Path, *, subject: str, version: str) -> Path:
        repo = tmp_path / "candidate"
        repo.mkdir()
        (repo / "pyproject.toml").write_text(f'[project]\nname = "x"\nversion = "{version}"\n', encoding="utf-8")
        env = {
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        for args in (["init", "-q"], ["add", "pyproject.toml"], ["commit", "-q", "-m", subject]):
            subprocess.run(["git", *args], cwd=repo, env={**os.environ, **env}, check=True, capture_output=True)
        return repo

    def _check(self, repo: Path, version: str) -> subprocess.CompletedProcess[str]:
        return _run_step(_step(_job(DRY_RUN_JOB), CANDIDATE_STEP), {"VERSION": version, "GITHUB_SHA": "f" * 40}, repo)

    def test_release_commit_with_matching_version_passes(self, tmp_path):
        repo = self._repo(tmp_path, subject="chore(release): v9.9.9", version="9.9.9")
        result = self._check(repo, "9.9.9")
        assert result.returncode == 0, result.stdout + result.stderr

    def test_other_head_commit_is_refused(self, tmp_path):
        repo = self._repo(tmp_path, subject="fix(release): late fix", version="9.9.9")
        result = self._check(repo, "9.9.9")
        assert result.returncode != 0
        assert "::error::" in result.stdout
        assert "chore(release): v9.9.9" in result.stdout

    def test_other_version_in_pyproject_is_refused(self, tmp_path):
        repo = self._repo(tmp_path, subject="chore(release): v9.9.9", version="9.9.8")
        result = self._check(repo, "9.9.9")
        assert result.returncode != 0
        assert "::error::" in result.stdout
        assert "9.9.8" in result.stdout
