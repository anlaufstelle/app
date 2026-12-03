"""The nightly budget check runs from any working directory and preserves failures."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.architecture
ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/perf-nightly.yml"
SCRIPT = ROOT / "scripts/dev/check_perf_budgets.py"

if not WORKFLOW.exists():
    pytest.skip("Public snapshot excludes .github/workflows/perf-nightly.yml and scripts/dev/", allow_module_level=True)


@pytest.mark.parametrize("from_repo", [False, True])
@pytest.mark.parametrize(
    ("stats", "exit_code", "message"),
    [
        ("Name,95%\n/events/,499\n", 0, "All endpoints within budget."),
        ("Name,95%\n/events/,501\n", 1, "Performance-Budget Overrun"),
        ("Name,wrong-column\n/events/,501\n", 2, "95%"),
        ("Name,95%\n/unknown/,111\n", 2, "No Locust measurements"),
    ],
)
def test_perf_budget_check(tmp_path, from_repo, stats, exit_code, message):
    csv = tmp_path / "stats.csv"
    csv.write_text(stats)
    assert SCRIPT.is_file()
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    commands = next(step["run"] for job in jobs.values() for step in job["steps"] if step.get("id") == "budgets")
    commands = commands.replace("python scripts/dev/check_perf_budgets.py perf_stats.csv", '"$1" "$2" "$3"')
    commands = commands.replace("tee budget-report.md", 'tee "$4"')
    result = subprocess.run(
        [
            "bash",
            "-c",
            commands,
            "check-perf",
            sys.executable,
            SCRIPT,
            csv,
            tmp_path / "budget-report.md",
        ],
        cwd=ROOT if from_repo else tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == exit_code, result.stdout + result.stderr
    assert message in (tmp_path / "budget-report.md").read_text()


ISSUE_TITLE = "perf: nightly budget regression"


def _steps():
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]["locust"]["steps"]


def _step(step_id):
    return next(step for step in _steps() if step.get("id") == step_id)


def test_budget_check_also_runs_after_a_failed_locust_run_that_left_results():
    """Refs #2031: a failed request makes Locust exit non-zero, but it still
    writes perf_stats.csv; the comparison must run on it."""
    locust = _step("locust")
    budgets = _step("budgets")

    assert "locust -f locustfile.py" in locust["run"]
    assert "continue-on-error" not in locust, "a red Locust run must keep the job red"
    assert budgets["if"] == "always() && hashFiles('perf_stats.csv') != ''"


def test_failed_locust_run_reaches_the_issue_and_the_job_stays_red():
    note = _step("locust-failure")
    issue = _step("issue")
    fail = next(step for step in _steps() if step.get("name") == "Fail job on regression")

    assert note["if"] == "always() && steps.locust.outcome == 'failure'"
    assert issue["if"] == "always() && (steps.budgets.outcome == 'failure' || steps.locust.outcome == 'failure')"
    assert fail["if"] == "always() && steps.budgets.outcome == 'failure'"


def test_locust_failure_note_is_added_to_an_existing_or_missing_report(tmp_path):
    script = _step("locust-failure")["run"]

    subprocess.run(["bash", "-c", script], cwd=tmp_path, check=True)
    assert "Locust headless" in (tmp_path / "budget-report.md").read_text()

    (tmp_path / "budget-report.md").write_text("Performance-Budget Overrun\n")
    subprocess.run(["bash", "-c", script], cwd=tmp_path, check=True)
    report = (tmp_path / "budget-report.md").read_text()
    assert report.startswith("Performance-Budget Overrun\n")
    assert "Locust headless" in report


def _run_issue_step(tmp_path, open_issues):
    """Run the issue step with a ``gh`` stub that lists *open_issues* and logs every call."""
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    listing = tmp_path / "listing.json"
    listing.write_text(json.dumps(open_issues))
    log = tmp_path / "gh.log"
    stub = stub_dir / "gh"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$*" >> "$GH_LOG"\n'
        'if [ "$1 $2" = "issue list" ]; then\n'
        "  jq_filter=\n"
        '  while [ $# -gt 0 ]; do if [ "$1" = "--jq" ]; then jq_filter=$2; fi; shift; done\n'
        '  python3 -c \'import json, os, sys; f = sys.argv[1]; data = json.load(open(os.environ["GH_LISTING"]));'
        ' assert f == "map(select(.title == env.TITLE)) | .[0].number // empty", f;'
        ' hits = [i["number"] for i in data if i["title"] == os.environ["TITLE"]];'
        ' print(hits[0] if hits else "", end="")\' "$jq_filter"\n'
        "fi\n"
    )
    stub.chmod(0o755)
    (tmp_path / "budget-report.md").write_text("Performance-Budget Overrun\n")
    step = _step("issue")
    env = {
        "PATH": f"{stub_dir}:/usr/bin:/bin",
        "GH_LOG": str(log),
        "GH_LISTING": str(listing),
        "GITHUB_REPOSITORY": "owner/repo",
        **{key: value for key, value in step["env"].items() if "${{" not in str(value)},
    }
    subprocess.run(["bash", "-c", step["run"]], cwd=tmp_path, env=env, check=True)
    return log.read_text().splitlines()


def test_open_regression_issue_gets_a_comment_instead_of_a_second_issue(tmp_path):
    calls = _run_issue_step(
        tmp_path,
        [{"number": 41, "title": "perf: other"}, {"number": 42, "title": ISSUE_TITLE}],
    )

    assert calls[-1] == "issue comment 42 --repo owner/repo --body-file budget-report.md"
    assert not any(call.startswith("issue create") for call in calls)


def test_without_an_open_regression_issue_a_new_one_is_created(tmp_path):
    calls = _run_issue_step(tmp_path, [{"number": 41, "title": f"{ISSUE_TITLE} (old)"}])

    assert calls[-1] == (
        f"issue create --repo owner/repo --title {ISSUE_TITLE} --body-file budget-report.md --label perf --label test"
    )
    assert not any(call.startswith("issue comment") for call in calls)
