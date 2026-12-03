"""DSGVO documentation package service."""

import hashlib
import json
import logging
from pathlib import Path

from django.conf import settings as django_settings
from django.utils import timezone
from django.utils.translation import gettext, gettext_noop

from core.models import DocumentType, Settings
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


def _settings_hash(settings_obj, document_type_overrides=()) -> str:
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

    ``document_type_overrides``: sortierte Sequenz von (Name, Tage)-Paaren je
    DocumentType mit eigener ``retention_days`` (Zeile 4 in dsfa.md § 2.3 —
    kein einzelnes Settings-Feld, deshalb als separates Argument statt als
    ``settings_obj``-Attribut; der Aufrufer berechnet die Liste aus der DB,
    siehe :func:`_document_type_retention_overrides`).
    """
    payload = {
        **_retention_values(settings_obj),
        "backup_retention_days": _backup_retention_days(),
        "templates_hash": hashlib.sha256(
            b"".join(path.name.encode() + b"\0" + path.read_bytes() for path in sorted(TEMPLATE_DIR.glob("*.md")))
        ).hexdigest(),
        "facility_full_name": getattr(settings_obj, "facility_full_name", "") or "",
        "document_type_overrides": [list(pair) for pair in document_type_overrides],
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
    for dt in DocumentType.objects.for_facility(facility).filter(
        entity_type=DocumentType.EntityType.EVENT, retention_days__isnull=False
    ):
        if dt.retention_days is None:
            continue
        overrides.append((dt.name, dt.retention_days))
    return overrides


def _format_document_type_overrides(overrides) -> str:
    """Rendert die (Name, Tage)-Paare aus :func:`_document_type_retention_overrides`
    als Ist-Wert-Text fuer die DSFA-Tabellenzelle. ``"keine"``, wenn kein
    Dokumentationstyp eine eigene Frist hat."""
    if not overrides:
        return "keine"
    return "; ".join(f"{name}: {days} Tage" for name, days in overrides)


def _build_footer(settings_obj, document_type_overrides=()) -> str:
    """Refs #840 (C-73): Versionsstempel-Footer fuer jedes gerenderte Dokument.

    Datum + Settings-Hash + Source-Code-Version (Commit-SHA, sofern gesetzt
    via #835). Aufsichts-Pruefungen erkennen so, ob das Paket aktuell ist.
    """
    commit = getattr(django_settings, "SOURCE_CODE_VERSION", "") or "n/a"
    settings_hash = _settings_hash(settings_obj, document_type_overrides)
    return (
        "\n\n---\n\n"
        f"<sub>Generiert: {timezone.now().isoformat(timespec='seconds')} · "
        f"Software-Version: {commit[:8]} · "
        f"Settings-Hash: {settings_hash}</sub>\n"
    )


def render_document(slug, facility):
    """Render a DSGVO template with facility data. Returns (content_str, filename)."""
    if slug not in DOCUMENTS:
        raise ValueError(f"Unknown document: {slug}")

    doc = DOCUMENTS[slug]
    template_path = TEMPLATE_DIR / doc["filename"]
    content = template_path.read_text(encoding="utf-8")

    try:
        settings_obj = facility.settings
    except Settings.DoesNotExist:
        settings_obj = None

    facility_name = resolve_facility_display_name(facility)
    document_type_overrides = _document_type_retention_overrides(facility)

    retention = _retention_values(settings_obj)
    replacements = {
        "{{ facility_name }}": facility_name,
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
    }

    for placeholder, value in replacements.items():
        content = content.replace(placeholder, value)

    # Refs #840 (C-73): Versionsstempel anhaengen — Datum + Settings-Hash +
    # Software-Version. Aufsichts-Pruefungen erkennen Aktualitaet.
    content += _build_footer(settings_obj, document_type_overrides)

    return content, doc["filename"]


def get_document_list():
    """Return list of available documents for display."""
    return [{"slug": slug, "name": gettext(doc["name"]), "article": doc["article"]} for slug, doc in DOCUMENTS.items()]
