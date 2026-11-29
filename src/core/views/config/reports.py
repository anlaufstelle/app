from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views.generic import TemplateView
from django_ratelimit.decorators import ratelimit

from core.constants import RATELIMIT_MUTATION
from core.reporting.registry import describe_report_sources, get_backend
from core.services.config.report_display import (
    StaleReportDisplayError,
    report_display_layout,
    report_display_revision,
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
        (report,) = describe_report_sources(self.request.current_facility, backends=(backend,))
        return {**super().get_context_data(**kwargs), "report": report}
