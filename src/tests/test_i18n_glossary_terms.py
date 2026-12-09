"""Guard: the English catalogue follows the glossary for four fixed terms.

``docs/en/glossary.md`` pairs one English term with each German one. The
catalogue had grown several variants for the same thing, so the same button
or hint read differently from page to page:

- Wirkungsziel = "Outcome goal" (not "impact goal")
- Dokumentationstyp = "Document type" (not "documentation type")
- Anwendungsbetreuung = "Application support" (not "application
  administration", "facility administrator" or a bare "administrator")
- Hausverbot = "Facility ban" (not "entry ban", "house ban" or "site ban")

Only the terms listed here are checked; other glossary pairs have more than
one established form in the catalogue and are decided separately.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.test_i18n_catalog import _parse_active_entries

PO_PATH = Path(__file__).resolve().parent.parent / "locale" / "en" / "LC_MESSAGES" / "django.po"

# (name, pattern in msgstr, pattern the msgid must contain for the rule to apply)
RULES = [
    ("impact goal", re.compile(r"impact[- ]goal", re.IGNORECASE), None),
    ("documentation type", re.compile(r"documentation[- ]type", re.IGNORECASE), None),
    (
        "application support",
        re.compile(r"application[- ]admin|facility[- ]admin|administrator", re.IGNORECASE),
        re.compile("Anwendungsbetreuung"),
    ),
    ("facility ban", re.compile(r"\b(?:entry|house|site)[- ]bans?\b", re.IGNORECASE), None),
]


def forbidden_variants(entries):
    """Return ``(rule, msgid)`` for every msgstr that uses an excluded variant."""
    found = []
    for msgid, _fuzzy, msgstrs in entries:
        for name, pattern, msgid_scope in RULES:
            if msgid_scope is not None and not msgid_scope.search(msgid):
                continue
            if any(pattern.search(value) for value in msgstrs):
                found.append((name, msgid))
    return found


def test_the_check_reports_the_excluded_variants():
    sample = [
        ("Wirkungsziel", False, ["Impact goal"]),
        ("An offenem Wirkungsziel", False, ["At an open impact-goal"]),
        ("Dokumentationstyp wechseln", False, ["Change documentation type"]),
        ("Nur die Anwendungsbetreuung kann das.", False, ["Only facility administrators can do this."]),
        ("Nur die Anwendungsbetreuung darf das.", False, ["Only the application administration may."]),
        ("Keine aktiven Hausverbote", False, ["No active entry bans"]),
        ("Hausverbots-Revision", False, ["House ban revision"]),
        ("Hausverbot", False, ["Site ban"]),
        ("Dokumentationstyp", False, ["Document type"]),
        ("Anwendungsbetreuung", False, ["Application support"]),
        ("Hausverbote", False, ["Facility bans"]),
        # A banner on a web site is not a ban.
        ("Hinweisbanner der Website", False, ["Web site banner"]),
        # An administrator that is not the Anwendungsbetreuung stays allowed.
        ("Bitte die Administration fragen.", False, ["Ask your administrator."]),
    ]

    assert [name for name, _ in forbidden_variants(sample)] == [
        "impact goal",
        "impact goal",
        "documentation type",
        "application support",
        "application support",
        "facility ban",
        "facility ban",
        "facility ban",
    ]


@pytest.mark.skipif(not PO_PATH.exists(), reason="English catalogue is missing")
def test_the_english_catalogue_uses_the_glossary_terms():
    entries = list(_parse_active_entries(PO_PATH.read_text(encoding="utf-8")))

    assert entries, "the parser found no entries"
    assert forbidden_variants(entries) == []
