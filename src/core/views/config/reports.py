from django.http import Http404
from django.utils.translation import gettext as _
from django.views.generic import TemplateView

from core.reporting.registry import describe_report_sources, get_backend
from core.views.mixins import FacilityAdminRequiredMixin


class ConfigReportListView(FacilityAdminRequiredMixin, TemplateView):
    template_name = "core/config/reports/list.html"

    def get_context_data(self, **kwargs):
        return {**super().get_context_data(**kwargs), "reports": describe_report_sources(self.request.current_facility)}


class ConfigReportDetailView(FacilityAdminRequiredMixin, TemplateView):
    template_name = "core/config/reports/detail.html"

    def get_context_data(self, **kwargs):
        try:
            backend = get_backend(kwargs["slug"])
        except KeyError as exc:
            raise Http404(_("Unbekanntes Berichts-Backend.")) from exc
        (report,) = describe_report_sources(self.request.current_facility, backends=(backend,))
        return {**super().get_context_data(**kwargs), "report": report}
