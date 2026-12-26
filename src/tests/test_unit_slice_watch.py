"""A unit slice that hangs or is cancelled keeps its log, and watching it never changes the result (Refs #3121).

The tests run the real command on a small tree with its own test files.
"""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.architecture
ROOT = Path(__file__).resolve().parents[2]
GREEN = "def test_green():\n    pass\n"
RED = "def test_red():\n    assert 1 == 2\n"
SLOW = "import time\n\n\ndef test_slow():\n    time.sleep(3)\n"
# Tests that note in a file that they run and then wait in line 5.
# ctypes.PyDLL keeps the GIL during the call, like C code that never releases it.
RUNNING = (
    "import ctypes, pathlib, time\n\ndef test_{0}():\n    pathlib.Path('running-{0}').touch()\n    {1}.sleep(90)\n"
)
HANGING = {"hang": RUNNING.format("hang", "ctypes.PyDLL(None)"), "slow": RUNNING.format("slow", "time")}
# Appended to the watcher of the small tree: the stacks wait until both tests run, for 60 seconds at most.
STACKS_OF_RUNNING_TESTS = """

_stacks = stacks


def stacks(progress):
    deadline = time.monotonic() + 60
    while len(list(progress.parent.glob("running-*"))) < 2 and time.monotonic() < deadline:
        time.sleep(0.1)
    return _stacks(progress)
"""


@pytest.fixture
def tree(tmp_path):
    ci = tmp_path / "scripts/ci"
    ci.mkdir(parents=True)
    for name in ("test_slices.py", "slice_watch.py", "slice_progress.py"):
        if (ROOT / "scripts/ci" / name).exists():
            shutil.copy(ROOT / "scripts/ci" / name, ci)
    (ci / "test_weights.json").write_text("{}")
    (tmp_path / "pytest.ini").write_text("[pytest]\ntestpaths = tests\nmarkers =\n    e2e: browser\n")
    (tmp_path / "tests").mkdir()
    return tmp_path


def start(tree, tests, *options, workers=2):
    for name, text in tests.items():
        (tree / f"tests/test_{name}.py").write_text(text)
    # The outer run hands its own worker, coverage and Django variables down; the small tree has none of them.
    own = ("PYTEST_", "COV_", "COVERAGE_", "DJANGO_")
    env = {key: value for key, value in os.environ.items() if not key.startswith(own)}
    env["SLICE_TEST_SECRET"] = "secret-of-the-environment"
    command = [sys.executable, "scripts/ci/test_slices.py", "--slices", "1", "--index", "1", "--log", "log.txt"]
    command += ["--progress", "progress", *options, "--run", "--", "-p", "no:django", "-p", "no:cacheprovider"]
    command += ["-n", str(workers), "-x", "--durations=0", "--durations-min=0"]
    pipes = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "text": True}
    return subprocess.Popen(command, cwd=tree, env=env, start_new_session=True, **pipes)


def wait_for(process, condition, message):
    deadline = time.monotonic() + 60
    while not condition():
        assert process.poll() is None, f"{message}; the slice ended with {process.returncode}"
        assert time.monotonic() < deadline, message
        time.sleep(0.1)


def cancel(process):
    """End the slice with all its processes, as GitHub does at a limit."""
    os.killpg(process.pid, signal.SIGKILL)
    return process.communicate()[0]


def run(tree, tests, *options, workers=2):
    process = start(tree, tests, *options, workers=workers)
    out, _ = process.communicate(timeout=120)
    return process.returncode, out


# Exit code of pytest itself for a red test: with xdist, -x interrupts the run, which counts as 2.
RED_CODE = {0: 1, 2: 2}


@pytest.mark.parametrize("workers", [0, 2])
def test_a_red_test_stays_red_and_a_green_one_green(tree, workers):
    assert run(tree, {"a": GREEN}, workers=workers)[0] == 0
    code, out = run(tree, {"b": RED}, "--watch-interval", "0.2", workers=workers)
    assert code == RED_CODE[workers], out
    assert "1 failed" in out and "1 failed" in (tree / "log.txt").read_text()


def test_the_log_names_time_memory_and_the_last_test_of_each_process(tree):
    code, out = run(tree, {"slow": SLOW, "more": SLOW}, "--watch-interval", "0.5")
    assert code == 0, out
    lines = [line for line in out.splitlines() if line.startswith("[slice ")]
    assert all(re.match(r"\[slice \d\d:\d\d:\d\dZ\] ", line) for line in lines)
    if Path("/proc/meminfo").exists():
        assert re.search(r"\d+ MB available", lines[-1])
    busy = [line for line in lines if line.count("::test_slow") == 2]
    assert busy and re.search(r"gw0 \d+s tests/test_(slow|more)\.py::test_slow", busy[0])
    log = (tree / "log.txt").read_text()
    assert set(lines) <= set(log.splitlines())
    assert "SECRET" not in log and "secret-of-the-environment" not in log
    for path in (tree / "progress").iterdir():
        assert "secret-of-the-environment" not in path.read_text()


def test_the_durations_are_written_while_the_slice_runs(tree):
    """--durations prints them only at the end, which a cancelled run never reaches."""
    process = start(tree, {"a": GREEN, "hang": SLOW.replace("3", "60")}, "--watch-interval", "0.5")
    durations, log = tree / "progress/durations.txt", tree / "log.txt"
    try:
        wait_for(
            process,
            lambda: durations.exists() and "teardown tests/test_a.py::test_green" in durations.read_text(),
            "no durations while the slice runs",
        )
        wait_for(process, lambda: "test_hang.py::test_slow" in log.read_text(), "the log does not name the test")
    finally:
        cancel(process)
    # The weights can be read from the file as from the output of a complete run.
    command = [sys.executable, str(tree / "scripts/ci/test_slices.py"), "--output", str(tree / "w.json")]
    subprocess.run([*command, "--durations", str(durations)], check=True)
    assert "tests/test_a.py" in json.loads((tree / "w.json").read_text())


@pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="needs /proc")
def test_the_stacks_of_all_processes_are_printed_even_if_a_test_keeps_the_gil(tree):
    watch = tree / "scripts/ci/slice_watch.py"
    watch.write_text(watch.read_text() + STACKS_OF_RUNNING_TESTS)
    process = start(tree, HANGING, "--stacks-after", "0")
    log = tree / "log.txt"
    try:
        # The stacks are written in one piece, gw1 before main.
        wait_for(process, lambda: log.exists() and "stacks of main" in log.read_text(), "no stacks")
    finally:
        out = cancel(process)
    for text in (out, log.read_text()):
        assert re.search(r"File .*test_hang\.py\", line 5 in test_hang", text), text
        assert re.search(r"File .*test_slow\.py\", line 5 in test_slow", text)
        assert re.findall(r"^\[slice \S+\] stacks of (\w+)", text, re.MULTILINE) == ["gw0", "gw1", "main"]
        assert re.search(r"File .*xdist.*dsession\.py", text)


@pytest.mark.parametrize("test, expected", [(GREEN, 0), (RED, RED_CODE[2])], ids=["green", "red"])
@pytest.mark.parametrize("trouble", ["missing", "syntax", "raises", "hangs", "directory", "plugin"])
def test_trouble_in_the_watcher_never_changes_the_result(tree, test, expected, trouble):
    watch = tree / "scripts/ci/slice_watch.py"
    assert watch.exists()
    if trouble == "missing":
        watch.unlink()
        (tree / "scripts/ci/slice_progress.py").unlink()
    elif trouble == "syntax":
        watch.write_text("def broken(:\n")
    elif trouble == "raises":
        watch.write_text(watch.read_text() + "\n\ndef status(progress):\n    raise RuntimeError('broken')\n")
    elif trouble == "hangs":
        watch.write_text(watch.read_text() + "\n\ndef status(progress):\n    time.sleep(600)\n")
    elif trouble == "directory":
        (tree / "progress").write_text("not a directory")
    else:
        plugin = tree / "scripts/ci/slice_progress.py"
        plugin.write_text(plugin.read_text() + "\n\ndef _write(*args):\n    raise RuntimeError('broken')\n")
    began = time.monotonic()
    code, out = run(tree, {"a": test}, "--watch-interval", "0.1", "--stacks-after", "0.2")
    assert code == expected, out
    assert time.monotonic() - began < 60


def test_a_signal_goes_only_to_processes_that_wait_for_it(tree):
    """An unhandled SIGUSR1 would end the process, for example one that took over a freed process ID."""
    sys.path.insert(0, str(ROOT / "scripts/ci"))
    try:
        import slice_watch
    finally:
        sys.path.pop(0)
    with subprocess.Popen(["sleep", "30"]) as bystander:
        assert not slice_watch.request_stack(bystander.pid)
        time.sleep(0.2)
        assert bystander.poll() is None
        bystander.kill()


def test_the_step_ends_before_the_job_and_leaves_its_files():
    """GitHub drops the log of a job that runs into its limit; a step limit leaves time for the uploads."""
    job = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["test"]
    steps = job["steps"]
    at = next(i for i, step in enumerate(steps) if "make test-unit-slice" in step.get("run", ""))
    # Before the step passed at most 1:28 minutes on 2026-12-25, the uploads took four seconds.
    assert steps[at]["timeout-minutes"] <= job["timeout-minutes"] - 5
    # The accepted 24.5 minutes of a job include the preparation, so a good slice never comes near the step limit.
    assert steps[at]["timeout-minutes"] >= job["timeout-minutes"] * 0.7 + 5
    assert not any("continue-on-error" in step for step in [job, *steps])
    assert "|" not in steps[at]["run"] and ";" not in steps[at]["run"]
    uploads = [step for step in steps[at + 1 :] if "actions/upload-artifact@" in step.get("uses", "")]
    assert len(uploads) == 2 and all(step["if"] == "always()" for step in uploads)
    assert len({step["uses"] for step in uploads}) == len({step["with"]["retention-days"] for step in uploads}) == 1
    paths = uploads[1]["with"]["path"].splitlines()
    assert paths == ["unit-durations-${{ matrix.slice }}.txt", "unit-progress-${{ matrix.slice }}/"]
    recipe = subprocess.run(
        ["make", "-n", "test-unit-slice", "INDEX=7"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    assert "--log unit-durations-7.txt" in recipe and "--progress unit-progress-7" in recipe
    assert "|" not in recipe and ";" not in recipe
    stacks_after = int(re.search(r"--stacks-after (\d+) ", recipe).group(1))
    limit = steps[at]["timeout-minutes"] * 60
    assert limit - 180 <= stacks_after <= limit - 60
