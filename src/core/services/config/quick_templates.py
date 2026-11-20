"""Audited writes for quick templates."""

from core.models import AuditLog
from core.services.audit import log_audit_event
from core.services.dashboard.quick_templates import CORE_VALUES_KEY


def save_quick_template(request, form):
    """Persist the validated form under the caller's configuration lock."""
    template = form.save(commit=False)
    creating = template._state.adding
    changed_fields = [name for name in form.Meta.fields if name in form.changed_data]
    old_values = template.prefilled_data
    values = form.prefilled_data()
    if values != old_values:
        old = template.prefilled_data if isinstance(template.prefilled_data, dict) else {}
        changed_fields.extend(
            key
            for key in old.keys() | values.keys()
            if f"value-{key}" in form.fields and old.get(key) != values.get(key)
        )
        old_core, core = old.get(CORE_VALUES_KEY, {}), values.get(CORE_VALUES_KEY, {})
        if not isinstance(old_core, dict):
            old_core = {}
        changed_fields.extend(
            key
            for key in old_core.keys() | core.keys()
            if f"core-{key}" in form.fields and old_core.get(key) != core.get(key)
        )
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
