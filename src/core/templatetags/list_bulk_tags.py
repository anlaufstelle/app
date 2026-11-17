"""Selection controls are offered only for the list's existing action rights."""

from django import template

from core.services.list_bulk_actions import bulk_actions

register = template.Library()


@register.simple_tag(takes_context=True)
def list_bulk_config(context, list_kind):
    request = context.get("request")
    if request is None or not request.user.is_authenticated or getattr(request, "current_facility", None) is None:
        return None
    actions = bulk_actions(request.user, list_kind)
    if not actions:
        return None
    return {
        "kind": list_kind,
        "actions": actions,
        "form_id": "bulk-" + list_kind + "-form",
        "return_to": request.get_full_path(),
    }
