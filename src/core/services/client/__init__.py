"""Client-Service Subpackage (Refs #959).

Buendelt alle Client-bezogenen Services, die vorher als drei flache
Module unter ``services/`` lagen:

* ``services/clients.py``        -> :mod:`core.services.client.main`
* ``services/client_export.py``  -> :mod:`core.services.client.export`
* ``services/dsgvo_package.py``  -> :mod:`core.services.client.dsgvo_package`

Module:

- :mod:`.main`           — Client-CRUD, Anonymisierung, Stage-Wechsel,
  Deletion-Request-Workflow, Restore.
- :mod:`.merge`          — Duplikat-Merge (Refs #1876, ADR-045):
  Vier-Augen-Antrag, Ausfuehrung, Tombstone, Undo.
- :mod:`.export`         — Auskunfts-Export nach DSGVO Art. 15
  (JSON + PDF).
- :mod:`.dsgvo_package`  — DSGVO-Templates fuer Betroffenenrechts-
  Auskunft (Verzeichnis, Footer-Builder).
"""

from core.services.client.dsgvo_package import (
    DOCUMENTS,
    _document_type_retention_overrides,
    _settings_hash,
    get_document_list,
    package_state,
    render_document,
)
from core.services.client.export import (
    _build_export_meta,
    _gather_activities,
    _gather_audit_trail,
    _gather_cases,
    _gather_client_fields,
    _gather_deletion_requests,
    _gather_entity_dynamic_data,
    _gather_entity_orphan_data,
    _gather_episodes,
    _gather_event_history,
    _gather_events,
    _gather_legal_holds,
    _gather_workitems,
    _serialize_event,
    export_client_data,
    export_client_data_pdf,
    render_client_export_html,
)
from core.services.client.main import (
    CLIENT_WRITE_REVOKED_MESSAGE,
    _delete_event_attachments_for_client,
    _delete_owned_attachments_for_client,
    _delete_recent_visits,
    _event_ids_for_client,
    _generalize_event_timestamps,
    _lock_client_event_rows,
    _redact_activities,
    _redact_case_deletion_requests,
    _redact_case_goals,
    _redact_cases_and_episodes,
    _redact_client_deletion_request,
    _redact_client_identity,
    _redact_deletion_requests,
    _redact_event_history,
    _redact_legal_holds,
    _redact_live_events,
    _redact_merged_source_references,
    _redact_rectification_requests,
    _redact_retention_proposals,
    _redact_workitems,
    _revoke_offline_bundles,
    anonymize_client,
    anonymize_client_now,
    anonymize_eligible_soft_deleted_clients,
    approve_client_deletion,
    create_client,
    create_or_get_client_deletion_request,
    get_pending_deletion_request,
    pending_deletion_client_ids,
    pending_merge_client_ids,
    reject_client_deletion,
    resolve_writable_client,
    restore_client,
    track_client_visit,
    update_client,
)
from core.services.client.merge import (
    approve_client_merge,
    create_or_get_client_merge_request,
    merge_clients,
    merge_requires_four_eyes,
    reject_client_merge,
    unmerge_client,
)
from core.services.client.restriction import (
    lift_processing_restriction,
    restrict_processing,
)
from core.services.client.targets import (
    client_activity_targets_q,
    client_and_event_targets_q,
)

__all__ = [
    "CLIENT_WRITE_REVOKED_MESSAGE",
    "DOCUMENTS",
    "_build_export_meta",
    "_delete_event_attachments_for_client",
    "_delete_owned_attachments_for_client",
    "_delete_recent_visits",
    "_document_type_retention_overrides",
    "_event_ids_for_client",
    "_generalize_event_timestamps",
    "_gather_activities",
    "_gather_audit_trail",
    "_gather_cases",
    "_gather_client_fields",
    "_gather_deletion_requests",
    "_gather_entity_dynamic_data",
    "_gather_entity_orphan_data",
    "_gather_episodes",
    "_gather_event_history",
    "_gather_events",
    "_gather_legal_holds",
    "_gather_workitems",
    "_lock_client_event_rows",
    "_redact_activities",
    "_redact_case_deletion_requests",
    "_redact_case_goals",
    "_redact_cases_and_episodes",
    "_redact_client_deletion_request",
    "_redact_client_identity",
    "_redact_deletion_requests",
    "_redact_event_history",
    "_redact_legal_holds",
    "_redact_live_events",
    "_redact_merged_source_references",
    "_redact_rectification_requests",
    "_redact_retention_proposals",
    "_redact_workitems",
    "_revoke_offline_bundles",
    "_serialize_event",
    "_settings_hash",
    "anonymize_client",
    "anonymize_client_now",
    "anonymize_eligible_soft_deleted_clients",
    "approve_client_deletion",
    "approve_client_merge",
    "client_activity_targets_q",
    "client_and_event_targets_q",
    "create_client",
    "export_client_data",
    "export_client_data_pdf",
    "render_client_export_html",
    "get_document_list",
    "get_pending_deletion_request",
    "lift_processing_restriction",
    "merge_clients",
    "merge_requires_four_eyes",
    "pending_deletion_client_ids",
    "pending_merge_client_ids",
    "reject_client_deletion",
    "reject_client_merge",
    "package_state",
    "render_document",
    "create_or_get_client_deletion_request",
    "create_or_get_client_merge_request",
    "resolve_writable_client",
    "restrict_processing",
    "restore_client",
    "track_client_visit",
    "unmerge_client",
    "update_client",
]
