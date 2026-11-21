"""Context for the shared chooser on create forms."""

from django.shortcuts import render

from core.services.dashboard.quick_templates import list_templates_for_user, template_form_defaults, template_url


def render_quick_template_form(request, template_name, context, entity_type, *, applied=None, case=None, status=200):
    preserve_input = request.method == "POST"
    client = context.get("client_id")
    if preserve_input:
        selected_client = getattr(context["form"], "cleaned_data", {}).get("client")
        client = getattr(selected_client, "pk", None)
    templates = list_templates_for_user(request.user, request.current_facility, entity_type=entity_type)
    return render(
        request,
        template_name,
        {
            **context,
            "applied_quick_template": applied,
            "quick_template_unavailable": not preserve_input and bool(request.GET.get("template")) and applied is None,
            "quick_template_preserve_input": preserve_input,
            "quick_template_links": [(item, template_url(item, client=client, case=case)) for item in templates],
        },
        status=status,
    )


def quick_template_initial(template):
    if template is None:
        return None
    return {**template_form_defaults(template), "document_type": template.document_type_id}
