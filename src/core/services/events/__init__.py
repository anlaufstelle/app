"""Event-Services-Paket — Re-Export-Hub (Refs #777, erweitert in #959).

Frueher lebten alle Funktionen in einem 715-LOC-Modul ``services/event.py``
mit fuenf Concerns. #777 schnitt sie in vier fokussierte
Submodule; Refs #959 hat zusaetzlich den Activity-Feed-Service aus dem
flachen ``services/feed.py`` ins Paket gezogen und den Kompatibilitaets-
Stub ``services/event.py`` entfernt.

Submodule:

- :mod:`.fields` — reine Helfer (Field-Template-Lookup, Marker-Parsing,
  Validation, Sensitivity-Filter, Stage-Index, Form-Splitting).
- :mod:`.context` — Detail-Context und Diff-Filter fuer Views (read-only).
- :mod:`.crud` — Event-Schreibpfade und Attachment-Mutationen.
- :mod:`.deletion` — 4-Augen-Loeschungs-Workflow.
- :mod:`.feed` — Activity-Feed-Aufbau (Zeitstrom).

Dieses ``__init__.py`` re-exportiert alle public Symbole. Aufrufer
schreiben ``from core.services.events import create_event``.
"""

from core.services.events.context import (
    _build_prior_versions,
    build_attachment_context,
    build_event_conflict_state,
    build_event_detail_context,
    resolve_default_document_type,
)
from core.services.events.crud import (
    apply_attachment_changes,
    create_event,
    decrypt_event_text_data,
    finalize_staged_files,
    merge_update_payload,
    soft_delete_event,
    update_event,
)
from core.services.events.deletion import (
    approve_deletion,
    create_or_get_event_deletion_request,
    get_pending_event_deletion_request,
    reject_deletion,
)
from core.services.events.feed import (
    _format_preview_value,
    build_feed_items,
    enrich_events_with_preview,
    get_time_range,
)
from core.services.events.fields import (
    CONTACT_STAGE_ORDER,
    _snapshot_field_metadata,
    build_redacted_delete_history,
    is_multi_file_marker,
    is_singleton_file_marker,
    normalize_file_marker,
    remove_restricted_fields,
    split_file_and_text_data,
    stage_index,
)
from core.services.events.idempotency import (
    get_idempotent_result,
    has_idempotency_payload_mismatch,
    normalize_idempotency_key,
    payload_fingerprint,
    remember_idempotent_result,
    resolve_idempotency_key,
)
from core.services.events.tally import (
    TALLY_IDEMPOTENCY_SCOPE,
    TallyIneligibilityReason,
    TallyLiveContext,
    TallyMode,
    build_tally_summary,
    current_tally_context,
    evaluate_tally_eligibility,
    new_tally_idempotency_key,
    tally_eligibilities,
    tally_request_matches_live_context,
)
from core.services.events.tally_undo import (
    TALLY_UNDO_SECONDS,
    TallyUndoDenied,
    mint_tally_undo_token,
    undo_tally_event,
)

__all__ = [
    "CONTACT_STAGE_ORDER",
    "TALLY_IDEMPOTENCY_SCOPE",
    "TALLY_UNDO_SECONDS",
    "TallyIneligibilityReason",
    "TallyLiveContext",
    "TallyMode",
    "TallyUndoDenied",
    "_build_prior_versions",
    "_format_preview_value",
    "_snapshot_field_metadata",
    "apply_attachment_changes",
    "approve_deletion",
    "build_attachment_context",
    "build_event_conflict_state",
    "build_event_detail_context",
    "build_feed_items",
    "build_redacted_delete_history",
    "build_tally_summary",
    "current_tally_context",
    "create_event",
    "decrypt_event_text_data",
    "enrich_events_with_preview",
    "evaluate_tally_eligibility",
    "finalize_staged_files",
    "get_idempotent_result",
    "get_time_range",
    "has_idempotency_payload_mismatch",
    "is_multi_file_marker",
    "is_singleton_file_marker",
    "merge_update_payload",
    "mint_tally_undo_token",
    "normalize_file_marker",
    "normalize_idempotency_key",
    "new_tally_idempotency_key",
    "payload_fingerprint",
    "get_pending_event_deletion_request",
    "reject_deletion",
    "remember_idempotent_result",
    "resolve_idempotency_key",
    "remove_restricted_fields",
    "create_or_get_event_deletion_request",
    "resolve_default_document_type",
    "soft_delete_event",
    "split_file_and_text_data",
    "tally_eligibilities",
    "tally_request_matches_live_context",
    "undo_tally_event",
    "stage_index",
    "update_event",
]
