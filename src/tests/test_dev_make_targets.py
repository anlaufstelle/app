"""Portable contributor targets must survive a stripped source tree."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture
ROOT = Path(__file__).resolve().parents[2]
# Set when the suite itself runs under make (e.g. ``make ci``); a nested make would then
# act as a sub-make, print "Entering directory" lines and inherit the outer variables.
OUTER_MAKE_VARIABLES = {"MAKELEVEL", "MAKEFLAGS", "MFLAGS", "MAKEOVERRIDES"}


def _make_env(**overrides):
    """Environment for a make subprocess that behaves like a top-level call."""
    env = {key: value for key, value in os.environ.items() if key not in OUTER_MAKE_VARIABLES}
    env.update(overrides)
    return env


@pytest.mark.parametrize(
    "target",
    ["dco-check", "commit-check", "export-checks", "mutation", "mutation-report", "mutation-delta", "mutation-skipped"],
)
def test_stripped_dev_targets_report_unavailable(tmp_path, target):
    shutil.copyfile(ROOT / "Makefile", tmp_path / "Makefile")
    result = subprocess.run(
        ["make", target, "PYTHON=false", "BASE=HEAD"],
        env=_make_env(),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "not available" in result.stdout


@pytest.mark.parametrize("target", ["mutation-file-scores", "mutation-nightly", "mutation-checkpoint-plan"])
def test_stripped_mutation_evidence_targets_report_unavailable(tmp_path, target):
    shutil.copyfile(ROOT / "Makefile", tmp_path / "Makefile")
    result = subprocess.run(
        ["make", target, "PYTHON=false", "BASE=HEAD"],
        env=_make_env(),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "not available" in result.stdout


def test_lock_default_is_shared_and_portable(tmp_path):
    shutil.copyfile(ROOT / "Makefile", tmp_path / "Makefile")
    (tmp_path / "probe.mk").write_text("include Makefile\nprint-lock:\n\t@echo $(CI_LOCK)\n")
    env = _make_env(XDG_RUNTIME_DIR=str(tmp_path))
    env.pop("CI_LOCK", None)
    result = subprocess.run(
        ["make", "-f", "probe.mk", "print-lock"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == str(tmp_path / "anlaufstelle-ci.lock")


@pytest.mark.parametrize("timeout", [None, "1800"])
@pytest.mark.parametrize("target", ["docs-screens", "e2e-server"])
def test_e2e_resource_targets_acquire_shared_lock(tmp_path, target, timeout):
    shutil.copyfile(ROOT / "Makefile", tmp_path / "Makefile")
    env = _make_env()
    env.pop("CI_LOCK_TIMEOUT", None)
    if timeout is not None:
        env["CI_LOCK_TIMEOUT"] = timeout
    result = subprocess.run(
        ["make", "-n", target, "CI_LOCK=/shared/ci.lock"],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'exec 9>"/shared/ci.lock"' in result.stdout
    assert f"flock -w {timeout or 14400} 9" in result.stdout
    assert "pkill" not in result.stdout
    assert 'kill "$server_pid"' in result.stdout


@pytest.mark.parametrize("target", ["docs-screens", "e2e-server"])
def test_busy_lock_prevents_e2e_preparation(tmp_path, target):
    import fcntl

    shutil.copyfile(ROOT / "Makefile", tmp_path / "Makefile")
    lock = tmp_path / "ci.lock"
    with lock.open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = subprocess.run(
            ["make", target, f"CI_LOCK={lock}", "CI_LOCK_TIMEOUT=0", "PYTHON=echo PREPARATION"],
            env=_make_env(),
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )
    assert result.returncode != 0
    assert "PREPARATION" not in result.stdout


def test_delta_target_guard_is_recognized_in_public_docs(tmp_path):
    checker = ROOT / "dev-ops/release/sanitize_release_tree.py"
    if not checker.exists():
        pytest.skip("dev-ops/release/ and scripts/dev/ are excluded from public snapshots")
    import sys

    shutil.copyfile(ROOT / "Makefile", tmp_path / "Makefile")
    (tmp_path / "README.md").write_text("`make mutation-delta BASE=HEAD`\n")
    result = subprocess.run(
        [sys.executable, str(checker), "--check-make-targets", str(tmp_path), "^scripts/dev/"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_delta_requires_base_before_calling_available_runner(tmp_path):
    shutil.copyfile(ROOT / "Makefile", tmp_path / "Makefile")
    runner = tmp_path / "scripts" / "dev" / "run_mutmut.py"
    runner.parent.mkdir(parents=True)
    runner.touch()
    result = subprocess.run(
        ["make", "mutation-delta", "PYTHON=echo RUNNER_CALLED"],
        env=_make_env(),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "BASE=<tag/ref> required" in result.stdout
    assert "RUNNER_CALLED" not in result.stdout


@pytest.mark.parametrize(
    ("variables", "arguments"),
    [
        ([], ""),
        (
            ["MUTANTS=run/mutants", "TRIAGE=reg.tsv", "STRICT=1", "JSON=1"],
            " --mutants run/mutants --triage reg.tsv --strict --json",
        ),
        (["STRICT=0"], ""),
        (["BASE=v0.99.11"], " --since v0.99.11"),
        (["BASE=v0.99.11", "REGISTER=state/register.json"], " --since v0.99.11 --register state/register.json"),
        (["BASE=v0.99.11", "MUTATION_SCOPE=files"], " --since v0.99.11 --scope files"),
    ],
)
def test_file_scores_target_passes_options_to_the_available_report(tmp_path, variables, arguments):
    shutil.copyfile(ROOT / "Makefile", tmp_path / "Makefile")
    report = tmp_path / "scripts" / "dev" / "mutation_file_scores.py"
    report.parent.mkdir(parents=True)
    report.touch()
    result = subprocess.run(
        ["make", "mutation-file-scores", "PYTHON=echo REPORT", *variables],
        env=_make_env(),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == f"REPORT scripts/dev/mutation_file_scores.py{arguments}"


def _with_nightly_tool(tmp_path):
    shutil.copyfile(ROOT / "Makefile", tmp_path / "Makefile")
    tool = tmp_path / "scripts" / "dev" / "mutation_nightly.py"
    tool.parent.mkdir(parents=True)
    tool.touch()


@pytest.mark.parametrize(
    ("variables", "arguments"),
    [
        ([], " run"),
        (["SINCE=v0.99.11", "FRESH=1"], " run --since v0.99.11 --fresh"),
        (["FRESH=0"], " run"),
        (
            ["SINCE=v0.99.11", "FILES_FROM=state/worklists/list.txt"],
            " run --since v0.99.11 --files-from state/worklists/list.txt",
        ),
        (
            ["SINCE=v0.99.11", "FILES_FROM=list.txt", "MUTATION_SCOPE=functions"],
            " run --since v0.99.11 --files-from list.txt --scope functions",
        ),
        (["MUTATION_SCOPE=files", "FRESH=1"], " run --scope files --fresh"),
        (["MAX_MUTANTS=2500"], " run --max-mutants 2500"),
        (
            ["MAX_MUTANTS=2500", "BACKOFF_UNTIL=01:00", "PULL=1"],
            " run --max-mutants 2500 --backoff-until 01:00 --pull",
        ),
        (["PULL=0"], " run"),
    ],
)
def test_nightly_target_passes_options_to_the_available_tool(tmp_path, variables, arguments):
    _with_nightly_tool(tmp_path)
    result = subprocess.run(
        ["make", "mutation-nightly", "PYTHON=echo NIGHTLY", *variables],
        env=_make_env(),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == f"NIGHTLY scripts/dev/mutation_nightly.py{arguments}"


@pytest.mark.parametrize(
    ("variables", "arguments"),
    [
        (["BASE=v0.99.11"], " plan --since v0.99.11"),
        (["BASE=v0.99.11", "JSON=1"], " plan --since v0.99.11 --json"),
        (["BASE=v0.99.11", "LIST=1", "JSON=1"], " plan --since v0.99.11 --write-list --json"),
        (["BASE=v0.99.11", "LIST=0"], " plan --since v0.99.11"),
        (
            ["BASE=v0.99.11", "LIST=1", "MUTATION_SCOPE=files"],
            " plan --since v0.99.11 --scope files --write-list",
        ),
        (["BASE=v0.99.11", "COUNT=1", "JSON=1"], " plan --since v0.99.11 --json --count-mutants"),
        (["BASE=v0.99.11", "COUNT=0"], " plan --since v0.99.11"),
    ],
)
def test_checkpoint_plan_target_passes_options_to_the_available_tool(tmp_path, variables, arguments):
    _with_nightly_tool(tmp_path)
    result = subprocess.run(
        ["make", "mutation-checkpoint-plan", "PYTHON=echo PLAN", *variables],
        env=_make_env(),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == f"PLAN scripts/dev/mutation_nightly.py{arguments}"


def test_checkpoint_plan_requires_base_before_calling_the_available_tool(tmp_path):
    _with_nightly_tool(tmp_path)
    result = subprocess.run(
        ["make", "mutation-checkpoint-plan", "PYTHON=echo PLAN_CALLED"],
        env=_make_env(),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "BASE=<release tag> required" in result.stdout
    assert "PLAN_CALLED" not in result.stdout


@pytest.mark.parametrize(
    ("variables", "arguments"),
    [
        (["BASE=v0.99.11"], " run --since v0.99.11"),
        (["BASE=v0.99.11", "FILES_FROM=list.txt", "RESUME=1"], " run --since v0.99.11 --files-from list.txt --resume"),
        (
            ["BASE=v0.99.11", "FILES_FROM=list.txt", "MUTATION_SCOPE=functions", "RESUME=1"],
            " run --since v0.99.11 --files-from list.txt --scope functions --resume",
        ),
    ],
)
def test_delta_target_passes_the_work_list_to_the_available_runner(tmp_path, variables, arguments):
    shutil.copyfile(ROOT / "Makefile", tmp_path / "Makefile")
    runner = tmp_path / "scripts" / "dev" / "run_mutmut.py"
    runner.parent.mkdir(parents=True)
    runner.touch()
    result = subprocess.run(
        ["make", "mutation-delta", "PYTHON=echo RUNNER", *variables],
        env=_make_env(),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == f"RUNNER scripts/dev/run_mutmut.py{arguments}"


def test_public_delta_without_base_reports_unavailable(tmp_path):
    shutil.copyfile(ROOT / "Makefile", tmp_path / "Makefile")
    result = subprocess.run(
        ["make", "mutation-delta", "PYTHON=false"],
        env=_make_env(),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "not available" in result.stdout
