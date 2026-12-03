"""Config-CRUD-Views für FieldTemplate (M0 P5b, Refs #1056).

Dünne ``View``-CBVs mit Verwendungszählern in der Liste (Dokumentationstyp-
Zuordnungen + Anhänge), Löschschutz mit read-only vorberechneten Blockern und
einem Toggle für die Soft-Delete-Alternative „deaktivieren". Alle Mutationen
laufen über :mod:`core.services.config` (Audit im Service); jeder Objekt-Lookup
ist über ``get_object_or_404(..., facility=request.current_facility)``
mandantengescoped (IDOR → 404).
"""

import logging
from copy import deepcopy
from urllib.parse import urlencode
from uuid import UUID

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View

from core.constants import RATELIMIT_MUTATION
from core.forms.config import FieldTemplateForm
from core.models import FieldTemplate
from core.reporting.registry import describe_field_bindings, diagnose_field_bindings
from core.services import config as config_service
from core.services.compliance.sensitivity import field_protection
from core.services.config import ConfigDeleteBlocked
from core.services.config.copy_name import unique_copy_name
from core.services.dashboard import MIN_QUERY_LENGTH
from core.services.dynamic_protection import interactive_configuration_rewrite
from core.services.list_columns import list_column_context
from core.services.list_ordering import apply_list_ordering, preserve_ordering
from core.services.option_usage import option_slugs_in_use
from core.services.saved_list_filters import (
    list_url,
    preserve_saved_selection,
    resolve_list_filter_state,
    saved_filter_context,
    saved_filter_guard,
)
from core.services.security import RequireSudoModeMixin
from core.utils.ratelimit import ratelimit
from core.views.config._context import field_usage_context
from core.views.mixins import (
    FacilityAdminRequiredMixin,
    HTMXPartialMixin,
    PaginatedListMixin,
)

logger = logging.getLogger(__name__)

FORM_TEMPLATE = "core/config/field_templates/form.html"
SEARCH_SUGGESTION_LIMIT = 5


class ConfigFieldTemplateSearchView(FacilityAdminRequiredMixin, View):
    """HTMX partial: field-template suggestions for the header field of the administration hub.

    Refs #3188. Same threshold and rate limit as the global search dropdown;
    the footer always offers the filtered list and the global search.
    """

    @method_decorator(ratelimit(key="user", rate="30/m", method="GET", block=True))
    def get(self, request):
        q = request.GET.get("q", "").strip()
        too_short = bool(q) and len(q) < MIN_QUERY_LENGTH
        field_templates = []
        if q and not too_short:
            field_templates = list(
                FieldTemplate.objects.for_facility(request.current_facility)
                .matching_name_or_slug(q)
                .order_by("name", "pk")[:SEARCH_SUGGESTION_LIMIT]
            )
        return render(
            request,
            "core/config/field_templates/partials/search_results.html",
            {"field_templates": field_templates, "q": q, "too_short": too_short},
        )


class ConfigFieldTemplateListView(FacilityAdminRequiredMixin, PaginatedListMixin, HTMXPartialMixin, View):
    """Liste der Feldvorlagen mit Suche + Filter (Typ/aktiv) und Verwendungszählern."""

    template_name = "core/config/field_templates/list.html"
    partial_template_name = "core/config/field_templates/partials/table.html"

    def get(self, request):
        if response := saved_filter_guard(request, "field_templates", load_default=True):
            return response
        params = resolve_list_filter_state("field_templates", request.GET, request.current_facility, request.user)
        qs = FieldTemplate.objects.for_facility(request.current_facility)

        q = request.GET.get("q", "").strip()
        if q:
            params["q"] = q
            qs = qs.matching_name_or_slug(q)

        field_type = params.get("field_type", "")
        if field_type:
            qs = qs.filter(field_type=field_type)

        active = params.get("is_active", "")
        if active == "true":
            qs = qs.filter(is_active=True)
        elif active == "false":
            qs = qs.filter(is_active=False)

        # distinct=True je Aggregat verhindert die Join-Fanout-Multiplikation
        # bei zwei gleichzeitigen Count()-Annotationen.
        qs = (
            qs.annotate(
                doctype_count=Count("document_type_fields", distinct=True),
                attachment_count=Count("attachments", distinct=True),
            )
            .prefetch_related("document_type_fields__document_type")
            .order_by("name")
        )
        qs = apply_list_ordering(qs, request, "field_templates")
        field_templates = self.paginate(qs, request)
        for template in field_templates:
            template.protection = field_protection(None, template)
            template.protection_by_type = [
                {
                    "name": assignment.document_type.name,
                    "protection": field_protection(assignment.document_type, template),
                }
                for assignment in template.document_type_fields.all()
            ]

        request.list_ordering_params = preserve_ordering(request, preserve_saved_selection(request, params))
        chip_labels = {
            "q": _("Suche: %(query)s") % {"query": q},
            "field_type": dict(FieldTemplate.FieldType.choices).get(field_type),
            "is_active": _("Aktiv") if active == "true" else _("Inaktiv"),
        }
        active_filters = [
            {
                "key": key,
                "text": label,
                "remove_url": list_url(
                    "field_templates",
                    preserve_ordering(
                        request,
                        preserve_saved_selection(
                            request, {name: value for name, value in params.items() if name != key}
                        ),
                    ),
                ),
            }
            for key, label in chip_labels.items()
            if params.get(key)
        ]
        context = {
            "field_templates": field_templates,
            "active_filters": active_filters,
            **list_column_context(request, "field_templates", field_templates),
            **saved_filter_context(request, "field_templates", params),
            "q": q,
            "selected_field_type": field_type,
            "selected_active": active,
            "field_types": FieldTemplate.FieldType.choices,
            "pagination_params": urlencode(request.list_ordering_params),
            "filter_form_oob": self.is_htmx(),
        }
        return self.render_htmx_or_full(context)


class ConfigFieldTemplateCreateView(FacilityAdminRequiredMixin, RequireSudoModeMixin, View):
    """Neue Feldvorlage anlegen (Slug wird automatisch erzeugt)."""

    def get(self, request):
        facility = request.current_facility
        templates = FieldTemplate.objects.for_facility(facility)
        try:
            source_id = UUID(request.GET.get("from", ""))
        except ValueError:
            source = None
        else:
            source = templates.filter(pk=source_id).first()

        initial = {}
        if source is not None:
            initial = {
                field: getattr(source, field)
                for field in (
                    "field_type",
                    "min_value",
                    "max_value",
                    "stopwatch_enabled",
                    "is_required",
                    "is_encrypted",
                    "show_in_read_views",
                    "show_as_badge",
                    "is_searchable",
                    "is_filterable",
                    "sensitivity",
                    "default_value",
                    "help_text",
                )
            }
            initial["name"] = unique_copy_name(templates, source.name)
            initial["options_json"] = deepcopy(source.options_json)
        form = FieldTemplateForm(facility=facility, initial=initial)
        return render(request, FORM_TEMPLATE, {"form": form, "is_edit": False, "copy_source": source})

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request):
        form = FieldTemplateForm(request.POST, facility=request.current_facility)
        if form.is_valid():
            obj = config_service.save_field_template(request, form, creating=True, facility=request.current_facility)
            messages.success(request, _("Feldvorlage „%(name)s“ wurde angelegt.") % {"name": obj.name})
            return redirect("core:config_fieldtemplate_list")
        return render(request, FORM_TEMPLATE, {"form": form, "is_edit": False})


class ConfigFieldTemplateUpdateView(FacilityAdminRequiredMixin, RequireSudoModeMixin, View):
    """Feldvorlage bearbeiten (Slug read-only/unveränderbar)."""

    def get(self, request, pk):
        field_template = get_object_or_404(FieldTemplate, pk=pk, facility=request.current_facility)
        form = FieldTemplateForm(
            instance=field_template,
            facility=request.current_facility,
            used_option_slugs=option_slugs_in_use(field_template),
        )
        context = {
            "form": form,
            "field_template": field_template,
            "is_edit": True,
            **field_usage_context(field_template),
            # E2 (Refs #1848): OHNE entity_type-Filter — FieldTemplate hat kein
            # entity_type-Feld (facility-weit, M:N über DocumentTypeField), die
            # Ereignis-Einschränkung von DocumentType gilt hier nicht.
            # facility durchgereicht (Review-Befund): nur verfügbare Backends
            # dürfen genannt werden, sonst 404-Widerspruch zu Panel/Export.
            "field_bindings": describe_field_bindings(field_template, request.current_facility),
            "report_binding_warnings": diagnose_field_bindings(field_template, request.current_facility),
        }
        return render(request, FORM_TEMPLATE, context)

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, pk):
        field_template = get_object_or_404(FieldTemplate, pk=pk, facility=request.current_facility)
        form = FieldTemplateForm(
            request.POST,
            instance=field_template,
            facility=request.current_facility,
            used_option_slugs=option_slugs_in_use(field_template),
        )
        if form.is_valid():
            try:
                with interactive_configuration_rewrite():
                    config_service.save_field_template(request, form, creating=False, facility=request.current_facility)
            except ValidationError as error:
                if hasattr(error, "error_dict"):
                    for field_name, errors in error.error_dict.items():
                        form.add_error(field_name if field_name in form.fields else None, errors)
                else:
                    form.add_error(None, error)
            else:
                messages.success(
                    request, _("Feldvorlage „%(name)s“ wurde aktualisiert.") % {"name": field_template.name}
                )
                return redirect("core:config_fieldtemplate_list")
        context = {
            "form": form,
            "field_template": field_template,
            "is_edit": True,
            **field_usage_context(field_template),
            "field_bindings": describe_field_bindings(field_template, request.current_facility),
            "report_binding_warnings": diagnose_field_bindings(field_template, request.current_facility),
        }
        return render(request, FORM_TEMPLATE, context)


class ConfigFieldTemplateDeleteView(FacilityAdminRequiredMixin, RequireSudoModeMixin, View):
    """Löschen mit read-only Blocker-Vorschau; primär „stattdessen deaktivieren"."""

    def get(self, request, pk):
        field_template = get_object_or_404(FieldTemplate, pk=pk, facility=request.current_facility)
        blockers = config_service.field_template_delete_blockers(field_template)
        return render(
            request,
            "core/config/field_templates/confirm_delete.html",
            {
                "field_template": field_template,
                "blockers": blockers,
                **field_usage_context(field_template),
                # Refs #1737 (A): Papierkorb-Anteil der Blockade → Ausweg-Hinweis.
                "client_trashed_count": config_service.field_template_trashed_client_count(field_template),
                # Refs #1818: zweiter Papierkorb, zweiter Ausweg-Link.
                "case_trashed_count": config_service.field_template_trashed_case_count(field_template),
            },
        )

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, pk):
        field_template = get_object_or_404(FieldTemplate, pk=pk, facility=request.current_facility)
        name = field_template.name
        try:
            config_service.delete_field_template(request, field_template)
        except ConfigDeleteBlocked as exc:
            for reason in exc.reasons:
                messages.error(request, reason)
            return redirect("core:config_fieldtemplate_delete", pk=field_template.pk)
        messages.success(request, _("Feldvorlage „%(name)s“ wurde gelöscht.") % {"name": name})
        return redirect("core:config_fieldtemplate_list")


class ConfigFieldTemplateToggleActiveView(FacilityAdminRequiredMixin, RequireSudoModeMixin, View):
    """Confirm deactivation and apply the explicitly requested activation state."""

    def get(self, request, pk):
        field_template = get_object_or_404(FieldTemplate, pk=pk, facility=request.current_facility)
        usage = field_usage_context(field_template)
        # Without its source a condition is dropped and its target shows unconditionally (rule E5).
        is_condition_source = any(
            condition.depends_on_field.field_template_id == field_template.pk
            for condition in usage["field_usage_conditions"]
        )
        return render(
            request,
            "core/config/field_templates/confirm_change.html",
            {"field_template": field_template, "is_condition_source": is_condition_source, **usage},
        )

    def get_sudo_redirect_path(self, request):
        if request.method == "POST" and request.POST.get("active") == "1":
            return reverse("core:config_fieldtemplate_list")
        return super().get_sudo_redirect_path(request)

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, pk):
        field_template = get_object_or_404(FieldTemplate, pk=pk, facility=request.current_facility)
        active = request.POST.get("active")
        if active not in {"0", "1"}:
            return HttpResponseBadRequest(_("Ungültige Zielaktion."))
        new_state = active == "1"
        try:
            config_service.set_field_template_active(request, field_template, active=new_state)
        except ValidationError as error:
            for message in error.messages:
                messages.error(request, message)
            return redirect("core:config_fieldtemplate_list")
        if new_state:
            messages.success(request, _("Feldvorlage „%(name)s“ wurde aktiviert.") % {"name": field_template.name})
        else:
            messages.success(request, _("Feldvorlage „%(name)s“ wurde deaktiviert.") % {"name": field_template.name})
        return redirect("core:config_fieldtemplate_list")
