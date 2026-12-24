"""Configuration package downloads for the facility administrator."""

import hashlib

import yaml
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import OperationalError
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import content_disposition_header
from django.utils.text import slugify
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views import View

from core.constants import RATELIMIT_MUTATION
from core.forms.packages import DocumentTypeCopyForm, PackageExportForm
from core.models import DocumentType, QuickTemplate
from core.packages.loader import PackageLoadError
from core.packages.schema import PackageValidationError, parse_package
from core.services.config.copy_name import unique_copy_name
from core.services.packages.apply import audit_package_export
from core.services.packages.copy import copy_document_type
from core.services.packages.export import export_package, package_to_yaml
from core.services.scoping import get_scoped_object
from core.services.security import RequireSudoModeMixin
from core.utils.deadlock import is_deadlock
from core.utils.ratelimit import ratelimit
from core.views.config.package_import import aborted_message
from core.views.mixins import FacilityAdminRequiredMixin


class PackageListView(FacilityAdminRequiredMixin, View):
    def get(self, request):
        return render(request, "core/config/packages/index.html")


class PackageExportView(FacilityAdminRequiredMixin, View):
    def _render(self, request, form):
        preset_count = (
            QuickTemplate.objects.for_facility(request.current_facility)
            .exclude(prefilled_data={})
            .exclude(document_type__entity_type="knowledge")
            .count()
        )
        return render(request, "core/config/packages/export.html", {"form": form, "preset_count": preset_count})

    def get(self, request):
        form = PackageExportForm(facility=request.current_facility)
        slug = request.GET.get("document_type")
        if slug and slug in dict(form.fields["document_types"].choices):
            form.initial.update(scope="selected", document_types=[slug])
        return self._render(request, form)

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request):
        facility = request.current_facility
        form = PackageExportForm(request.POST, facility=facility)
        if not form.is_valid():
            return self._render(request, form)

        values = form.cleaned_data
        selected = values["scope"] == "selected"
        try:
            data = export_package(
                facility,
                document_types=values["document_types"] if selected else None,
                field_templates=values["field_templates"] if selected else None,
                include_time_filters=values["include_time_filters"],
                include_quick_templates=values["include_quick_templates"],
                include_prefilled=values["include_prefilled"],
            )
            if not any(data[key] for key in ("document_types", "field_templates", "time_filters", "quick_templates")):
                form.add_error(None, _("Die Auswahl enthält keine Konfigurationsobjekte."))
                return self._render(request, form)
            content = package_to_yaml(data).encode("utf-8")
        except (PackageValidationError, yaml.YAMLError) as exc:
            form.add_error(None, str(exc))
            return self._render(request, form)

        audit_package_export(request, parse_package(data), sha256=hashlib.sha256(content).hexdigest())
        filename = f"{slugify(facility.name) or 'einrichtung'}-{timezone.localdate().isoformat()}.yaml"
        return HttpResponse(
            content,
            content_type="application/x-yaml; charset=utf-8",
            headers={
                "Content-Disposition": content_disposition_header(True, filename),
                "Cache-Control": "no-store",
            },
        )


class DocumentTypeCopyView(FacilityAdminRequiredMixin, RequireSudoModeMixin, View):
    def _source(self, request, pk):
        return get_scoped_object(
            DocumentType.objects.exclude(entity_type=DocumentType.EntityType.KNOWLEDGE),
            request,
            pk=pk,
        )

    def _render(self, request, source, form):
        return render(
            request,
            "core/config/packages/doctype_copy.html",
            {
                "source": source,
                "form": form,
                "back_link": {"url": reverse("core:config_doctype_detail", args=[source.pk]), "label": source.name},
            },
        )

    def get(self, request, pk):
        source = self._source(request, pk)
        kinds = DocumentType.objects.for_facility(request.current_facility)
        return self._render(
            request, source, DocumentTypeCopyForm(initial={"name": unique_copy_name(kinds, source.name)})
        )

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, pk):
        source = self._source(request, pk)
        form = DocumentTypeCopyForm(request.POST)
        if form.is_valid():
            try:
                copied = copy_document_type(request, source, **form.cleaned_data)
            except (ValidationError, PackageLoadError, PackageValidationError) as exc:
                form.add_error(None, exc if isinstance(exc, ValidationError) else str(exc))
            except OperationalError as exc:
                if not is_deadlock(exc):
                    raise
                form.add_error(None, aborted_message())
            else:
                count = copied.fields.count()
                messages.success(
                    request,
                    ngettext(
                        "Inaktive Kopie mit %(fields)s Feldzuordnung angelegt.",
                        "Inaktive Kopie mit %(fields)s Feldzuordnungen angelegt.",
                        count,
                    )
                    % {"fields": count},
                )
                return redirect("core:config_doctype_detail", pk=copied.pk)
        return self._render(request, source, form)
