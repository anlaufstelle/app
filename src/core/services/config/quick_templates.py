"""Audited writes for quick templates."""

from core.models import AuditLog
from core.services.audit import log_audit_event
from core.services.dashboard.quick_templates import CORE_VALUES_KEY, filter_template_data


def save_quick_template(request, form):
    """Persist the validated form under the caller's configuration lock."""
    template = form.save(commit=False)
    creating = template._state.adding
    changed_fields = [name for name in form.Meta.fields if name in form.changed_data]
    if template.document_type_id != form.document_type.pk:
        template.document_type = form.document_type
        changed_fields.append("document_type")
    old_values = template.prefilled_data
    values = form.prefilled_data()
    if values != old_values:
        old = template.prefilled_data if isinstance(template.prefilled_data, dict) else {}
        # Field names only, never values. New values only come from the form's fields; a stored
        # prefill the form no longer offers (type switch, field removed or no longer allowed) is
        # dropped on save and therefore named as changed as well (#2843).
        changed_fields.extend(
            key for key in old.keys() | values.keys() if key != CORE_VALUES_KEY and old.get(key) != values.get(key)
        )
        old_core, core = old.get(CORE_VALUES_KEY, {}), values.get(CORE_VALUES_KEY, {})
        if not isinstance(old_core, dict):
            old_core = {}
        changed_fields.extend(key for key in old_core.keys() | core.keys() if old_core.get(key) != core.get(key))
        template.prefilled_data = values
    if creating:
        template.created_by = request.user
    if creating or values != old_values or changed_fields:
        template.save()
        action = AuditLog.Action.CONFIG_CREATE if creating else AuditLog.Action.CONFIG_UPDATE
        log_audit_event(
            request,
            action,
            target_obj=template,
            detail={"name": template.name, "changed_fields": sorted(set(changed_fields))},
        )
    return template


def prefilled_field_status(template):
    """Return the safe field count and whether any stored values are omitted."""
    values = filter_template_data(template.document_type, template.prefilled_data or {})
    stale = values != template.prefilled_data
    core_values = values.pop(CORE_VALUES_KEY, {})
    return len(values) + len(core_values), stale


def delete_quick_template(request, template):
    """Delete a template locked by the caller; the audit names it without its values."""
    target_id = str(template.pk)
    name = template.name
    template.delete()
    log_audit_event(
        request,
        AuditLog.Action.CONFIG_DELETE,
        target_type=template.__class__.__name__,
        target_id=target_id,
        detail={"name": name},
    )
