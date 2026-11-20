from urllib.parse import urlencode

from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.vary import vary_on_headers

from core.nav import ZEITSTROM
from core.services.activity_list import activity_list
from core.services.dashboard.activity import activity_target_prefetch
from core.services.events.feed import activity_person_label
from core.views.mixins import AssistantOrAboveRequiredMixin, HTMXPartialMixin, PaginatedListMixin


@method_decorator(vary_on_headers("HX-Request", "HX-Target", "HX-History-Restore-Request"), name="dispatch")
class ActivityListView(AssistantOrAboveRequiredMixin, PaginatedListMixin, HTMXPartialMixin, View):
    template_name = "core/activities/list.html"
    partial_template_name = "core/activities/partials/table.html"

    def is_htmx(self):
        return super().is_htmx() and self.request.headers.get("HX-Target") == "activity-results"

    def get(self, request):
        queryset, context = activity_list(request.current_facility, request.user, request.GET)
        queryset = queryset.select_related("actor", "target_type").prefetch_related(activity_target_prefetch())
        page = self.paginate(queryset, request)
        params = context["filters"]
        if context["q"]:
            params = {**params, "q": context["q"]}
        for activity in page:
            activity.feed_person = activity_person_label(activity)
        context["back_link"] = {
            "url": reverse(ZEITSTROM.url_name, query={"type": "activities"}),
            "label": ZEITSTROM.label,
        }
        return self.render_htmx_or_full(
            {**context, "page": page, "pagination_params": urlencode(params), "partial": self.is_htmx()}
        )
