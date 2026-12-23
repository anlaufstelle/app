from urllib.parse import urlencode

from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views import View
from django.views.decorators.vary import vary_on_headers

from core.retention.legal_holds import active_hold_activity_ids
from core.services.activity_list import activity_list
from core.services.dashboard.activity import activity_target_prefetch
from core.services.day_window import list_day_params, list_day_window
from core.services.events.feed import activity_person_label
from core.services.extended_list_tables import EXTENDED_LISTS
from core.services.list_columns import column_configuration, list_column_context
from core.services.list_ordering import apply_list_ordering, preserve_ordering
from core.services.list_periods import period_text
from core.services.saved_list_filters import (
    list_url,
    preserve_saved_selection,
    saved_filter_context,
    saved_filter_guard,
)
from core.views.mixins import AssistantOrAboveRequiredMixin, HTMXPartialMixin, PaginatedListMixin
from core.views.utils import saved_list_snapshot


@method_decorator(vary_on_headers("HX-Request", "HX-Target", "HX-History-Restore-Request"), name="get")
class ActivityListView(AssistantOrAboveRequiredMixin, PaginatedListMixin, HTMXPartialMixin, View):
    template_name = "core/activities/list.html"
    partial_template_name = "core/activities/partials/table.html"

    def is_htmx(self):
        return super().is_htmx() and self.request.headers.get("HX-Target") == "activity-results"

    @saved_list_snapshot
    def get(self, request):
        if response := saved_filter_guard(request, "activities", load_default=True):
            return response
        config = column_configuration(request, "activities")
        queryset, context = activity_list(request.current_facility, request.user, list_day_params(request.GET))
        queryset = queryset.select_related("actor", "target_type").prefetch_related(activity_target_prefetch())
        queryset = apply_list_ordering(queryset, request, "activities")
        page = self.paginate(queryset, request)
        params = context["filters"]
        if context["q"]:
            params = {**params, "q": context["q"]}
        for activity in page:
            activity.feed_person = activity_person_label(activity)
        page_params = preserve_ordering(request, preserve_saved_selection(request, params))
        request.list_ordering_params = page_params
        candidates = {
            "q": (_("Suche: %(query)s") % {"query": context["q"]}, ("q",)),
            "verb": (dict(context["verbs"]).get(params.get("verb")), ("verb",)),
            "object_type": (context["object_types"].get(params.get("object_type")), ("object_type",)),
        }
        if "date_from" in params or "date_to" in params:
            candidates["period"] = (
                _("Zeitraum: %(period)s") % {"period": period_text(params)},
                ("date_from", "date_to"),
            )
        if shift := context["selected_shift"]:
            candidates["time_filter"] = (_("Schicht: %(shift)s") % {"shift": shift.label}, ("time_filter",))
        active_filters = []
        for key, (label, drop) in candidates.items():
            if label and any(name in params for name in drop):
                remaining = {name: value for name, value in params.items() if name not in drop}
                active_filters.append(
                    {
                        "key": key,
                        "text": label,
                        "remove_url": list_url(
                            "activities", preserve_ordering(request, preserve_saved_selection(request, remaining))
                        ),
                    }
                )
        choices = {
            "verb": context["verbs"],
            "object_type": context["object_types"].items(),
            "time_filter": [(str(shift.pk), shift.label) for shift in context["shifts"]],
        }
        controls = [
            {
                "key": key,
                "label": option.label,
                "choices": choices.get(key),
                "date": option.date,
                "quick": key in config["layout"]["quick_filters"],
                "selected": params.get(key, ""),
            }
            for key, option in EXTENDED_LISTS["activities"].filters.items()
        ]
        columns = list_column_context(request, "activities", page, configuration=config)
        visible = {column["base"] for column in columns["list_columns"]["columns"]}
        saved = saved_filter_context(request, "activities", params, configuration=config)
        return self.render_htmx_or_full(
            {
                **context,
                **columns,
                **saved,
                "day_window": list_day_window("core:activity_list", page_params, context["shifts"]),
                "show_creator": "created_by" in visible,
                "creator_columns_url": reverse("core:list_columns", kwargs={"list_kind": "activities"})
                + "?"
                + urlencode({"back": request.get_full_path()}),
                "show_description": "description" in visible,
                "detail_colspan": len(visible) + 1,
                "activity_filter_controls": controls,
                "activity_search_params": [(key, value) for key, value in page_params.items() if key != "q"],
                "active_filters": active_filters,
                "active_filter_count": len(active_filters),
                "page": page,
                # Refs #3169: effective legal holds of the page, fixed number of queries.
                "active_legal_hold_activity_ids": active_hold_activity_ids(request.current_facility, page),
                "pagination_params": urlencode(page_params),
                "partial": self.is_htmx(),
            }
        )
