from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views.generic import TemplateView
from django_ratelimit.decorators import ratelimit

from core.constants import RATELIMIT_MUTATION
from core.reporting.presentation import (
    Presentation,
    bar_chart_fields,
    effective_columns,
    selectable_columns,
    stored_report_display,
)
from core.reporting.registry import describe_report_sources, get_backend
from core.services.config.report_display import (
    StaleReportDisplayError,
    report_columns_revision,
    report_display_layout,
    report_display_revision,
    save_report_columns,
    save_report_display,
)
from core.views.mixins import FacilityAdminRequiredMixin


class ConfigReportListView(FacilityAdminRequiredMixin, TemplateView):
    template_name = "core/config/reports/list.html"

    def get_context_data(self, **kwargs):
        facility = self.request.current_facility
        reports = {report["backend"].slug: report for report in describe_report_sources(facility)}
        layout = report_display_layout(facility, reports)
        return {
            **super().get_context_data(**kwargs),
            "reports": [{**reports[slug], "is_visible": visible} for slug, visible in layout.items()],
            "report_display_revision": report_display_revision(facility, layout),
        }


class ConfigReportReorderView(ConfigReportListView):
    http_method_names = ["post", "options"]

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request):
        try:
            save_report_display(
                request, request.POST.getlist("order"), request.POST.getlist("visible"), request.POST.get("revision")
            )
        except StaleReportDisplayError as exc:
            return self.render_to_response(self.get_context_data(report_display_error=str(exc)), status=409)
        except ValueError as exc:
            return self.render_to_response(self.get_context_data(report_display_error=str(exc)), status=400)
        messages.success(request, _("Berichtskarten gespeichert."))
        return redirect("core:config_report_list")


class ConfigReportDetailView(FacilityAdminRequiredMixin, TemplateView):
    template_name = "core/config/reports/detail.html"

    def get_context_data(self, **kwargs):
        try:
            backend = get_backend(kwargs["slug"])
        except KeyError as exc:
            raise Http404(_("Unbekanntes Berichts-Backend.")) from exc

        facility = self.request.current_facility
        (report,) = describe_report_sources(facility, backends=(backend,))
        available = {spec.key: spec for spec in selectable_columns(backend)}
        stored, presentation = stored_report_display(facility, backend)
        chart_fields = bar_chart_fields(backend, backend.get_field_specs())
        selected_presentation = Presentation.TABLE
        if presentation == Presentation.BAR and bar_chart_fields(backend, effective_columns(backend, stored)):
            selected_presentation = Presentation.BAR
        enabled = [key for key in stored if key in available] or list(available)
        order = [*enabled, *(key for key in available if key not in enabled)]
        if kwargs.get("show_submitted_columns"):
            submitted = self.request.POST.getlist("order")
            if len(submitted) == len(available) and set(submitted) == set(available):
                order = submitted
            enabled = self.request.POST.getlist("columns")
            selected_presentation = self.request.POST.get("presentation", selected_presentation)

        return {
            **super().get_context_data(**kwargs),
            "report": report,
            "report_columns": [available[key] for key in order],
            "report_selected_columns": enabled,
            "report_columns_revision": report_columns_revision(facility, backend, stored, presentation),
            "report_chart_fields": chart_fields,
            "report_presentation_choices": Presentation.choices,
            "report_selected_presentation": selected_presentation,
        }

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, slug):
        try:
            backend = get_backend(slug)
        except KeyError as exc:
            raise Http404(_("Unbekanntes Berichts-Backend.")) from exc

        try:
            save_report_columns(
                request,
                backend,
                request.POST.getlist("order"),
                request.POST.getlist("columns"),
                request.POST.get("revision"),
                presentation=request.POST.get("presentation"),
                reset=request.POST.get("operation") == "reset",
            )
        except StaleReportDisplayError as exc:
            context = self.get_context_data(slug=slug, report_columns_error=str(exc))
            return self.render_to_response(context, status=409)
        except ValueError as exc:
            context = self.get_context_data(slug=slug, report_columns_error=str(exc), show_submitted_columns=True)
            return self.render_to_response(context, status=400)

        if bar_chart_fields(backend, backend.get_field_specs()):
            messages.success(request, _("Berichtsdarstellung gespeichert."))
        else:
            messages.success(request, _("Berichtsspalten gespeichert."))
        return redirect("core:config_report_detail", slug=slug)
