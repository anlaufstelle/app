"""``restore.sh --accept-missing-media``: restore although the media archive is lost (#3342)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from django.db import connection

from tests.test_ops_restore_media_order import (
    OPS_DIR,
    _base_env,
    _install_real_media_docker,
    _make_sandbox,
    _rewrite_manifest_media_hash,
    _run_hwm_restore,
    _signed_hwm_payload,
)

pytestmark = pytest.mark.architecture

OPTION = "--accept-missing-media"
SKIP_ANCHOR = "--skip-audit-anchor"
COUNTER = OPS_DIR / "lib" / "count_missing_attachments.py"
CHECKER = OPS_DIR / "lib" / "check_attachments.py"
TWO_ROWS = '["facility-123","document.enc"]\n["facility-123","second.enc"]'
NAMES = ("facility-123", "document.enc", "second.enc")
# The shell and both container scripts must judge a stored path alike.
VALID_PARTS = ["a.enc", ".a", "..a", "a.", "...", ". ", " ", 'a"', 'a",".', '"', "a\\", "\\", "a\nb", "ä.enc", "null"]
INVALID_PARTS = ["", ".", "..", "/", "/a", "a/", "a/b", "../a", 'a"/b', None]


class Restore:
    """A set whose media archive is lost, and a media directory holding one of two files."""

    def __init__(self, tmp_path: Path, *, bound: bool = True, archive_lost: bool = True) -> None:
        self.root, bindir, self.action_log, self.dump, self.archive = _make_sandbox(tmp_path)
        if not bound:
            _rewrite_manifest_media_hash(self.dump.with_name("anlaufstelle_2026-09-10_020000.manifest"), None)
        if archive_lost:
            self.archive.unlink()
            self.archive.with_name(f"{self.archive.name}.hmac").unlink()
        self.media = tmp_path / "container" / "media"
        (self.media / "facility-123").mkdir(parents=True)
        (self.media / "facility-123" / "document.enc").write_bytes(b"kept")
        _install_real_media_docker(bindir)
        self.env = _base_env(self.root, bindir, self.action_log) | {
            "HOST_MEDIA_ROOT": str(self.media),
            "CONTAINER_MEDIA_ROOT": "/data/media",
            # The maintenance container reads its own MEDIA_ROOT.
            "MEDIA_ROOT": str(self.media),
            "ATTACHMENT_ROWS": TWO_ROWS,
        }

    def run(self, *args: str, stdin: str = "", **env: str) -> subprocess.CompletedProcess[str]:
        """Run restore.sh; stdout holds both streams in the order of the messages."""
        return subprocess.run(
            ["bash", str(self.root / "scripts" / "ops" / "restore.sh"), *args],
            input=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=self.env | env,
            cwd=self.root,
            timeout=30,
        )

    def patch_docker(self, old: str, new: str) -> None:
        docker = next(path / "docker" for path in map(Path, self.env["PATH"].split(":")) if (path / "docker").exists())
        stub = docker.read_text(encoding="utf-8")
        assert stub.count(old) == 1
        docker.write_text(stub.replace(old, new), encoding="utf-8")

    def stop_python_containers(self) -> None:
        """``docker compose run`` answers like a daemon that cannot start the container."""
        self.patch_docker(
            "#!/usr/bin/env bash\n",
            '#!/usr/bin/env bash\n[[ "$*" != *"--entrypoint python3 -T maintenance"* ]] || exit 125\n',
        )

    @property
    def actions(self) -> list[str]:
        return self.action_log.read_text(encoding="utf-8").splitlines()

    @property
    def switched(self) -> bool:
        return any("RENAME TO" in line for line in self.actions)

    @property
    def stopped_writers(self) -> bool:
        return any("stop web cron" in line for line in self.actions)

    @property
    def dropped_recovery_database(self) -> bool:
        return 'DROP DATABASE IF EXISTS "anlaufstelle_restore_' in self.actions[-1]


@pytest.mark.parametrize("bound", [True, False], ids=["archive-lost", "never-bound"])
def test_option_switches_after_a_warning_with_both_numbers(tmp_path: Path, bound: bool) -> None:
    restore = Restore(tmp_path, bound=bound)

    result = restore.run("--yes", OPTION, str(restore.dump))

    assert result.returncode == 0, result.stdout
    assert restore.switched
    assert "RESTORE-SATZ WIEDERHERGESTELLT: 2026-09-10_020000" in result.stdout
    warning = result.stdout.index(f"WARNUNG: {OPTION}: Kein Medienarchiv zum Satz.")
    total = result.stdout.index("Anhänge in der wiederhergestellten Datenbank: 2.")
    volume = result.stdout.index("Davon fehlen im vorhandenen Medien-Volume: 1.")
    assert warning < total < volume < result.stdout.index("Stoppe schreibende Dienste")
    assert "Anhänge prüfen und ein neues Backup erstellen" in result.stdout[volume:]
    assert not [name for name in NAMES if name in result.stdout]
    # The media volume stays as it is, and the run claims no restore proof.
    assert (restore.media / "facility-123" / "document.enc").read_bytes() == b"kept"
    assert not [line for line in restore.actions if "mark_restore_verified" in line or "rm -rf" in line]


def test_warning_says_when_the_volume_could_not_be_checked(tmp_path: Path) -> None:
    restore = Restore(tmp_path)

    result = restore.run("--yes", OPTION, str(restore.dump), MEDIA_ROOT="")

    assert result.returncode == 0, result.stdout
    assert restore.switched
    assert "Anhänge in der wiederhergestellten Datenbank: 2." in result.stdout
    assert "Das vorhandene Medien-Volume wurde nicht geprüft." in result.stdout
    assert "Davon fehlen" not in result.stdout


def test_a_container_that_does_not_start_leaves_valid_paths_accepted(tmp_path: Path) -> None:
    restore = Restore(tmp_path)
    restore.stop_python_containers()

    result = restore.run("--yes", OPTION, str(restore.dump))

    assert result.returncode == 0, result.stdout
    assert restore.switched
    assert "Das vorhandene Medien-Volume wurde nicht geprüft." in result.stdout


def test_option_without_attachments_switches_and_says_so(tmp_path: Path) -> None:
    restore = Restore(tmp_path)

    result = restore.run("--yes", OPTION, str(restore.dump), ATTACHMENT_ROWS="")

    assert result.returncode == 0, result.stdout
    assert restore.switched
    assert "Die wiederhergestellte Datenbank enthält keine Anhänge" in result.stdout
    assert "Anhänge prüfen" not in result.stdout


@pytest.mark.parametrize(
    ("args", "stdin"), [(("--yes",), ""), ((), "ja\n")], ids=["non-interactive", "confirmed-at-the-prompt"]
)
def test_confirmation_alone_does_not_accept_a_lost_archive(tmp_path: Path, args: tuple[str, ...], stdin: str) -> None:
    restore = Restore(tmp_path)

    result = restore.run(*args, str(restore.dump), stdin=stdin)

    assert result.returncode == 1, result.stdout
    assert "Satz unvollstaendig: Medien-Archiv fehlt" in result.stdout
    assert OPTION in result.stdout
    assert not [line for line in restore.actions if " psql " in line]


def test_confirmation_alone_does_not_accept_a_set_without_archive(tmp_path: Path) -> None:
    restore = Restore(tmp_path, bound=False)

    result = restore.run("--yes", str(restore.dump))

    assert result.returncode == 1, result.stdout
    assert "lists 2 attachment(s), but this backup set has no media archive" in result.stdout
    assert OPTION in result.stdout
    assert not restore.switched
    assert not restore.stopped_writers
    assert restore.dropped_recovery_database


def test_other_errors_of_the_set_do_not_suggest_the_option(tmp_path: Path) -> None:
    restore = Restore(tmp_path)
    restore.dump.write_bytes(restore.dump.read_bytes() + b"changed")

    result = restore.run("--yes", str(restore.dump))

    assert result.returncode == 1, result.stdout
    assert "Manifest-Dump-Hash passt nicht" in result.stdout
    assert OPTION not in result.stdout


@pytest.mark.parametrize("args", [("--yes",), ("--yes", OPTION)], ids=["without-option", "with-option"])
def test_existing_archive_must_be_passed(tmp_path: Path, args: tuple[str, ...]) -> None:
    restore = Restore(tmp_path, archive_lost=False)

    result = restore.run(*args, str(restore.dump))

    assert result.returncode == 1, result.stdout
    assert f"pass it as the second argument: {restore.archive}" in result.stdout
    assert not [line for line in restore.actions if " psql " in line]


@pytest.mark.parametrize("args", [(OPTION,), ()], ids=["with-option", "without-option"])
def test_an_unbound_archive_is_named_before_the_switch(tmp_path: Path, args: tuple[str, ...]) -> None:
    """The signed manifest binds no archive, so the one next to the dump cannot be restored."""
    restore = Restore(tmp_path, bound=False, archive_lost=False)

    result = restore.run(*args, str(restore.dump), stdin="ja\n", ATTACHMENT_ROWS=TWO_ROWS if args else "")

    assert result.returncode == 0, result.stdout
    notice = result.stdout.index(f"nicht gebunden: {restore.archive.name}")
    assert notice < result.stdout.index("Lege Wiederherstellungs-Datenbank") < result.stdout.index("Schalte auf")
    assert not [name for name in NAMES if name in result.stdout]

    refused = restore.run("--yes", str(restore.dump), str(restore.archive))
    assert refused.returncode == 1
    assert "Der Satz bindet kein Medien-Archiv" in refused.stdout


@pytest.mark.parametrize("bound", [True, False], ids=["archive-lost", "never-bound"])
def test_no_archive_is_named_when_none_lies_next_to_the_dump(tmp_path: Path, bound: bool) -> None:
    restore = Restore(tmp_path, bound=bound)

    result = restore.run("--yes", OPTION, str(restore.dump))

    assert result.returncode == 0, result.stdout
    assert "nicht gebunden" not in result.stdout


def test_option_stops_when_the_attachments_cannot_be_read(tmp_path: Path) -> None:
    restore = Restore(tmp_path)
    restore.patch_docker("        printf '%s\\n' \"$ATTACHMENT_ROWS\"\n", "        exit 1\n")

    result = restore.run("--yes", OPTION, str(restore.dump))

    assert result.returncode == 1, result.stdout
    assert "could not read the attachments of the restored database" in result.stdout
    assert not restore.switched
    assert not restore.stopped_writers
    assert restore.dropped_recovery_database


@pytest.mark.parametrize("container_starts", [True, False], ids=["container-starts", "container-fails"])
def test_option_does_not_cover_an_invalid_attachment_path(tmp_path: Path, container_starts: bool) -> None:
    restore = Restore(tmp_path)
    if not container_starts:
        restore.stop_python_containers()
    rows = '["facility-123","document.enc"]\n["facility-123","../outside.enc"]'

    result = restore.run("--yes", OPTION, str(restore.dump), ATTACHMENT_ROWS=rows)

    assert result.returncode == 1, result.stdout
    assert "invalid path" in result.stdout
    assert "outside.enc" not in result.stdout
    assert not restore.switched
    assert not restore.stopped_writers
    assert restore.dropped_recovery_database


@pytest.mark.parametrize("exit_code", [2, 127, 137], ids=["error", "missing", "killed"])
@pytest.mark.parametrize("last", ["second.enc", "../outside.enc"], ids=["valid", "invalid"])
def test_option_stops_when_the_paths_cannot_be_checked(tmp_path: Path, exit_code: int, last: str) -> None:
    """The run ends as for an invalid path, but does not claim to have found one (Refs #3342)."""
    restore = Restore(tmp_path)
    grep = Path(restore.env["PATH"].split(":")[0]) / "grep"
    # Only the check of the paths carries this part of its pattern; every other grep works.
    grep.write_text(
        f"""#!/usr/bin/env bash
[[ "$*" != *'{{0,2}}'* ]] || exit {exit_code}
exec {shutil.which("grep")} "$@"
""",
        encoding="utf-8",
    )
    grep.chmod(0o755)
    rows = f'["facility-123","document.enc"]\n["facility-123","{last}"]'

    result = restore.run("--yes", OPTION, str(restore.dump), ATTACHMENT_ROWS=rows)

    assert result.returncode == 1, result.stdout
    assert "could not check the attachment paths of the restored database; not switching over" in result.stdout
    assert "invalid path" not in result.stdout
    assert not [name for name in (*NAMES, "outside.enc") if name in result.stdout]
    assert not restore.switched
    assert not restore.stopped_writers
    assert restore.dropped_recovery_database


@pytest.mark.parametrize("damage", ["incomplete", "changed", "missing-sidecar", "missing-file"])
def test_option_does_not_lift_a_check_of_a_passed_archive(tmp_path: Path, damage: str) -> None:
    restore = Restore(tmp_path, archive_lost=False)
    if damage == "changed":
        restore.archive.write_bytes(restore.archive.read_bytes() + b"changed")
    elif damage == "missing-sidecar":
        restore.archive.with_name(f"{restore.archive.name}.hmac").unlink()
    elif damage == "missing-file":
        restore.archive.unlink()

    # The archive of the fixture contains neither of the two attachments.
    result = restore.run("--yes", OPTION, str(restore.dump), str(restore.archive))

    assert result.returncode == 1, result.stdout
    assert f"HINWEIS: {OPTION} hat hier keine Wirkung" in result.stdout
    assert not restore.switched
    assert not restore.stopped_writers
    assert (restore.media / "facility-123" / "document.enc").read_bytes() == b"kept"
    if damage == "incomplete":
        assert restore.dropped_recovery_database


def test_option_with_a_complete_archive_restores_the_media_as_usual(tmp_path: Path) -> None:
    restore = Restore(tmp_path, archive_lost=False)

    result = restore.run(
        "--yes", OPTION, str(restore.dump), str(restore.archive), ATTACHMENT_ROWS='["nested","beta.txt"]'
    )

    assert result.returncode == 0, result.stdout
    assert f"HINWEIS: {OPTION} hat hier keine Wirkung" in result.stdout
    assert "Medien-Wiederherstellung abgeschlossen." in result.stdout
    assert "Anhänge prüfen" not in result.stdout
    assert (restore.media / "nested" / "beta.txt").read_bytes() == b"fuenf"


@pytest.mark.parametrize(
    "order",
    [(OPTION, "--yes", "DUMP"), ("--yes", "DUMP", OPTION), ("DUMP", OPTION, "--yes"), (OPTION, "--yes", "--", "DUMP")],
)
def test_option_works_in_any_position(tmp_path: Path, order: tuple[str, ...]) -> None:
    restore = Restore(tmp_path)

    result = restore.run(*(str(restore.dump) if arg == "DUMP" else arg for arg in order))

    assert result.returncode == 0, result.stdout
    assert restore.switched


@pytest.mark.parametrize(
    "options",
    [(), (SKIP_ANCHOR,), (OPTION,), (SKIP_ANCHOR, OPTION)],
    ids=["no-option", "skip-anchor", "missing-media", "both"],
)
def test_failure_after_the_switch_repeats_the_options(tmp_path: Path, options: tuple[str, ...]) -> None:
    """The hint names every option of the run; without one of them the repeat stops or acts differently."""
    result, _, _ = _run_hwm_restore(tmp_path, _signed_hwm_payload(tmp_path), stream_fails=True, extra_args=options)

    assert result.returncode != 0
    assert "writers must remain stopped" in result.stderr
    assert f"Repeat {' '.join(('restore.sh --yes', *options))} with the same signed" in result.stderr


@pytest.mark.parametrize("args", [(), ("--unknown",)], ids=["usage", "unknown-option"])
def test_option_is_listed_in_the_help(tmp_path: Path, args: tuple[str, ...]) -> None:
    result = Restore(tmp_path).run(*args)

    assert result.returncode == 1
    assert OPTION in result.stdout


def test_help_prints_the_usage_without_a_restore(tmp_path: Path) -> None:
    restore = Restore(tmp_path)

    result = restore.run("--help")

    assert result.returncode == 0
    assert OPTION in result.stdout
    assert restore.actions == []


def _count(rows: list[tuple[str, str]], media_root: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", COUNTER.read_text(encoding="utf-8")],
        input="".join(f"{json.dumps(row)}\n" for row in rows),
        capture_output=True,
        text=True,
        env={**os.environ, "MEDIA_ROOT": media_root},
        timeout=10,
    )


def test_counter_counts_everything_that_is_not_a_file(tmp_path: Path) -> None:
    (tmp_path / "facility").mkdir()
    (tmp_path / "facility" / "kept.enc").write_bytes(b"")
    (tmp_path / "facility" / "directory.enc").mkdir()
    rows = [("facility", "kept.enc"), ("facility", "gone.enc"), ("facility", "directory.enc"), ("other", "gone.enc")]

    assert _count(rows, str(tmp_path)).stdout == "3\n"
    # A media directory that was never created holds none of the files.
    assert _count(rows, str(tmp_path / "absent")).stdout == "4\n"


@pytest.mark.parametrize(
    ("name", "media_root", "exit_code"),
    [("a.enc", "", 1), ("a.enc", "relative", 1), ("a" * 5000, None, 1), ("..", None, 3), ("a/b.enc", None, 3)],
    ids=["unset", "relative", "unreadable", "parent", "nested"],
)
def test_counter_gives_no_number_when_it_cannot_tell(
    tmp_path: Path, name: str, media_root: str | None, exit_code: int
) -> None:
    result = _count([("facility", "kept.enc"), ("facility", name)], str(tmp_path) if media_root is None else media_root)

    assert result.returncode == exit_code
    assert result.stdout == ""


def _accepted_by_the_shell(rows: str) -> bool:
    script = 'source "$1"; backup_attachment_paths_valid "$2" && echo valid || echo invalid'
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script, "bash", str(OPS_DIR / "lib" / "backup-set.sh"), rows],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert (result.returncode, result.stderr) == (0, "")
    return result.stdout == "valid\n"


@pytest.mark.django_db
@pytest.mark.parametrize("position", ["facility", "name"])
def test_shell_and_containers_judge_a_path_alike(tmp_path: Path, position: str) -> None:
    """The rows come from PostgreSQL, so its JSON spelling is part of the comparison."""
    for valid, part in [(True, part) for part in VALID_PARTS] + [(False, part) for part in INVALID_PARTS]:
        pair = (part, "kept.enc") if position == "facility" else ("facility", part)
        with connection.cursor() as cursor:
            cursor.execute("SELECT json_build_array(%s::text, %s::text)::text", pair)
            row = cursor.fetchone()[0]
        checked = subprocess.run(
            [sys.executable, str(CHECKER), str(tmp_path)], input=row, capture_output=True, text=True, timeout=10
        )

        assert _accepted_by_the_shell(row) is valid, row
        assert _accepted_by_the_shell(f'["facility", "kept.enc"]\n{row}\n["facility", "kept.enc"]') is valid, row
        # Exit code 3 of the counter and this message of the checker name the path itself.
        assert (_count([pair], str(tmp_path)).returncode != 3) is valid, row
        assert ("Ungueltiger Anhangpfad" not in checked.stderr) is valid, row


def test_the_shell_needs_no_temporary_file_for_the_check() -> None:
    """A full disk must not let an invalid path pass: bash stores a long here-string in a file."""
    script = """
source "$1"
rows='["facility","../outside.enc"]'
for _ in $(seq 3000); do rows+=$'\\n["facility","aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.enc"]'; done
trap '' XFSZ
ulimit -f 0
backup_attachment_paths_valid "$rows" && echo valid || echo "status $?"
"""
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script, "bash", str(OPS_DIR / "lib" / "backup-set.sh")],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert (result.stdout, result.stderr) == ("status 1\n", "")


@pytest.mark.parametrize("rows", ["", "no json", '["facility"]', '["facility", "a.enc", "b.enc"]', '["facility", 1]'])
def test_the_shell_accepts_nothing_but_pairs_of_names(rows: str) -> None:
    assert not _accepted_by_the_shell(rows)
