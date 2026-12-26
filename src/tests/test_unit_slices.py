"""Exercise unit slicing and coverage validation through their command line."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture
ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/ci/test_slices.py"


# Largest share of the collected files that may lack a measured duration. Such a file counts one
# second in the cut; the 404 public files without one on 2026-12-25 took 11 seconds on average.
# Five percent (about 88 files) hide roughly 15 minutes of test time: 1.2 minutes per job with six
# slices and two workers, which the budget estimate below still covers. A single new file is far
# below that; 23 percent, as on that day, is not.
MAX_UNWEIGHTED_SHARE = 0.05


def invoke(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True)


@pytest.fixture(scope="module")
def real_collection():
    """Output of the collection that the slices divide; collected once because it takes long."""
    command = [sys.executable, "-m", "pytest", "-m", "not e2e", "--ignore=src/tests/e2e"]
    result = subprocess.run(
        [*command, "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


@pytest.fixture
def stage_collection(real_collection, tmp_path):
    """The collected tests below src/tests: Stage runs these, the release tooling tests are not exported."""
    nodes = [line for line in real_collection.splitlines() if line.startswith("src/tests/") and ".py::" in line]
    assert nodes
    path = tmp_path / "stage-collection.txt"
    path.write_text("\n".join(nodes) + "\n")
    return path


def test_weighted_partition_is_complete_disjoint_and_deterministic(tmp_path):
    collection = tmp_path / "collected.txt"
    nodes = [f"src/tests/test_{letter}.py::test_value[{n}]" for letter in "abcdefg" for n in range(3)]
    collection.write_text("\n".join(nodes) + "\n21 tests collected\n")
    weights = tmp_path / "weights.json"
    weights.write_text(
        json.dumps(
            {
                f"src/tests/test_{letter}.py": weight
                for letter, weight in zip("abcdef", [90, 60, 40, 20, 10, 5], strict=True)
            }
        )
    )
    buckets = []
    for index in range(1, 4):
        args = ("--collection", collection, "--weights", weights, "--index", index)
        result = invoke(*args)
        assert result.returncode == 0, result.stderr
        assert invoke(*args).stdout == result.stdout
        buckets.append(result.stdout.splitlines())
    expected = {node.split("::")[0] for node in nodes}
    assert all(buckets)
    assert sum(map(len, buckets)) == len(expected)
    assert set().union(*map(set, buckets)) == expected
    assert all(set(left).isdisjoint(right) for i, left in enumerate(buckets) for right in buckets[i + 1 :])
    assert buckets[0] == ["src/tests/test_a.py"]


@pytest.mark.parametrize("mutation", ["missing", "duplicate"])
def test_partition_validation_rejects_corrupted_file_lists(tmp_path, mutation):
    collection = tmp_path / "collection.txt"
    collection.write_text("a.py::test_a\nb.py::test_b\nc.py::test_c\n")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps([["a.py"], ["b.py"], [] if mutation == "missing" else ["a.py", "c.py"]]))
    result = invoke("--collection", collection, "--validate", manifest)
    assert result.returncode == 2
    assert "partition" in result.stderr


def test_weights_include_all_duration_phases(tmp_path):
    durations = tmp_path / "durations.txt"
    durations.write_text(
        "0.50s setup src/tests/test_a.py::test_one\n"
        "1.25s call src/tests/test_a.py::test_one\n"
        "0.25s teardown src/tests/test_a.py::test_one\n"
        "2.00s call src/tests/test_b.py::test_two[p]\n"
    )
    output = tmp_path / "weights.json"
    result = invoke("--durations", durations, "--output", output)
    assert result.returncode == 0, result.stderr
    assert json.loads(output.read_text()) == {"src/tests/test_a.py": 2.0, "src/tests/test_b.py": 2.0}


def test_weights_of_several_runs_are_their_mean(tmp_path):
    """The sum would double every file of two runs against a file that only one of them contains (Refs #3663)."""
    first, second = tmp_path / "run-1.txt", tmp_path / "run-2.txt"
    first.write_text("1.00s setup src/tests/test_a.py::test_one\n2.00s call src/tests/test_a.py::test_one\n")
    second.write_text("5.00s call src/tests/test_a.py::test_one\n4.00s call src/tests/test_b.py::test_two\n")
    output = tmp_path / "weights.json"
    result = invoke("--durations", first, second, "--output", output)
    assert result.returncode == 0, result.stderr
    assert json.loads(output.read_text()) == {"src/tests/test_a.py": 4.0, "src/tests/test_b.py": 4.0}


@pytest.mark.parametrize(
    "status, missing", [("success", False), ("failure", False), ("cancelled", False), ("success", True)]
)
def test_coverage_gate_requires_success_and_all_six_files(tmp_path, status, missing):
    for index in range(1, 7):
        directory = tmp_path / f"unit-coverage-{index}"
        directory.mkdir()
        if not (missing and index == 6):
            (directory / f".coverage.{index}").write_bytes(b"coverage")
    result = invoke("--coverage-dir", tmp_path, "--slices", 6, "--test-result", status)
    assert result.returncode == (0 if status == "success" and not missing else 2), result.stderr


def test_workflow_combines_coverage_after_all_slices():
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    indexes = jobs["test"]["strategy"]["matrix"]["slice"]
    assert indexes == [1, 2, 3, 4, 5, 6]
    assert jobs["test"]["strategy"]["fail-fast"] is False
    assert jobs["test"]["timeout-minutes"] == 35
    combine = jobs["coverage"]
    assert combine["needs"] == ["test"]
    assert combine["if"] == "always()"
    gate = next(step for step in combine["steps"] if "make test-unit-combine" in step.get("run", ""))
    assert gate["env"]["TEST_RESULT"] == "${{ needs.test.result }}"
    coverage_recipe = subprocess.run(
        ["make", "--no-print-directory", "-n", "test-unit-combine", "TEST_RESULT=failure"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    validate, drop_stamps, combine_coverage, report = coverage_recipe.splitlines()
    assert f'--coverage-dir unit-coverage --slices {len(indexes)} --test-result "failure"' in validate
    # The combined data replace those of a full run, so its stamp must not outlive them.
    assert drop_stamps == "rm -f .coverage.stamp .coverage.carried"
    coverage_dirs = [f"unit-coverage/unit-coverage-{index}" for index in indexes]
    assert combine_coverage.split()[1:] == ["-m", "coverage", "combine", *coverage_dirs]
    assert "coverage report --fail-under=96" in report
    slice_commands = "\n".join(step.get("run", "") for step in jobs["test"]["steps"])
    assert "make test-unit-slice" in slice_commands
    assert "UNIT_SLICES=${{ strategy.job-total }}" in slice_commands
    recipe = subprocess.run(
        ["make", "-n", "test-unit-slice", "INDEX=1"], cwd=ROOT, capture_output=True, text=True, check=True
    )
    slice_commands += recipe.stdout
    assert "--cov-fail-under=96" not in slice_commands
    assert "--cov-fail-under=0" in slice_commands


def test_real_collection_is_partitioned_exactly_once(tmp_path, real_collection):
    collection = tmp_path / "collection.txt"
    collection.write_text(real_collection)
    nodes = [line for line in real_collection.splitlines() if ".py::" in line]
    expected = {node.split("::")[0] for node in nodes}
    import yaml

    job = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["test"]
    indexes = job["strategy"]["matrix"]["slice"]
    count = len(indexes)
    assert indexes == list(range(1, count + 1))
    buckets = []
    for index in indexes:
        sliced = invoke("--collection", collection, "--slices", count, "--index", index)
        assert sliced.returncode == 0, sliced.stderr
        buckets.append(sliced.stdout.splitlines())
    assert all(buckets)
    assert sum(map(len, buckets)) == len(expected)
    assert set().union(*map(set, buckets)) == expected
    assert all(set(left).isdisjoint(right) for i, left in enumerate(buckets) for right in buckets[i + 1 :])
    assert sum(sum(node.split("::")[0] in bucket for node in nodes) for bucket in buckets) == len(nodes)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(buckets))
    validated = invoke("--collection", collection, "--slices", count, "--validate", manifest)
    assert validated.returncode == 0, validated.stderr


def test_combined_coverage_enforces_the_threshold_on_the_union(tmp_path):
    source = tmp_path / "sample.py"
    source.write_text(
        "import sys\n"
        "def first():\n    value = 1\n    return value\n"
        "def second():\n    value = 2\n    return value\n"
        "if sys.argv[1] == 'first':\n    first()\n"
        "else:\n    second()\n"
    )

    def coverage(*args):
        return subprocess.run(
            [sys.executable, "-m", "coverage", *args],
            cwd=tmp_path,
            # The enclosing pytest-cov run may use a different coverage basename.
            env={**os.environ, "COVERAGE_FILE": str(tmp_path / ".coverage")},
            text=True,
            capture_output=True,
            check=False,
        )

    for index, branch in enumerate(["first", "second", "first"], 1):
        directory = tmp_path / f"unit-coverage-{index}"
        directory.mkdir()
        data = directory / f".coverage.{index}"
        run = coverage("run", "--rcfile=/dev/null", f"--data-file={data}", str(source), branch)
        assert run.returncode == 0, run.stdout + run.stderr
        partial = coverage("report", "--rcfile=/dev/null", f"--data-file={data}", "--fail-under=96")
        assert partial.returncode == 2, partial.stdout + partial.stderr
    gate = invoke("--coverage-dir", tmp_path, "--test-result", "success")
    assert gate.returncode == 0, gate.stderr
    combined = coverage("combine", "--rcfile=/dev/null", *(str(tmp_path / f"unit-coverage-{i}") for i in range(1, 4)))
    assert combined.returncode == 0, combined.stdout + combined.stderr
    report = coverage("report", "--rcfile=/dev/null", "--fail-under=96")
    assert report.returncode == 0, report.stdout + report.stderr
    assert "100%" in report.stdout


def test_coverage_gate_does_not_assume_an_omitted_status_is_success(tmp_path):
    for index in range(1, 4):
        directory = tmp_path / f"unit-coverage-{index}"
        directory.mkdir()
        (directory / f".coverage.{index}").write_bytes(b"coverage")
    result = invoke("--coverage-dir", tmp_path)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "did not succeed" in result.stderr


def test_workflow_slice_estimates_stay_below_seventy_percent(stage_collection):
    import yaml

    job = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["test"]
    count = len(job["strategy"]["matrix"]["slice"])
    summary = invoke("--collection", stage_collection, "--slices", count, "--summary")
    assert summary.returncode == 0, summary.stdout + summary.stderr
    loads = [float(value) * 60 for value in re.findall(r"([\d.]+) weighted minutes", summary.stdout)]
    assert len(loads) == count
    recipe = subprocess.run(
        ["make", "-n", "test-unit-slice", "INDEX=1"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    assert f"--slices {count} " in recipe
    workers = int(re.search(r" -n (\d+) ", recipe).group(1))
    assert workers > 0
    # File weights include both workers' durations; reserve six minutes beyond ideal parallel time.
    assert max(loads) / workers + 6 * 60 < job["timeout-minutes"] * 60 * 0.7


def test_few_collected_files_lack_a_measured_duration(stage_collection):
    """Outdated weights make the cut uneven without any other test noticing (Refs #3121)."""
    files = {line.split("::")[0] for line in stage_collection.read_text().splitlines()}
    unweighted = sorted(files - set(json.loads((ROOT / "scripts/ci/test_weights.json").read_text())))
    assert len(unweighted) <= MAX_UNWEIGHTED_SHARE * len(files), (
        f"{len(unweighted)} of {len(files)} test files have no duration in scripts/ci/test_weights.json; "
        f"renew it from a full run (make test-unit-weights): {unweighted[:10]}"
    )


def test_slowest_index_names_the_slice_with_the_highest_weighted_load(tmp_path):
    collection = tmp_path / "collected.txt"
    collection.write_text("src/tests/test_a.py::t\nsrc/tests/test_b.py::t\nsrc/tests/test_c.py::t\n")
    weights = tmp_path / "weights.json"
    # Greedy cut: a (10) fills slice 1, b and c (9 each) share slice 2, which carries 18.
    weights.write_text(json.dumps({"src/tests/test_a.py": 10, "src/tests/test_b.py": 9, "src/tests/test_c.py": 9}))
    common = ("--collection", collection, "--weights", weights, "--slices", 2)
    slowest = invoke(*common, "--index", "slowest")
    assert slowest.returncode == 0, slowest.stderr
    assert slowest.stdout == invoke(*common, "--index", 2).stdout
    assert slowest.stdout.splitlines() == ["src/tests/test_b.py", "src/tests/test_c.py"]
    assert "slowest slice: 2 of 2" in slowest.stderr


@pytest.mark.parametrize("value", ["fastest", "0", "3"])
def test_an_unknown_or_out_of_range_index_is_refused(tmp_path, value):
    collection = tmp_path / "collected.txt"
    collection.write_text("src/tests/test_a.py::t\nsrc/tests/test_b.py::t\n")
    result = invoke("--collection", collection, "--slices", 2, "--index", value)
    assert result.returncode == 2


def _workflow(name):
    import yaml

    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text())


def test_unit_smoke_workflow_runs_only_the_slowest_slice_with_the_setup_of_the_matrix_job():
    """Stage smoke run (Refs #3121): a dispatch-only workflow of its own next to the full test.yml."""
    smoke_workflow, full_workflow = _workflow("test-smoke.yml"), _workflow("test.yml")
    assert smoke_workflow[True] == {"workflow_dispatch": None}
    assert smoke_workflow["permissions"] == {"contents": "read"}
    (smoke,) = smoke_workflow["jobs"].values()
    matrix = full_workflow["jobs"]["test"]
    run_at = next(i for i, step in enumerate(matrix["steps"]) if "make test-unit-slice" in step.get("run", ""))
    assert smoke["steps"][:run_at] == matrix["steps"][:run_at]
    assert smoke["services"] == matrix["services"]
    assert smoke["timeout-minutes"] == matrix["timeout-minutes"]
    assert smoke["runs-on"] == matrix["runs-on"]
    run = smoke["steps"][run_at]
    assert run["run"] == "make test-unit-slice INDEX=slowest PYTHON=python"
    assert run["env"] == {**matrix["steps"][run_at]["env"], "COVERAGE_FILE": ".coverage.slowest"}
    # A slice that hangs or is cancelled keeps its log here as well: same step limit, same upload.
    assert run["timeout-minutes"] == matrix["steps"][run_at]["timeout-minutes"] < smoke["timeout-minutes"]
    matrix_upload = next(step for step in matrix["steps"] if step.get("name") == "Upload slice durations")
    (upload,) = smoke["steps"][run_at + 1 :]
    assert upload == json.loads(json.dumps(matrix_upload).replace("${{ matrix.slice }}", "slowest"))
    assert upload["if"] == "always()"
    assert upload["with"]["path"].splitlines() == ["unit-durations-slowest.txt", "unit-progress-slowest/"]
    # Without UNIT_SLICES the Makefile default cuts the suite like the matrix of test.yml does.
    recipe = subprocess.run(
        ["make", "-n", "test-unit-slice", "INDEX=slowest"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    assert f"--slices {len(matrix['strategy']['matrix']['slice'])} --index slowest " in recipe
    assert "--log unit-durations-slowest.txt --progress unit-progress-slowest " in recipe


def test_smoke_workflows_never_carry_a_name_of_the_full_ci():
    """A skipped or partial run must never pass for a full one: no shared workflow or job names."""
    full = [_workflow(name) for name in ("test.yml", "e2e.yml", "lint.yml", "codeql.yml", "release.yml")]
    smoke = [_workflow(name) for name in ("test-smoke.yml", "e2e-smoke.yml")]

    def job_names(workflow):
        return {job.get("name") or key for key, job in workflow["jobs"].items()}

    full_names = {workflow["name"] for workflow in full} | set().union(*map(job_names, full))
    for workflow in smoke:
        assert workflow["name"] not in full_names
        assert not job_names(workflow) & full_names
        assert all(not name.startswith(("test (", "E2E-Scheibe")) for name in job_names(workflow))
