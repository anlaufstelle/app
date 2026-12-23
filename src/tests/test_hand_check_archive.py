"""The release checklist must keep historical checks out of the active delta."""

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture
ROOT = Path(__file__).resolve().parents[2]


def run_guard(root):
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts/check_hand_check_archive.py"), "--root", str(root)],
        capture_output=True,
        text=True,
        check=False,
    )


def prepare(root):
    dev = root / "docs/dev"
    dev.mkdir(parents=True)
    (dev / "hand-checks.md").write_text("## [Unreleased]\n\n- [#2](https://example.org/2) — New.\n")
    (dev / "hand-checks-archive-v0.99.5.md").write_text("## Archive\n- [#1](https://example.org/1) — Old.\n")
    (dev / "release-checklist.md").write_text("- [ ] `python scripts/check_hand_check_archive.py`\n")
    (root / "CHANGELOG.md").write_text("## [Unreleased]\n[#2](x)\n## [0.99.5]\n[#1](x)\n")
    return dev


def test_rejects_archived_check_in_unreleased(tmp_path):
    dev = prepare(tmp_path)
    with (dev / "hand-checks.md").open("a") as handle:
        handle.write("- [#1](https://example.org/1) — Old.\n")
    result = run_guard(tmp_path)
    assert result.returncode == 1
    assert "#1" in result.stdout


def test_allows_new_check_for_archived_tracker(tmp_path):
    dev = prepare(tmp_path)
    (dev / "hand-checks.md").write_text("## [Unreleased]\n- [#1](https://example.org/1) — Different check.\n")
    (tmp_path / "CHANGELOG.md").write_text("## [Unreleased]\n[#1](x)\n## [0.99.5]\n[#1](x)\n")
    assert run_guard(tmp_path).returncode == 0


def test_rejects_same_check_with_normalized_whitespace(tmp_path):
    dev = prepare(tmp_path)
    (dev / "hand-checks.md").write_text("## [Unreleased]\n- [#1](https://example.org/1) —   Old.   \n")
    assert run_guard(tmp_path).returncode == 1


def test_rejects_newly_released_check_missing_from_archive(tmp_path):
    prepare(tmp_path)
    (tmp_path / "CHANGELOG.md").write_text("## [Unreleased]\n\n## [0.99.6]\n[#2](x)\n")
    result = run_guard(tmp_path)
    assert result.returncode == 1
    assert "#2" in result.stdout


def test_release_gates_runs_archive_guard():
    result = subprocess.run(["make", "-n", "release-gates"], cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == 0
    assert "scripts/check_hand_check_archive.py" in result.stdout


def test_accepts_current_delta(tmp_path):
    prepare(tmp_path)
    assert run_guard(tmp_path).returncode == 0


def test_rejects_released_check_in_the_english_excerpt(tmp_path):
    """The English texts differ from the archived German ones, the issue is what they share (Refs #3345)."""
    dev = prepare(tmp_path)
    english = dev / "en/hand-checks.md"
    english.parent.mkdir()
    released, current = "- [#1](https://example.org/1) — Before.\n", "- [#2](https://example.org/2) — Now.\n"
    english.write_text(f"## [Unreleased]\n\n{current}{released}\n## Earlier checks\n")
    result = run_guard(tmp_path)
    assert result.returncode == 1
    assert result.stdout == "Historical hand-check in [Unreleased] of en/hand-checks.md: #1 — Before.\n"

    english.write_text(f"## [Unreleased]\n\n{current}\n## Earlier checks\n\n{released}")
    result = run_guard(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


def test_requires_an_unreleased_section_in_the_english_excerpt(tmp_path):
    dev = prepare(tmp_path)
    (dev / "en").mkdir()
    (dev / "en/hand-checks.md").write_text("## Earlier checks\n")
    result = run_guard(tmp_path)
    assert result.returncode == 1
    assert "[Unreleased]" in result.stdout


def test_requires_checklist_step(tmp_path):
    dev = prepare(tmp_path)
    (dev / "release-checklist.md").write_text("# Checklist\n")
    result = run_guard(tmp_path)
    assert result.returncode == 1
    assert "checklist" in result.stdout


def test_repository_hand_check_delta_is_current():
    if not (ROOT / "docs" / "dev").exists():
        pytest.skip("docs/dev/ is absent from public snapshots")
    assert (ROOT / "docs/dev/en/hand-checks.md").is_file()
    result = run_guard(ROOT)
    assert result.returncode == 0, result.stdout + result.stderr


def test_rejects_archived_advisory_check(tmp_path):
    dev = prepare(tmp_path)
    check = "- [GHSA-68fv-2mgg-jv7q](https://github.com/advisories/GHSA-68fv-2mgg-jv7q) — Audit clean.\n"
    (dev / "hand-checks.md").write_text("## [Unreleased]\n" + check)
    (dev / "hand-checks-archive-v0.99.6.md").write_text(check)
    result = run_guard(tmp_path)
    assert result.returncode == 1
    assert "GHSA-68fv-2mgg-jv7q" in result.stdout


def test_rejects_unarchived_check_from_an_older_release(tmp_path):
    prepare(tmp_path)
    (tmp_path / "CHANGELOG.md").write_text("## [Unreleased]\n\n## [0.99.6]\n[#1](x)\n## [0.99.5]\n[#2](x)\n")
    result = run_guard(tmp_path)
    assert result.returncode == 1
    assert "#2" in result.stdout
