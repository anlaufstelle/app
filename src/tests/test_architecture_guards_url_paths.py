"""Architecture guard — every literal URL path segment is English (Refs #3194).

The guard walks the complete URL configuration (all resolvers, recursively,
including the admin site) and checks each literal path segment. Converters
such as ``<uuid:pk>`` and named regex groups are values, not names, and are
skipped. A segment fails when it is one of the former German segments or when
it contains anything other than lowercase ASCII letters, digits, ``.``, ``-``
and ``_`` (``_`` only because Django's admin site ships ``password_change``).

Some values fill a converter and still end up in the address: the help page
slugs (``/help/<slug>/``), the section anchors the application links to
(``/help/<slug>/#<anchor>``) and the keys of the GDPR documents
(``/gdpr/<document>/``). The second half of this module checks them against
the same rule: only ``a-z``, ``0-9`` and ``-``, and no word of a former German
value.
"""

from __future__ import annotations

import re

import pytest
from django.urls import URLResolver, get_resolver, path, re_path

from core.services.client import DOCUMENTS
from core.views.help import HELP_PAGES

pytestmark = pytest.mark.architecture

# Former German segments from the rename table in #3194 plus the segments
# found during the rename that the table did not list.
GERMAN_SEGMENTS = frozenset(
    {
        "verwaltung",
        "einstellungen",
        "zugaenge",
        "datenschutz",
        "betroffenenrechte",
        "hilfe",
        "notizen",
        "dsgvo",
        "vvt",
        "zeitstrom",
        "redaktion",
        "papierkorb",
        "neu",
        "bearbeiten",
        "loeschen",
        "endgueltig-loeschen",
        "wiederherstellen",
        "archivieren",
        "reaktivieren",
        "abbrechen",
        "anpassen",
        "versionen",
        "zuordnung",
        "probelauf",
        "uebernehmen",
        "impressum",
        "datenschutzerklaerung",
        "einladung",
        "entsperren",
        "zweiter-faktor",
        "aufheben",
    }
)

ALLOWED_SEGMENT = re.compile(r"[a-z0-9._-]+")

_CONVERTER = re.compile(r"<[^<>]*>")
_NAMED_GROUP = re.compile(r"\(\?P<\w+>[^()]*\)")


def literal_segments(route: str) -> list[str]:
    """Return the literal segments of a joined route or regex pattern string."""
    text = _CONVERTER.sub("", _NAMED_GROUP.sub("", route))
    text = text.replace("^", "").replace("$", "").replace(r"\Z", "")
    return [segment for segment in text.split("/") if segment]


def iter_routes(url_patterns, prefix: str = ""):
    """Yield the joined pattern string of every leaf route below ``url_patterns``."""
    for pattern in url_patterns:
        route = prefix + str(pattern.pattern)
        if isinstance(pattern, URLResolver):
            yield from iter_routes(pattern.url_patterns, route)
        else:
            yield route


def segment_violations(url_patterns) -> list[str]:
    """Describe every literal segment that is German or uses a forbidden character."""
    findings = []
    for route in iter_routes(url_patterns):
        for segment in literal_segments(route):
            if segment in GERMAN_SEGMENTS:
                findings.append(f"{route}: German segment {segment!r}")
            elif not ALLOWED_SEGMENT.fullmatch(segment):
                findings.append(f"{route}: segment {segment!r} has characters outside a-z, 0-9, '.', '-', '_'")
    return findings


def _view(request):  # pragma: no cover - never dispatched
    return None


def test_url_configuration_uses_only_english_path_segments():
    patterns = get_resolver().url_patterns
    assert sum(1 for _ in iter_routes(patterns)) > 100, "Expected the full URL configuration"

    assert segment_violations(patterns) == []


@pytest.mark.parametrize(
    ("route", "expected"),
    [
        ("help/", []),
        ("knowledge/<uuid:pk>/edit/", []),
        ("manifest.json", []),
        ("admin-mgmt/password_change/", []),
        ("admin-mgmt/^(?P<app_label>core)/$", []),
        ("admin-mgmt/(?P<url>.*)$", []),
        ("hilfe/", ["hilfe/: German segment 'hilfe'"]),
        ("knowledge/<uuid:pk>/bearbeiten/", ["knowledge/<uuid:pk>/bearbeiten/: German segment 'bearbeiten'"]),
        ("Help/", ["Help/: segment 'Help' has characters outside a-z, 0-9, '.', '-', '_'"]),
        ("löschen/", ["löschen/: segment 'löschen' has characters outside a-z, 0-9, '.', '-', '_'"]),
        ("a b/", ["a b/: segment 'a b' has characters outside a-z, 0-9, '.', '-', '_'"]),
    ],
)
def test_segment_check_flags_german_and_non_ascii_segments(route, expected):
    pattern = re_path(route, _view) if "(?P<" in route else path(route, _view)

    assert segment_violations([pattern]) == expected


def test_nested_resolvers_are_walked_with_their_prefix():
    inner = [path("papierkorb/", _view)]
    outer = [path("knowledge/", (inner, None, None))]

    assert segment_violations(outer) == ["knowledge/papierkorb/: German segment 'papierkorb'"]


def test_every_ticket_segment_is_listed():
    ticket_segments = {
        "verwaltung", "einstellungen", "zugaenge", "datenschutz", "betroffenenrechte", "hilfe",
        "notizen", "dsgvo", "vvt", "zeitstrom", "redaktion", "papierkorb", "neu", "bearbeiten",
        "loeschen", "endgueltig-loeschen", "wiederherstellen", "archivieren", "reaktivieren",
        "abbrechen", "anpassen", "versionen", "zuordnung", "probelauf", "uebernehmen", "impressum",
        "datenschutzerklaerung",
    }  # fmt: skip

    assert ticket_segments <= GERMAN_SEGMENTS


# Former German help slugs, help section anchors and GDPR document keys. A
# value fails when it is one of them or contains one of their words.
GERMAN_URL_VALUES = frozenset(
    {
        # Help page slugs
        "startseite",
        "arbeitszentrale",
        "zeitstrom",
        "aufgaben",
        "personen",
        "faelle",
        "dateien",
        "statistik",
        "datenschutz",
        "verwaltung",
        # Help section anchors
        "kontakte-liste",
        "stoppuhr",
        "vier-augen-prinzip",
        "loeschfristen",
        "feldbedingungen",
        "stoppuhr-zahlenfelder",
        # GDPR document keys
        "verarbeitungsverzeichnis",
        "dsfa",
        "loeschkonzept",
        "av-vertrag",
        "informationspflichten",
        "mitarbeiter-informationspflichten",
    }
)
GERMAN_URL_WORDS = frozenset(word for value in GERMAN_URL_VALUES for word in value.split("-"))

ALLOWED_VALUE = re.compile(r"[a-z0-9-]+")


def value_violations(kind: str, values) -> list[str]:
    """Describe every URL value that is German or uses a forbidden character."""
    findings = []
    for value in values:
        if not ALLOWED_VALUE.fullmatch(value):
            findings.append(f"{kind} {value!r} has characters outside a-z, 0-9, '-'")
        elif value in GERMAN_URL_VALUES or GERMAN_URL_WORDS.intersection(value.split("-")):
            findings.append(f"{kind} {value!r} is German")
    return findings


def test_help_slugs_are_english():
    assert value_violations("help slug", HELP_PAGES) == []


def test_help_section_anchors_are_english():
    anchors = [section.anchor for page in HELP_PAGES.values() for section in page.sections]
    assert anchors, "Expected help sections with anchors"

    assert value_violations("help anchor", anchors) == []


def test_gdpr_document_keys_are_english():
    assert value_violations("GDPR document", DOCUMENTS) == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("clients", []),
        ("four-eyes-principle", []),
        ("personen", ["help slug 'personen' is German"]),
        ("stoppuhr-number-fields", ["help slug 'stoppuhr-number-fields' is German"]),
        ("employee-informationspflichten", ["help slug 'employee-informationspflichten' is German"]),
        ("Clients", ["help slug 'Clients' has characters outside a-z, 0-9, '-'"]),
        ("work_center", ["help slug 'work_center' has characters outside a-z, 0-9, '-'"]),
        ("fälle", ["help slug 'fälle' has characters outside a-z, 0-9, '-'"]),
    ],
)
def test_value_check_flags_german_words_and_forbidden_characters(value, expected):
    assert value_violations("help slug", [value]) == expected
