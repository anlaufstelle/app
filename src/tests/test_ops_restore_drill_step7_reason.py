"""Operator guidance when the restore-drill compliance marker fails."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture

RESTORE_DRILL = Path(__file__).resolve().parents[2] / "scripts" / "ops" / "restore-drill.sh"


def test_failed_compliance_marker_names_likely_container_cause(tmp_path: Path) -> None:
    script = RESTORE_DRILL.read_text(encoding="utf-8")
    marker = "# Schritt 7: Bei vollem Erfolg den Restore-Test im AuditLog dokumentieren.\n"
    step_seven = script.split(marker, maxsplit=1)[1].split("if [[ ${#DRILL_SKIPPED[@]} -gt 0 ]]", maxsplit=1)[0]
    harness = tmp_path / "step-seven.sh"
    harness.write_text(
        """#!/usr/bin/env bash
set -uo pipefail
DRILL_FAILED=0
DRILL_UNDETERMINED=0
DRILL_SKIPPED=()
DRILL_MEDIA_SCOPE=no_attachments
LATEST_DB=/backup/anlaufstelle_2026-09-23_120000.sql.gz.enc
DRILL_DB=anlaufstelle_restore_drill
dc() {
    [[ "$*" == "exec -T web python manage.py mark_restore_verified --note "* ]] || return 99
    return 1
}
ok() { echo "OK   - $*"; }
fail() { echo "FAIL - $*"; DRILL_FAILED=1; }
"""
        + step_seven,
        encoding="utf-8",
    )

    result = subprocess.run(
        ["bash", str(harness)],
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr
    assert "Schritt 7: mark_restore_verified fehlgeschlagen" in result.stdout
    assert "web-Container nicht laeuft oder nicht healthy ist" in result.stdout
    assert "siehe Runbook" in result.stdout


def _run_step_seven(tmp_path: Path, stderr: str, exit_code: int = 1) -> str:
    """Run step 7 against a marker command that fails with ``stderr``; return the drill output."""
    script = RESTORE_DRILL.read_text(encoding="utf-8")
    step_seven = script.split("# Schritt 7: Bei vollem Erfolg", maxsplit=1)[1].split("\n", maxsplit=1)[1]
    step_seven = step_seven.split("if [[ ${#DRILL_SKIPPED[@]} -gt 0 ]]", maxsplit=1)[0]
    (tmp_path / "stderr").write_text(stderr, encoding="utf-8")
    harness = tmp_path / "step-seven.sh"
    harness.write_text(
        f"""#!/usr/bin/env bash
set -uo pipefail
DRILL_FAILED=0
DRILL_UNDETERMINED=0
DRILL_SKIPPED=()
DRILL_MEDIA_SCOPE=no_attachments
LATEST_DB=/backup/anlaufstelle_2026-09-23_120000.sql.gz.enc
DRILL_DB=anlaufstelle_restore_drill
dc() {{ echo "stdout of the command"; cat "{tmp_path}/stderr" >&2; return {exit_code}; }}
ok() {{ echo "OK   - $*"; }}
fail() {{ echo "FAIL - $*"; DRILL_FAILED=1; }}
"""
        + step_seven
        + '\necho "DRILL_FAILED=$DRILL_FAILED"\n',
        encoding="utf-8",
    )
    result = subprocess.run(["bash", str(harness)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "FAIL - Schritt 7: mark_restore_verified fehlgeschlagen" in result.stdout
    assert result.stdout.endswith("DRILL_FAILED=1\n")
    return result.stdout + result.stderr


def test_older_image_without_media_scope_is_named_instead_of_the_container(tmp_path: Path) -> None:
    output = _run_step_seven(
        tmp_path,
        "usage: manage.py mark_restore_verified [-h] [--note NOTE]\n"
        "manage.py mark_restore_verified: error: unrecognized arguments: --media-scope no_attachments\n",
        exit_code=2,
    )

    assert "Reason: the image of the web container does not know --media-scope yet" in output
    assert "web-Container nicht laeuft" not in output


def test_stopped_container_is_named(tmp_path: Path) -> None:
    output = _run_step_seven(tmp_path, 'service "web" is not running\n')

    assert "Reason: the web container is not running" in output


@pytest.mark.parametrize(
    ("stderr", "reason"),
    [
        (
            "Traceback (most recent call last):\n"
            '  File "/app/manage.py", line 22, in <module>\n'
            'django.db.utils.OperationalError: connection to server at "db", port 5432 failed: '
            'FATAL: password authentication failed for user "secret-user"\n',
            "Reason: the command stopped with django.db.utils.OperationalError (exit code 1)",
        ),
        (
            "Traceback (most recent call last):\n"
            '  File "/app/db.py", line 9, in connect\n'
            'psycopg.OperationalError: connection failed: connection to server at "10.9.8.7", port 5432 failed\n'
            "\nThe above exception was the direct cause of the following exception:\n\n"
            "Traceback (most recent call last):\n"
            '  File "/app/manage.py", line 22, in <module>\n'
            'django.db.utils.OperationalError: connection failed: connection to server at "10.9.8.7", port 5432 '
            "failed: Connection refused\n"
            "\tIs the server running on that host and accepting TCP/IP connections?\n",
            "Reason: the command stopped with django.db.utils.OperationalError (exit code 1)",
        ),
        (
            "Traceback (most recent call last):\n"
            '  File "/app/manage.py", line 22, in <module>\n'
            "django.core.exceptions.ImproperlyConfigured: two lines\n"
            "secret.valueError: second line of the message\n",
            "Reason: the command stopped with django.core.exceptions.ImproperlyConfigured (exit code 1)",
        ),
        (
            "SystemCheckError: System check identified some issues:\n\nERRORS:\n?: secret-value\n",
            "Reason: the command stopped with SystemCheckError (exit code 1)",
        ),
        (
            'the setting quotes "secret.valueError: x"\n  secret.valueError: x\nand ends here\n',
            "Reason: unknown (exit code 1)",
        ),
        (
            'invalid interpolation format for services.web.environment.API_KEY: "secret-value"\n',
            "Reason: unknown (exit code 1)",
        ),
        ("", "Reason: unknown (exit code 1)"),
    ],
)
def test_reason_is_one_line_without_quoted_values(tmp_path: Path, stderr: str, reason: str) -> None:
    output = _run_step_seven(tmp_path, stderr)

    assert [line.strip() for line in output.splitlines() if "Reason:" in line] == [reason]
    assert "secret" not in output
    assert "5432" not in output
    assert "10.9.8.7" not in output


def test_multi_line_database_error_does_not_blame_the_web_container(tmp_path: Path) -> None:
    output = _run_step_seven(
        tmp_path,
        "Traceback (most recent call last):\n"
        "django.db.utils.OperationalError: connection failed: Connection refused\n"
        "\tIs the server running on that host and accepting TCP/IP connections?\n",
    )

    assert "web-Container nicht laeuft" not in output
