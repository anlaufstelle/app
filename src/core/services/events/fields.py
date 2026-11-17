"""Event field, search-index and history helpers (Refs #777, #2525).

Read helpers are shared by crud.py and context.py. The maintenance helper
rebuild_event_search_text writes only the derived index within a facility.

Entity-independent dynamic-data and file-marker helpers are re-exported
from core.services.dynamic_data to preserve existing imports and patches
(Refs #1058, #1738, ADR-039). Search helpers keep their event-compatible aliases; delete-history snapshots,
form splitting and JSON serialization remain event-specific here.
"""

from __future__ import annotations

from datetime import date, time

from django.core.files.uploadedfile import UploadedFile

from core.models import Client, Event, Facility
from core.services.dynamic_data import (
    _is_file_marker,
    build_field_template_lookup,
    file_marker_slugs,
    is_multi_file_marker,
    is_singleton_file_marker,
    normalize_file_marker,
    remove_restricted_fields,
    validate_data_json,
)
from core.services.events.history_diff import build_field_redaction_marker
from core.services.search_index import compute_search_text as compute_event_search_text

# M2 (Refs #1058): Alt-Alias auf den jetzt oeffentlichen Namen. ``crud.py`` und
# ``services/events/__init__.py`` importieren weiterhin ``_validate_data_json``;
# der Alias haelt diese Pfade (und Test-Monkeypatches) unveraendert gueltig.
_validate_data_json = validate_data_json

__all__ = [
    "CONTACT_STAGE_ORDER",
    "_is_file_marker",
    "_serialize_json_value",
    "_snapshot_field_metadata",
    "_validate_data_json",
    "build_field_template_lookup",
    "build_redacted_delete_history",
    "compute_event_search_text",
    "file_marker_slugs",
    "is_multi_file_marker",
    "is_singleton_file_marker",
    "normalize_file_marker",
    "rebuild_event_search_text",
    "remove_restricted_fields",
    "split_file_and_text_data",
    "stage_index",
    "validate_data_json",
]


# Ordered contact stages (lowest -> highest).
CONTACT_STAGE_ORDER = [
    Client.ContactStage.IDENTIFIED,
    Client.ContactStage.QUALIFIED,
]


def rebuild_event_search_text(facility: Facility, *, dry_run: bool = False) -> tuple[int, int]:
    """Compatibility entry point for callers rebuilding contacts only."""
    from core.services.search_index import _rebuild_search_indexes

    return _rebuild_search_indexes(facility, (Event,), dry_run=dry_run)


def stage_index(stage):
    """Return numeric index for a contact stage (higher = more qualified)."""
    try:
        return CONTACT_STAGE_ORDER.index(stage)
    except ValueError:
        return -1


def _serialize_json_value(value):
    """Normalisiert Form-``cleaned_data``-Werte auf das JSON-Wire-Format.

    Refs #1073: ``DynamicEventDataForm`` liefert fuer DATE/TIME-Felder
    ``datetime.date``/``datetime.time``-Objekte — ``Event.data_json`` ist
    aber ein JSONField ohne Custom-Encoder, der Save wirft sonst
    ``TypeError`` (Fehler 500). ISO-Strings sind das etablierte Format:
    der Seed schreibt sie, ``bans.py`` liest via ``date.fromisoformat``.
    ``datetime`` ist eine ``date``-Subklasse und damit mit abgedeckt.
    """
    if isinstance(value, (date, time)):
        return value.isoformat()
    return value


def _snapshot_field_metadata(document_type):
    """Return a frozen snapshot of field labels, sensitivity and encryption status.

    Format: ``{ "slug": {"name": "...", "sensitivity": "...", "is_encrypted": bool}, ... }``
    """
    result = {}
    for dtf in document_type.fields.select_related("field_template"):
        ft = dtf.field_template
        result[ft.slug] = {
            "name": ft.name,
            "sensitivity": ft.sensitivity,
            "is_encrypted": ft.is_encrypted,
        }
    return result


def build_redacted_delete_history(event):
    """Return ``data_before``-Payload fuer EventHistory(DELETE) — redaktiert.

    Refs #714: Beide Loesch-Pfade (manuelles ``soft_delete_event`` und
    automatisches ``retention._soft_delete_events``) muessen denselben
    redaktierten Payload schreiben.

    Format: ``{"_redacted": True, "fields": [...slugs...]}`` — nur die
    Feld-Namen bleiben erhalten, damit der Audit nachvollziehen kann
    *was* es gab, nicht *welche Werte*. Gebaut wird er ueber die gemeinsame
    Fabrik in ``history_diff``, damit Produzent und Erkenner nicht driften.
    """
    return build_field_redaction_marker((event.data_json or {}).keys())


def split_file_and_text_data(cleaned_data):
    """Split a form's ``cleaned_data`` into ``(file_fields, text_data)``.

    ``MultipleFileField`` liefert eine Liste von ``UploadedFile``, klassische
    ``FileField`` eine einzelne ``UploadedFile``. Beide werden auf eine Liste
    pro Slug normalisiert.
    """
    file_fields = {}
    text_data = {}
    for key, value in cleaned_data.items():
        if isinstance(value, list) and value and all(isinstance(v, UploadedFile) for v in value):
            file_fields[key] = value
        elif isinstance(value, UploadedFile):
            file_fields[key] = [value]
        else:
            text_data[key] = value
    return file_fields, text_data
