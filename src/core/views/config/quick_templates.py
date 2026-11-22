"""Facility-scoped quick template lists and authoring."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View

from core.constants import RATELIMIT_MUTATION
from core.forms.quick_templates import QuickTemplateForm, QuickTemplateTypeForm
from core.models import DocumentType, QuickTemplate
from core.services.config.quick_templates import (
    delete_quick_template,
    prefilled_field_count,
    save_quick_template,
)
from core.services.dynamic_protection import lock_dynamic_protection
from core.utils.ratelimit import ratelimit
from core.views.mixins import FacilityAdminRequiredMixin
from core.views.standard_table import StandardTableMixin

FORM_TEMPLATE = "core/config/quick_templates/form.html"
LIST_ROUTE = "core:config_quick_template_list"


def _facility_template(request, pk, *, lock=False):
    templates = (
        QuickTemplate.objects.for_facility(request.current_facility)
        .filter(document_type__facility=request.current_facility)
        .select_related("document_type")
    )
    if lock:
        templates = templates.select_for_update(of=("self",))
    return get_object_or_404(templates, pk=pk)


class ConfigQuickTemplateListView(FacilityAdminRequiredMixin, StandardTableMixin, View):
    table_kind = "quick_templates"
    search_fields = ["name", "document_type__name"]

    def get(self, request):
        templates = (
            QuickTemplate.objects.for_facility(request.current_facility)
            .filter(document_type__facility=request.current_facility)
            .select_related("document_type")
            .order_by("document_type__entity_type", "sort_order", "name", "pk")
        )
        type_filter = QuickTemplateTypeForm(request.GET, facility=request.current_facility, active_only=False)
        type_filter.fields["document_type"].required = False
        valid = type_filter.is_valid()
        selected = type_filter.cleaned_data.get("document_type") if valid else None
        if selected:
            templates = templates.filter(document_type=selected)
        elif not valid:
            templates = templates.none()
        active = request.GET.get("is_active", "")
        if active == "true":
            templates = templates.filter(is_active=True, document_type__is_active=True)
        elif active == "false":
            templates = templates.exclude(is_active=True, document_type__is_active=True)
        else:
            active = ""
        entity_type = request.GET.get("entity_type", "")
        if entity_type in DocumentType.EntityType.values:
            templates = templates.filter(document_type__entity_type=entity_type)
        else:
            entity_type = ""
        page = self.paginate(self.table_queryset(templates), request)
        for template in page:
            template.prefilled_count = prefilled_field_count(template)
        context = self.table_context(
            page,
            {"is_active": active, "entity_type": entity_type, "document_type": str(selected.pk) if selected else ""},
        )
        return render(
            request,
            "core/config/quick_templates/list.html",
            {**context, "page": page, "type_filter": type_filter, "selected_type": selected},
            status=200 if valid else 400,
        )


class ConfigQuickTemplateEditView(FacilityAdminRequiredMixin, View):
    def _template(self, request, pk, *, lock=False):
        return _facility_template(request, pk, lock=lock)

    def _render(self, request, form, *, template=None, status=200):
        return render(
            request,
            FORM_TEMPLATE,
            {"form": form, "template": template},
            status=status,
        )

    def _new_template(self, request, form):
        return QuickTemplate(facility=request.current_facility, document_type=form.cleaned_data["document_type"])

    def get(self, request, pk=None):
        if pk is None:
            type_form = QuickTemplateTypeForm(request.GET or None, facility=request.current_facility)
            if not type_form.is_valid():
                return self._render(request, type_form)
            template = self._new_template(request, type_form)
        else:
            template = self._template(request, pk)
        return self._render(request, QuickTemplateForm(instance=template), template=template)

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, pk=None):
        with transaction.atomic():
            lock_dynamic_protection(request.current_facility.pk)
            if pk is None:
                type_form = QuickTemplateTypeForm(request.POST, facility=request.current_facility)
                if not type_form.is_valid():
                    return self._render(request, type_form, status=400)
                template = self._new_template(request, type_form)
            else:
                template = self._template(request, pk, lock=True)
            form = QuickTemplateForm(request.POST, instance=template)
            if form.is_valid():
                try:
                    save_quick_template(request, form)
                except ValidationError as exc:
                    form.add_error(None, exc.messages)
                else:
                    messages.success(request, _("Die Schnellvorlage wurde gespeichert."))
                    return redirect(LIST_ROUTE)
        return self._render(request, form, template=template, status=400)


class ConfigQuickTemplateDeleteView(FacilityAdminRequiredMixin, View):
    """Delete a quick template after confirmation; it otherwise blocks deleting its type."""

    def get(self, request, pk):
        template = _facility_template(request, pk)
        return render(request, "core/config/quick_templates/confirm_delete.html", {"template": template})

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, pk):
        with transaction.atomic():
            lock_dynamic_protection(request.current_facility.pk)
            template = _facility_template(request, pk, lock=True)
            name = template.name
            delete_quick_template(request, template)
        messages.success(request, _("Die Schnellvorlage „%(name)s“ wurde gelöscht.") % {"name": name})
        return redirect(LIST_ROUTE)
