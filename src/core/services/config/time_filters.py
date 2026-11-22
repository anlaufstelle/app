"""Audited writes for facility time windows."""

from core.models import AuditLog
from core.services.audit import log_audit_event


def save_time_filter(request, window, changed_fields):
    """Save under the caller's configuration lock and audit the changed field names."""
    creating = window._state.adding
    if not creating and not changed_fields:
        return
    window.save(update_fields=None if creating else changed_fields)
    log_audit_event(
        request,
        AuditLog.Action.CONFIG_CREATE if creating else AuditLog.Action.CONFIG_UPDATE,
        target_obj=window,
        detail={"name": window.label, "changed_fields": changed_fields},
    )


def delete_time_filter(request, window):
    """Delete only the time window and record its identity."""
    target_id = str(window.pk)
    name = window.label
    window.delete()
    log_audit_event(
        request,
        AuditLog.Action.CONFIG_DELETE,
        target_type="TimeFilter",
        target_id=target_id,
        detail={"name": name},
    )
