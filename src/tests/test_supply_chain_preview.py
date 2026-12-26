"""Preview of supply-chain deadlines and the combined ``make supply-chain`` run (Refs #3379).

``scripts/supply_chain_preview.py`` reads the last image scan report and asks upstream for newer
versions. A check it could not complete is "not checkable" and exits with code 2, never green.
Network and registry are replaced here; nothing is queried for real.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
import subprocess  # noqa: S404
import urllib.error
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture

REPO_ROOT = Path(__file__).resolve().parents[2]
PREVIEW = REPO_ROOT / "scripts" / "supply_chain_preview.py"
SUPPLY_CHAIN = REPO_ROOT / "scripts" / "supply_chain.py"
TODAY = "2026-12-18"
PLATFORMS = ("linux/amd64", "linux/arm64")
GO_CVES = [f"CVE-2026-{number}" for number in (97044, 97047, 97048, 97049, 97050, 97053)]


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _finding(cve: str, package: str = "stdlib", fixed: str = "1.27.5", target: str = "usr/bin/caddy", **extra) -> dict:
    cls = "lang-pkgs" if target.startswith("usr/") else "os-pkgs"
    return {"id": cve, "package": package, "installed": "1", "fixed": fixed, "target": target, "class": cls} | extra


def _scan(role: str, repository: str, platform: str, *, grace=(), unrated=()) -> dict:
    return {
        "role": role,
        "repository": repository,
        "reference": repository,
        "platform": platform,
        "grace": list(grace),
        "unrated": list(unrated),
    }


def _report(*scans: dict) -> dict:
    return {
        "started_at": "2026-12-18T01:09:13+00:00",
        "run": {"kind": "local", "source_commit": "c" * 40},
        "scans": list(scans or (_scan("app", "app", p) for p in PLATFORMS)),
    }


@pytest.fixture
def preview(monkeypatch):
    """The preview with an upstream that offers nothing newer and no open Dependabot branch."""
    module = _load(PREVIEW, "supply_chain_preview_under_test")
    pinned = dict(ref.split("@") for ref in module.pinned_images())
    # A rolling tag such as 18-alpine shows the build of the fully specified tag.
    pinned |= {rolling: digest for ref, digest in pinned.items() if (rolling := module.rolling_tag(ref))}
    monkeypatch.setattr(module, "tag_digest", lambda ref: pinned[ref])
    monkeypatch.setattr(module, "latest_supercronic", lambda: module.pinned_supercronic())
    monkeypatch.setattr(module, "latest_caddy", lambda: module.pinned_caddy())
    monkeypatch.setattr(module, "dependabot_branches_with", lambda digest: [])
    module.test_digests = pinned
    return module


def _run(module, tmp_path, capsys, report=None, exceptions=(), *args, pip_audit=()):
    path = tmp_path / "image-scan-report.json"
    if report is not None:
        path.write_text(json.dumps(report))
    exc = tmp_path / "exceptions.json"
    exc.write_text(json.dumps({"exceptions": list(exceptions)}))
    pip_exc = tmp_path / "pip-audit-exceptions.json"
    pip_exc.write_text(json.dumps({"exceptions": list(pip_audit)}))
    files = ["--report", str(path), "--exceptions", str(exc), "--pip-audit-exceptions", str(pip_exc)]
    code = module.main([*files, "--today", TODAY, *args])
    return code, capsys.readouterr().out


def _exception(expires: str) -> dict:
    return {"vulnerability": "CVE-2026-1", "image": "redis", "package": "busybox", "reason": "r", "expires": expires}


class TestDeadlines:
    def test_grace_periods_ending_within_the_window_are_listed_once_for_all_platforms(self, preview, tmp_path, capsys):
        go = _finding("CVE-2026-97044", grace_until="2026-12-24")
        krb5 = _finding("CVE-2026-137717", "krb5-libs", "1.22.4-r0", "postgres (alpine)", grace_until="2026-12-29")
        scans = [_scan("third-party", "postgres", p, grace=[krb5]) for p in PLATFORMS]
        scans += [_scan("third-party", "caddy", p, grace=[go]) for p in PLATFORMS]
        scans.append(_scan("app", "app", "linux/amd64"))
        code, out = _run(preview, tmp_path, capsys, _report(*scans))
        assert code == 0
        expected = (
            "2026-12-24 grace period ends: caddy (linux/amd64, linux/arm64) CVE-2026-97044 stdlib 1 "
            "in /usr/bin/caddy, fixed in 1.27.5"
        )
        assert expected in out
        assert out.count("CVE-2026-97044") == 1
        assert out.index("2026-12-24 grace") < out.index("2026-12-29 grace")
        assert out.splitlines()[-1] == "Preview: 2 notice(s)"

    @pytest.mark.parametrize(("end", "listed"), [("2027-01-01", True), ("2027-01-02", False)])
    def test_window_covers_fourteen_days_including_the_last(self, preview, tmp_path, capsys, end, listed):
        grace = _scan("third-party", "caddy", "linux/amd64", grace=[_finding("CVE-2026-2", grace_until=end)])
        _, out = _run(preview, tmp_path, capsys, _report(grace), [_exception(end)])
        assert ("grace period ends" in out) is listed
        assert ("exception ends: redis CVE-2026-1 busybox" in out) is listed

    def test_window_is_configurable(self, preview, tmp_path, capsys):
        _, out = _run(preview, tmp_path, capsys, _report(), [_exception("2027-01-15")], "--days", "28")
        assert "2027-01-15 exception ends" in out

    @pytest.mark.parametrize(("end", "listed"), [("2027-01-01", True), ("2027-01-02", False)])
    def test_pip_audit_exceptions_are_listed_like_those_of_the_scan(self, preview, tmp_path, capsys, end, listed):
        entry = {"vulnerability": "CVE-2026-3", "package": "pillow", "reason": "r", "expires": end}
        code, out = _run(preview, tmp_path, capsys, _report(), pip_audit=[entry])
        assert code == 0
        assert (f"{end} exception ends: pip-audit CVE-2026-3 pillow" in out) is listed

    def test_unusable_pip_audit_exceptions_are_not_checkable(self, preview, tmp_path, capsys):
        code, out = _run(preview, tmp_path, capsys, _report(), pip_audit=[{"vulnerability": "CVE-2026-3"}])
        assert code == 2
        assert "not checkable: exceptions file" in out


class TestUnratedAppFindings:
    def test_unrated_findings_with_a_fix_in_the_app_image_are_listed(self, preview, tmp_path, capsys):
        """The dry run of v0.99.14 carried the Go findings like this, three days before they blocked."""
        unrated = [_finding(cve, target="usr/local/bin/supercronic") for cve in GO_CVES]
        unrated.append(_finding("CVE-2026-146837", "libc6", "", "app (debian 13.8)"))
        scans = [_scan("app", "ghcr.io/anlaufstelle/stage", p, unrated=unrated) for p in PLATFORMS]
        scans.append(_scan("third-party", "caddy", "linux/amd64", unrated=[_finding("GO-2026-5932")]))
        code, out = _run(preview, tmp_path, capsys, _report(*scans))
        assert code == 0
        for cve in GO_CVES:
            assert f"unrated, fix available: {cve} stdlib 1 in /usr/local/bin/supercronic, fixed in 1.27.5" in out
        assert "CVE-2026-146837" not in out, "no fix, nothing to do"
        assert "GO-2026-5932" not in out, "third-party images are not ours to rebuild"
        assert out.splitlines()[-1] == "Preview: 6 notice(s)"

    def test_report_without_app_image_is_not_checkable(self, preview, tmp_path, capsys):
        scan = _scan("third-party", "caddy", "linux/amd64", grace=[_finding("CVE-2026-2", grace_until="2026-12-24")])
        code, out = _run(preview, tmp_path, capsys, _report(scan))
        assert code == 2
        assert "2026-12-24 grace period ends" in out, "the other checks still report"
        assert "not checkable: the report has no scan of the app image" in out

    @pytest.mark.parametrize("content", [None, "not json", "[]", "{}"])
    def test_missing_or_unusable_report_is_not_checkable(self, preview, tmp_path, capsys, content):
        if content is not None:
            (tmp_path / "image-scan-report.json").write_text(content)
        code, out = _run(preview, tmp_path, capsys)
        assert code == 2
        deadlines = out.split("== Grace periods")[1].split("== supercronic")[0]
        assert "not checkable: scan report" in deadlines
        assert "none" not in deadlines, "an unread report must not look like a clean one"


class TestSupercronic:
    @pytest.mark.parametrize(("latest", "newer"), [("v0.2.51", False), ("v0.2.52", True), ("v0.10.0", True)])
    def test_newer_version_than_the_pin_is_named(self, preview, tmp_path, capsys, monkeypatch, latest, newer):
        monkeypatch.setattr(preview, "pinned_supercronic", lambda: "v0.2.51")
        monkeypatch.setattr(preview, "latest_supercronic", lambda: latest)
        code, out = _run(preview, tmp_path, capsys, _report())
        assert code == 0
        assert (f"supercronic {latest} is available, pinned is v0.2.51" in out) is newer

    def test_pin_is_read_from_the_dockerfile(self, preview):
        dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        assert f"\nENV SUPERCRONIC_VERSION={preview.pinned_supercronic()}\n" in dockerfile

    def test_missing_pin_is_not_checkable(self, preview, tmp_path, capsys, monkeypatch):
        monkeypatch.setattr(preview, "ROOT", tmp_path)
        monkeypatch.setattr(preview, "newer_vendor_images", lambda not_checkable: [])
        for content in (None, "FROM scratch\n"):
            if content is not None:
                (tmp_path / "Dockerfile").write_text(content)
            code, out = _run(preview, tmp_path, capsys, _report())
            assert code == 2
            assert "not checkable: supercronic version in the Dockerfile" in out
            assert "not checkable: Caddy version in deploy/caddy/go.mod" in out

    def test_network_error_is_not_checkable(self, tmp_path, capsys, monkeypatch):
        module = _load(PREVIEW, "supply_chain_preview_network")

        def refuse(*_args, **_kwargs):
            raise urllib.error.URLError("no route to host")

        monkeypatch.setattr(module.urllib.request, "urlopen", refuse)
        monkeypatch.setattr(module, "newer_vendor_images", lambda not_checkable: [])
        code, out = _run(module, tmp_path, capsys, _report())
        assert code == 2
        assert "not checkable: supercronic releases" in out
        assert "not checkable: Caddy releases" in out
        assert out.splitlines()[-1] == "Preview: 0 notice(s), 2 check(s) NOT CHECKABLE"


class TestCaddy:
    @pytest.mark.parametrize(("latest", "newer"), [("v2.11.9", False), ("v2.11.10", True), ("v2.9.0", False)])
    def test_newer_version_than_the_pin_is_named(self, preview, tmp_path, capsys, monkeypatch, latest, newer):
        monkeypatch.setattr(preview, "pinned_caddy", lambda: "v2.11.9")
        monkeypatch.setattr(preview, "latest_caddy", lambda: latest)
        code, out = _run(preview, tmp_path, capsys, _report())
        assert code == 0
        assert (f"Caddy {latest} is available, pinned is v2.11.9" in out) is newer

    def test_pin_is_read_from_the_module_file(self, preview):
        module_file = (REPO_ROOT / "deploy" / "caddy" / "go.mod").read_text(encoding="utf-8")
        assert f"\nrequire github.com/caddyserver/caddy/v2 {preview.pinned_caddy()}\n" in module_file

    def test_latest_release_is_asked_at_the_project(self, tmp_path, monkeypatch):
        module = _load(PREVIEW, "supply_chain_preview_caddy")
        asked = []

        def answer(request, timeout):
            asked.append(request.full_url)
            return io.BytesIO(b'{"tag_name": "v2.11.10"}')

        monkeypatch.setattr(module.urllib.request, "urlopen", answer)
        assert module.latest_caddy() == "v2.11.10"
        assert asked == ["https://api.github.com/repos/caddyserver/caddy/releases/latest"]


class TestVendorImages:
    NEW = "sha256:" + "9" * 64

    def _with_new_redis(self, preview, monkeypatch) -> str:
        redis = next(ref for ref in preview.test_digests if ref.startswith("redis:"))
        monkeypatch.setattr(preview, "tag_digest", lambda ref: (preview.test_digests | {redis: self.NEW})[ref])
        return redis

    def test_pinned_images_cover_compose_dockerfiles_and_the_scanner(self, preview):
        repositories = {ref.split(":")[0] for ref in preview.pinned_images()}
        expected = {"postgres", "redis", "clamav/clamav", "python", "node", "golang", "aquasec/trivy"}
        assert repositories == expected

    def test_newer_build_names_the_dependabot_state(self, preview, tmp_path, capsys, monkeypatch):
        redis = self._with_new_redis(preview, monkeypatch)
        code, out = _run(preview, tmp_path, capsys, _report())
        assert code == 0
        assert f"{redis} has a newer build {self.NEW}, not proposed by Dependabot (as of the last git fetch)" in out
        branch = "origin/dependabot/base-images-1"
        monkeypatch.setattr(preview, "dependabot_branches_with", lambda digest: [branch] if digest == self.NEW else [])
        _, out = _run(preview, tmp_path, capsys, _report())
        assert f"{redis} has a newer build {self.NEW}, proposed in {branch}" in out

    def test_newer_version_behind_the_rolling_tag_is_named(self, preview, tmp_path, capsys, monkeypatch):
        """18.7-alpine3.25 never moves to 18.8; the rolling tag shows it."""
        digests = preview.test_digests | {"postgres:18-alpine": self.NEW}
        monkeypatch.setattr(preview, "tag_digest", lambda ref: digests[ref])
        _, out = _run(preview, tmp_path, capsys, _report())
        assert f"has a newer vendor version: postgres:18-alpine is {self.NEW}, not proposed by Dependabot" in out

    @pytest.mark.parametrize(
        ("ref", "rolling"),
        [
            ("postgres:18.7-alpine3.25", "postgres:18-alpine"),
            ("golang:1.27.5-alpine3.25", "golang:1.27-alpine"),
            ("python:3.15-slim", None),
            ("redis:8-alpine", None),
            ("clamav/clamav:stable", None),
        ],
    )
    def test_rolling_tag(self, preview, ref, rolling):
        assert preview.rolling_tag(ref) == rolling

    def test_digest_of_a_tag_is_the_hash_of_the_raw_index(self, monkeypatch):
        module = _load(PREVIEW, "supply_chain_preview_digest")
        calls = []
        monkeypatch.setattr(module.scan_images, "_docker", lambda cmd, what: calls.append(cmd) or '{"manifests": []}')
        expected = "sha256:" + hashlib.sha256(b'{"manifests": []}').hexdigest()
        assert module.tag_digest("redis:8-alpine") == expected
        assert calls == [["buildx", "imagetools", "inspect", "--raw", "redis:8-alpine"]]
        monkeypatch.setattr(module.scan_images, "_docker", lambda cmd, what: "")
        with pytest.raises(module.NotCheckableError, match="empty answer"):
            module.tag_digest("redis:8-alpine")

    def test_failed_lookup_is_not_checkable_and_the_other_images_are_still_checked(
        self, preview, tmp_path, capsys, monkeypatch
    ):
        redis = self._with_new_redis(preview, monkeypatch)
        answered = preview.tag_digest

        def lookup(ref):
            if ref.startswith("clamav/"):
                raise preview.NotCheckableError("registry timeout")
            return answered(ref)

        monkeypatch.setattr(preview, "tag_digest", lookup)
        code, out = _run(preview, tmp_path, capsys, _report())
        assert code == 2
        assert "not checkable: registry timeout" in out
        assert f"{redis} has a newer build" in out


class TestDependabotBranches:
    """The proposals are read from the fetched branches of the clone, without a GitHub login."""

    DIGEST = "sha256:" + "8" * 64

    def _git(self, repo: Path, *args: str) -> None:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", "-C", str(repo), *identity, *args], check=True, capture_output=True)  # noqa: S603, S607

    def test_only_branches_that_carry_the_digest_are_named(self, tmp_path, monkeypatch):
        module = _load(PREVIEW, "supply_chain_preview_git")
        self._git(tmp_path, "init", "-q")
        self._git(tmp_path, "commit", "-q", "--allow-empty", "-m", "base")
        self._git(tmp_path, "update-ref", "refs/remotes/origin/dependabot/pip/other", "HEAD")
        (tmp_path / "docker-compose.prod.yml").write_text(f"image: redis:8-alpine@{self.DIGEST}\n")
        self._git(tmp_path, "add", "docker-compose.prod.yml")
        self._git(tmp_path, "commit", "-q", "-m", "bump")
        self._git(tmp_path, "update-ref", "refs/remotes/origin/dependabot/docker/base-images", "HEAD")
        monkeypatch.setattr(module, "ROOT", tmp_path)
        assert module.dependabot_branches_with(self.DIGEST) == ["origin/dependabot/docker/base-images"]
        assert module.dependabot_branches_with("sha256:" + "7" * 64) == []

    def test_tree_without_git_is_not_checkable(self, tmp_path, monkeypatch):
        module = _load(PREVIEW, "supply_chain_preview_no_git")
        monkeypatch.setattr(module, "ROOT", tmp_path)
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
        with pytest.raises(module.NotCheckableError, match="Dependabot branches"):
            module.dependabot_branches_with(self.DIGEST)


PART_STUB = """#!/bin/sh
printf '%s\\t' "$@" >> "{log}"; echo >> "{log}"
exit {code}
"""


class TestSupplyChainCommand:
    """``make supply-chain`` runs every part, also after a red one, and ends with one line per part."""

    def _run(self, tmp_path, codes: dict[str, int]):
        module = _load(SUPPLY_CHAIN, "supply_chain_under_test")
        log = tmp_path / "calls.log"
        parts = module.parts(["--build-app-image"], tmp_path / "out", "high", "c" * 40)
        assert [name for name, _ in parts] == ["image scan", "pip-audit", "audit-js", "preview"]
        stubbed = []
        for index, (name, command) in enumerate(parts):
            stub = tmp_path / f"part{index}"
            stub.write_text(PART_STUB.format(log=log, code=codes.get(name, 0)))
            stub.chmod(0o755)
            stubbed.append((name, [str(stub), *command]))
        code = module.run(stubbed)
        return code, [line.split("\t") for line in log.read_text().splitlines()]

    def test_all_parts_run_and_each_ends_in_its_own_line(self, tmp_path, capfd):
        code, calls = self._run(tmp_path, {})
        assert code == 0
        assert capfd.readouterr().out.splitlines()[-5:] == [
            "== supply chain ==",
            "image scan: OK",
            "pip-audit: OK",
            "audit-js: OK",
            "preview: OK",
        ]
        commands = [" ".join(call) for call in calls]
        assert "scan_images.py --build-app-image" in commands[0]
        assert f"--source-commit {'c' * 40}" in commands[0]
        assert "scripts/pip_audit_gate.py" in commands[1]
        assert "audit-js" in commands[2]
        assert str(tmp_path / "out" / "image-scan-report.json") in commands[3]

    @pytest.mark.parametrize("red", ["image scan", "pip-audit", "audit-js", "preview"])
    def test_a_red_part_makes_the_run_red_and_the_others_still_run(self, tmp_path, capfd, red):
        code, calls = self._run(tmp_path, {red: 2})
        assert code == 1
        assert len(calls) == 4
        lines = capfd.readouterr().out.splitlines()[-4:]
        assert [line for line in lines if not line.endswith(": OK")] == [f"{red}: FAILED (exit 2)"]

    def test_missing_tool_is_a_failed_part(self, tmp_path, capfd):
        module = _load(SUPPLY_CHAIN, "supply_chain_missing_tool")
        assert module.run([("pip-audit", [str(tmp_path / "absent")])]) == 1
        assert "pip-audit: FAILED (not available)" in capfd.readouterr().out

    @pytest.mark.parametrize(
        ("variables", "expected"),
        [([], "--build-app-image"), (["LOCAL_APP_IMAGE=app:dev"], "--local-app-image app:dev")],
    )
    def test_make_target(self, variables, expected):
        result = subprocess.run(  # noqa: S603
            ["make", "-n", "--no-print-directory", "supply-chain", "PYTHON=python", *variables],  # noqa: S607
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
            timeout=60,
            check=True,
        )
        command = result.stdout.replace('"', "")
        assert f"scripts/supply_chain.py {expected}" in command
        assert "|| true" not in command
        assert re.search(r"--source-commit \S", command)
