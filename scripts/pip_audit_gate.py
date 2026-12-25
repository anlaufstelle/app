#!/usr/bin/env python3
"""``pip-audit`` for ``requirements.txt`` with time-limited exceptions (Refs #3379).

The release gates, ``make supply-chain`` and the ``audit`` job of ``test.yml`` all call this script.
``pip-audit --ignore-vuln`` hides an identifier in every package and without a deadline, so the script
runs ``pip-audit`` twice: the first run lists the findings, the second one decides and ignores only
identifiers whose every finding is covered by a valid exception.

Exceptions live in ``scripts/pip_audit_exceptions.json``: ``vulnerability`` (identifier or alias),
``package``, ``reason`` and ``expires`` (``YYYY-MM-DD``, valid through that UTC day, at most
``MAX_EXCEPTION_DAYS`` days ahead). One that matches no finding is reported as superfluous.

Exit code: the one of ``pip-audit`` · 1 also for an expired exception, whether or not its finding still
occurs · 2 = exceptions file unusable or ``pip-audit`` missing.

Stdlib only; ``pip-audit`` is taken from the directory of the running interpreter.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess  # noqa: S404
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXCEPTIONS_FILE = ROOT / "scripts" / "pip_audit_exceptions.json"
PIP_AUDIT = Path(sys.executable).parent / "pip-audit"
ARGUMENTS = ("-r", "requirements.txt")
# Shorter than for the third-party images: a Python package can be replaced or patched here.
MAX_EXCEPTION_DAYS = 28


class ExceptionsFileError(Exception):
    """The exceptions file is unusable; no audit result may count."""


class AuditError(Exception):
    """``pip-audit`` ended without a usable list of findings."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def _today() -> dt.date:
    return dt.datetime.now(dt.UTC).date()


def _normalized(package: str) -> str:
    """Package name as pip-audit prints it (PEP 503)."""
    return re.sub(r"[-_.]+", "-", package.strip()).lower()


def load_exceptions(path: Path, today: dt.date) -> list[dict]:
    """All entries with a parsed ``expires``; expired ones are included, the caller has to reject them."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ExceptionsFileError(f"exceptions file {path} unreadable ({exc})") from exc
    entries = data.get("exceptions") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ExceptionsFileError(f"exceptions file {path}: 'exceptions' list missing")
    parsed = []
    for index, entry in enumerate(entries):
        where = f"exceptions file {path}: entry {index}"
        fields = ("vulnerability", "package", "reason", "expires")
        if not isinstance(entry, dict) or any(
            not isinstance(entry.get(field), str) or not entry[field].strip() for field in fields
        ):
            raise ExceptionsFileError(f"{where} needs non-empty {', '.join(fields)}")
        try:
            expires = dt.date.fromisoformat(entry["expires"])
        except ValueError as exc:
            raise ExceptionsFileError(f"{where} has no valid expiry date") from exc
        if expires > today + dt.timedelta(days=MAX_EXCEPTION_DAYS):
            raise ExceptionsFileError(
                f"{where} expires {expires.isoformat()}, more than {MAX_EXCEPTION_DAYS} days after {today.isoformat()}"
            )
        parsed.append({**entry, "package": _normalized(entry["package"]), "expires": expires})
    return parsed


def audit_findings() -> list[tuple[str, set[str]]]:
    """Package and identifiers (with aliases) of every finding, without any exception."""
    command = [str(PIP_AUDIT), *ARGUMENTS, "--format", "json"]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)  # noqa: S603
    if result.returncode == 0:
        return []
    # pip-audit ends with 1 on findings and on its own errors; only findings come with an answer.
    try:
        findings = [
            (_normalized(dependency["name"]), {vulnerability["id"], *vulnerability["aliases"]})
            for dependency in json.loads(result.stdout)["dependencies"]
            for vulnerability in dependency.get("vulns", [])
        ]
    except (ValueError, KeyError, TypeError):
        findings = []
    if result.returncode != 1 or not findings:
        raise AuditError(result.returncode, f"pip-audit failed (exit {result.returncode})\n{result.stderr.strip()}")
    return findings


def applicable(exceptions: list[dict], findings: list[tuple[str, set[str]]]) -> list[str]:
    """Identifiers to ignore; prints for every exception whether it is used."""
    ignored = []
    for entry in exceptions:
        vulnerability, label = entry["vulnerability"], f"{entry['package']} {entry['vulnerability']}"
        affected = {package for package, ids in findings if vulnerability in ids}
        uncovered = affected - {e["package"] for e in exceptions if e["vulnerability"] == vulnerability}
        if entry["package"] not in affected:
            print(f"superfluous: {label} — no such finding, remove the exception")
        elif uncovered:
            print(f"not applied: {label} — also found in {', '.join(sorted(uncovered))}")
        else:
            print(f"excepted until {entry['expires'].isoformat()}: {label} — {entry['reason']}")
            ignored.append(vulnerability)
    return list(dict.fromkeys(ignored))


def main() -> int:
    today = _today()
    try:
        exceptions = load_exceptions(EXCEPTIONS_FILE, today)
        expired = [entry for entry in exceptions if entry["expires"] < today]
        valid = [entry for entry in exceptions if entry["expires"] >= today]
        ignored = applicable(valid, audit_findings()) if valid else []
        options = [option for vulnerability in ignored for option in ("--ignore-vuln", vulnerability)]
        sys.stdout.flush()
        code = subprocess.run([str(PIP_AUDIT), *ARGUMENTS, *options], cwd=ROOT, check=False).returncode  # noqa: S603
    except ExceptionsFileError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except AuditError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return exc.code
    except OSError as exc:
        print(f"ERROR: pip-audit not available ({exc})", file=sys.stderr)
        return 2
    for entry in expired:
        print(
            f"expired: {entry['package']} {entry['vulnerability']} on {entry['expires'].isoformat()} — "
            "renew with a reason or remove it",
            file=sys.stderr,
        )
    return code or (1 if expired else 0)


if __name__ == "__main__":
    sys.exit(main())
