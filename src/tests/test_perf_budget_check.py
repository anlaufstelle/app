"""The nightly budget check runs from any working directory and preserves failures."""

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.architecture
ROOT = Path(__file__).resolve().parents[2]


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
    workflow = ROOT / ".github/workflows/perf-nightly.yml"
    if not workflow.exists():
        pytest.skip(".github/workflows/perf-nightly.yml is excluded from the public snapshot")
    script = ROOT / "scripts/dev/check_perf_budgets.py"
    if not script.exists():
        pytest.skip("scripts/dev/ is excluded from the public snapshot")
    jobs = yaml.safe_load(workflow.read_text())["jobs"]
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
            script,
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
