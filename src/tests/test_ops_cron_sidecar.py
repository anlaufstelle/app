"""Guards fuer den Cron-Sidecar und den Redis-Cache-Service (Refs #794, #795).

Beide Features leben in Dateien, die keine Test-Suite sonst anfasst
(``docker-compose.prod.yml``, ``deploy/crontab``, ``Dockerfile``). Sie tragen
aber harte Betriebs- und DSGVO-Invarianten:

* Die Jobs im Sidecar MUESSEN als BYPASSRLS-Admin-Rolle laufen, sonst filtert
  RLS sie auf 0 Zeilen bzw. sie brechen fail-loud ab (Refs #1016 A1.1) — die
  Retention (Art. 5 Abs. 1 lit. e) liefe dann jede Nacht ins Leere.
* Die Schedules in ``deploy/crontab`` MUESSEN mit der autoritativen Liste in
  ``docs/ops-runbook.md`` § 3 uebereinstimmen — sonst laufen Betriebs-Doku und
  ausgelieferte Realitaet auseinander.
* supercronic MUSS versions- und sha256-gepinnt ins Image kommen (dieselbe
  Integritaetszusage wie ``pip wheel --require-hashes``).
* Der Redis-Service darf keinen Host-Port und keine Persistenz haben.

Bewusst textbasiert (kein YAML-Parser): identisch zu allen anderen Ops-Guards
im Repo (``test_architecture_guards_ops.py``) und unabhaengig davon, ob PyYAML
gerade transitiv im Dev-Env liegt.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_PROD = REPO_ROOT / "docker-compose.prod.yml"
CRONTAB = REPO_ROOT / "deploy" / "crontab"
DOCKERFILE = REPO_ROOT / "Dockerfile"
RUNBOOK = REPO_ROOT / "docs" / "ops-runbook.md"


# Der ausgelieferte Zeitplan, eingefroren gegen docs/ops-runbook.md § 3.1.
# Backup fehlt hier bewusst: es faehrt ``docker compose exec`` und braeuchte
# den Docker-Socket im Sidecar (root-aequivalent auf dem Host) — es bleibt
# Host-Cron, siehe Runbook § 3.3.
EXPECTED_JOBS = {
    "enforce_retention": "0 3 * * *",
    "verify_audit_chain": "30 3 * * *",
    "create_statistics_snapshots": "0 4 1 * *",
    "cleanup_orphan_storage_files": "30 4 * * *",
    "clearsessions": "0 5 * * *",
    "detect_breaches": "30 * * * *",
}


def _service_block(compose_text: str, service: str) -> str:
    """Schneidet den YAML-Block eines Compose-Service heraus (Einrueckung 2).

    Kommentarzeilen fliegen raus: die Compose-Dateien dieses Repos sind stark
    kommentiert, und ein Guard darf nicht auf die Prosa ueber einer Einstellung
    anschlagen ("KEIN ports:" haette sonst als ``ports:`` gezaehlt).
    """
    match = re.search(
        rf"^  {re.escape(service)}:\n(?P<body>(?:(?:    .*)?\n)*)",
        compose_text,
        re.MULTILINE,
    )
    assert match is not None, f"Service '{service}' fehlt in docker-compose.prod.yml"
    return "\n".join(line for line in match.group("body").splitlines() if not line.lstrip().startswith("#"))


def _crontab_job_lines() -> list[str]:
    """Nicht-Kommentar-, nicht-Leerzeilen aus ``deploy/crontab``."""
    return [
        line
        for line in CRONTAB.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


class TestShippedCrontab:
    """``deploy/crontab`` — die ausgelieferte Job-Definition des Sidecars."""

    def test_every_line_is_a_five_field_cron_entry(self) -> None:
        """supercronic erwartet das klassische 5-Felder-Format OHNE User-Feld.

        Ein versehentlich uebernommenes 6. Feld (System-``/etc/crontab``-Format,
        wie es in Host-Anleitungen ueblich ist) wuerde supercronic als Teil des
        Kommandos interpretieren: der Job scheitert dann bei jedem Tick, aber
        der Container laeuft weiter — ein Ausfall, den niemand sieht."""
        for line in _crontab_job_lines():
            fields = line.split(maxsplit=5)
            assert len(fields) == 6, f"keine 5 Zeitfelder + Kommando: {line!r}"
            schedule, command = fields[:5], fields[5]
            for field in schedule:
                assert re.fullmatch(r"[\d*/,\-]+", field), f"ungueltiges Cron-Feld {field!r} in {line!r}"
            assert command.startswith("python manage.py "), (
                f"Kommando muss ein manage.py-Command im Container sein: {command!r}"
            )

    def test_schedules_match_the_runbook(self) -> None:
        """Genau die Jobs und Zeiten aus docs/ops-runbook.md § 3.1 — nicht mehr, nicht weniger."""
        found = {}
        for line in _crontab_job_lines():
            *schedule, command = line.split(maxsplit=5)
            found[command.removeprefix("python manage.py ").strip()] = " ".join(schedule)
        assert found == EXPECTED_JOBS

    def test_no_docker_socket_dependent_job(self) -> None:
        """Kein ``backup.sh``/``docker`` im Sidecar.

        Das Backup faehrt ``docker compose exec`` (pg_dump im db-Container,
        tar im web-Container). Damit es im Sidecar liefe, muesste der
        Docker-Socket hineingemountet werden — das ist root-aequivalent auf dem
        Host und wuerde ``cap_drop: ALL`` / ``no-new-privileges`` des gesamten
        Stacks entwerten. Backup bleibt daher Host-Cron (Runbook § 3.3)."""
        for line in _crontab_job_lines():
            assert "docker" not in line, f"Sidecar-Job darf kein docker aufrufen: {line!r}"
            assert "backup.sh" not in line, f"Backup gehoert nicht in den Sidecar: {line!r}"

    def test_runbook_documents_every_shipped_job(self) -> None:
        """Doku und ausgelieferte Datei duerfen nicht auseinanderlaufen."""
        runbook = RUNBOOK.read_text(encoding="utf-8")
        for command in EXPECTED_JOBS:
            assert command in runbook, f"{command} laeuft im Sidecar, steht aber nicht im Runbook"


class TestCronSidecarService:
    """``cron``-Service in docker-compose.prod.yml."""

    def test_runs_jobs_as_admin_db_role(self) -> None:
        """DSGVO-kritisch (Refs #1016 A1.1 / #1335): BYPASSRLS-Rolle statt App-Rolle.

        Ausserhalb eines HTTP-Requests setzt niemand die GUC
        ``app.current_facility_id``. Als RLS-gefilterte App-Rolle saehe
        ``enforce_retention`` 0 Zeilen; der Guard in ``enforce_retention.py``
        bricht deshalb fail-loud ab — die Aufbewahrungsfristen wuerden nie
        durchgesetzt. Genau dieselbe Umschaltung macht der Dev-Pfad in
        ``dev-ops/deploy/run-as-admin.sh``."""
        block = _service_block(COMPOSE_PROD.read_text(encoding="utf-8"), "cron")
        assert "POSTGRES_USER: ${POSTGRES_ADMIN_USER}" in block
        assert "POSTGRES_PASSWORD: ${POSTGRES_ADMIN_PASSWORD}" in block

    def test_uses_supercronic_with_the_repo_crontab(self) -> None:
        block = _service_block(COMPOSE_PROD.read_text(encoding="utf-8"), "cron")
        assert "/usr/local/bin/supercronic" in block
        assert "./deploy/crontab:/etc/anlaufstelle/crontab:ro" in block

    def test_is_hardened_and_has_no_ports(self) -> None:
        """Gleiche Runtime-Haertung wie web (Refs #1374); ein Scheduler ohne
        Netz-Endpunkt darf keinen Port exponieren."""
        block = _service_block(COMPOSE_PROD.read_text(encoding="utf-8"), "cron")
        assert '"no-new-privileges:true"' in block
        assert "read_only: true" in block
        assert "cap_drop:" in block
        assert "ports:" not in block

    def test_does_not_tmpfs_over_the_static_manifest(self) -> None:
        """Anders als web laeuft im Sidecar KEIN Entrypoint-collectstatic.

        Ein ``/app/staticfiles``-tmpfs (aus dem web-Service kopiert) wuerde das
        im Image gebackene Staticfiles-Manifest verdecken; jedes Template mit
        ``{% static %}`` — z.B. in einer Breach-Benachrichtigung — wuerfe dann
        einen ValueError."""
        block = _service_block(COMPOSE_PROD.read_text(encoding="utf-8"), "cron")
        assert "/app/staticfiles" not in block

    def test_sets_an_explicit_timezone(self) -> None:
        """Ohne TZ liefe der Container in UTC — "03:00" waere je nach Jahreszeit
        04:00/05:00 Ortszeit und die im Runbook zugesagte Reihenfolge
        (Backup 02:00 vor Retention 03:00) waere nicht mehr garantiert."""
        block = _service_block(COMPOSE_PROD.read_text(encoding="utf-8"), "cron")
        assert "TZ: ${TZ:-Europe/Berlin}" in block


class TestRedisCacheService:
    """``redis``-Service in docker-compose.prod.yml (Refs #795)."""

    def test_image_is_digest_pinned(self) -> None:
        block = _service_block(COMPOSE_PROD.read_text(encoding="utf-8"), "redis")
        assert re.search(r"image: redis:\d+-alpine@sha256:[0-9a-f]{64}", block), (
            "Redis-Image muss wie die uebrigen Images per @sha256 gepinnt sein (Refs #1373)"
        )

    def test_has_no_host_port(self) -> None:
        """Der Cache haengt nur im ``internal``-Netz; ``requirepass`` ist eine
        zweite Schranke und kein Grund, den Dienst am Host zu veroeffentlichen."""
        block = _service_block(COMPOSE_PROD.read_text(encoding="utf-8"), "redis")
        assert "ports:" not in block

    def test_persistence_is_disabled(self) -> None:
        """Reiner Cache: RDB und AOF aus, kein Volume.

        Persistenz waere hier ein Datenschutz-Minus — sie schriebe
        Rate-Limit-Schluessel (Client-IPs, User-IDs) auf die Platte, wo keine
        Retention sie erfasst."""
        block = _service_block(COMPOSE_PROD.read_text(encoding="utf-8"), "redis")
        assert "--save" in block
        assert "--appendonly" in block
        assert "volumes:" not in block

    def test_is_hardened(self) -> None:
        block = _service_block(COMPOSE_PROD.read_text(encoding="utf-8"), "redis")
        assert '"no-new-privileges:true"' in block
        assert "read_only: true" in block
        assert "user: redis" in block

    def test_requirepass_is_wired_from_env(self) -> None:
        """Das einfache ``-`` laesst ein leeres ``REDIS_PASSWORD=`` die
        Authentifizierung wirklich abschalten, analog zu ``--save ""``."""
        block = _service_block(COMPOSE_PROD.read_text(encoding="utf-8"), "redis")
        assert "- --requirepass\n      - ${REDIS_PASSWORD-}" in block

    def test_healthcheck_authenticates(self) -> None:
        """``redis-cli ping`` endet bei NOAUTH mit Exit 0. Ohne ``grep -q
        PONG`` waere der Healthcheck mit requirepass falsch gruen und ``web``
        startete gegen einen nicht erreichbaren Cache."""
        block = _service_block(COMPOSE_PROD.read_text(encoding="utf-8"), "redis")
        assert "--no-auth-warning" in block
        assert "grep -q PONG" in block

    def test_redis_password_reaches_only_the_redis_service(self) -> None:
        """Die App erhaelt das Passwort nur eingebettet in ``REDIS_URL``.

        Ein eigener Environment-Key in den App-Services waere unnoetige
        Angriffsoberflaeche und koppelte den Allowlist-Guard an eine zweite
        Bedingung.
        """
        text = COMPOSE_PROD.read_text(encoding="utf-8")
        redis = _service_block(text, "redis")
        assert re.search(r"^\s+REDIS_PASSWORD:", redis, re.MULTILINE)
        for service in ("web", "maintenance", "cron"):
            block = _service_block(text, service)
            assert not re.search(r"^\s+REDIS_PASSWORD:", block, re.MULTILINE)

    def test_env_example_documents_redis_password(self) -> None:
        """Der Kommentar dokumentiert das Secret, ohne es zum aktiven
        Runtime-Key der Web-Allowlist zu machen."""
        text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        assert "REDIS_PASSWORD" in text
        assert not re.search(r"^REDIS_PASSWORD=", text, re.MULTILINE)

    @pytest.mark.parametrize("service", ["web", "maintenance", "cron"])
    def test_app_services_point_at_the_shipped_redis(self, service: str) -> None:
        """``${REDIS_URL-...}`` (EIN Bindestrich) statt ``:-``: so bleibt ein
        bewusst LEER gesetztes REDIS_URL leer und ``prod.py`` faellt auf den
        DatabaseCache zurueck. Mit ``:-`` wuerde der Default auch die
        Abschaltung ueberschreiben. ``:+`` setzt das Credential-Segment nur
        mit Passwort, sodass der Default sonst byte-identisch bleibt."""
        block = _service_block(COMPOSE_PROD.read_text(encoding="utf-8"), service)
        assert "REDIS_URL: ${REDIS_URL-redis://${REDIS_PASSWORD:+:${REDIS_PASSWORD}@}redis:6379/1}" in block


def _supercronic_stage() -> str:
    """The Dockerfile stage that builds supercronic, without comment lines."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    match = re.search(r"^FROM [^\n]* AS supercronic\n.*?(?=^FROM )", text, re.MULTILINE | re.DOTALL)
    assert match is not None, "Dockerfile has no stage 'supercronic'"
    return "\n".join(line for line in match.group().splitlines() if not line.lstrip().startswith("#"))


def _pin(name: str) -> str:
    match = re.search(rf"^ENV {name}=(\S+)$", _supercronic_stage(), re.MULTILINE)
    assert match is not None, f"{name} is not pinned in the supercronic stage"
    return match.group(1)


class TestSupercronicBuild:
    """supercronic is compiled in its own Dockerfile stage (Refs #3379)."""

    PAYLOAD = b"source archive"

    def _run_build_step(self, tmp_path: Path, checksum: str, **env: str) -> tuple[int, list[str]]:
        """Run the real ``RUN`` instruction of the stage with stubs for the download, tar and the compiler.

        Returns the exit code and the calls of ``tar`` and ``go``; checksum and shell logic are the shipped ones.
        """
        runs = re.findall(r"^RUN (.*?)(?<!\\)$", _supercronic_stage(), re.MULTILINE | re.DOTALL)
        build, *later = runs
        # Only the license texts are collected from the finished program afterwards (Refs #3593).
        assert [step.split()[:2] for step in later] == [["sh", "/usr/local/bin/collect-go-licenses.sh"]], (
            "download, check and build belong into one instruction"
        )
        archive = tmp_path / "supercronic.tar.gz"
        path = re.search(r"wget -q -O (\S+) ", build)
        assert path is not None, "download changed, the stubs no longer apply"
        script = build.replace("\\\n", " ").replace(path.group(1), str(archive))
        tools, log = tmp_path / "bin", tmp_path / "calls.log"
        tools.mkdir()
        log.touch()
        (tmp_path / "payload").write_bytes(self.PAYLOAD)
        stubs = {
            "wget": f'echo "$*" > "{tmp_path}/url"\ncp "{tmp_path}/payload" "{archive}"',
            "tar": f'echo "tar" >> "{log}"',
            "go": f'echo "go CGO_ENABLED=$CGO_ENABLED GOOS=$GOOS GOARCH=$GOARCH $*" >> "{log}"',
        }
        for name, body in stubs.items():
            (tools / name).write_text(f"#!/bin/sh\n{body}\n")
            (tools / name).chmod(0o755)
        result = subprocess.run(
            ["/bin/sh", "-c", script],
            cwd=tmp_path,
            env={
                "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
                "SUPERCRONIC_VERSION": _pin("SUPERCRONIC_VERSION"),
                "SUPERCRONIC_SHA256": checksum,
                **env,
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        return result.returncode, log.read_text().splitlines()

    def test_version_checksum_and_compiler_are_pinned(self) -> None:
        assert re.fullmatch(r"v\d+\.\d+\.\d+", _pin("SUPERCRONIC_VERSION"))
        assert re.fullmatch(r"[0-9a-f]{64}", _pin("SUPERCRONIC_SHA256"))
        compiler = re.match(r"FROM \S+ golang:(\d+)\.(\d+)\.(\d+)-\S+@sha256:[0-9a-f]{64} AS", _supercronic_stage())
        assert compiler is not None, "the Go image needs a full version and a digest"
        assert tuple(int(part) for part in compiler.groups()) >= (1, 27, 5), (
            "CVE-2026-97044 and five more findings in the Go standard library are fixed in 1.27.5"
        )

    def test_tampered_archive_stops_the_build_before_unpacking(self, tmp_path: Path) -> None:
        """A moved release tag or a manipulated download must not reach the compiler."""
        code, calls = self._run_build_step(tmp_path, _pin("SUPERCRONIC_SHA256"))
        assert code != 0
        assert calls == []

    @pytest.mark.parametrize("arch", ["amd64", "arm64", ""])
    def test_matching_archive_is_compiled_for_the_target(self, tmp_path: Path, arch: str) -> None:
        """Without TARGETARCH (classic builder) Go gets an empty value and compiles for the host."""
        target = {"TARGETOS": "linux" if arch else "", "TARGETARCH": arch}
        code, calls = self._run_build_step(tmp_path, hashlib.sha256(self.PAYLOAD).hexdigest(), **target)
        assert code == 0
        assert calls[0] == "tar"
        version = _pin("SUPERCRONIC_VERSION")
        assert calls[1:] == [
            f"go CGO_ENABLED=0 GOOS={target['TARGETOS']} GOARCH={arch} build -trimpath "
            f"-ldflags -X main.Version={version} -o /out/supercronic ."
        ]
        url = (tmp_path / "url").read_text()
        assert f"https://codeload.github.com/aptible/supercronic/tar.gz/refs/tags/{version}" in url

    def test_stage_declares_the_target_and_works_in_both_builders(self) -> None:
        """The classic builder sets no BUILDPLATFORM and ignores ``ADD --checksum`` without a message."""
        stage = _supercronic_stage()
        assert stage.startswith("FROM --platform=${BUILDPLATFORM:-linux} "), "emulated or no build otherwise"
        assert re.search(r"^ARG TARGETOS$", stage, re.MULTILINE)
        assert re.search(r"^ARG TARGETARCH$", stage, re.MULTILINE), "arm64 would get the binary of the build host"
        assert "ADD " not in stage

    def test_module_check_against_go_sum_stays_on(self) -> None:
        for switch in ("GONOSUMDB", "GONOSUMCHECK", "GOSUMDB", "GOFLAGS", "GOINSECURE", "GOPRIVATE", "-mod=mod"):
            assert switch not in _supercronic_stage()

    def test_image_contains_the_compiled_binary(self) -> None:
        text = DOCKERFILE.read_text(encoding="utf-8")
        final = text[text.index(" AS final\n") :]
        assert "COPY --from=supercronic /out/supercronic /usr/local/bin/supercronic" in final
        assert text.count("/usr/local/bin/supercronic") == 1
