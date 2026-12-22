"""Only a complete restore drill writes a compliance proof; defaults cannot bypass anchors."""

from __future__ import annotations

import hashlib
import hmac
import json
import subprocess
from pathlib import Path

import pytest

from tests.test_ops_backup_hwm import AUDIT_KEY, _restore_sandbox
from tests.test_ops_restore_media_order import _base_env, _make_sandbox, _rewrite_manifest_media_hash

pytestmark = pytest.mark.architecture

_PROOF = "mark_restore_verified"
_NO_PROOF_LINE = "kein Compliance-Nachweis geschrieben"


def _valid_hwm_payload() -> str:
    signature = hmac.new(AUDIT_KEY.encode(), b"{}", hashlib.sha256).hexdigest()
    return f'{{"version":1,"chains":{{}},"sig":"{signature}"}}'


def test_missing_default_anchor_writes_no_compliance_proof(tmp_path: Path) -> None:
    """Der Kern des Befunds: Luecke im Drill, aber gruene Compliance-Karte."""
    _, docker_log, result = _restore_sandbox(tmp_path, hwm_payload=None, hwm_configured=False)

    assert result.returncode == 1, f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    assert "FAIL - Schritt 2b: Kein Audit-HWM-Backup" in result.stdout
    assert _PROOF not in docker_log.read_text(encoding="utf-8"), (
        "Ein Lauf, der ausdruecklich keinen vollstaendigen Nachweis behauptet, darf den "
        "Compliance-Nachweis nicht schreiben"
    )


def test_missing_default_anchor_reports_failure(tmp_path: Path) -> None:
    """Der Betreiber muss die Folge im Protokoll lesen koennen, nicht raten."""
    _, _, result = _restore_sandbox(tmp_path, hwm_payload=None, hwm_configured=False)

    assert result.returncode == 1, result.stdout
    assert "DRILL FEHLGESCHLAGEN" in result.stdout
    assert "FAIL - Schritt 2b: Kein Audit-HWM-Backup" in result.stdout


def test_complete_run_still_writes_the_proof(tmp_path: Path) -> None:
    """Kontrollprobe: am gruenen Pfad aendert sich nichts."""
    _, docker_log, result = _restore_sandbox(tmp_path, hwm_payload=_valid_hwm_payload())

    assert result.returncode == 0, f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    assert _PROOF in docker_log.read_text(encoding="utf-8")
    assert _NO_PROOF_LINE not in result.stdout


def test_failed_run_still_writes_no_proof(tmp_path: Path) -> None:
    """Kontrollprobe: ein FAIL bleibt Exit 1 und ohne Nachweis."""
    _, docker_log, result = _restore_sandbox(tmp_path, hwm_payload='{"version":1,"chains":{},"sig":"manipuliert"}')

    assert result.returncode == 1, f"STDOUT:\n{result.stdout}"
    assert _PROOF not in docker_log.read_text(encoding="utf-8")


def test_proof_step_is_guarded_by_the_gap_counter() -> None:
    """Strukturpin: die Nachweis-Bedingung nennt die Luecken-Zaehlung.

    Ohne sie faellt der Zusammenhang bei der naechsten Erweiterung wieder
    auseinander — der Exit-Code kennt die Luecke, Schritt 7 nicht.
    """
    drill = (Path(__file__).resolve().parents[2] / "scripts" / "ops" / "restore-drill.sh").read_text(encoding="utf-8")
    step_seven = drill.split("# Schritt 7:", maxsplit=1)[1].split("Uebersprungen (", maxsplit=1)[0]

    assert "DRILL_SKIPPED[@]" in step_seven, (
        "Schritt 7 muss die uebersprungenen Pflichtschritte kennen, bevor er den Nachweis schreibt"
    )
    assert step_seven.index("DRILL_SKIPPED[@]") < step_seven.index(_PROOF)


def _run_media_drill(
    tmp_path: Path, *, archive: bool, attachments: tuple[str, ...] = (), query_fails: bool = False
) -> tuple[list[str], subprocess.CompletedProcess[str]]:
    """Run the drill on a set with or without a media archive; return its proof calls."""
    root, bindir, action_log, _, media_backup = _make_sandbox(tmp_path)
    if not archive:
        _rewrite_manifest_media_hash(media_backup.with_name("anlaufstelle_2026-09-10_020000.manifest"), None)
        media_backup.unlink()
        media_backup.with_name(f"{media_backup.name}.hmac").unlink()
    env = _base_env(root, bindir, action_log)
    env["ATTACHMENT_ROWS"] = "\n".join(json.dumps(["nested", name]) for name in attachments)
    env["TEST_ATTACHMENT_QUERY_FAIL"] = "1" if query_fails else "0"
    result = subprocess.run(
        ["bash", str(root / "scripts" / "ops" / "restore-drill.sh"), "--prod"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=env,
        cwd=root,
        timeout=30,
    )
    return [line for line in action_log.read_text(encoding="utf-8").splitlines() if _PROOF in line], result


@pytest.mark.parametrize(
    ("archive", "attachments", "scope"),
    [
        pytest.param(True, ("beta.txt",), "media_verified", id="attachments-found-in-archive"),
        pytest.param(False, (), "no_attachments", id="database-only-set"),
        # backup.sh archives the media directory even when it holds no attachment.
        pytest.param(True, (), "no_attachments", id="archive-without-attachments"),
    ],
)
def test_proof_names_the_media_scope_of_this_run(
    tmp_path: Path, archive: bool, attachments: tuple[str, ...], scope: str
) -> None:
    proofs, result = _run_media_drill(tmp_path, archive=archive, attachments=attachments)

    assert result.returncode == 0, f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    assert len(proofs) == 1
    assert proofs[0].endswith(f" --media-scope {scope}")


def test_attachments_without_media_archive_fail_and_write_no_proof(tmp_path: Path) -> None:
    proofs, result = _run_media_drill(tmp_path, archive=False, attachments=("beta.txt",))

    assert result.returncode == 1, result.stdout
    assert "FAIL - Schritt 6: Anhangspruefung ohne Medienarchiv fehlgeschlagen" in result.stdout
    assert proofs == []


@pytest.mark.parametrize("archive", [True, False])
def test_partly_missing_attachments_write_no_proof(tmp_path: Path, archive: bool) -> None:
    proofs, result = _run_media_drill(tmp_path, archive=archive, attachments=("beta.txt", "missing.txt"))

    assert result.returncode == 1, result.stdout
    assert proofs == []


@pytest.mark.parametrize("archive", [True, False])
def test_failed_attachment_query_is_not_reported_as_no_attachments(tmp_path: Path, archive: bool) -> None:
    proofs, result = _run_media_drill(tmp_path, archive=archive, query_fails=True)

    assert result.returncode == 1, result.stdout
    assert "FAIL - Schritt 6: Anhangspruefung" in result.stdout
    assert proofs == []
