"""DSGVO documentation package service."""

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from django.conf import settings as django_settings
from django.contrib.postgres.expressions import ArraySubquery
from django.db.models import Exists, Q
from django.db.models.functions import JSONObject
from django.utils import timezone
from django.utils.translation import gettext, gettext_noop

from core.models import Case, DocumentType, Event, EventHistory, Facility, Milestone, OutcomeGoal, Settings
from core.models.event import BILLABLE_HISTORY_KEY
from core.modules import active_modules
from core.services.events.history_diff import build_field_redaction_marker
from core.services.facility import resolve_facility_display_name

logger = logging.getLogger(__name__)

# Refs #784 — Templates leben jetzt im App-Paket (``core/dsgvo_templates/``),
# damit sie im Docker-Image enthalten sind. Frueher zeigte TEMPLATE_DIR
# auf ``<repo>/docs/dsgvo-templates``, das aber per ``.dockerignore``
# nicht ins Image kopiert wurde — DSGVO-Paket-Download warf
# ``FileNotFoundError`` in Produktion.
# Refs #959: dieses Modul ist jetzt unter ``services/client/`` — TEMPLATE_DIR
# muss daher ``../../dsgvo_templates`` aufloesen, nicht ``../dsgvo_templates``.
TEMPLATE_DIR = Path(__file__).resolve().parent.parent.parent / "dsgvo_templates"
DEFAULT_BACKUP_RETENTION_DAYS = 90

# Refs #3317: the time budget passages of a template come in one variant per
# state of the facility. ``active``: the module is in effect. ``off``: it is not
# and nothing from an earlier use is stored. ``retained``: it is not, but
# budgets or billable flags from an earlier use are still stored.
TIME_BUDGET_STATES = frozenset({"active", "off", "retained"})
# A block opens with ``{% time_budget <state> [<state> ...] %}`` and closes with
# ``{% end time_budget %}``, each on a line of its own; blocks do not nest.
_TIME_BUDGET_BLOCK_OPEN = re.compile(r"\{% time_budget (?P<states>[a-z]+(?: [a-z]+)*) %\}")
_TIME_BUDGET_BLOCK_CLOSE = "{% end time_budget %}"
# A placeholder such as ``{{ facility_name }}``; the template text is scanned
# once, so an inserted value is never read as a placeholder again.
_PLACEHOLDER = re.compile(r"\{\{ [a-z_]+ \}\}")
# The kinds of records an earlier time budget use can leave behind, in the
# order the ``retained`` passages name them (``{{ time_budget_records }}``).
TIME_BUDGET_RECORD_KINDS = {
    "case_budgets": "Fallbudgets",
    "goal_budgets": "Budgets von Wirkungszielen",
    "milestone_budgets": "Budgets von Meilensteinen",
    "billable_contacts": "Kennzeichnungen von Kontakten als abrechenbar",
    "billable_history": "Einträge der Kontakthistorie zur Kennzeichnung als abrechenbar",
    # The retention sweep replaces the values of a history column with a
    # marker that keeps only its field names; the flag's name stays among them
    # and the access report still lists it, without a value.
    "redacted_billable_history": (
        "Feldnamen der Kennzeichnung als abrechenbar ohne gespeicherten Wert "
        "in redigierten Einträgen der Kontakthistorie"
    ),
}

# Keys are the English address of each document (/gdpr/<key>/, Refs #3194);
# ``filename`` is the German name of the rendered document that operators
# receive and keep, so it stays German like the document itself.
DOCUMENTS = {
    "processing-records": {
        "name": gettext_noop("Verzeichnis von Verarbeitungstätigkeiten"),
        "article": "Art. 30 DSGVO",
        "filename": "verarbeitungsverzeichnis.md",
    },
    "dpia": {
        "name": gettext_noop("Datenschutz-Folgenabschätzung"),
        "article": "Art. 35 DSGVO",
        "filename": "dsfa.md",
    },
    "deletion-concept": {
        "name": gettext_noop("Löschkonzept"),
        "article": "Art. 5 Abs. 1 lit. e / Art. 17 DSGVO",
        "filename": "loeschkonzept.md",
    },
    "dpa": {
        "name": gettext_noop("Auftragsverarbeitungsvertrag"),
        "article": "Art. 28 DSGVO",
        "filename": "av-vertrag.md",
    },
    "toms": {
        "name": gettext_noop("Technische und Organisatorische Maßnahmen"),
        "article": "Art. 32 DSGVO",
        "filename": "toms.md",
    },
    "information-obligations": {
        "name": gettext_noop("Informationspflichten"),
        "article": "Art. 13/14 DSGVO",
        "filename": "informationspflichten.md",
    },
    "employee-information-obligations": {
        "name": gettext_noop("Informationspflichten für Beschäftigte"),
        "article": "Art. 13/14 DSGVO / § 26 BDSG",
        "filename": "mitarbeiter_informationspflichten.md",
    },
}


def _retention_values(settings_obj) -> dict[str, int]:
    """Retention-relevante Settings-Felder mit ihren Defaults (Refs #1827).

    ``_settings_hash()`` und ``render_document()`` verwenden dasselbe Inventar.
    Ohne Einrichtungs-Einstellungen gelten die Vorgaben aus ``Settings``.
    """
    return {
        "retention_anonymous_days": getattr(settings_obj, "retention_anonymous_days", 90),
        "retention_identified_days": getattr(settings_obj, "retention_identified_days", 365),
        "retention_qualified_days": getattr(settings_obj, "retention_qualified_days", 3650),
        "retention_activities_days": getattr(settings_obj, "retention_activities_days", 365),
        "client_trash_days": getattr(settings_obj, "client_trash_days", 30),
        "knowledge_trash_days": getattr(settings_obj, "knowledge_trash_days", 30),
        "auditlog_retention_months": getattr(settings_obj, "auditlog_retention_months", 24),
        "auditlog_system_retention_months": django_settings.AUDITLOG_SYSTEM_RETENTION_MONTHS,
        "deletion_request_retention_days": getattr(settings_obj, "deletion_request_retention_days", 1095),
        "retention_rejected_retry_days": getattr(settings_obj, "retention_rejected_retry_days", 365),
        "retention_open_case_inactive_days": getattr(settings_obj, "retention_open_case_inactive_days", 365),
        # Refs #2065 (ADR-050): jede Friststellung zwingt zum Abgleich mit
        # Verarbeitungsverzeichnis und Loeschkonzept (ADR-021) — die beiden
        # Historien-Fristen gehoeren deshalb in die Vorlagen, nicht nur ins
        # Admin-Handbuch.
        "eventhistory_detail_months": getattr(settings_obj, "eventhistory_detail_months", 24),
        "eventhistory_chronicle_months": getattr(settings_obj, "eventhistory_chronicle_months", 24),
        # Refs #2492: the handover note period is a hard deletion with its own
        # setting; DSFA, deletion concept and VVT render it, so it is part of
        # the stamp as well (otherwise a changed period kept the old hash).
        "retention_handover_notes_days": getattr(settings_obj, "retention_handover_notes_days", 90),
        "retention_personal_notes_days": getattr(settings_obj, "retention_personal_notes_days", 90),
    }


def _backup_retention_days() -> int:
    """Age limit of the longest local backup tier for the deletion concept (Refs #2050, #2464).

    ``backup.sh`` removes monthly archives locally with ``find -mtime +90``:
    an archive becomes eligible once it is older than 90 full days and is
    only removed by a later successful run (rotation is skipped after an
    off-site failure), and off-site copies are never deleted by the script.
    The value is therefore a minimum age pinned to the shipped script, not a
    deadline. A facility with a different rotation documents it
    organisationally in its approved deletion concept.
    """
    return DEFAULT_BACKUP_RETENTION_DAYS


def _settings_hash(
    settings_obj, facility_name, document_type_overrides=(), time_budget_state="off", time_budget_records=()
) -> str:
    """Refs #840 (C-73), erweitert Refs #1762: kurzer Hash der retention-
    relevanten Settings plus der abgeleiteten Dokumentationstyp-Ausnahmen.

    Macht im Footer sichtbar, ob das Paket auf einem geaenderten Settings-
    Stand basiert — Aufsichts-Pruefungen koennen damit Aktualitaet verifizieren.

    Refs #1762: dsfa.md § 2.3 rendert inzwischen alle sieben Aufbewahrungs-
    fristen als Ist-Wert (vorher nur die ersten drei; die restlichen vier
    standen als "Standardwert mit Pruefauftrag"-Prosa). Ohne die drei
    zusaetzlichen Settings-Felder sowie ``document_type_overrides`` im Hash
    wuerde eine inhaltlich geaenderte DSFA denselben Settings-Stempel tragen
    wie zuvor — der Aktualitaetsnachweis fuer Aufsichtspruefungen waere unwahr.

    ``facility_name`` (Refs #3366): the name the documents show, from
    ``PackageState.facility_name``. The full name in the settings may be
    blank, and the documents then show the short name of the facility.

    ``document_type_overrides``: ordered (name, days) pairs of the document
    types with a ``retention_days`` of their own (row 4 in dsfa.md § 2.3). It
    is no single settings field, hence a separate argument instead of an
    attribute of ``settings_obj``. The documents take it from
    :func:`package_state`, which reads it in the one statement of
    :func:`_read_package_row` with the same filter and order as
    :func:`_document_type_retention_overrides`; the test
    ``test_the_one_statement_reads_the_document_type_periods_like_the_retention_job``
    in ``test_dsgvo_download_read_state.py`` holds both to the same pairs.

    ``time_budget_state`` (Refs #3317) selects the time budget passages of
    three templates; the template bytes alone do not show which variant a
    package carries, so the state is part of the stamp. So are the
    ``time_budget_records`` the ``retained`` passages name.
    """
    payload = {
        **_retention_values(settings_obj),
        "backup_retention_days": _backup_retention_days(),
        "templates_hash": hashlib.sha256(
            b"".join(path.name.encode() + b"\0" + path.read_bytes() for path in sorted(TEMPLATE_DIR.glob("*.md")))
        ).hexdigest(),
        # The key keeps its earlier name, so the hash of a facility with a full name stays the same (Refs #3366).
        "facility_full_name": facility_name,
        "document_type_overrides": [list(pair) for pair in document_type_overrides],
        "time_budget_state": time_budget_state,
        "time_budget_records": list(time_budget_records),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:8]


def _document_type_retention_overrides(facility) -> list[tuple[str, int]]:
    """Refs #1762: Ist-Wert fuer Zeile 4 (dsfa.md § 2.3, "Abweichende Frist
    einzelner Dokumentationstypen").

    ``DocumentType.retention_days`` ist kein einzelnes Settings-Feld, sondern
    pro Dokumentationstyp gesetzt — der Ist-Wert muss deshalb ueber alle
    DocumentTypes der Facility abgeleitet (berechnet) werden. Gleiche
    Filterung wie ``core.retention.enforcement.enforce_document_type_retention``
    (``entity_type=EVENT`` und ``retention_days`` gesetzt; ``is_active`` spielt
    keine Rolle), damit die DSFA exakt beschreibt, was der Aufbewahrungs-Job
    tatsaechlich durchsetzt. Liefert eine Liste von (Name, Tage)-Paaren in
    Modell-Standardreihenfolge (``sort_order``, ``name``); leer, wenn kein Typ
    eine eigene Frist hat.

    Refs #1738 (M24/G4): Der ``entity_type``-Filter kam mit der Event-only-Regel
    fuer ``retention_days`` (ADR-039) dazu. Ohne ihn wies Zeile 4 die Frist
    eines Personen- oder Fall-Typs als **durchgesetzte** Frist aus, obwohl sie
    nirgends durchgesetzt wird — eine Falschaussage in genau dem Dokument, das
    Aufsichtspruefungen als Ist-Beschreibung dient. Fuer Personen- und
    Fall-Daten gilt der Owner-Lebenszyklus.
    """
    overrides: list[tuple[str, int]] = []
    for dt in _document_type_override_query(facility):
        if dt.retention_days is None:
            continue
        overrides.append((dt.name, dt.retention_days))
    return overrides


def _document_type_override_query(facility):
    """The document types whose own period the retention job enforces, in model order (Refs #1762, #3317).

    Shared by :func:`_document_type_retention_overrides` and the one
    statement of :func:`_read_package_row`.
    """
    return DocumentType.objects.for_facility(facility).filter(
        entity_type=DocumentType.EntityType.EVENT, retention_days__isnull=False
    )


def _format_document_type_overrides(overrides) -> str:
    """Rendert die (Name, Tage)-Paare aus :func:`_document_type_retention_overrides`
    als Ist-Wert-Text fuer die DSFA-Tabellenzelle. ``"keine"``, wenn kein
    Dokumentationstyp eine eigene Frist hat."""
    if not overrides:
        return "keine"
    return "; ".join(f"{name}: {days} Tage" for name, days in overrides)


def _build_footer(
    settings_obj, facility_name, document_type_overrides=(), time_budget_state="off", time_budget_records=()
) -> str:
    """Refs #840 (C-73): Versionsstempel-Footer fuer jedes gerenderte Dokument.

    Datum + Settings-Hash + Source-Code-Version (Commit-SHA, sofern gesetzt
    via #835). Aufsichts-Pruefungen erkennen so, ob das Paket aktuell ist.
    """
    commit = getattr(django_settings, "SOURCE_CODE_VERSION", "") or "n/a"
    settings_hash = _settings_hash(
        settings_obj, facility_name, document_type_overrides, time_budget_state, time_budget_records
    )
    return (
        "\n\n---\n\n"
        f"<sub>Generiert: {timezone.now().isoformat(timespec='seconds')} · "
        f"Software-Version: {commit[:8]} · "
        f"Settings-Hash: {settings_hash}</sub>\n"
    )


def _time_budget_record_queries(facility) -> dict:
    """The stored records of each kind of :data:`TIME_BUDGET_RECORD_KINDS` for one facility (Refs #3317).

    Case, goal and milestone budgets, contacts marked as billable, contact
    history entries that carry the billable flag and redacted ones that still
    name it among their field names, on either side, all of this one facility
    and including records in the trash.
    """
    billable_history = Q(data_before__has_key=BILLABLE_HISTORY_KEY) | Q(data_after__has_key=BILLABLE_HISTORY_KEY)
    # JSON containment: a redaction marker whose field names include the flag.
    redacted_flag = build_field_redaction_marker([BILLABLE_HISTORY_KEY])
    redacted_billable_history = Q(data_before__contains=redacted_flag) | Q(data_after__contains=redacted_flag)
    return {
        "case_budgets": Case.objects.for_facility(facility).filter(time_budget_minutes__isnull=False),
        "goal_budgets": OutcomeGoal.objects.filter(case__facility=facility, time_budget_minutes__isnull=False),
        "milestone_budgets": Milestone.objects.filter(goal__case__facility=facility, time_budget_minutes__isnull=False),
        "billable_contacts": Event.objects.for_facility(facility).filter(is_billable=True),
        "billable_history": EventHistory.objects.filter(billable_history, event__facility=facility),
        "redacted_billable_history": EventHistory.objects.filter(redacted_billable_history, event__facility=facility),
    }


# Annotation names on the statement of :func:`_read_package_row`: the record kinds and the document type periods.
_STORED = {kind: f"stored_{kind}" for kind in TIME_BUDGET_RECORD_KINDS}
_OVERRIDE_PAIRS = "document_type_override_pairs"


class PackageRow(NamedTuple):
    """What the one statement of :func:`_read_package_row` returns (Refs #3317).

    ``facility`` carries the joined settings row; the record kinds and the
    document type periods are taken from the annotations of the same row.
    """

    facility: Facility
    stored_record_kinds: tuple[str, ...]
    document_type_overrides: tuple[tuple[str, int], ...]


def _read_package_row(facility) -> PackageRow:
    """The facility row and every database value the documents depend on, from one statement (Refs #3317).

    Facility name, the joined settings row (switches, periods and full name),
    whether each kind of time budget record is stored and the document types
    with a period of their own. The settings form saves module switches,
    periods and name together; one statement sees that save completely or not
    at all, so documents and hash never pair a switch with a period or name
    from before or after it, and a budget committed together with the switch
    is never named as a record of an earlier use. A facility without a
    settings row still gives its row; the settings then read as missing.
    """
    stored = _time_budget_record_queries(facility)
    overrides = (
        _document_type_override_query(facility)
        .order_by(*(DocumentType._meta.ordering or ()))
        .values(pair=JSONObject(name="name", days="retention_days"))
    )
    row = (
        Facility.objects.select_related("settings")
        .annotate(
            **{_STORED[kind]: Exists(query) for kind, query in stored.items()},
            **{_OVERRIDE_PAIRS: ArraySubquery(overrides)},
        )
        .get(pk=facility.pk)
    )
    return PackageRow(
        facility=row,
        stored_record_kinds=tuple(kind for kind in TIME_BUDGET_RECORD_KINDS if getattr(row, _STORED[kind])),
        document_type_overrides=tuple((pair["name"], pair["days"]) for pair in getattr(row, _OVERRIDE_PAIRS)),
    )


def _time_budget_from(row: PackageRow, settings_obj) -> tuple[str, tuple[str, ...]]:
    """State of the time budget module and the stored record kinds of a :func:`_read_package_row` result.

    Uses the effective module state, so a disabled parent module (cases or
    people) switches the time budget off as well; without settings the module
    defaults apply. Stored records are only named while the module is not in
    effect. Reads nothing.
    """
    if "time_budget" in active_modules(settings_obj):
        return "active", ()
    records = row.stored_record_kinds
    return ("retained" if records else "off"), records


def _time_budget(facility) -> tuple[str, tuple[str, ...]]:
    """State of the time budget module and the stored record kinds for one facility (Refs #3317)."""
    state = package_state(facility)
    return state.time_budget_state, state.time_budget_records


def _time_budget_state(facility) -> str:
    """State of the time budget module for the documents of one facility (Refs #3317)."""
    return _time_budget(facility)[0]


def _format_time_budget_records(records) -> str:
    """Name the stored record kinds as a German enumeration, e.g. ``A, B und C``."""
    names = [TIME_BUDGET_RECORD_KINDS[kind] for kind in records]
    return " und ".join([", ".join(names[:-1]), names[-1]]) if len(names) > 1 else "".join(names)


def _select_time_budget_blocks(content: str, state: str) -> str:
    """Keep the time budget blocks written for ``state`` and drop the others (Refs #3317).

    Marker lines never reach the document. An unknown state, a malformed
    marker or a nested, unopened or unclosed block raises ``ValueError``.
    """
    if state not in TIME_BUDGET_STATES:
        raise ValueError(f"Unknown time budget state: {state}")
    kept = []
    block_states = None
    for line in content.splitlines(keepends=True):
        marker = line.strip()
        opening = _TIME_BUDGET_BLOCK_OPEN.fullmatch(marker)
        if opening:
            states = frozenset(opening["states"].split())
            if block_states is not None or not states <= TIME_BUDGET_STATES:
                raise ValueError(f"Invalid time budget block: {marker}")
            block_states = states
        elif marker == _TIME_BUDGET_BLOCK_CLOSE:
            if block_states is None:
                raise ValueError("Time budget block closed without opening")
            block_states = None
        elif marker.startswith("{%"):
            raise ValueError(f"Invalid time budget block: {marker}")
        elif block_states is None or state in block_states:
            kept.append(line)
    if block_states is not None:
        raise ValueError("Time budget block not closed")
    return "".join(kept)


@dataclass(frozen=True)
class PackageState:
    """What the documents of one facility are rendered from (Refs #3317).

    Read once per package, so that all seven documents describe the same
    state and carry the same hash, even if records change while they render.
    """

    facility_id: object
    settings: object
    facility_name: str
    document_type_overrides: tuple[tuple[str, int], ...]
    time_budget_state: str
    time_budget_records: tuple[str, ...]


def package_state(facility) -> PackageState:
    """Read the facility data the documents depend on, once and by one statement (Refs #3317).

    Settings already loaded on ``facility`` are not used: every value comes
    from :func:`_read_package_row`, so a download and the management command
    render one saved state, whichever settings their caller has read before.
    Without a settings row the defaults apply.
    """
    row = _read_package_row(facility)
    try:
        settings_obj = row.facility.settings
    except Settings.DoesNotExist:
        settings_obj = None
    time_budget_state, time_budget_records = _time_budget_from(row, settings_obj)
    return PackageState(
        facility_id=facility.pk,
        settings=settings_obj,
        facility_name=resolve_facility_display_name(row.facility),
        document_type_overrides=row.document_type_overrides,
        time_budget_state=time_budget_state,
        time_budget_records=time_budget_records,
    )


def render_document(slug, facility, state=None):
    """Render a DSGVO template with facility data. Returns (content_str, filename).

    ``state`` from :func:`package_state` renders several documents of one
    package from one read (Refs #3317); without it the document reads its own.
    """
    if slug not in DOCUMENTS:
        raise ValueError(f"Unknown document: {slug}")
    if state is None:
        state = package_state(facility)
    elif state.facility_id != facility.pk:
        raise ValueError("Package state of another facility")

    doc = DOCUMENTS[slug]
    template_path = TEMPLATE_DIR / doc["filename"]
    content = template_path.read_text(encoding="utf-8")

    settings_obj = state.settings
    document_type_overrides = state.document_type_overrides
    time_budget_state, time_budget_records = state.time_budget_state, state.time_budget_records
    content = _select_time_budget_blocks(content, time_budget_state)

    retention = _retention_values(settings_obj)
    replacements = {
        "{{ facility_name }}": state.facility_name,
        "{{ date }}": timezone.localdate().strftime("%d.%m.%Y"),
        "{{ retention_anonymous_days }}": str(retention["retention_anonymous_days"]),
        "{{ retention_identified_days }}": str(retention["retention_identified_days"]),
        "{{ retention_qualified_days }}": str(retention["retention_qualified_days"]),
        # Refs #1762: vormals "Standardwert mit Pruefauftrag"-Prosa in
        # dsfa.md § 2.3 Zeilen 4-7, jetzt echte Ist-Wert-Platzhalter.
        "{{ retention_activities_days }}": str(retention["retention_activities_days"]),
        "{{ client_trash_days }}": str(retention["client_trash_days"]),
        "{{ knowledge_trash_days }}": str(retention["knowledge_trash_days"]),
        "{{ auditlog_retention_months }}": str(retention["auditlog_retention_months"]),
        "{{ auditlog_system_retention_months }}": str(retention["auditlog_system_retention_months"]),
        "{{ deletion_request_retention_days }}": str(retention["deletion_request_retention_days"]),
        "{{ retention_rejected_retry_days }}": str(retention["retention_rejected_retry_days"]),
        "{{ retention_open_case_inactive_days }}": str(retention["retention_open_case_inactive_days"]),
        "{{ eventhistory_detail_months }}": str(retention["eventhistory_detail_months"]),
        "{{ eventhistory_chronicle_months }}": str(retention["eventhistory_chronicle_months"]),
        "{{ retention_handover_notes_days }}": str(retention["retention_handover_notes_days"]),
        "{{ retention_personal_notes_days }}": str(retention["retention_personal_notes_days"]),
        "{{ retention_document_type_overrides }}": _format_document_type_overrides(document_type_overrides),
        "{{ backup_retention_days }}": str(_backup_retention_days()),
        "{{ time_budget_records }}": _format_time_budget_records(time_budget_records),
    }

    # Refs #3317: one pass over the template text. Replacing one placeholder
    # after the other read a facility name such as "{{ time_budget_records }}"
    # as the next placeholder.
    content = _PLACEHOLDER.sub(lambda match: replacements.get(match.group(0), match.group(0)), content)

    # Refs #840 (C-73): Versionsstempel anhaengen — Datum + Settings-Hash +
    # Software-Version. Aufsichts-Pruefungen erkennen Aktualitaet.
    content += _build_footer(
        settings_obj, state.facility_name, document_type_overrides, time_budget_state, time_budget_records
    )

    return content, doc["filename"]


def get_document_list():
    """Return list of available documents for display."""
    return [{"slug": slug, "name": gettext(doc["name"]), "article": doc["article"]} for slug, doc in DOCUMENTS.items()]
