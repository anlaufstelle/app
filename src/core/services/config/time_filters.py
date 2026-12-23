"""Audited writes for facility time windows."""

from django.utils.translation import gettext as _

from core.models import AuditLog, TimeFilter
from core.services.audit import log_audit_event
from core.services.config.delete_blockers import ConfigDeleteBlocked


def time_filter_delete_blockers(windows):
    """Tell for each of the queryset *windows* with handover notes why it has to stay, by primary key (Refs #3344).

    The notes name their shift and are kept until their retention period ends.
    """
    return {
        window.pk: _(
            "Das Zeitfenster „%(name)s“ lässt sich nicht löschen, weil Übergabenotizen dazu gespeichert sind. "
            "Deaktivieren Sie es stattdessen."
        )
        % {"name": window.label}
        for window in windows.filter(handover_notes__isnull=False).distinct()
    }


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
    """Delete only the time window, unless handover notes name it, and record its identity."""
    blockers = time_filter_delete_blockers(TimeFilter.objects.for_facility(window.facility_id).filter(pk=window.pk))
    if blockers:
        raise ConfigDeleteBlocked(list(blockers.values()))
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
