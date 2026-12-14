import re
import subprocess
from pathlib import Path, PurePosixPath

import pytest
import yaml

pytestmark = pytest.mark.architecture

PROD_COMPOSE = Path("docker-compose.prod.yml")
RUNBOOKS = (Path("docs/ops-runbook.md"), Path("docs/en/ops-runbook.md"))
ADMIN_GUIDES = (Path("docs/admin-guide.md"), Path("docs/en/admin-guide.md"))


def _maintenance_default(compose: dict[str, object]) -> str:
    value = compose["services"]["web"]["environment"]["MAINTENANCE_FLAG_FILE"]
    match = re.fullmatch(r"\$\{MAINTENANCE_FLAG_FILE:-([^}]+)}", value)
    assert match is not None, "MAINTENANCE_FLAG_FILE must have a non-empty Compose default"
    return match.group(1)


def _maintenance_section(path: Path, heading: str = "### 6.5a ") -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith(heading))
    end = next(
        (index for index in range(start + 1, len(lines)) if lines[index].startswith("### ")),
        len(lines),
    )
    return "\n".join(lines[start:end])


def test_default_flag_is_on_a_named_web_volume() -> None:
    compose = yaml.safe_load(PROD_COMPOSE.read_text(encoding="utf-8"))
    flag_path = PurePosixPath(_maintenance_default(compose))
    named_volumes = set(compose.get("volumes", {}))
    matching_mounts: list[str] = []

    for mount in compose["services"]["web"].get("volumes", []):
        source, target, *_options = mount.split(":")
        target_path = PurePosixPath(target)
        if source in named_volumes and (flag_path == target_path or target_path in flag_path.parents):
            matching_mounts.append(target)

    assert matching_mounts, f"{flag_path} must be stored below a named web volume"


# The commands read the path the running web container is configured with, so
# a custom MAINTENANCE_FLAG_FILE is honoured too (Refs #3037).
CONFIGURED_TOUCH = """exec -T web sh -c 'touch "$MAINTENANCE_FLAG_FILE"'"""
CONFIGURED_REMOVE = """exec -T web sh -c 'rm -f "$MAINTENANCE_FLAG_FILE"'"""


# Section 6.5a documents the mode; 13.1 switches it on and off around a
# data-preserving reinstall.
@pytest.mark.parametrize("heading", ["### 6.5a ", "### 13.1 "])
@pytest.mark.parametrize("runbook", RUNBOOKS)
def test_runbook_uses_the_configured_container_flag_path(runbook: Path, heading: str) -> None:
    compose = yaml.safe_load(PROD_COMPOSE.read_text(encoding="utf-8"))
    flag_path = _maintenance_default(compose)
    section = _maintenance_section(runbook, heading)

    assert "MAINTENANCE_FLAG_FILE" in compose["services"]["web"]["environment"]
    assert CONFIGURED_TOUCH in section
    assert CONFIGURED_REMOVE in section
    assert f"exec -T web touch {flag_path}" not in section
    assert f"exec -T web rm -f {flag_path}" not in section


def _assert_stops_on_failure(command: str) -> None:
    # Run only the check with a failing Docker stub, never the restart or cleanup.
    result = subprocess.run(
        ["bash", "-c", f"PATH=\ndocker() {{ echo failed; return 1; }}\n{command}\necho continued"],
        capture_output=True,
        text=True,
        env={},
        timeout=5,
    )
    assert result.stdout.splitlines() == ["failed"]
    assert result.returncode != 0


@pytest.mark.parametrize(
    ("path", "heading"),
    [
        *((book, section) for book in RUNBOOKS for section in ("### 1.2 ", "### 2.3 ", "### 6.5a ", "### 13.1 ")),
        *((guide, section) for guide in ADMIN_GUIDES for section in ("### 3.3 ", "### 4.2 ")),
        (ADMIN_GUIDES[0], "### Schritt 4:"),
        (ADMIN_GUIDES[1], "### Step 4:"),
        (Path("docs/disaster-recovery.md"), "### Schritt 5 "),
    ],
)
def test_docs_stop_before_restart_on_migration_failure(path: Path, heading: str) -> None:
    section = _maintenance_section(path, heading).replace("\\\n", " ")
    (command,) = [line for line in section.splitlines() if "docker-migrate.sh maintenance" in line]
    _assert_stops_on_failure(command)
    assert 'docker compose "${compose_files[@]}"' in command
    assert section.index("compose_files=(-f docker-compose.prod.yml)") < section.index(command)


def test_disaster_recovery_stops_on_anchor_failure() -> None:
    section = _maintenance_section(Path("docs/disaster-recovery.md"), "### Schritt 4b ")
    (check,) = [line for line in section.splitlines() if "maintenance verify_audit_chain --require-anchor" in line]
    _assert_stops_on_failure(check)


@pytest.mark.parametrize("path", [*ADMIN_GUIDES, *RUNBOOKS])
def test_restore_checks_the_imported_anchor_before_migration_and_restart(path: Path) -> None:
    heading = "### 3.3 " if path in ADMIN_GUIDES else "### 2.3 "
    section = _maintenance_section(path, heading).replace("\\\n", " ")
    (check,) = [line for line in section.splitlines() if "maintenance verify_audit_chain --require-anchor" in line]
    _assert_stops_on_failure(check)
    assert 'docker compose "${compose_files[@]}"' in check
    assert section.index("sudo ./scripts/ops/restore.sh") < section.index(check) < section.index("docker-migrate.sh")
    restart = 'docker compose "${compose_files[@]}" up -d'
    assert restart in section[section.index("docker-migrate.sh") :]
