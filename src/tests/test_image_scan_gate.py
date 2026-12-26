"""Vulnerability gate for the app image and the production third-party images.

``scripts/scan_images.py`` runs Trivy as a digest-pinned container image
against the app image (each platform on its own) and the third-party images
pinned in ``docker-compose.prod.yml``. Every test puts a stub ``docker`` on
``PATH``; nothing is pulled or scanned for real.

A check that could not be completed (missing digest, scanner, database or
registry error, unusable scanner output, missing Go detection for supercronic or
Caddy in the app image) exits with code 2 and never looks like a clean result.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import subprocess  # noqa: S404
import sys
import time
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.architecture

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "scan_images.py"
COMPOSE = REPO_ROOT / "docker-compose.prod.yml"
APP = "ghcr.io/anlaufstelle/app@sha256:" + "a" * 64
# Go programs compiled into the app image, each with one of its modules.
APP_PROGRAMS = {
    "usr/local/bin/supercronic": "github.com/robfig/cron/v3",
    "usr/local/bin/caddy": "github.com/caddyserver/caddy/v2",
}
TRIVY = "aquasec/trivy@sha256:" + "b" * 64
PLATFORMS = ("linux/amd64", "linux/arm64")
# Exceptions may run at most 90 days; fixtures expire well inside that window.
VALID_UNTIL = (dt.datetime.now(dt.UTC).date() + dt.timedelta(days=30)).isoformat()
ABSENT = object()  # marks a field that is left out of an exceptions entry

# The stub keeps the database state in the mounted cache directory like Trivy does: a download is
# skipped while the cached state counts as current, and only ``clean --vuln-db`` removes it.
STUB = r"""#!/usr/bin/env python3
import datetime, json, os, shutil, sys, time
from pathlib import Path
argv = sys.argv[1:]
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(json.dumps(argv) + "\n")
if argv[:3] == ["buildx", "imagetools", "inspect"] and "/trivy-db" in argv[-1]:
    if argv[-1].split("@")[0].rsplit(":", 1)[0] in os.environ.get("STUB_DB_LOOKUP_FAILS", "").split():
        sys.stderr.write("ERROR: 503 Service Unavailable\n")
        sys.exit(1)
    sys.stdout.write("" if os.environ.get("STUB_DB_LOOKUP_EMPTY") else json.dumps({"stub manifest of": argv[-1]}))
    sys.exit(0)
if argv[:3] == ["buildx", "imagetools", "inspect"]:
    if os.environ.get("STUB_INSPECT_EXIT"):
        sys.stderr.write("ERROR: failed to fetch the index\n")
        sys.exit(int(os.environ["STUB_INSPECT_EXIT"]))
    indexes = json.loads(open(os.environ["STUB_INDEXES"]).read())
    archs = indexes.get(argv[-1], ["amd64", "arm64"])
    if archs is None:
        sys.stdout.write(json.dumps({"mediaType": "application/vnd.oci.image.manifest.v1+json", "layers": []}))
        sys.exit(0)
    manifests = [{"digest": "sha256:" + "d" * 64, "platform": {"os": "linux", "architecture": a}} for a in archs]
    manifests.append({"digest": "sha256:" + "e" * 64, "platform": {"os": "unknown", "architecture": "unknown"}})
    sys.stdout.write(json.dumps({"mediaType": "application/vnd.oci.image.index.v1+json", "manifests": manifests}))
    sys.exit(0)
if argv[:2] == ["buildx", "inspect"]:
    sys.stdout.write("Name: default\nDriver: docker\n\nNodes:\nName: default\n")
    sys.stdout.write("Platforms: " + os.environ.get("STUB_BUILD_PLATFORMS", "linux/amd64, linux/amd64/v2") + "\n")
    sys.exit(0)
if argv[:2] == ["buildx", "build"]:
    if os.environ.get("STUB_BUILD_EXIT"):
        sys.stderr.write("ERROR: failed to solve: apt-get upgrade\n")
        sys.exit(int(os.environ["STUB_BUILD_EXIT"]))
    sys.exit(0)
if argv[:2] == ["image", "inspect"]:
    if os.environ.get("STUB_LOCAL_MISSING"):
        sys.stderr.write("Error: No such image\n")
        sys.exit(1)
    arch = "arm64" if argv[-1].endswith("arm64") else "amd64"
    sys.stdout.write(json.dumps([{"Id": "sha256:" + "f" * 64, "Os": "linux", "Architecture": arch}]))
    sys.exit(0)
if argv[:2] == ["image", "rm"]:
    sys.exit(0)
if argv[:2] == ["image", "save"]:
    Path(argv[argv.index("--output") + 1]).write_text(argv[-1])
    sys.exit(0)
mounts = [argv[i + 1].split(":") for i, a in enumerate(argv) if a == "-v"]
cache = Path(next(m[0] for m in mounts if m[1] == "/trivy-cache"))
metadata = cache / "db" / "metadata.json"
if "clean" in argv:
    if "--vuln-db" in argv and not os.environ.get("STUB_CLEAN_IS_NOOP"):
        shutil.rmtree(cache / "db", ignore_errors=True)
    sys.exit(0)
if "--download-db-only" in argv:
    code = int(os.environ.get("STUB_DB_EXIT", "0"))
    source = argv[argv.index("--db-repository") + 1]
    if source.split("@")[0] in os.environ.get("STUB_DB_GONE", "").split():
        code = 1
    if code:
        sys.stderr.write("FATAL failed to download vulnerability DB\n")
    elif not metadata.exists():
        metadata.parent.mkdir(parents=True)
        db = json.loads(os.environ["STUB_VERSION"]).get("VulnerabilityDB")
        if db and not db["DownloadedAt"]:
            db["DownloadedAt"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        metadata.write_text(json.dumps(db))
    sys.exit(code)
if "version" in argv:
    if os.environ.get("STUB_BINARY_OUTPUT"):
        sys.stdout.buffer.write(b"\xff\xfe not utf-8")
        sys.exit(0)
    version = json.loads(os.environ["STUB_VERSION"])
    version["VulnerabilityDB"] = json.loads(metadata.read_text())
    sys.stdout.write(json.dumps(version))
    sys.exit(0)
hold = Path(os.environ.get("STUB_HOLD", "/nonexistent"))
while hold.exists():
    time.sleep(0.05)
code = int(os.environ.get("STUB_SCAN_EXIT", "0"))
if code:
    sys.stderr.write("FATAL image scan error: unable to inspect the image\n")
    sys.exit(code)
scans = json.loads(open(os.environ["STUB_SCANS"]).read())
if "--input" in argv:
    archive = next(m[0] for m in mounts if m[1] == argv[argv.index("--input") + 1])
    arch = "arm64" if Path(archive).read_text().endswith("arm64") else "amd64"
    sys.stdout.write(scans["local|linux/" + arch])
    sys.exit(0)
platform = argv[argv.index("--platform") + 1]
sys.stdout.write(scans.get(argv[-1] + "|" + platform, scans.get("*")))
"""

DB_AGE = dt.timedelta(hours=1, minutes=30)


def _version(now: dt.datetime | None = None, *, age: dt.timedelta = DB_AGE) -> dict:
    """``trivy version`` output for a database of the given age.

    ``now`` is the frozen clock of an in-process run. Without it (subprocess on the real clock) the stub
    fills in the time of the download.
    """
    base = now or dt.datetime.now(dt.UTC)
    return {
        "Version": "0.0.0-stub",
        "VulnerabilityDB": {
            "Version": 2,
            "UpdatedAt": (base - age).isoformat(),
            "NextUpdate": (base - age + dt.timedelta(hours=24)).isoformat(),
            "DownloadedAt": now.isoformat() if now else None,
        },
    }


TRIVY_STATUS = object()  # default: the Status Trivy reports for the given FixedVersion


def _vuln(
    severity: str,
    cve: str = "CVE-2026-0001",
    pkg: str = "openssl",
    fixed: object = "3.0.1",
    status: object = TRIVY_STATUS,
    published: object = ABSENT,
) -> dict:
    """A Trivy finding in the form Trivy writes it.

    Trivy omits ``FixedVersion`` when there is no fix (``fixed=""`` or ``ABSENT``)
    and reports ``Status: fixed`` with a fixed version, ``affected`` without.
    ``status=ABSENT`` leaves the status out; any other value is used as given.
    """
    vuln = {"VulnerabilityID": cve, "PkgName": pkg, "InstalledVersion": "3.0.0"}
    if not (fixed is ABSENT or fixed == ""):
        vuln["FixedVersion"] = fixed
    if status is TRIVY_STATUS:
        status = "fixed" if "FixedVersion" in vuln else "affected"
    if status is not ABSENT:
        vuln["Status"] = status
    if published is not ABSENT:
        vuln["PublishedDate"] = published
    return vuln | {"Severity": severity, "Title": "controlled test finding"}


def _report(
    ref: str, platform: str, *, vulns=(), go=tuple(APP_PROGRAMS), arch: str | None = None, created: str | None = None
) -> str:
    results = [
        {
            "Target": f"{ref} (debian 13.1)",
            "Class": "os-pkgs",
            "Type": "debian",
            "Packages": [{"Name": "openssl", "Version": "3.0.0"}],
            "Vulnerabilities": list(vulns),
        }
    ]
    if ref == APP:
        results += [
            {
                "Target": program,
                "Class": "lang-pkgs",
                "Type": "gobinary",
                "Packages": [
                    {"Name": APP_PROGRAMS[program], "Version": "v3.0.1"},
                    {"Name": "stdlib", "Version": "v1.24.4"},
                ],
            }
            for program in go
        ]
    return json.dumps(
        {
            "SchemaVersion": 2,
            "ArtifactName": ref,
            "ArtifactType": "container_image",
            "Metadata": {
                "OS": {"Family": "debian", "Name": "13.1"},
                "ImageConfig": {"architecture": arch or platform.split("/")[1], "os": "linux"}
                | ({"created": created} if created else {}),
            },
            "Results": results,
        }
    )


def _compose_images() -> list[str]:
    images = re.findall(r"^\s*image:\s*(\S+)\s*$", COMPOSE.read_text(encoding="utf-8"), re.MULTILINE)
    return sorted({i for i in images if "anlaufstelle/app" not in i})


def _stub_env(tmp_path, *, scans=None, env=None, trivy=TRIVY, exceptions=None, indexes=None, now=None):
    """Stub ``docker`` and its input files; returns the environment and the exceptions file."""
    tools = tmp_path / "bin"
    tools.mkdir(exist_ok=True)
    stub = tools / "docker"
    stub.write_text(STUB.replace("#!/usr/bin/env python3", f"#!{sys.executable}", 1))
    stub.chmod(0o755)
    scans_file = tmp_path / "scans.json"
    default = {f"{ref}|{p}": _report(ref, p) for ref in [APP, *_compose_images()] for p in PLATFORMS}
    default |= {f"local|{p}": _report(APP, p) for p in PLATFORMS}
    scans_file.write_text(json.dumps(default | (scans or {})))
    exc_file = tmp_path / "exceptions.json"
    exc_file.write_text(json.dumps({"exceptions": exceptions or []}))
    indexes_file = tmp_path / "indexes.json"
    indexes_file.write_text(json.dumps(indexes or {}))
    log = tmp_path / "docker.log"
    full_env = {
        "STUB_INDEXES": str(indexes_file),
        **os.environ,
        "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(log),
        "STUB_SCANS": str(scans_file),
        "STUB_VERSION": json.dumps(_version(now)),
        **({"IMAGE_SCAN_TRIVY_IMAGE": trivy} if trivy else {}),
        **(env or {}),
    }
    if not trivy:
        full_env.pop("IMAGE_SCAN_TRIVY_IMAGE", None)
    return full_env, exc_file


def _run(tmp_path, *args, scans=None, env=None, app=APP, trivy=TRIVY, exceptions=None, indexes=None):
    full_env, exc_file = _stub_env(tmp_path, scans=scans, env=env, trivy=trivy, exceptions=exceptions, indexes=indexes)
    log = Path(full_env["STUB_LOG"])
    out = tmp_path / "out"
    result = subprocess.run(  # noqa: S603
        [
            sys.executable,
            str(SCRIPT),
            "--app-image",
            app,
            "--out-dir",
            str(out),
            "--exceptions",
            str(exc_file),
            *args,
        ],
        capture_output=True,
        text=True,
        env=full_env,
        cwd=REPO_ROOT,
        timeout=60,
        check=False,
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return result, calls, out


def _load_module():
    spec = importlib.util.spec_from_file_location("scan_images_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _scan_calls(calls):
    return sorted((c[-1], c[c.index("--platform") + 1]) for c in calls if "--platform" in c)


class TestCoverage:
    def test_clean_scan_covers_app_per_platform_and_every_compose_image(self, tmp_path):
        result, calls, out = _run(tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr
        expected = sorted((ref, p) for ref in [APP, *_compose_images()] for p in PLATFORMS)
        assert _scan_calls(calls) == expected
        assert len(_compose_images()) == 3
        assert all(TRIVY in c for c in calls if c[0] == "run"), "every scanner call runs the pinned image"

    def test_report_records_tool_db_time_digest_architecture_and_role(self, tmp_path):
        version = _version()
        result, _, out = _run(tmp_path, env={"STUB_VERSION": json.dumps(version)})
        assert result.returncode == 0, result.stderr
        report = json.loads((out / "image-scan-report.json").read_text())
        assert report["scanner"]["version"] == "0.0.0-stub"
        assert report["scanner"]["image"] == TRIVY
        assert report["database"]["updated_at"] == version["VulnerabilityDB"]["UpdatedAt"]
        assert report["started_at"] and report["finished_at"]
        assert report["result"] == "pass"
        roles = {(s["reference"], s["platform"]): s for s in report["scans"]}
        app_amd64 = roles[(APP, "linux/amd64")]
        assert app_amd64["role"] == "app"
        assert app_amd64["digest"] == "sha256:" + "a" * 64
        assert app_amd64["architecture"] == "amd64"
        assert roles[(APP, "linux/arm64")]["architecture"] == "arm64"
        third = [s for s in report["scans"] if s["reference"] != APP]
        assert third and all(s["role"] == "third-party" for s in third)
        summary = (out / "image-scan-summary.txt").read_text()
        assert "app" in summary and "third-party" in summary and "0.0.0-stub" in summary

    def test_supercronic_and_its_go_modules_are_listed(self, tmp_path):
        result, _, out = _run(tmp_path)
        assert result.returncode == 0, result.stderr
        report = json.loads((out / "image-scan-report.json").read_text())
        app = next(s for s in report["scans"] if s["reference"] == APP)
        go = app["go_binaries"]["usr/local/bin/supercronic"]
        assert "github.com/robfig/cron/v3@v3.0.1" in go and "stdlib@v1.24.4" in go
        assert "usr/local/bin/supercronic" in (out / "image-scan-summary.txt").read_text()

    def test_caddy_and_its_go_modules_are_listed(self, tmp_path):
        result, _, out = _run(tmp_path)
        assert result.returncode == 0, result.stderr
        report = json.loads((out / "image-scan-report.json").read_text())
        app = next(s for s in report["scans"] if s["reference"] == APP)
        go = app["go_binaries"]["usr/local/bin/caddy"]
        assert "github.com/caddyserver/caddy/v2@v3.0.1" in go and "stdlib@v1.24.4" in go

    @pytest.mark.parametrize("missing", ["usr/local/bin/supercronic", "usr/local/bin/caddy"])
    def test_missing_go_detection_is_a_visible_coverage_gap(self, tmp_path, missing):
        found = [program for program in APP_PROGRAMS if program != missing]
        scans = {f"{APP}|linux/arm64": _report(APP, "linux/arm64", go=found)}
        result, _, out = _run(tmp_path, scans=scans)
        assert result.returncode == 2
        report = json.loads((out / "image-scan-report.json").read_text())
        gap = next(s for s in report["scans"] if s["reference"] == APP and s["platform"] == "linux/arm64")
        assert gap["coverage_gaps"] == [f"/{missing}: no Go binary detected"]
        assert report["result"] == "incomplete"
        assert "COVERAGE GAP" in (out / "image-scan-summary.txt").read_text()

    def test_scan_of_the_wrong_architecture_is_rejected(self, tmp_path):
        scans = {f"{APP}|linux/arm64": _report(APP, "linux/arm64", arch="amd64")}
        result, _, _ = _run(tmp_path, scans=scans)
        assert result.returncode == 2

    def test_compose_image_without_digest_is_rejected(self, tmp_path):
        compose = tmp_path / "compose.yml"
        compose.write_text("services:\n  db:\n    image: postgres:18-alpine\n")
        result, calls, _ = _run(tmp_path, "--compose", str(compose))
        assert result.returncode == 2
        assert "postgres:18-alpine" in result.stderr
        assert _scan_calls(calls) == []


class TestThreshold:
    def test_finding_at_the_threshold_blocks(self, tmp_path):
        scans = {f"{APP}|linux/amd64": _report(APP, "linux/amd64", vulns=[_vuln("HIGH")])}
        result, _, out = _run(tmp_path, scans=scans)
        assert result.returncode == 1
        assert "CVE-2026-0001" in result.stderr
        assert json.loads((out / "image-scan-report.json").read_text())["result"] == "fail"

    def test_finding_in_a_third_party_image_blocks(self, tmp_path):
        ref = _compose_images()[0]
        scans = {f"{ref}|linux/arm64": _report(ref, "linux/arm64", vulns=[_vuln("CRITICAL", pkg="libc")])}
        result, _, _ = _run(tmp_path, scans=scans)
        assert result.returncode == 1

    def test_finding_below_the_threshold_passes_but_is_reported(self, tmp_path):
        scans = {f"{APP}|linux/amd64": _report(APP, "linux/amd64", vulns=[_vuln("MEDIUM")])}
        result, _, out = _run(tmp_path, scans=scans)
        assert result.returncode == 0, result.stderr
        assert "CVE-2026-0001" in (out / "image-scan-summary.txt").read_text()

    def test_threshold_is_configurable(self, tmp_path):
        scans = {f"{APP}|linux/amd64": _report(APP, "linux/amd64", vulns=[_vuln("MEDIUM")])}
        result, _, _ = _run(tmp_path, "--level", "medium", scans=scans)
        assert result.returncode == 1


def _scan_line(summary: str, ref: str, platform: str) -> str:
    return next(line for line in summary.splitlines() if line.startswith("[") and f"] {ref} {platform} " in line)


class TestUnfixedFindingsInTheAppImage:
    """In the app image a finding without a published fix is counted and listed
    but does not block; a finding with a fix blocks. Third-party images keep
    the plain rule."""

    def _app_scans(self, *vulns):
        return {f"{APP}|linux/amd64": _report(APP, "linux/amd64", vulns=list(vulns))}

    def test_app_finding_without_fix_passes_and_is_listed_as_unfixed(self, tmp_path):
        scans = self._app_scans(_vuln("CRITICAL", cve="CVE-2026-0100", pkg="libxml2", fixed=""))
        result, _, out = _run(tmp_path, "--require-app-image", scans=scans)
        assert result.returncode == 0, result.stdout + result.stderr
        report = json.loads((out / "image-scan-report.json").read_text())
        assert report["result"] == "pass"
        app = next(s for s in report["scans"] if s["reference"] == APP and s["platform"] == "linux/amd64")
        assert app["result"] == "pass"
        assert app["blocking"] == []
        assert [(f["id"], f["package"], f["fixed"]) for f in app["unfixed"]] == [("CVE-2026-0100", "libxml2", "")]
        summary = (out / "image-scan-summary.txt").read_text()
        assert summary.splitlines()[0] == "Image scan: PASS"
        lines = summary.splitlines()
        header = lines.index("    UNFIXED (no fix published, not blocking):")
        assert lines[header + 1] == "      CVE-2026-0100 [critical] libxml2 3.0.0 no fix"
        assert "BLOCKING" not in summary + result.stderr

    def test_app_finding_with_fix_blocks(self, tmp_path):
        scans = self._app_scans(_vuln("HIGH", cve="CVE-2026-0101", fixed="3.0.1"))
        result, _, out = _run(tmp_path, "--require-app-image", scans=scans)
        assert result.returncode == 1, result.stdout + result.stderr
        assert "CVE-2026-0101" in result.stderr
        report = json.loads((out / "image-scan-report.json").read_text())
        app = next(s for s in report["scans"] if s["reference"] == APP and s["platform"] == "linux/amd64")
        assert [f["id"] for f in app["blocking"]] == ["CVE-2026-0101"]
        assert app["unfixed"] == []

    def test_app_finding_without_fix_below_the_threshold_stays_below_threshold(self, tmp_path):
        scans = self._app_scans(_vuln("MEDIUM", fixed=""))
        result, _, out = _run(tmp_path, scans=scans)
        assert result.returncode == 0, result.stderr
        report = json.loads((out / "image-scan-report.json").read_text())
        app = next(s for s in report["scans"] if s["reference"] == APP and s["platform"] == "linux/amd64")
        assert app["unfixed"] == [] and len(app["below_threshold"]) == 1

    def test_app_image_rule_does_not_depend_on_the_repository_name(self, tmp_path):
        stage = "ghcr.io/anlaufstelle/stage@sha256:" + "a" * 64
        scans = {}
        for p in PLATFORMS:  # _report only adds supercronic for APP; reuse that report under the stage name
            data = json.loads(_report(APP, p, vulns=[_vuln("HIGH", fixed="")]))
            data["ArtifactName"] = stage
            scans[f"{stage}|{p}"] = json.dumps(data)
        result, _, out = _run(tmp_path, "--require-app-image", app=stage, scans=scans)
        assert result.returncode == 0, result.stdout + result.stderr
        report = json.loads((out / "image-scan-report.json").read_text())
        stage_scans = [s for s in report["scans"] if s["reference"] == stage]
        assert {s["role"] for s in stage_scans} == {"app"}
        assert all(len(s["unfixed"]) == 1 and not s["blocking"] for s in stage_scans)

    def test_third_party_finding_without_fix_still_blocks(self, tmp_path):
        ref = _compose_images()[0]
        scans = {f"{ref}|linux/amd64": _report(ref, "linux/amd64", vulns=[_vuln("HIGH", fixed="")])}
        result, _, out = _run(tmp_path, scans=scans)
        assert result.returncode == 1, result.stdout + result.stderr
        report = json.loads((out / "image-scan-report.json").read_text())
        third = next(s for s in report["scans"] if s["reference"] == ref and s["platform"] == "linux/amd64")
        assert len(third["blocking"]) == 1 and third["unfixed"] == []
        assert "UNFIXED" not in (out / "image-scan-summary.txt").read_text()

    def test_third_party_finding_without_fix_also_blocks_without_app_image(self, tmp_path):
        ref = _compose_images()[0]
        scans = {f"{ref}|linux/amd64": _report(ref, "linux/amd64", vulns=[_vuln("HIGH", fixed="")])}
        result, _, _ = _run(tmp_path, app="", scans=scans)
        assert result.returncode == 1, result.stdout + result.stderr

    def test_summary_line_counts_every_class(self, tmp_path):
        scans = self._app_scans(
            _vuln("HIGH", cve="CVE-2026-0201", fixed=""),
            _vuln("CRITICAL", cve="CVE-2026-0202", fixed=""),
            _vuln("HIGH", cve="CVE-2026-0203", fixed="3.0.1"),
            _vuln("LOW", cve="CVE-2026-0204", fixed=""),
            _vuln("UNKNOWN", cve="CVE-2026-0205", fixed=""),
        )
        result, _, out = _run(tmp_path, scans=scans)
        assert result.returncode == 1, result.stdout + result.stderr
        summary = (out / "image-scan-summary.txt").read_text()
        line = _scan_line(summary, APP, "linux/amd64")
        assert line.endswith(
            ": fail — blocking 1, excepted 0, grace 0 (not blocking), unfixed 2 (not blocking), "
            "below threshold 1, unrated 1"
        ), line
        clean = _scan_line(summary, APP, "linux/arm64")
        assert clean.endswith(
            ": pass — blocking 0, excepted 0, grace 0 (not blocking), unfixed 0 (not blocking), "
            "below threshold 0, unrated 0"
        ), clean
        third = _scan_line(summary, _compose_images()[0], "linux/amd64")
        assert "unfixed 0 (not blocking)" in third

    def test_incomplete_scan_with_unfixed_findings_stays_exit_2(self, tmp_path):
        scans = {f"{APP}|linux/amd64": _report(APP, "linux/amd64", vulns=[_vuln("HIGH", fixed="")], go=())}
        result, _, out = _run(tmp_path, scans=scans)
        assert result.returncode == 2, result.stdout + result.stderr
        assert json.loads((out / "image-scan-report.json").read_text())["result"] == "incomplete"


NO_FIX_STATUSES = ("affected", "will_not_fix", "fix_deferred", "end_of_life", "under_investigation")


def _app_amd64(out: Path) -> dict:
    report = json.loads((out / "image-scan-report.json").read_text())
    return next(s for s in report["scans"] if s["reference"] == APP and s["platform"] == "linux/amd64")


class TestFixStatusOfAppFindingsIsFailClosed:
    """An app finding counts as unfixed only with both of Trivy's no-fix signals:
    no fixed version and a no-fix status. Every other combination blocks and is
    marked "fix status unknown"; third-party images keep the plain rule."""

    def _run_app(self, tmp_path, vuln):
        scans = {f"{APP}|linux/amd64": _report(APP, "linux/amd64", vulns=[vuln])}
        return _run(tmp_path, "--require-app-image", scans=scans)

    def _assert_blocks_with_unknown_status(self, result, out, status_repr, fixed_repr):
        assert result.returncode == 1, result.stdout + result.stderr
        app = _app_amd64(out)
        assert app["unfixed"] == []
        assert [f["blocking_reason"] for f in app["blocking"]] == ["fix status unknown"]
        reason = f"fix status unknown (status {status_repr}, fixed version {fixed_repr})"
        assert reason in result.stderr
        summary = (out / "image-scan-summary.txt").read_text()
        assert f"    BLOCKING CVE-2026-0300 [high] openssl 3.0.0 no fix — {reason}" in summary.splitlines()
        assert json.loads((out / "image-scan-report.json").read_text())["result"] == "fail"

    def test_stub_has_the_trivy_form(self):
        without_fix, with_fix = _vuln("HIGH", fixed=""), _vuln("HIGH")
        assert "FixedVersion" not in without_fix and without_fix["Status"] == "affected"
        assert with_fix["FixedVersion"] == "3.0.1" and with_fix["Status"] == "fixed"

    @pytest.mark.parametrize("status", NO_FIX_STATUSES)
    def test_missing_fixed_version_with_a_no_fix_status_is_unfixed(self, tmp_path, status):
        result, _, out = self._run_app(tmp_path, _vuln("HIGH", cve="CVE-2026-0300", fixed="", status=status))
        assert result.returncode == 0, result.stdout + result.stderr
        app = _app_amd64(out)
        assert app["blocking"] == []
        assert [(f["id"], f["status"], f["fixed"]) for f in app["unfixed"]] == [("CVE-2026-0300", status, "")]

    def test_empty_fixed_version_with_a_no_fix_status_is_unfixed(self, tmp_path):
        vuln = _vuln("HIGH", cve="CVE-2026-0300", fixed="") | {"FixedVersion": ""}
        result, _, out = self._run_app(tmp_path, vuln)
        assert result.returncode == 0, result.stdout + result.stderr
        assert len(_app_amd64(out)["unfixed"]) == 1

    def test_status_fixed_without_fixed_version_blocks(self, tmp_path):
        result, _, out = self._run_app(tmp_path, _vuln("HIGH", cve="CVE-2026-0300", fixed="", status="fixed"))
        self._assert_blocks_with_unknown_status(result, out, "'fixed'", "''")

    def test_missing_status_without_fixed_version_blocks(self, tmp_path):
        result, _, out = self._run_app(tmp_path, _vuln("HIGH", cve="CVE-2026-0300", fixed="", status=ABSENT))
        self._assert_blocks_with_unknown_status(result, out, "None", "''")

    @pytest.mark.parametrize(
        "status", ["new_status", "Affected", "", 3, ["affected"]], ids=["unknown", "case", "empty", "number", "list"]
    )
    def test_unknown_status_without_fixed_version_blocks(self, tmp_path, status):
        result, _, out = self._run_app(tmp_path, _vuln("HIGH", cve="CVE-2026-0300", fixed="", status=status))
        self._assert_blocks_with_unknown_status(result, out, repr(status), "''")

    @pytest.mark.parametrize(
        "fixed", [0, [], {}, False, ["3.0.1"]], ids=["zero", "list", "dict", "false", "list-value"]
    )
    def test_fixed_version_that_is_not_a_string_blocks(self, tmp_path, fixed):
        vuln = _vuln("HIGH", cve="CVE-2026-0300", fixed=fixed, status="affected")
        result, _, out = self._run_app(tmp_path, vuln)
        assert result.returncode == 1, result.stdout + result.stderr
        app = _app_amd64(out)
        assert app["unfixed"] == []
        assert [f["blocking_reason"] for f in app["blocking"]] == ["fix status unknown"]
        assert "fix status unknown" in result.stderr

    def test_fixed_version_blocks_whatever_the_status(self, tmp_path):
        vuln = _vuln("HIGH", cve="CVE-2026-0300", fixed="3.0.1", status="affected")
        result, _, out = self._run_app(tmp_path, vuln)
        assert result.returncode == 1, result.stdout + result.stderr
        app = _app_amd64(out)
        assert [f["id"] for f in app["blocking"]] == ["CVE-2026-0300"]
        assert "blocking_reason" not in app["blocking"][0]
        assert "fix status unknown" not in result.stderr

    def test_third_party_finding_with_unclear_status_blocks_without_the_app_marker(self, tmp_path):
        ref = _compose_images()[0]
        vuln = _vuln("HIGH", cve="CVE-2026-0300", fixed="", status="fixed")
        scans = {f"{ref}|linux/amd64": _report(ref, "linux/amd64", vulns=[vuln])}
        result, _, out = _run(tmp_path, scans=scans)
        assert result.returncode == 1, result.stdout + result.stderr
        report = json.loads((out / "image-scan-report.json").read_text())
        third = next(s for s in report["scans"] if s["reference"] == ref and s["platform"] == "linux/amd64")
        assert len(third["blocking"]) == 1 and "blocking_reason" not in third["blocking"][0]
        assert "fix status unknown" not in result.stderr


class TestExceptions:
    def _entry(self, **overrides):
        return {
            "vulnerability": "CVE-2026-0001",
            "image": "ghcr.io/anlaufstelle/app",
            "package": "openssl",
            "reason": "Not reachable: the affected function is unused; fixed package pending.",
            "expires": VALID_UNTIL,
        } | overrides

    def _scans(self):
        return {f"{APP}|linux/amd64": _report(APP, "linux/amd64", vulns=[_vuln("CRITICAL")])}

    def test_valid_exception_suppresses_and_is_reported(self, tmp_path):
        result, _, out = _run(tmp_path, scans=self._scans(), exceptions=[self._entry()])
        assert result.returncode == 0, result.stderr
        summary = (out / "image-scan-summary.txt").read_text()
        assert VALID_UNTIL in summary and "Not reachable" in summary

    def test_expired_exception_blocks(self, tmp_path):
        result, _, _ = _run(tmp_path, scans=self._scans(), exceptions=[self._entry(expires="2000-01-01")])
        assert result.returncode == 1
        assert "expired" in result.stderr

    def test_exception_for_another_image_does_not_apply(self, tmp_path):
        result, _, _ = _run(tmp_path, scans=self._scans(), exceptions=[self._entry(image="redis")])
        assert result.returncode == 1

    def test_exception_without_reason_is_rejected(self, tmp_path):
        result, _, _ = _run(tmp_path, exceptions=[self._entry(reason="")])
        assert result.returncode == 2

    @pytest.mark.parametrize("field", ["vulnerability", "image", "package", "reason", "expires"])
    @pytest.mark.parametrize(
        "value", [ABSENT, "", "  ", None, 0, []], ids=["absent", "empty", "blank", "null", "number", "list"]
    )
    def test_exception_without_a_required_field_is_rejected(self, tmp_path, field, value):
        """An entry without image or package would cover the id in every image and package; JSON null
        or a non-string value must not count as a set field (str(None) is "None")."""
        entry = self._entry()
        if value is ABSENT:
            del entry[field]
        else:
            entry[field] = value
        # A valid entry comes first so the message must point at index 1, not 0.
        result, calls, _ = _run(tmp_path, scans=self._scans(), exceptions=[self._entry(), entry])
        assert result.returncode == 2, result.stdout + result.stderr
        assert "entry 1 needs non-empty" in result.stderr
        assert not _scan_calls(calls)

    def test_expiry_far_in_the_future_is_rejected(self, tmp_path):
        result, calls, _ = _run(tmp_path, scans=self._scans(), exceptions=[self._entry(expires="9999-12-31")])
        assert result.returncode == 2, result.stdout + result.stderr
        assert "more than 90 days" in result.stderr
        assert not _scan_calls(calls)

    @pytest.mark.parametrize(("days", "valid"), [(0, True), (90, True), (91, False), (3650, False)])
    def test_expiry_is_capped_at_90_days_after_today(self, tmp_path, days, valid):
        module = _load_module()
        today = dt.date(2026, 11, 5)
        path = tmp_path / "exceptions.json"
        entry = self._entry(expires=(today + dt.timedelta(days=days)).isoformat())
        path.write_text(json.dumps({"exceptions": [entry]}))
        if valid:
            assert module.load_exceptions(path, today)[0]["expires"] == today + dt.timedelta(days=days)
        else:
            with pytest.raises(module.IncompleteScanError, match="more than 90 days"):
                module.load_exceptions(path, today)

    def test_versioned_exceptions_file_is_valid(self, tmp_path):
        data = json.loads((REPO_ROOT / "scripts" / "image_scan_exceptions.json").read_text())
        assert isinstance(data["exceptions"], list)

    def test_versioned_exceptions_are_scoped_to_a_third_party_image_and_package(self):
        """No global entry and none for the app image; every entry parses with reason and expiry."""
        spec = importlib.util.spec_from_file_location("scan_images_exc", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        today = dt.datetime.now(dt.UTC).date()
        entries = module.load_exceptions(REPO_ROOT / "scripts" / "image_scan_exceptions.json", today)
        compose_repos = {ref.split("@")[0].split(":")[0] for ref in _compose_images()}
        for entry in entries:
            assert entry.get("image") in compose_repos, entry
            assert entry.get("package"), entry
            if entry["package"] == "stdlib" or entry["package"].startswith("github.com/"):
                assert entry.get("target", "").startswith("/"), f"binary finding without target: {entry}"
        keys = [(e["image"], e["package"], e["vulnerability"]) for e in entries]
        assert len(keys) == len(set(keys))


class TestIncompleteScanIsNeverGreen:
    @pytest.mark.parametrize("app", ["ghcr.io/anlaufstelle/app:v0.99.10", "ghcr.io/anlaufstelle/app@sha256:abc"])
    def test_app_image_without_digest_fails_before_scanning(self, tmp_path, app):
        result, calls, _ = _run(tmp_path, app=app)
        assert result.returncode == 2
        assert "digest" in result.stderr
        assert _scan_calls(calls) == []

    def test_scanner_error_fails(self, tmp_path):
        result, _, out = _run(tmp_path, env={"STUB_SCAN_EXIT": "1"})
        assert result.returncode == 2
        assert "unable to inspect the image" in result.stderr

    def test_database_error_fails_before_scanning(self, tmp_path):
        result, calls, _ = _run(tmp_path, env={"STUB_DB_EXIT": "1"})
        assert result.returncode == 2
        assert _scan_calls(calls) == []

    def test_missing_database_metadata_fails(self, tmp_path):
        result, _, _ = _run(tmp_path, env={"STUB_VERSION": json.dumps({"Version": "0.0.0-stub"})})
        assert result.returncode == 2

    @pytest.mark.parametrize("raw", ["not json", "[]", json.dumps({"ArtifactName": APP})])
    def test_unusable_scanner_output_fails(self, tmp_path, raw):
        result, _, _ = _run(tmp_path, scans={f"{APP}|linux/amd64": raw})
        assert result.returncode == 2

    def test_every_trivy_run_over_an_image_has_its_own_timeout(self, tmp_path):
        """Trivy gives up after five minutes by default."""
        _, calls, _ = _run(tmp_path, "--build-app-image", app="")
        runs = [c for c in calls if c[0] == "run" and "image" in c]
        assert any("--input" in c for c in runs) and any("--download-db-only" in c for c in runs)
        assert {c[c.index("--timeout") + 1] if "--timeout" in c else None for c in runs} == {"30m"}

    def test_missing_docker_fails(self, tmp_path):
        result, _, _ = _run(tmp_path, env={"PATH": str(tmp_path / "empty")})
        assert result.returncode == 2

    def test_unpinned_scanner_image_is_refused(self, tmp_path):
        result, calls, _ = _run(tmp_path, trivy="aquasec/trivy:latest")
        assert result.returncode == 2
        assert calls == []

    def test_placeholder_scanner_pin_is_refused(self, tmp_path):
        """A scanner pin reset to the all-zero placeholder can never run green."""
        result, calls, _ = _run(tmp_path, trivy="aquasec/trivy@sha256:" + "0" * 64)
        assert result.returncode == 2
        assert "placeholder" in result.stderr
        assert calls == []

    def test_scanner_image_constant_is_pinned_by_digest(self):
        source = SCRIPT.read_text(encoding="utf-8")
        match = re.search(r'^TRIVY_IMAGE = "([^"]+)"', source, re.MULTILINE)
        assert match is not None
        assert re.fullmatch(r"aquasec/trivy@sha256:[0-9a-f]{64}", match.group(1))
        assert not match.group(1).endswith("0" * 64)


APP_NOT_SCANNED = "app image: not scanned here — required in the release workflow before signing"


class TestBeforeTheImageBuild:
    """``make release-gates`` runs before the image exists: without an app image
    only the third-party images are scanned, and the report says so."""

    def test_without_app_image_only_third_party_images_are_scanned(self, tmp_path):
        result, calls, out = _run(tmp_path, app="")
        assert result.returncode == 0, result.stdout + result.stderr
        assert _scan_calls(calls) == sorted((ref, p) for ref in _compose_images() for p in PLATFORMS)
        summary = (out / "image-scan-summary.txt").read_text()
        assert APP_NOT_SCANNED in summary.splitlines()
        assert summary.splitlines()[0] != "Image scan: PASS"
        assert "[app]" not in summary
        report = json.loads((out / "image-scan-report.json").read_text())
        assert report["app_image"] == {"scanned": False, "note": APP_NOT_SCANNED.removeprefix("app image: ")}
        assert all(s["role"] == "third-party" for s in report["scans"])

    def test_without_app_image_a_third_party_finding_still_blocks(self, tmp_path):
        ref = _compose_images()[0]
        scans = {f"{ref}|linux/amd64": _report(ref, "linux/amd64", vulns=[_vuln("HIGH")])}
        result, _, _ = _run(tmp_path, app="", scans=scans)
        assert result.returncode == 1

    def test_required_app_image_missing_fails_before_scanning(self, tmp_path):
        result, calls, _ = _run(tmp_path, "--require-app-image", app="")
        assert result.returncode == 2
        assert "app image" in result.stderr
        assert calls == []

    def test_full_scan_reports_the_app_image_as_scanned(self, tmp_path):
        result, _, out = _run(tmp_path, "--require-app-image")
        assert result.returncode == 0, result.stderr
        report = json.loads((out / "image-scan-report.json").read_text())
        assert report["app_image"]["scanned"] is True
        summary = (out / "image-scan-summary.txt").read_text()
        assert summary.splitlines()[0] == "Image scan: PASS"
        assert APP_NOT_SCANNED not in summary


def _recipe(target: str) -> str:
    text = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    match = re.search(rf"^{target}:[^\n]*\n(?P<body>(?:\t[^\n]*\n)+)", text, re.MULTILINE)
    assert match is not None, target
    return match.group("body")


class TestWiring:
    def test_make_target_runs_the_scan(self):
        text = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
        phony = " ".join(re.findall(r"^\.PHONY:(.*)$", text, re.MULTILINE)).split()
        assert "scan-images" in phony
        recipe = _recipe("scan-images")
        assert "scripts/scan_images.py" in recipe and "$(APP_IMAGE_OPTION)" in recipe
        assert "|| true" not in recipe
        # The pre-tag check accepts a local scan only for the commit it names (Refs #3121).
        assert '--source-commit "$$(git rev-parse HEAD 2>/dev/null)"' in recipe

    @pytest.mark.parametrize(
        ("variables", "expected", "absent"),
        [
            ([], ["--build-app-image"], ["--app-image", "--local-app-image"]),
            ([f"APP_IMAGE={APP}"], ["--app-image", APP], ["--build-app-image", "--local-app-image"]),
            (["LOCAL_APP_IMAGE=app:dev"], ["--local-app-image", "app:dev"], ["--build-app-image", "--app-image"]),
        ],
    )
    def test_make_target_always_names_an_app_image(self, variables, expected, absent):
        result = subprocess.run(  # noqa: S603
            ["make", "-n", "--no-print-directory", "scan-images", "PYTHON=python", *variables],  # noqa: S607
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
            timeout=60,
            check=True,
        )
        words = result.stdout.replace('"', "").split()
        assert all(word in words for word in expected), result.stdout
        assert not any(word in words for word in absent), result.stdout

    def test_release_workflow_scans_the_built_digest_before_signing(self):
        workflow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "release.yml").read_text())
        steps = workflow["jobs"]["build-and-push"]["steps"]
        names = [s.get("id") or s.get("name") for s in steps]
        scan_index = next(i for i, s in enumerate(steps) if "scan_images.py" in str(s.get("run", "")))
        build_index = names.index("build")
        sign_index = next(i for i, s in enumerate(steps) if "cosign sign" in str(s.get("run", "")))
        assert build_index < scan_index < sign_index
        scan = steps[scan_index]
        assert "steps.build.outputs.digest" in json.dumps(scan)
        assert "--require-app-image" in scan["run"]
        assert scan.get("continue-on-error", False) is False
        upload = next(s for s in steps if "upload-artifact" in str(s.get("uses", "")))
        assert upload.get("if") == "always()"
        assert re.search(r"@[0-9a-f]{40}$", upload["uses"])


def _final_stage_apt_run() -> str:
    """The ``RUN`` instruction of the final Dockerfile stage that installs OS packages."""
    text = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8").replace("\\\n", " ")
    final = re.search(r"^FROM [^\n]* AS final$", text, re.MULTILINE)
    assert final is not None, "Dockerfile has no 'AS final' stage"
    run = re.search(r"^RUN [^\n]*apt-get install[^\n]*$", text[final.end() :], re.MULTILINE)
    assert run is not None, "final stage installs no OS packages with apt-get"
    return re.sub(r"\s+", " ", run.group(0))


@pytest.mark.skipif(not (REPO_ROOT / "Dockerfile").exists(), reason="tree without Dockerfile")
class TestAppImageAppliesDebianSecurityFixes:
    """The app image gate blocks every finding with a published fix.

    The base image is pinned by digest, so Debian security updates released after the
    pin would otherwise end up in the image as blocking findings. The final stage
    therefore upgrades the installed packages before it installs the application's
    OS packages, and drops the package lists in the same layer.
    """

    def test_final_stage_upgrades_before_installing(self):
        run = _final_stage_apt_run()
        update = run.find("apt-get update")
        upgrade = run.find("apt-get upgrade -y")
        install = run.find("apt-get install")
        assert 0 <= update < upgrade < install, run

    def test_package_lists_are_removed_in_the_same_layer(self):
        run = _final_stage_apt_run()
        assert run.rfind("rm -rf /var/lib/apt/lists/*") > run.rfind("apt-get install"), run

    @pytest.mark.parametrize("guide", ["docs/admin-guide.md", "docs/en/admin-guide.md"])
    def test_documented_local_build_never_reuses_a_cached_final_stage(self, guide):
        text = (REPO_ROOT / guide).read_text(encoding="utf-8")
        builds = re.findall(r"^docker build .*$", text, re.MULTILINE)
        assert builds == ["docker build --pull --no-cache-filter final -t ghcr.io/anlaufstelle/app:local ."]

    def test_release_build_never_reuses_a_cached_final_stage(self):
        workflow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "release.yml").read_text())
        build = next(s for s in workflow["jobs"]["build-and-push"]["steps"] if s.get("id") == "build")
        filters = [f.strip() for f in str(build["with"].get("no-cache-filters", "")).replace("\n", ",").split(",")]
        assert "final" in filters, build["with"]


def _clamav() -> str:
    return next(ref for ref in _compose_images() if ref.startswith("clamav/"))


class TestPublishedPlatforms:
    """Third-party images are scanned on the platforms their index publishes;
    the app image must publish both."""

    def test_platforms_are_read_from_the_index_of_every_image(self, tmp_path):
        result, calls, _ = _run(tmp_path)
        assert result.returncode == 0, result.stderr
        lookups = [c[-1] for c in calls if c[:3] == ["buildx", "imagetools", "inspect"]]
        inspected = sorted(ref for ref in lookups if "/trivy-db" not in ref)  # the database has its own lookup
        assert inspected == sorted([APP, *_compose_images()])

    def test_third_party_image_without_arm64_is_reported_as_not_scanned(self, tmp_path):
        clamav = _clamav()
        result, calls, out = _run(tmp_path, indexes={clamav: ["amd64"]})
        assert result.returncode == 0, result.stdout + result.stderr
        assert (clamav, "linux/arm64") not in _scan_calls(calls)
        assert (clamav, "linux/amd64") in _scan_calls(calls)
        summary = (out / "image-scan-summary.txt").read_text()
        assert f"{clamav}: not published for linux/arm64 (not scanned)" in summary.splitlines()
        assert f"{clamav} linux/arm64" not in summary
        report = json.loads((out / "image-scan-report.json").read_text())
        assert report["not_published"] == [{"reference": clamav, "platform": "linux/arm64"}]

    def test_third_party_image_without_amd64_fails(self, tmp_path):
        result, _, _ = _run(tmp_path, indexes={_clamav(): ["arm64"]})
        assert result.returncode == 2
        assert "linux/amd64" in result.stderr

    def test_app_image_without_arm64_fails(self, tmp_path):
        result, calls, _ = _run(tmp_path, indexes={APP: ["amd64"]})
        assert result.returncode == 2
        assert "linux/arm64" in result.stderr
        assert _scan_calls(calls) == []

    def test_failed_index_lookup_fails(self, tmp_path):
        result, _, _ = _run(tmp_path, env={"STUB_INSPECT_EXIT": "1"})
        assert result.returncode == 2

    def test_reference_without_an_index_fails(self, tmp_path):
        result, _, _ = _run(tmp_path, indexes={_clamav(): None})
        assert result.returncode == 2


def _without_os_packages(ref: str, platform: str, packages: list) -> str:
    data = json.loads(_report(ref, platform))
    data["Results"] = [r for r in data["Results"] if r["Class"] != "os-pkgs"]
    if packages is not None:
        data["Results"].insert(
            0, {"Target": f"{ref} (alpine)", "Class": "os-pkgs", "Type": "alpine", "Packages": packages}
        )
    return json.dumps(data)


class TestPackageCoverage:
    @pytest.mark.parametrize("packages", [None, []], ids=["no-os-pkgs-result", "os-pkgs-without-packages"])
    def test_scan_without_os_packages_is_a_coverage_gap(self, tmp_path, packages):
        ref = _compose_images()[0]
        scans = {f"{ref}|linux/amd64": _without_os_packages(ref, "linux/amd64", packages)}
        result, _, out = _run(tmp_path, scans=scans)
        assert result.returncode == 2
        assert "operating system packages" in (out / "image-scan-summary.txt").read_text()

    def test_compose_file_without_third_party_images_fails(self, tmp_path):
        compose = tmp_path / "compose.yml"
        compose.write_text("services:\n  db:\n    build: .\n")
        result, calls, _ = _run(tmp_path, "--compose", str(compose), app="")
        assert result.returncode == 2
        assert "no third-party images" in result.stderr
        assert calls == []


def _release_gates(tmp_path: Path, env: dict) -> tuple[str, list[str]]:
    """Run the gate script with stub tools; returns its output and the arguments of the image scan."""
    gates = REPO_ROOT / "dev-ops" / "release" / "release-gates.sh"
    if not gates.exists():
        pytest.skip("dev-ops/ nicht im Public-Snapshot — Guard nur im Dev-Repo relevant")
    repo = tmp_path / "repo"
    (repo / "dev-ops" / "release").mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "dev-ops" / "release" / "release-gates.sh").write_text(gates.read_text(encoding="utf-8"))
    tools = tmp_path / "gate-tools"
    tools.mkdir()
    log = tmp_path / "python.log"
    stubs = {
        "python": f'printf "%s\\t" "$@" >> "{log}"; echo >> "{log}"',
        "git": f'[ "$1 $2" = "rev-parse HEAD" ] && echo {GATE_COMMIT}',
        "pip-audit": ":",
        "msgfmt": ":",
        "make": ":",
    }
    for name, body in stubs.items():
        (tools / name).write_text(f"#!/bin/sh\n{body}\nexit 0\n")
        (tools / name).chmod(0o755)
    result = subprocess.run(  # noqa: S603
        ["bash", str(repo / "dev-ops" / "release" / "release-gates.sh")],  # noqa: S607
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PYTHON": str(tools / "python"),
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "APP_IMAGE": "",
            "LOCAL_APP_IMAGE": "",
            **env,
        },
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [line.rstrip("\t").split("\t") for line in log.read_text().splitlines()]
    return result.stdout, next(call for call in calls if call[0] == "scripts/scan_images.py")


GATE_COMMIT = "d" * 40


class TestReleaseGatesResult:
    """The local gate scans what the release workflow scans: the app image is always part of it (Refs #3379)."""

    def test_gate_builds_and_scans_the_app_image_for_the_current_commit(self, tmp_path):
        out, args = _release_gates(tmp_path, {})
        assert "  ✓ image-scan" in out.splitlines()
        assert "third-party images only" not in out
        assert "--build-app-image" in args
        assert args[args.index("--source-commit") + 1] == GATE_COMMIT

    @pytest.mark.parametrize(
        ("variable", "option", "ref"),
        [("APP_IMAGE", "--app-image", APP), ("LOCAL_APP_IMAGE", "--local-app-image", "a:b")],
        ids=["published", "local"],
    )
    def test_gate_scans_a_given_app_image_instead(self, tmp_path, variable, option, ref):
        out, args = _release_gates(tmp_path, {variable: ref})
        assert "  ✓ image-scan" in out.splitlines()
        assert args[args.index(option) + 1] == ref
        assert "--build-app-image" not in args
        assert args[args.index("--source-commit") + 1] == GATE_COMMIT


def _postgres() -> str:
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    return compose["services"]["db"]["image"]


def _postgres_repository() -> str:
    return _postgres().split("@")[0].split(":")[0]


def _with_go_findings(ref: str, platform: str, targets: list[str]) -> str:
    data = json.loads(_report(ref, platform))
    for target in targets:
        data["Results"].append(
            {
                "Target": target,
                "Class": "lang-pkgs",
                "Type": "gobinary",
                "Packages": [{"Name": "stdlib", "Version": "v1.24.6"}],
                "Vulnerabilities": [_vuln("HIGH", cve="CVE-2026-0002", pkg="stdlib")],
            }
        )
    return json.dumps(data)


class TestBinaryScopedExceptions:
    """Exceptions for findings in binaries name the binary; the same finding in
    another binary of the same image stays blocking."""

    def _entry(self, **overrides):
        return {
            "vulnerability": "CVE-2026-0002",
            "image": _postgres_repository(),
            "package": "stdlib",
            "target": "/usr/local/bin/gosu",
            "reason": "Helper that only runs in the entrypoint.",
            "expires": VALID_UNTIL,
        } | overrides

    def _scans(self, targets):
        ref = _postgres()
        return {f"{ref}|{p}": _with_go_findings(ref, p, targets) for p in PLATFORMS}

    def test_exception_covers_the_named_binary(self, tmp_path):
        result, _, out = _run(tmp_path, scans=self._scans(["usr/local/bin/gosu"]), exceptions=[self._entry()])
        assert result.returncode == 0, result.stderr
        assert "usr/local/bin/gosu" in (out / "image-scan-summary.txt").read_text()

    def test_same_finding_in_another_binary_blocks(self, tmp_path):
        scans = self._scans(["usr/local/bin/gosu", "usr/local/bin/other"])
        result, _, _ = _run(tmp_path, scans=scans, exceptions=[self._entry()])
        assert result.returncode == 1
        assert "usr/local/bin/other" in result.stderr

    def test_exception_without_target_does_not_cover_a_binary_finding(self, tmp_path):
        entry = self._entry()
        del entry["target"]
        result, _, _ = _run(tmp_path, scans=self._scans(["usr/local/bin/gosu"]), exceptions=[entry])
        assert result.returncode == 1

    @pytest.mark.parametrize("value", ["", " ", None, 0, []], ids=["empty", "blank", "null", "number", "list"])
    def test_empty_target_is_rejected(self, tmp_path, value):
        """The target may be absent, but a present target must be a non-blank string."""
        result, calls, _ = _run(tmp_path, exceptions=[self._entry(), self._entry(target=value)])
        assert result.returncode == 2, result.stdout + result.stderr
        assert "entry 1: target must be a non-empty string" in result.stderr
        assert not _scan_calls(calls)


class TestRunContext:
    """The report names what was scanned for: the run kind and the source commit.

    The release workflow scans the same candidate twice, in its dry run before
    the tag push and in the release itself; the pre-tag check accepts only a
    recent green scan of the candidate commit (Refs #3121).
    """

    SHA = "c" * 40

    def test_report_and_summary_name_run_kind_and_source_commit(self, tmp_path):
        given = TestRecordedDatabaseState()._given()
        result, _, out = _run(tmp_path, "--run-kind", "dry-run", "--source-commit", self.SHA, *given)
        assert result.returncode == 0, result.stdout + result.stderr
        report = json.loads((out / "image-scan-report.json").read_text())
        assert report["run"] == {"kind": "dry-run", "source_commit": self.SHA}
        summary = (out / "image-scan-summary.txt").read_text().splitlines()
        assert f"Run: dry-run, source commit {self.SHA}" in summary

    def test_release_and_dry_run_reports_differ(self, tmp_path):
        reports = {}
        for kind in ("release", "dry-run"):
            (tmp_path / kind).mkdir()
            given = TestRecordedDatabaseState()._given()
            result, _, out = _run(tmp_path / kind, "--run-kind", kind, "--source-commit", self.SHA, *given)
            assert result.returncode == 0, result.stdout + result.stderr
            reports[kind] = json.loads((out / "image-scan-report.json").read_text())["run"]
        assert reports["release"]["kind"] == "release"
        assert reports["dry-run"]["kind"] == "dry-run"

    def test_default_is_a_local_run_without_recorded_commit(self, tmp_path):
        result, _, out = _run(tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr
        report = json.loads((out / "image-scan-report.json").read_text())
        assert report["run"] == {"kind": "local", "source_commit": None}
        assert "Run: local, source commit not recorded" in (out / "image-scan-summary.txt").read_text()

    @pytest.mark.parametrize("commit", ["c" * 39, "C" * 40, "main", "c" * 40 + "\n"])
    def test_malformed_source_commit_is_incomplete_before_scanning(self, tmp_path, commit):
        result, calls, _ = _run(tmp_path, "--source-commit", commit)
        assert result.returncode == 2
        assert "source commit" in result.stderr
        assert calls == []

    def _local_run(self, tmp_path, head, status):
        """A local run with a git that reports the given state of the working tree."""
        tools = tmp_path / "bin"
        tools.mkdir()
        (tools / "git").write_text(
            f"#!/bin/sh\ncase \"$*\" in *rev-parse*) echo {head} ;; *status*) printf '{status}' ;; esac\n"
        )
        (tools / "git").chmod(0o755)
        result, _, out = _run(tmp_path, "--build-app-image", "--source-commit", self.SHA, app="")
        assert result.returncode == 0, result.stdout + result.stderr
        run = json.loads((out / "image-scan-report.json").read_text())["run"]
        return run, (out / "image-scan-summary.txt").read_text().splitlines()[1]

    def test_local_run_from_a_clean_tree_records_the_commit(self, tmp_path):
        run, line = self._local_run(tmp_path, self.SHA, "")
        assert run == {"kind": "local", "source_commit": self.SHA}
        assert line == f"Run: local, source commit {self.SHA}"

    @pytest.mark.parametrize(
        ("head", "status", "reason"),
        [
            ("c" * 40, " M Dockerfile\\n", "working tree has uncommitted changes on top of " + "c" * 40),
            ("d" * 40, "", f"working tree is at {'d' * 40}, not at {'c' * 40}"),
        ],
        ids=["edited", "other commit"],
    )
    def test_local_run_never_names_a_commit_it_did_not_scan(self, tmp_path, head, status, reason):
        """The image is built from the working tree; the pre-tag check trusts the commit in the report."""
        run, line = self._local_run(tmp_path, head, status)
        assert run == {"kind": "local", "source_commit": None, "deviation": reason}
        assert line == f"Run: local, source commit not recorded: {reason}"

    def test_report_names_the_platforms_and_the_exceptions_it_was_scanned_with(self, tmp_path):
        """The pre-tag check compares these with the conditions of the release scan (Refs #3121)."""
        result, _, out = _run(tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr
        report = json.loads((out / "image-scan-report.json").read_text())
        assert report["platforms"] == ["linux/amd64", "linux/arm64"]
        exceptions = Path(report["exceptions"]["file"])
        assert report["exceptions"]["sha256"] == hashlib.sha256(exceptions.read_bytes()).hexdigest()
        (tmp_path / "one").mkdir()
        result, _, out = _run(tmp_path / "one", "--platform", "linux/amd64")
        assert json.loads((out / "image-scan-report.json").read_text())["platforms"] == ["linux/amd64"]

    def test_unknown_run_kind_is_rejected(self, tmp_path):
        result, calls, _ = _run(tmp_path, "--run-kind", "rehearsal")
        assert result.returncode == 2
        assert calls == []


class TestNothingScanned:
    def test_run_without_a_single_scan_fails(self, tmp_path):
        indexes = {ref: ["amd64"] for ref in _compose_images()}
        result, calls, _ = _run(tmp_path, "--platform", "linux/arm64", app="", indexes=indexes)
        assert result.returncode == 2
        assert _scan_calls(calls) == []

    def test_undecodable_docker_output_fails_with_a_message(self, tmp_path):
        result, _, _ = _run(tmp_path, env={"STUB_BINARY_OUTPUT": "1"})
        assert result.returncode == 2
        assert "Traceback" not in result.stderr
        assert "UTF-8" in result.stderr


# Grace-period fixtures: the image was built before the identifier was published.
# The scan clock is set relative to them.
BUILT_RAW = "2026-11-05T19:08:30.016975331Z"  # the form Trivy reports (nanoseconds, UTC)
PUBLISHED_RAW = "2026-11-09T14:15:22.517Z"
PUBLISHED = dt.datetime.fromisoformat(PUBLISHED_RAW)
# A scan time at which an eligible finding is inside its grace period and every
# fixture date is usable (after the build and the publication, before the end).
SCAN_TIME = PUBLISHED + dt.timedelta(days=1)
GRACE_END = "2026-11-23"  # publication date + 14 days, valid through that day
GUARDED = "CVE-2026-0001"  # the finding a guard test withholds the grace period from
CONTROL = "CVE-2026-0002"  # an eligible finding scanned under the same clock


def _third_party_ref() -> str:
    return _postgres()


def _other_third_party_ref() -> str:
    return next(ref for ref in _compose_images() if ref.startswith("redis"))


def _fresh(severity: str = "HIGH", **kwargs) -> dict:
    """A finding with a fix whose identifier was published after the image build."""
    return _vuln(severity, **({"published": PUBLISHED_RAW} | kwargs))


def _control() -> dict:
    """An eligible finding; in a guard test it shows that only the guard withholds the grace period."""
    return _fresh(cve=CONTROL, pkg="libxslt")


def _scan_of(report: dict, ref: str) -> dict:
    return next(s for s in report["scans"] if s["reference"] == ref and s["platform"] == "linux/amd64")


class TestGracePeriodForThirdPartyFixes:
    """A third-party finding below ``critical`` with a published fix whose identifier
    was published after the build of the scanned image does not block until 14 days
    after its publication: the image cannot be patched here, and the upstream
    maintainer needs time to rebuild it. It stays visible in its own class with the
    end of the grace period. Everything else is unchanged: the app image has no grace
    period; a finding without fix, with an unclear fix status, at ``critical``, known
    when the image was built, or without usable dates still blocks unless an
    exception covers it."""

    def _scan(
        self, tmp_path, monkeypatch, *vulns, now, created=BUILT_RAW, ref=None, exceptions=None, app="", control_ref=None
    ):
        """Scan ``vulns`` in ``ref``; with ``control_ref`` that image carries the eligible control finding."""
        ref = ref or _third_party_ref()
        scans = {f"{ref}|linux/amd64": _report(ref, "linux/amd64", vulns=list(vulns), created=created)}
        if control_ref:
            scans[f"{control_ref}|linux/amd64"] = _report(
                control_ref, "linux/amd64", vulns=[_control()], created=BUILT_RAW
            )
        env, exc_file = _stub_env(tmp_path, scans=scans, exceptions=exceptions, now=now)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        module = _load_module()
        monkeypatch.setattr(module, "_clock", lambda: now)
        out = tmp_path / "out"
        argv = ["--app-image", app, "--out-dir", str(out), "--exceptions", str(exc_file)]
        code = module.main([*argv, *(["--require-app-image"] if app else [])])
        report = json.loads((out / "image-scan-report.json").read_text())
        return code, _scan_of(report, ref), (out / "image-scan-summary.txt").read_text(), report

    def _assert_only_the_guard_withholds_grace(self, code, scan, control_scan=None):
        """The guarded finding blocks without a grace period, while the eligible control
        finding (in ``control_scan``, by default in the same scan) gets one under the same
        clock: the dates allow a grace period, so only the condition under test withholds it."""
        control_scan = control_scan or scan
        assert CONTROL not in [f["id"] for f in control_scan["blocking"]]
        assert [f["id"] for f in control_scan["grace"]] == [CONTROL]
        assert [f["id"] for f in scan["blocking"]] == [GUARDED]
        assert "grace_ended" not in scan["blocking"][0]
        assert GUARDED not in [f["id"] for f in scan["grace"]]
        assert code == 1

    def test_fresh_fixable_high_finding_inside_the_grace_period_does_not_block(self, tmp_path, monkeypatch):
        now = PUBLISHED + dt.timedelta(days=3)
        code, scan, summary, report = self._scan(tmp_path, monkeypatch, _fresh(pkg="krb5-libs"), now=now)
        assert code == 0, summary
        assert report["result"] == "pass"
        assert scan["blocking"] == []
        assert [(f["id"], f["grace_until"]) for f in scan["grace"]] == [("CVE-2026-0001", GRACE_END)]
        assert scan["grace"][0]["published"] == PUBLISHED_RAW
        assert scan["image_created"] == BUILT_RAW
        assert report["grace_days"] == 14
        line = _scan_line(summary, _third_party_ref(), "linux/amd64")
        assert line.endswith(
            ": pass — blocking 0, excepted 0, grace 1 (not blocking), unfixed 0 (not blocking), "
            "below threshold 0, unrated 0"
        ), line
        assert f"    grace until {GRACE_END}: CVE-2026-0001 [high] krb5-libs 3.0.0 fixed in 3.0.1" in summary

    def test_grace_period_is_valid_through_its_last_day(self, tmp_path, monkeypatch):
        now = dt.datetime(2026, 11, 23, 23, 59, tzinfo=dt.UTC)
        code, scan, summary, _ = self._scan(tmp_path, monkeypatch, _fresh(), now=now)
        assert code == 0, summary
        assert len(scan["grace"]) == 1

    def test_finding_blocks_once_the_grace_period_has_ended(self, tmp_path, monkeypatch):
        now = dt.datetime(2026, 11, 24, 0, 1, tzinfo=dt.UTC)
        code, scan, summary, report = self._scan(tmp_path, monkeypatch, _fresh(), now=now)
        assert code == 1
        assert report["result"] == "fail"
        expected = f"BLOCKING CVE-2026-0001 [high] openssl 3.0.0 fixed in 3.0.1 — grace period ended {GRACE_END}"
        assert expected in summary
        assert scan["grace"] == []
        assert [f["grace_ended"] for f in scan["blocking"]] == [GRACE_END]

    def test_finding_known_when_the_image_was_built_gets_no_grace_period(self, tmp_path, monkeypatch):
        # The fix may well have existed at build time; a rebuild alone would not bring it.
        old = _vuln("HIGH", published="2026-10-21T08:00:00Z")
        code, scan, _, _ = self._scan(tmp_path, monkeypatch, old, _control(), now=SCAN_TIME)
        self._assert_only_the_guard_withholds_grace(code, scan)

    def test_critical_finding_gets_no_grace_period(self, tmp_path, monkeypatch):
        code, scan, _, _ = self._scan(tmp_path, monkeypatch, _fresh("CRITICAL"), _control(), now=SCAN_TIME)
        self._assert_only_the_guard_withholds_grace(code, scan)

    def test_finding_without_fix_still_needs_an_exception(self, tmp_path, monkeypatch):
        code, scan, _, _ = self._scan(tmp_path, monkeypatch, _fresh(fixed=""), _control(), now=SCAN_TIME)
        self._assert_only_the_guard_withholds_grace(code, scan)

    @pytest.mark.parametrize("fixed, status", [("", "fixed"), (ABSENT, ABSENT), (3, "fixed"), ("", "mystery")])
    def test_unclear_fix_status_gets_no_grace_period(self, tmp_path, monkeypatch, fixed, status):
        vuln = _fresh(fixed=fixed, status=status)
        code, scan, _, _ = self._scan(tmp_path, monkeypatch, vuln, _control(), now=SCAN_TIME)
        self._assert_only_the_guard_withholds_grace(code, scan)

    def test_app_image_gets_no_grace_period(self, tmp_path, monkeypatch):
        # The control finding sits in a third-party image of the same run.
        code, scan, summary, report = self._scan(
            tmp_path, monkeypatch, _fresh(), now=SCAN_TIME, ref=APP, app=APP, control_ref=_third_party_ref()
        )
        assert scan["role"] == "app"
        self._assert_only_the_guard_withholds_grace(code, scan, _scan_of(report, _third_party_ref()))
        assert [line for line in summary.splitlines() if "grace until" in line] == [
            f"    grace until {GRACE_END}: {CONTROL} [high] libxslt 3.0.0 fixed in 3.0.1"
        ]

    @pytest.mark.parametrize(
        "created",
        [None, "yesterday", "2026-11-05T19:08:30", "2026-11-11T00:00:00Z", 1730000000],
        ids=["missing", "garbage", "without-offset", "after-the-scan", "not-a-string"],
    )
    def test_image_without_a_usable_build_date_gets_no_grace_period(self, tmp_path, monkeypatch, created):
        # The control finding sits in another third-party image with a usable build date.
        other = _other_third_party_ref()
        code, scan, _, report = self._scan(
            tmp_path, monkeypatch, _fresh(), now=SCAN_TIME, created=created, control_ref=other
        )
        self._assert_only_the_guard_withholds_grace(code, scan, _scan_of(report, other))

    @pytest.mark.parametrize("created", [PUBLISHED_RAW, "2026-11-09T15:15:22.517+01:00"], ids=["same", "same-instant"])
    def test_identifier_published_at_the_build_time_gets_no_grace_period(self, tmp_path, monkeypatch, created):
        # Only an identifier published after the build gets a grace period; at the same
        # instant it may already have been known to the build.
        other = _other_third_party_ref()
        code, scan, _, report = self._scan(
            tmp_path, monkeypatch, _fresh(), now=SCAN_TIME, created=created, control_ref=other
        )
        self._assert_only_the_guard_withholds_grace(code, scan, _scan_of(report, other))

    def test_identifier_published_just_after_the_build_gets_a_grace_period(self, tmp_path, monkeypatch):
        created = (PUBLISHED - dt.timedelta(milliseconds=1)).isoformat()
        code, scan, summary, _ = self._scan(tmp_path, monkeypatch, _fresh(), now=SCAN_TIME, created=created)
        assert code == 0, summary
        assert [f["id"] for f in scan["grace"]] == [GUARDED]

    @pytest.mark.parametrize("created", ["1970-01-01T00:00:00Z", "1980-01-01T00:00:00Z", "1999-12-31T23:59:59+00:00"])
    def test_implausibly_old_build_date_gets_no_grace_period(self, tmp_path, monkeypatch, created):
        # A placeholder build date (reproducible builds often use the Unix epoch) would
        # make every identifier look newer than the image; it is not trusted.
        other = _other_third_party_ref()
        code, scan, summary, report = self._scan(
            tmp_path, monkeypatch, _fresh(), now=SCAN_TIME, created=created, control_ref=other
        )
        self._assert_only_the_guard_withholds_grace(code, scan, _scan_of(report, other))
        note = f"build date {created} is before 2000-01-01, likely a placeholder: no grace period"
        assert scan["build_date_note"] == note
        assert f"    NOTE {note}" in summary.splitlines()
        assert "build_date_note" not in _scan_of(report, other)

    def test_earliest_plausible_build_date_allows_a_grace_period(self, tmp_path, monkeypatch):
        code, scan, summary, _ = self._scan(
            tmp_path, monkeypatch, _fresh(), now=SCAN_TIME, created="2000-01-01T00:00:00Z"
        )
        assert code == 0, summary
        assert [f["id"] for f in scan["grace"]] == [GUARDED]
        assert "build_date_note" not in scan
        assert "NOTE" not in summary

    def test_app_image_gets_no_build_date_note(self, tmp_path, monkeypatch):
        code, scan, summary, _ = self._scan(
            tmp_path, monkeypatch, now=SCAN_TIME, created="1970-01-01T00:00:00Z", ref=APP, app=APP
        )
        assert code == 0, summary
        assert "build_date_note" not in scan
        assert "NOTE" not in summary

    def test_earliest_build_date_constant(self):
        assert _load_module().EARLIEST_BUILD_DATE.isoformat() == "2000-01-01T00:00:00+00:00"

    @pytest.mark.parametrize(
        "published",
        [ABSENT, None, "", "soon", "2026-11-09T14:15:22", "2026-11-11T00:00:00Z", 1730000000],
        ids=["absent", "null", "empty", "garbage", "without-offset", "after-the-scan", "not-a-string"],
    )
    def test_finding_without_a_usable_publication_date_gets_no_grace_period(self, tmp_path, monkeypatch, published):
        vuln = _vuln("HIGH", published=published)
        code, scan, _, _ = self._scan(tmp_path, monkeypatch, vuln, _control(), now=SCAN_TIME)
        self._assert_only_the_guard_withholds_grace(code, scan)

    def test_publication_date_with_offset_counts_in_utc(self, tmp_path, monkeypatch):
        # 23:30 at UTC-02:00 is already 2026-11-10 in UTC: the grace period ends a day later.
        now = dt.datetime(2026, 11, 24, 12, 0, tzinfo=dt.UTC)
        vuln = _vuln("HIGH", published="2026-11-09T23:30:00-02:00")
        code, scan, _, _ = self._scan(tmp_path, monkeypatch, vuln, now=now)
        assert code == 0
        assert [f["grace_until"] for f in scan["grace"]] == ["2026-11-24"]

    def test_valid_exception_takes_precedence_over_the_grace_period(self, tmp_path, monkeypatch):
        entry = {
            "vulnerability": "CVE-2026-0001",
            "image": _postgres_repository(),
            "package": "openssl",
            "reason": "Decided case by case.",
            "expires": "2026-12-01",
        }
        # Both findings are eligible for a grace period; only the covered one is excepted.
        code, scan, _, _ = self._scan(tmp_path, monkeypatch, _fresh(), _control(), now=SCAN_TIME, exceptions=[entry])
        assert scan["blocking"] == []
        assert [f["id"] for f in scan["grace"]] == [CONTROL]
        assert [f["id"] for f in scan["excepted"]] == [GUARDED]
        assert code == 0

    def test_scan_without_findings_has_an_empty_grace_class(self, tmp_path, monkeypatch):
        code, scan, summary, _ = self._scan(tmp_path, monkeypatch, now=SCAN_TIME)
        assert code == 0
        assert scan["grace"] == []
        assert "grace 0 (not blocking)" in _scan_line(summary, _third_party_ref(), "linux/amd64")
        assert "grace until" not in summary

    def test_grace_period_is_shorter_than_an_exception(self):
        module = _load_module()
        assert module.GRACE_DAYS == 14
        assert module.GRACE_DAYS < module.MAX_EXCEPTION_DAYS
        assert module.GRACE_MAX_SEVERITY == "high"


def _cached_database(out: Path, *, updated: dt.datetime, downloaded: dt.datetime) -> None:
    """The cache an earlier run left in the output directory."""
    metadata = out / "trivy-cache" / "db" / "metadata.json"
    metadata.parent.mkdir(parents=True)
    state = {"UpdatedAt": updated.isoformat(), "DownloadedAt": downloaded.isoformat()}
    state["NextUpdate"] = (updated + dt.timedelta(hours=24)).isoformat()
    metadata.write_text(json.dumps({"Version": 2} | state))


class TestFreshDatabase:
    """Every run judges with a database it downloaded itself, at most 12 hours old (Refs #3379).

    Four local scans of one day reused the state of the evening before: the cache lies in the output
    directory, and Trivy skips the download while the cached state counts as current.
    """

    def _main(self, tmp_path, monkeypatch, *, age: dt.timedelta, now: dt.datetime = SCAN_TIME):
        env, exc_file = _stub_env(tmp_path, env={"STUB_VERSION": json.dumps(_version(now, age=age))})
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        module = _load_module()
        monkeypatch.setattr(module, "_clock", lambda: now)
        out = tmp_path / "out"
        code = module.main(["--app-image", APP, "--out-dir", str(out), "--exceptions", str(exc_file)])
        calls = [json.loads(line) for line in Path(env["STUB_LOG"]).read_text().splitlines()]
        return code, calls, out

    def test_database_is_reloaded_although_the_cache_holds_a_current_state(self, tmp_path):
        now = dt.datetime.now(dt.UTC)
        stale = now - dt.timedelta(hours=10)
        _cached_database(tmp_path / "out", updated=stale, downloaded=now - dt.timedelta(hours=9))
        version = _version()
        result, _, out = _run(tmp_path, env={"STUB_VERSION": json.dumps(version)})
        assert result.returncode == 0, result.stdout + result.stderr
        database = json.loads((out / "image-scan-report.json").read_text())["database"]
        assert database["updated_at"] == version["VulnerabilityDB"]["UpdatedAt"]
        assert dt.datetime.fromisoformat(database["downloaded_at"]) >= now

    def test_database_of_an_earlier_run_is_never_accepted(self, tmp_path):
        """Even a young state does not count when this run did not download it."""
        now = dt.datetime.now(dt.UTC)
        _cached_database(tmp_path / "out", updated=now - dt.timedelta(hours=2), downloaded=now - dt.timedelta(hours=1))
        result, calls, out = _run(tmp_path, env={"STUB_CLEAN_IS_NOOP": "1"})
        assert result.returncode == 2
        assert "not downloaded by this run" in result.stderr
        assert _scan_calls(calls) == []

    def test_database_of_exactly_twelve_hours_is_accepted_and_its_age_reported(self, tmp_path, monkeypatch):
        code, _, out = self._main(tmp_path, monkeypatch, age=dt.timedelta(hours=12))
        assert code == 0
        assert json.loads((out / "image-scan-report.json").read_text())["database"]["age_hours"] == 12.0
        line = next(
            ln for ln in (out / "image-scan-summary.txt").read_text().splitlines() if ln.startswith("Database:")
        )
        assert line.endswith(", age 12.0 hours (at most 12)"), line

    def test_database_older_than_twelve_hours_is_incomplete_before_scanning(self, tmp_path, monkeypatch, capsys):
        code, calls, out = self._main(tmp_path, monkeypatch, age=dt.timedelta(hours=12, seconds=1))
        assert code == 2
        assert "older than 12 hours" in capsys.readouterr().err
        assert _scan_calls(calls) == []
        assert not (out / "image-scan-report.json").exists()

    def test_database_from_the_future_is_unusable(self, tmp_path, monkeypatch, capsys):
        code, calls, _ = self._main(tmp_path, monkeypatch, age=dt.timedelta(hours=-1))
        assert code == 2
        assert "no usable timestamps" in capsys.readouterr().err
        assert _scan_calls(calls) == []

    def test_incomplete_run_leaves_no_report_of_an_earlier_run(self, tmp_path):
        out = tmp_path / "out"
        out.mkdir()
        for name in ("image-scan-report.json", "image-scan-summary.txt", "trivy-00-postgres-amd64.json"):
            (out / name).write_text("Image scan: PASS")
        (out / "notes.txt").write_text("kept")
        result, _, _ = _run(tmp_path, env={"STUB_DB_EXIT": "1"})
        assert result.returncode == 2
        assert [p.name for p in out.iterdir() if p.is_file()] == ["notes.txt"]

    @pytest.mark.parametrize(
        ("args", "indexes", "message"),
        [
            ((), {APP: None}, "ERROR: image scan incomplete"),
            (("--judged-at", "2026-01-01T00:00:00+00:00"), None, "--judged-at belongs to"),
        ],
        ids=["image not published as an index", "refused option"],
    )
    def test_a_run_that_stops_before_the_first_scan_leaves_an_empty_folder(self, tmp_path, args, indexes, message):
        """The folder tells the release tooling that a scan was tried and gave no result."""
        result, _, _ = _run(tmp_path, *args, indexes=indexes)
        assert result.returncode == 2
        assert message in result.stderr
        assert list((tmp_path / "out").iterdir()) == []


class TestOneScanPerFolder:
    """A second scan with the same output directory would delete database and reports of the first (Refs #3379)."""

    @pytest.fixture
    def first(self, tmp_path):
        """A scan that waits in its first Trivy run until the file ``hold`` is gone."""
        hold = tmp_path / "hold"
        hold.touch()
        env, exc_file = _stub_env(tmp_path, env={"STUB_HOLD": str(hold)})
        command = [sys.executable, str(SCRIPT), "--app-image", APP, "--exceptions", str(exc_file)]
        process = subprocess.Popen(  # noqa: S603
            [*command, "--out-dir", str(tmp_path / "out")],
            env=env,
            cwd=REPO_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        log = Path(env["STUB_LOG"])
        deadline = time.monotonic() + 30
        while not (log.exists() and _scan_calls(map(json.loads, log.read_text().splitlines()))):
            assert process.poll() is None and time.monotonic() < deadline, "the first scan did not start"
            time.sleep(0.05)
        yield process, hold
        hold.unlink(missing_ok=True)
        process.kill()
        process.communicate()

    def test_a_second_scan_stops_at_once_and_deletes_nothing(self, tmp_path, first):
        process, hold = first
        out = tmp_path / "out"
        (out / "trivy-00-postgres-amd64.json").write_text("raw report of the first scan")
        before = {path: path.read_bytes() for path in out.rglob("*") if path.is_file()}
        assert out / "trivy-cache/db/metadata.json" in before
        calls = (tmp_path / "docker.log").read_text()
        (tmp_path / "link").symlink_to(out)
        result, _, _ = _run(tmp_path, "--out-dir", str(tmp_path / "link"))
        assert result.returncode == 2, result.stdout + result.stderr
        assert result.stderr == (
            f"ERROR: image scan incomplete — another scan is running in {tmp_path / 'link'}; "
            "nothing was changed there. Wait for it or use another folder (--out-dir, IMAGE_SCAN_DIR)\n"
        )
        assert {path: path.read_bytes() for path in out.rglob("*") if path.is_file()} == before
        assert (tmp_path / "docker.log").read_text() == calls
        hold.unlink()
        output, _ = process.communicate(timeout=60)
        assert process.returncode == 0, output
        assert json.loads((out / "image-scan-report.json").read_text())["result"] == "pass"

    def test_a_scan_in_another_folder_runs(self, tmp_path, first):
        result, _, _ = _run(tmp_path, "--out-dir", str(tmp_path / "other"))
        assert result.returncode == 0, result.stdout + result.stderr

    def test_a_killed_scan_does_not_block_the_next_one(self, tmp_path, first):
        """Its docker client may still be there; only the scan itself counts."""
        process, _ = first
        process.kill()
        process.wait()
        result, _, _ = _run(tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr


MIRROR, UPSTREAM = "mirror.gcr.io/aquasec/trivy-db", "ghcr.io/aquasecurity/trivy-db"


def _newest_state(repository: str) -> str:
    """Reference by digest of the manifest the stub returns for the newest state."""
    manifest = json.dumps({"stub manifest of": f"{repository}:2"})
    return f"{repository}@sha256:{hashlib.sha256(manifest.encode()).hexdigest()}"


def _downloads(calls: list[list[str]]) -> list[str]:
    return [c[c.index("--db-repository") + 1] for c in calls if "--download-db-only" in c]


class TestRecordedDatabaseState:
    """The report names the database by digest, and a later run can load exactly that state (Refs #3121)."""

    GIVEN = f"{MIRROR}@sha256:{'9' * 64}"

    def _given(self, reference: str = GIVEN) -> list[str]:
        return ["--database", reference, "--judged-at", dt.datetime.now(dt.UTC).isoformat(timespec="seconds")]

    def test_a_scan_resolves_the_digest_before_the_download_and_records_it(self, tmp_path):
        before = dt.datetime.now(dt.UTC).replace(microsecond=0)
        result, calls, out = _run(tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr
        assert _downloads(calls) == [_newest_state(MIRROR)]
        lookup = calls.index(["buildx", "imagetools", "inspect", "--raw", f"{MIRROR}:2"])
        assert lookup < next(i for i, c in enumerate(calls) if "--download-db-only" in c)
        report = json.loads((out / "image-scan-report.json").read_text())
        assert report["database"]["reference"] == _newest_state(MIRROR)
        assert report["database"]["source"] == "newest"
        assert report["database"]["updated_at"]
        assert before <= dt.datetime.fromisoformat(report["judged_at"]) <= dt.datetime.now(dt.UTC)
        summary = (out / "image-scan-summary.txt").read_text().splitlines()
        assert f"Database reference: {_newest_state(MIRROR)} (newest)" in summary
        assert f"Judged at: {report['judged_at']}, counts for a release until {report['valid_until']}" in summary

    @pytest.mark.parametrize("variable", ["STUB_DB_LOOKUP_FAILS", "STUB_DB_GONE"])
    def test_without_a_given_state_the_second_repository_steps_in_and_is_named(self, tmp_path, variable):
        result, calls, out = _run(tmp_path, env={variable: MIRROR})
        assert result.returncode == 0, result.stdout + result.stderr
        assert _downloads(calls)[-1] == _newest_state(UPSTREAM)
        report = json.loads((out / "image-scan-report.json").read_text())
        assert report["database"]["reference"] == _newest_state(UPSTREAM)

    @pytest.mark.parametrize(
        "env", [{"STUB_DB_LOOKUP_FAILS": f"{MIRROR} {UPSTREAM}"}, {"STUB_DB_LOOKUP_EMPTY": "1"}], ids=["down", "empty"]
    )
    def test_no_repository_with_a_state_is_incomplete(self, tmp_path, env):
        result, calls, _ = _run(tmp_path, env=env)
        assert result.returncode == 2
        assert MIRROR in result.stderr and UPSTREAM in result.stderr
        assert _downloads(calls) == [] and _scan_calls(calls) == []

    def test_a_given_state_is_loaded_without_looking_up_the_newest(self, tmp_path):
        result, calls, out = _run(tmp_path, *self._given())
        assert result.returncode == 0, result.stdout + result.stderr
        assert _downloads(calls) == [self.GIVEN]
        assert not any(c[:2] == ["buildx", "imagetools"] and "/trivy-db" in c[-1] for c in calls)
        database = json.loads((out / "image-scan-report.json").read_text())["database"]
        assert (database["reference"], database["source"]) == (self.GIVEN, "given")

    def test_a_given_state_that_is_gone_is_an_error_and_never_replaced(self, tmp_path):
        result, calls, out = _run(tmp_path, *self._given(), env={"STUB_DB_GONE": MIRROR})
        assert result.returncode == 2
        assert _downloads(calls) == [self.GIVEN]
        assert _scan_calls(calls) == []
        assert not (out / "image-scan-report.json").exists()

    @pytest.mark.parametrize(
        "reference",
        [
            f"{MIRROR}:2",
            MIRROR,
            f"{MIRROR}:2@sha256:{'9' * 64}",
            f"{MIRROR}@sha256:{'9' * 63}",
            f"{MIRROR}@sha256:{'9' * 64}\n",
            f"{MIRROR}@sha512:{'9' * 64}",
            f"ghcr.io/example/trivy-db@sha256:{'9' * 64}",
            f"{MIRROR}-x@sha256:{'9' * 64}",
            f"docker.io/{MIRROR}@sha256:{'9' * 64}",
            f"sha256:{'9' * 64}",
        ],
    )
    def test_only_a_digest_of_a_known_repository_is_accepted(self, tmp_path, reference):
        result, calls, _ = _run(tmp_path, *self._given(reference))
        assert result.returncode == 2
        assert "vulnerability database" in result.stderr
        assert calls == []

    @pytest.mark.parametrize(
        ("kind", "options", "message"),
        [
            ("dry-run", [], "needs --database"),
            ("release", [], "needs --database"),
            ("release", ["--database", "", "--judged-at", ""], "needs --database"),
            ("dry-run", ["--database", "newest"], "needs the recorded database state"),
        ],
    )
    def test_a_run_of_the_release_workflow_never_gets_the_newest_state_by_accident(
        self, tmp_path, kind, options, message
    ):
        result, calls, _ = _run(tmp_path, "--run-kind", kind, *options)
        assert result.returncode == 2
        assert message in result.stderr
        assert calls == []

    @pytest.mark.parametrize("kind", ["release", "local"])
    def test_the_newest_state_can_be_asked_for_by_name(self, tmp_path, kind):
        result, calls, out = _run(tmp_path, "--run-kind", kind, "--database", "newest", "--judged-at", "")
        assert result.returncode == 0, result.stdout + result.stderr
        assert _downloads(calls) == [_newest_state(MIRROR)]
        assert json.loads((out / "image-scan-report.json").read_text())["database"]["source"] == "newest"

    def test_known_repositories_are_the_two_of_the_scanner(self):
        assert _load_module().DB_REPOSITORIES == (MIRROR, UPSTREAM)


class TestVerdictTime:
    """A recorded state counts for 24 hours from its own verdict, whoever scans with it later (Refs #3121)."""

    GIVEN = TestRecordedDatabaseState.GIVEN
    NOW = SCAN_TIME.replace(microsecond=0)  # The report names whole seconds.
    JUDGED = NOW - dt.timedelta(hours=20)

    def _main(self, tmp_path, monkeypatch, judged_at, *, db_age_at_verdict=dt.timedelta(hours=2), now=NOW):
        """Scan at ``now`` with a given state whose database is ``db_age_at_verdict`` older than ``JUDGED``."""
        age = now - self.JUDGED + db_age_at_verdict
        env, exc_file = _stub_env(tmp_path, env={"STUB_VERSION": json.dumps(_version(now, age=age))})
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        module = _load_module()
        monkeypatch.setattr(module, "_clock", lambda: now)
        out = tmp_path / "out"
        argv = ["--app-image", APP, "--out-dir", str(out), "--exceptions", str(exc_file)]
        code = module.main([*argv, "--database", self.GIVEN, "--judged-at", judged_at])
        log = Path(env["STUB_LOG"])
        return code, [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else [], out

    def test_a_later_run_repeats_the_time_of_the_verdict_and_never_renews_it(self, tmp_path, monkeypatch):
        code, _, out = self._main(tmp_path, monkeypatch, self.JUDGED.isoformat())
        assert code == 0
        report = json.loads((out / "image-scan-report.json").read_text())
        assert dt.datetime.fromisoformat(report["judged_at"]) == self.JUDGED
        assert dt.datetime.fromisoformat(report["valid_until"]) == self.JUDGED + dt.timedelta(hours=24)
        assert dt.datetime.fromisoformat(report["finished_at"]) == self.NOW
        # 22 hours old at this run, 2 hours at the verdict: the limit of a fresh scan applies to the latter.
        assert report["database"]["age_hours"] == 2.0
        assert "age 2.0 hours at the verdict (at most 12)" in (out / "image-scan-summary.txt").read_text()

    @pytest.mark.parametrize(("past", "code"), [(dt.timedelta(), 0), (dt.timedelta(seconds=1), 2)])
    def test_the_verdict_counts_for_exactly_24_hours(self, tmp_path, monkeypatch, capsys, past, code):
        now = self.JUDGED + dt.timedelta(hours=24) + past
        actual, calls, _ = self._main(tmp_path, monkeypatch, self.JUDGED.isoformat(), now=now)
        assert actual == code
        if code:
            assert "older than 24 hours" in capsys.readouterr().err
            assert calls == []

    @pytest.mark.parametrize(
        "judged_at",
        ["", "yesterday", JUDGED.replace(tzinfo=None).isoformat(), (SCAN_TIME + dt.timedelta(seconds=1)).isoformat()],
        ids=["missing", "unreadable", "without offset", "future"],
    )
    def test_an_unusable_time_is_incomplete_before_any_call(self, tmp_path, monkeypatch, capsys, judged_at):
        code, calls, _ = self._main(tmp_path, monkeypatch, judged_at)
        assert code == 2
        assert "time of the verdict" in capsys.readouterr().err
        assert calls == []

    @pytest.mark.parametrize(
        ("db_age", "message"),
        [
            (dt.timedelta(hours=12), None),
            (dt.timedelta(hours=12, seconds=1), "already older than 12 hours at the time of the verdict"),
            (dt.timedelta(seconds=-1), "newer than the verdict"),
        ],
        ids=["limit", "too old", "newer"],
    )
    def test_the_time_must_fit_the_database(self, tmp_path, monkeypatch, capsys, db_age, message):
        """Nobody can refresh an old state by naming a later time."""
        code, calls, _ = self._main(tmp_path, monkeypatch, self.JUDGED.isoformat(), db_age_at_verdict=db_age)
        assert code == (2 if message else 0)
        if message:
            assert message in capsys.readouterr().err
            assert _scan_calls(calls) == []

    def test_a_time_without_a_state_is_refused(self, tmp_path):
        result, calls, _ = _run(tmp_path, "--judged-at", dt.datetime.now(dt.UTC).isoformat())
        assert result.returncode == 2
        assert "--database" in result.stderr
        assert calls == []


def _supercronic_finding(platform: str) -> str:
    report = json.loads(_report(APP, platform))
    go = next(r for r in report["Results"] if r.get("Type") == "gobinary")
    go["Vulnerabilities"] = [_vuln("HIGH", cve="CVE-2026-97044", pkg="stdlib", fixed="1.27.5")]
    return json.dumps(report)


class TestLocalAppImage:
    """Before the release the app image exists only locally: the gate builds it like the release
    workflow (fresh base image, no cached package layer) and scans it under the same rules (Refs #3379)."""

    def _local(self, tmp_path, *args, **kwargs):
        return _run(tmp_path, *args, app="", **kwargs)

    def test_build_is_scanned_and_marked_as_a_local_build(self, tmp_path):
        result, calls, out = self._local(tmp_path, "--build-app-image")
        assert result.returncode == 0, result.stdout + result.stderr
        summary = (out / "image-scan-summary.txt").read_text()
        assert summary.splitlines()[0] == "Image scan: PASS"
        assert "app image: local build by this run, not the published image" in summary
        report = json.loads((out / "image-scan-report.json").read_text())
        assert report["app_image"] == {"scanned": True, "source": "local-build", "not_scanned": ["linux/arm64"]}
        app = [s for s in report["scans"] if s["role"] == "app"]
        assert [(s["platform"], s["digest"]) for s in app] == [("linux/amd64", "sha256:" + "f" * 64)]
        assert len(report["scans"]) == 1 + 2 * len(_compose_images())

    def test_build_pulls_the_base_and_never_reuses_the_package_layer(self, tmp_path):
        """A cached ``apt-get upgrade`` layer of two weeks hid the difference to the release image."""
        _, calls, _ = self._local(tmp_path, "--build-app-image")
        builds = [c for c in calls if c[:2] == ["buildx", "build"]]
        assert len(builds) == 1
        build = builds[0]
        assert "--pull" in build and "--load" in build
        assert build[build.index("--no-cache-filter") + 1] == "final"
        assert build[build.index("--platform") + 1] == "linux/amd64"
        assert build[-1] == str(REPO_ROOT)

    def test_unbuildable_arm64_is_reported_as_not_scanned(self, tmp_path):
        _, _, out = self._local(tmp_path, "--build-app-image")
        assert (
            "app image: linux/arm64 cannot be built here (not scanned)" in (out / "image-scan-summary.txt").read_text()
        )

    def test_both_platforms_are_built_where_the_builder_supports_them(self, tmp_path):
        result, calls, out = self._local(
            tmp_path, "--build-app-image", env={"STUB_BUILD_PLATFORMS": "linux/amd64*, linux/arm64, linux/arm/v7"}
        )
        assert result.returncode == 0, result.stdout + result.stderr
        report = json.loads((out / "image-scan-report.json").read_text())
        assert [s["platform"] for s in report["scans"] if s["role"] == "app"] == ["linux/amd64", "linux/arm64"]
        assert report["app_image"]["not_scanned"] == []

    def test_a_single_platform_that_cannot_be_built_is_named_as_the_reason(self, tmp_path):
        """Not the note for a scan nobody asked an app image of: here it was asked for (Refs #3379)."""
        result, calls, out = self._local(tmp_path, "--build-app-image", "--platform", "linux/arm64")
        assert result.returncode == 0, result.stdout + result.stderr
        assert not [c for c in calls if c[:2] == ["buildx", "build"]]
        summary = (out / "image-scan-summary.txt").read_text().splitlines()
        assert summary[0] == "Image scan: PASS (third-party images only)"
        assert [line for line in summary if line.startswith("app image:")] == [
            "app image: linux/arm64 cannot be built here (not scanned)"
        ]
        assert json.loads((out / "image-scan-report.json").read_text())["app_image"]["scanned"] is False

    def test_missing_amd64_builder_is_incomplete(self, tmp_path):
        result, calls, _ = self._local(tmp_path, "--build-app-image", env={"STUB_BUILD_PLATFORMS": "linux/arm64"})
        assert result.returncode == 2
        assert "linux/amd64" in result.stderr
        assert not [c for c in calls if c[:2] == ["buildx", "build"]]

    def test_finding_in_the_local_build_blocks_without_the_partial_scan_marker(self, tmp_path):
        scans = {"local|linux/amd64": _supercronic_finding("linux/amd64")}
        result, _, out = self._local(tmp_path, "--build-app-image", scans=scans)
        assert result.returncode == 1
        summary = (out / "image-scan-summary.txt").read_text()
        assert summary.splitlines()[0] == "Image scan: FAIL"
        assert "BLOCKING CVE-2026-97044 [high] stdlib 3.0.0 in /usr/local/bin/supercronic fixed in 1.27.5" in summary

    def test_failed_build_is_incomplete_and_removes_nothing(self, tmp_path):
        result, calls, out = self._local(tmp_path, "--build-app-image", env={"STUB_BUILD_EXIT": "1"})
        assert result.returncode == 2
        assert "failed to solve" in result.stderr
        assert not (out / "image-scan-report.json").exists()

    @pytest.mark.parametrize("env", [{}, {"STUB_SCAN_EXIT": "1"}])
    def test_built_image_and_archive_are_removed_after_the_scan(self, tmp_path, env):
        _, calls, out = self._local(tmp_path, "--build-app-image", env=env)
        build = next(c for c in calls if c[:2] == ["buildx", "build"])
        tag = build[build.index("--tag") + 1]
        assert [c[-1] for c in calls if c[:2] == ["image", "rm"]] == [tag]
        assert not list(out.glob("*.tar"))

    def test_given_local_image_is_scanned_but_neither_built_nor_removed(self, tmp_path):
        result, calls, out = self._local(tmp_path, "--local-app-image", "registry.test/app:dev-amd64")
        assert result.returncode == 0, result.stdout + result.stderr
        assert not [c for c in calls if c[:2] in (["buildx", "build"], ["image", "rm"])]
        summary = (out / "image-scan-summary.txt").read_text()
        assert summary.splitlines()[0] == "Image scan: PASS"
        assert "app image: local image registry.test/app:dev-amd64, not built by this run" in summary
        report = json.loads((out / "image-scan-report.json").read_text())
        assert report["app_image"]["source"] == "local-image"
        assert [s["platform"] for s in report["scans"] if s["role"] == "app"] == ["linux/amd64"]

    @pytest.mark.parametrize(
        ("created", "shown"),
        [("2026-12-06T09:30:00.123456789Z", "2026-12-06T09:30:00.123456789Z"), (None, "not recorded")],
    )
    def test_given_local_image_names_its_build_time(self, tmp_path, created, shown):
        """An image built days ago carries the Debian packages of that day; the reader has to see that."""
        scans = {"local|linux/amd64": _report(APP, "linux/amd64", created=created)}
        _, _, out = self._local(tmp_path, "--local-app-image", "app:dev", scans=scans)
        summary = (out / "image-scan-summary.txt").read_text().splitlines()
        line = next(ln for ln in summary if ln.startswith("app image:"))
        origin = f"local image app:dev, not built by this run, build time {shown}"
        assert line == f"app image: {origin}, not the published image"

    def test_missing_local_image_is_incomplete(self, tmp_path):
        result, _, _ = self._local(tmp_path, "--local-app-image", "app:gone", env={"STUB_LOCAL_MISSING": "1"})
        assert result.returncode == 2
        assert "No such image" in result.stderr

    @pytest.mark.parametrize(
        "args",
        [
            ["--build-app-image", "--local-app-image", "app:dev"],
            ["--build-app-image", "--app-image", APP],
            ["--build-app-image", "--require-app-image"],
            ["--build-app-image", "--run-kind", "dry-run"],
            ["--local-app-image", "app:dev", "--run-kind", "release"],
        ],
    )
    def test_local_image_never_stands_in_for_the_published_one(self, tmp_path, args):
        result, calls, _ = self._local(tmp_path, *args)
        assert result.returncode == 2
        assert "local app image" in result.stderr
        assert calls == []
