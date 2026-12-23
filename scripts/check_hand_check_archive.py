#!/usr/bin/env python3
"""Reject historical release checks in the active hand-check delta, German and English."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STEP = "python scripts/check_hand_check_archive.py"
# The English file holds excerpts of the German one and has no archive of its own.
CHECKLISTS = ("hand-checks.md", "en/hand-checks.md")


def entries(text: str) -> set[tuple[str, str]]:
    """Identify checks by issue and whitespace-normalized text, ignoring link URLs."""
    return {
        (number, " ".join(body.split()))
        for number, body in re.findall(r"^\s*- \[(#[0-9]+|GHSA-[a-z0-9-]+)\]\([^\n]+?\)\s*[—–-]\s*(.*)$", text, re.M)
    }


def unreleased(text: str) -> str:
    match = re.search(r"^## \[Unreleased\][^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if match is None:
        raise ValueError("Missing [Unreleased] section")
    return match[1]


def findings(root: Path) -> list[str]:
    dev = root / "docs/dev"
    archived: set[tuple[str, str]] = set()
    archives = sorted(dev.glob("hand-checks-archive-*.md"))
    if not archives:
        return ["Missing hand-check archive"]
    for archive in archives:
        archived.update(entries(archive.read_text()))
    changelog = (root / "CHANGELOG.md").read_text()
    current_issues = set(re.findall(r"\[#(\d+)\]", unreleased(changelog)))
    releases = re.findall(r"^## \[(?!Unreleased\])[^\n]+\n(.*?)(?=^## |\Z)", changelog, re.M | re.S)
    released_issues = set(re.findall(r"\[#(\d+)\]", "\n".join(releases)))
    errors = []
    for name in CHECKLISTS:
        if name != CHECKLISTS[0] and not (dev / name).exists():
            continue
        checks = entries(unreleased((dev / name).read_text()))
        stale = checks & archived
        stale.update(
            (number, body) for number, body in checks if number.removeprefix("#") in released_issues - current_issues
        )
        errors += [
            f"Historical hand-check in [Unreleased] of {name}: {number} — {body}"
            for number, body in sorted(stale, key=lambda entry: (entry[0], entry[1]))
        ]
    if STEP not in (dev / "release-checklist.md").read_text():
        errors.append("Missing hand-check archive guard in release checklist")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    if not (args.root / "docs" / "dev").exists():
        print("Hand-check archive: not available in the public source tree")
        return 0
    try:
        errors = findings(args.root)
    except (OSError, ValueError) as error:
        print(f"Hand-check archive check unavailable: {error}")
        return 1
    for error in errors:
        print(error)
    if not errors:
        print("Hand-check archive: active delta contains no historical checks")
    return bool(errors)


if __name__ == "__main__":
    raise SystemExit(main())
