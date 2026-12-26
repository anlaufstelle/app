#!/usr/bin/env python3
"""Preview of supply-chain work that is due soon, read from the last image scan and from upstream.

The image scan (``scripts/scan_images.py``) judges the current state. This preview names what will
change that judgement or can be fixed already (Refs #3379):

* grace periods in the scan report and exceptions in ``scripts/image_scan_exceptions.json`` and
  ``scripts/pip_audit_exceptions.json`` that end within ``--days`` days (default 14, the last day
  included),
* findings of the app image without a severity that already have a fix: they do not block yet, but
  may as soon as the database rates them,
* newer releases of the programs compiled in the ``Dockerfile``, which Dependabot does not know:
  supercronic (pin in the ``Dockerfile``) and Caddy (pin in ``deploy/caddy/go.mod``),
* newer vendor builds of the pinned images, with the Dependabot branch that proposes them. A fully
  specified tag (``18.7-alpine3.25``) never moves to the next version, so its rolling tag
  (``18-alpine``) is compared as well. The branches are read from this clone as of the last
  ``git fetch``; no GitHub login is used.

Exit 0: every check was completed; notices are listed and counted, they are not failures. Exit 2: at
least one check was not checkable (no usable report, no scan of the app image, network, registry or
Git error). That is never a clean result; the remaining checks still report.

Usage::

    python scripts/supply_chain_preview.py --report ~/.cache/anlaufstelle-image-scan/image-scan-report.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import re
import subprocess  # noqa: S404
import sys
import urllib.request
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPORT = Path.home() / ".cache" / "anlaufstelle-image-scan" / "image-scan-report.json"
DEFAULT_DAYS = 14
SUPERCRONIC_LATEST_URL = "https://api.github.com/repos/aptible/supercronic/releases/latest"
CADDY_LATEST_URL = "https://api.github.com/repos/caddyserver/caddy/releases/latest"
CADDY_GO_MOD = "deploy/caddy/go.mod"
TIMEOUT_SECONDS = 30
# Files with digest pins, besides the compose file and the scanner image of scan_images.py.
DOCKERFILES = ("Dockerfile", "deploy/postgres/Dockerfile")
SUPERCRONIC_PIN_RE = re.compile(r"^ENV SUPERCRONIC_VERSION=(\S+)$", re.MULTILINE)
CADDY_PIN_RE = re.compile(r"^require github\.com/caddyserver/caddy/v2 (\S+)$", re.MULTILINE)
FROM_RE = re.compile(r"^FROM\s+(?:--\S+\s+)*(?P<ref>\S+@sha256:[0-9a-f]{64})", re.MULTILINE)
FULL_TAG_RE = re.compile(r"^(?P<line>\d+(?:\.\d+)*)\.\d+(?P<variant>-[a-z]+)\d+(?:\.\d+)*$")


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scan_images = _load(ROOT / "scripts" / "scan_images.py", "scan_images_for_preview")
pip_audit_gate = _load(ROOT / "scripts" / "pip_audit_gate.py", "pip_audit_gate_for_preview")


class NotCheckableError(Exception):
    """A check could not be completed; the result must not count as clean."""


def load_report(path: Path) -> dict:
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise NotCheckableError(f"scan report {path} unreadable ({exc})") from exc
    if not isinstance(report, dict) or not isinstance(report.get("scans"), list):
        raise NotCheckableError(f"scan report {path} has no list of scans")
    return report


def _describe(finding: dict) -> str:
    target = "" if finding.get("class") == "os-pkgs" else f" in /{str(finding.get('target') or '').lstrip('/')}"
    return f"{finding['id']} {finding['package']} {finding['installed']}{target}, fixed in {finding['fixed']}"


def _by_platform(report: dict, role: str, field: str) -> dict[tuple[str, str, str], list[str]]:
    """Findings with a fix as (end date, repository, description), each with the platforms it occurs on."""
    grouped: dict[tuple[str, str, str], list[str]] = {}
    for scan in report["scans"]:
        if scan["role"] != role:
            continue
        for finding in scan[field]:
            if not finding["fixed"]:
                continue
            key = (finding.get("grace_until", ""), scan["repository"], _describe(finding))
            platforms = grouped.setdefault(key, [])
            if scan["platform"] not in platforms:
                platforms.append(scan["platform"])
    return grouped


def ending_grace_periods(report: dict, last_day: dt.date) -> list[str]:
    return [
        f"{end} grace period ends: {repository} ({', '.join(platforms)}) {text}"
        for (end, repository, text), platforms in sorted(_by_platform(report, "third-party", "grace").items())
        if dt.date.fromisoformat(end) <= last_day
    ]


def ending_exceptions(path: Path, today: dt.date, last_day: dt.date) -> list[str]:
    try:
        entries = scan_images.load_exceptions(path, today)
    except scan_images.IncompleteScanError as exc:
        raise NotCheckableError(str(exc)) from exc
    return sorted(
        f"{entry['expires'].isoformat()} exception ends: {entry['image']} {entry['vulnerability']} {entry['package']}"
        for entry in entries
        if entry["expires"] <= last_day
    )


def ending_pip_audit_exceptions(path: Path, today: dt.date, last_day: dt.date) -> list[str]:
    try:
        entries = pip_audit_gate.load_exceptions(path, today)
    except pip_audit_gate.ExceptionsFileError as exc:
        raise NotCheckableError(str(exc)) from exc
    return sorted(
        f"{entry['expires'].isoformat()} exception ends: pip-audit {entry['vulnerability']} {entry['package']}"
        for entry in entries
        if entry["expires"] <= last_day
    )


def unrated_app_findings(report: dict) -> list[str]:
    if not any(scan["role"] == "app" for scan in report["scans"]):
        raise NotCheckableError("the report has no scan of the app image")
    return [
        f"unrated, fix available: {text} ({', '.join(platforms)})"
        for (_, _, text), platforms in sorted(_by_platform(report, "app", "unrated").items())
    ]


def _pin(path: str, pattern: re.Pattern[str], what: str) -> str:
    try:
        match = pattern.search((ROOT / path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise NotCheckableError(f"{what} ({exc})") from exc
    if match is None:
        raise NotCheckableError(f"{what} (no version pinned)")
    return match.group(1)


def pinned_supercronic() -> str:
    return _pin("Dockerfile", SUPERCRONIC_PIN_RE, "supercronic version in the Dockerfile")


def pinned_caddy() -> str:
    return _pin(CADDY_GO_MOD, CADDY_PIN_RE, f"Caddy version in {CADDY_GO_MOD}")


def _latest_release(url: str, name: str) -> str:
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            return str(json.load(response)["tag_name"])
    except (OSError, ValueError, KeyError, TypeError) as exc:  # URLError and timeouts are OSError
        raise NotCheckableError(f"{name} releases ({exc})") from exc


def latest_supercronic() -> str:
    return _latest_release(SUPERCRONIC_LATEST_URL, "supercronic")


def latest_caddy() -> str:
    return _latest_release(CADDY_LATEST_URL, "Caddy")


def _version(tag: str, name: str) -> tuple[int, ...]:
    if re.fullmatch(r"v\d+(\.\d+)+", tag) is None:
        raise NotCheckableError(f"{name} releases (version {tag!r} is not of the form v1.2.3)")
    return tuple(int(part) for part in tag[1:].split("."))


def newer_supercronic() -> list[str]:
    pinned, latest = pinned_supercronic(), latest_supercronic()
    if _version(latest, "supercronic") <= _version(pinned, "supercronic"):
        return []
    return [f"supercronic {latest} is available, pinned is {pinned}; raise version and checksum in the Dockerfile"]


def newer_caddy() -> list[str]:
    pinned, latest = pinned_caddy(), latest_caddy()
    if _version(latest, "Caddy") <= _version(pinned, "Caddy"):
        return []
    return [f"Caddy {latest} is available, pinned is {pinned}; raise it in {CADDY_GO_MOD} (steps in the Dockerfile)"]


def pinned_images() -> list[str]:
    """Every digest-pinned image as ``<repo>:<tag>@<digest>``: compose file, Dockerfiles, scanner."""
    try:
        refs = scan_images.compose_images(scan_images.COMPOSE_FILE)
        for name in DOCKERFILES:
            refs += FROM_RE.findall((ROOT / name).read_text(encoding="utf-8"))
    except (OSError, scan_images.IncompleteScanError) as exc:
        raise NotCheckableError(f"pinned images ({exc})") from exc
    repository, digest = scan_images.parse_digest_ref(scan_images.TRIVY_IMAGE, "scanner image")
    return list(dict.fromkeys([*refs, f"{repository}:latest@{digest}"]))


def rolling_tag(ref: str) -> str | None:
    """``postgres:18-alpine`` for ``postgres:18.7-alpine3.25``; ``None`` when the tag itself moves on."""
    repository, _, tag = ref.rpartition(":")
    match = FULL_TAG_RE.match(tag)
    return f"{repository}:{match.group('line')}{match.group('variant')}" if match else None


def tag_digest(ref: str) -> str:
    """Digest the registry serves for a tag now.

    The digest of an index is the SHA-256 of its raw bytes. ``--raw`` reads only the index; ``--format``
    also fetches the manifests behind it and uses up the anonymous pull limit of Docker Hub.
    """
    command = ["buildx", "imagetools", "inspect", "--raw", ref]
    try:
        raw = scan_images._docker(command, f"registry lookup of {ref}")
    except scan_images.IncompleteScanError as exc:
        raise NotCheckableError(str(exc)) from exc
    if not raw.strip():
        raise NotCheckableError(f"registry lookup of {ref}: empty answer")
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _git(*args: str, accepted: tuple[int, ...] = (0,)) -> str:
    try:
        result = subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise NotCheckableError(f"Dependabot branches ({exc})") from exc
    if result.returncode not in accepted:
        raise NotCheckableError(f"Dependabot branches ({result.stderr.strip() or f'git exit {result.returncode}'})")
    return result.stdout


def dependabot_branches_with(digest: str) -> list[str]:
    """Fetched Dependabot branches whose tree contains ``digest``."""
    branches = _git("for-each-ref", "--format=%(refname:short)", "refs/remotes/origin/dependabot/**").split()
    # ``git grep`` exits with 1 when nothing matches.
    return [b for b in branches if _git("grep", "-l", "-F", "-e", digest, b, "--", accepted=(0, 1))]


def newer_vendor_images(not_checkable: Callable[[str], None]) -> list[str]:
    """Newer builds and versions of the pinned images; a failed lookup affects only its own image."""
    newer: list[tuple[str, str]] = []
    for pinned in pinned_images():
        ref, _, digest = pinned.partition("@")
        try:
            current = tag_digest(ref)
            if current != digest:
                newer.append((f"{ref} has a newer build {current}", current))
            rolling = rolling_tag(ref)
            if rolling and (latest := tag_digest(rolling)) not in (current, digest):
                newer.append((f"{ref} has a newer vendor version: {rolling} is {latest}", latest))
        except NotCheckableError as exc:
            not_checkable(str(exc))
    lines = []
    for text, digest in newer:
        try:
            branches = dependabot_branches_with(digest)
        except NotCheckableError as exc:
            not_checkable(str(exc))
            lines.append(f"{text}, Dependabot state unknown")
            continue
        state = f"proposed in {', '.join(branches)}" if branches else "not proposed by Dependabot"
        lines.append(f"{text}, {state} (as of the last git fetch)")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deadlines and available updates of the supply chain.")
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT, help="image-scan-report.json of the last scan")
    parser.add_argument("--exceptions", type=Path, default=scan_images.EXCEPTIONS_FILE)
    parser.add_argument("--pip-audit-exceptions", type=Path, default=pip_audit_gate.EXCEPTIONS_FILE)
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS, help="length of the preview in days")
    parser.add_argument("--today", type=dt.date.fromisoformat, default=None, help="start of the preview (YYYY-MM-DD)")
    args = parser.parse_args(argv)
    today = args.today or dt.datetime.now(dt.UTC).date()
    last_day = today + dt.timedelta(days=args.days)
    gaps: list[str] = []
    notices: list[str] = []

    def not_checkable(reason: str) -> None:
        gaps.append(reason)
        print(f"  not checkable: {reason}")

    def section(title: str, *checks: Callable[[], list[str]]) -> None:
        print(f"== {title} ==")
        before = len(gaps)
        lines: list[str] = []
        for check in checks:
            try:
                lines += check()
            except NotCheckableError as exc:
                not_checkable(str(exc))
        for line in lines or (["none"] if len(gaps) == before else []):
            print(f"  {line}")
        notices.extend(lines)

    report: dict = {}
    unusable: NotCheckableError | None = None
    try:
        report = load_report(args.report)
        commit = (report.get("run") or {}).get("source_commit") or "not recorded"
        print(f"Scan report of {report.get('started_at')}, source commit {commit}")
    except NotCheckableError as exc:
        unusable = exc

    def grace_periods() -> list[str]:
        if unusable:
            raise unusable
        return ending_grace_periods(report, last_day)

    section(
        f"Grace periods and exceptions ending by {last_day.isoformat()}",
        grace_periods,
        lambda: ending_exceptions(args.exceptions, today, last_day),
        lambda: ending_pip_audit_exceptions(args.pip_audit_exceptions, today, last_day),
    )
    if not unusable:
        section("Unrated findings with a fix in the app image", lambda: unrated_app_findings(report))
    section("supercronic", newer_supercronic)
    section("Caddy", newer_caddy)
    section("Pinned vendor images", lambda: newer_vendor_images(not_checkable))
    print(f"Preview: {len(notices)} notice(s)" + (f", {len(gaps)} check(s) NOT CHECKABLE" if gaps else ""))
    return 2 if gaps else 0


if __name__ == "__main__":
    sys.exit(main())
