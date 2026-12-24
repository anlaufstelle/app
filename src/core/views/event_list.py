"""Paginated contacts with role-visible timeline contents."""

from urllib.parse import urlencode

from django.http import JsonResponse
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View

from core.modules import module_enabled
from core.retention.legal_holds import active_hold_event_ids
from core.services.day_window import link_names_missing_shift, list_day_params, list_day_window
from core.services.events.list_filters import (
    event_list_active_filters,
    event_list_day_groups,
    event_list_exclusion_controls,
    event_list_options,
    event_list_page_contents,
    event_list_period_segments,
    event_list_queryset,
    event_list_url_params,
    resolve_event_list_filters,
    search_event_filter_cases,
    search_event_filter_clients,
)
from core.services.field_filters import field_filter_controls, filterable_fields
from core.services.list_columns import column_configuration, list_column_context
from core.services.list_ordering import apply_list_ordering, preserve_ordering, preserve_ordering_links
from core.services.list_periods import reversed_period_reasons
from core.services.saved_list_filters import (
    preserve_saved_filter_chips,
    preserve_saved_selection,
    saved_filter_context,
    saved_filter_guard,
)
from core.services.system.bans import can_filter_active_bans
from core.utils.ratelimit import ratelimit
from core.views.mixins import (
    AssistantOrAboveRequiredMixin,
    CasesRequiredMixin,
    ClientsRequiredMixin,
    HTMXPartialMixin,
    PaginatedListMixin,
    StaffRequiredMixin,
)
from core.views.utils import saved_list_snapshot


class EventListView(AssistantOrAboveRequiredMixin, PaginatedListMixin, HTMXPartialMixin, View):
    """Show the same content visibility as the Zeitstrom; no access audit."""

    template_name = "core/events/list.html"
    partial_template_name = "core/events/partials/table.html"

    @saved_list_snapshot
    def get(self, request):
        if response := saved_filter_guard(request, "events", load_default=True):
            return response
        facility = request.current_facility
        params = list_day_params(request.GET)
        column_config = column_configuration(request, "events")
        options = {key: list(values) for key, values in event_list_options(facility, request.user, params).items()}
        filters = resolve_event_list_filters(params, facility, request.user, options=options)
        document_type = next(
            (item for item in options["document_types"] if str(item.pk) == filters.get("doc_type")), None
        )
        fields = filterable_fields(document_type, request.user)
        queryset = event_list_queryset(facility, request.user, filters, options=options).select_related(None).only("id")
        queryset = apply_list_ordering(queryset, request, "events")
        request.list_ordering_params = preserve_ordering(
            request, preserve_saved_selection(request, event_list_url_params(filters))
        )
        events = self.paginate(queryset, request)
        if not column_config["customized"]:
            events.object_list = event_list_page_contents(facility, request.user, events.object_list)
        base_url = reverse("core:event_list")
        active_filters = preserve_saved_filter_chips(
            request, event_list_active_filters(filters, options, base_url=base_url, fields=fields)
        )
        preserve_ordering_links(request, active_filters)
        period_segments, period_extra = event_list_period_segments(filters, base_url=base_url)
        preserve_saved_filter_chips(request, [*period_segments, period_extra], url_key="url")
        preserve_ordering_links(request, [*period_segments, period_extra], url_key="url")
        return self.render_htmx_or_full(
            {
                **options,
                **list_column_context(request, "events", events, configuration=column_config),
                **saved_filter_context(request, "events", filters, configuration=column_config),
                "events": events,
                # Refs #3169: effective legal holds of the page, fixed number of queries.
                "active_legal_hold_event_ids": active_hold_event_ids(facility, events.object_list),
                "event_list_time_only": not request.list_sort,
                "day_groups": (
                    [{"events": events.object_list}]
                    if request.list_sort
                    else event_list_day_groups(queryset, events.object_list)
                )
                if not column_config["customized"]
                else [],
                "filters": filters,
                "empty_list_reasons": reversed_period_reasons(filters),
                "shift_missing": link_names_missing_shift(params, filters.get("time_filter")),
                "day_window": list_day_window("core:event_list", request.list_ordering_params, options["time_filters"]),
                "show_cases": request.user.is_staff_or_above and module_enabled(facility, "cases"),
                "selected_client": options["clients"][0] if filters.get("client") else None,
                "selected_case": options["cases"][0] if filters.get("case") else None,
                "pagination_params": urlencode(
                    preserve_ordering(request, preserve_saved_selection(request, event_list_url_params(filters))),
                    doseq=True,
                ),
                "selected_document_type": document_type,
                "field_controls": field_filter_controls(fields, filters),
                "fixed_exclusions": event_list_exclusion_controls(filters, options),
                "can_filter_active_bans": can_filter_active_bans(facility, request.user, document_type),
                "active_filters": active_filters,
                "active_filter_count": len(active_filters),
                "clear_filters_url": base_url + "?no_default=1",
                "period_segments": period_segments,
                "period_extra": period_extra,
                "filter_form_oob": self.is_htmx(),
                "result_count_oob": self.is_htmx(),
            }
        )


# Refs #3343: the person and case choices of the contacts filter are searched
# here instead of being rendered as complete option lists. Both endpoints
# return the same records the filter accepts, at most 30 per request; the rate
# limit mirrors the person autocomplete of the forms. A header says that there
# are more hits, without their number; the field then asks to refine the search.
def _choices_response(records, more, label):
    response = JsonResponse([{"id": str(item.pk), "label": getattr(item, label)} for item in records], safe=False)
    if more:
        response.headers["X-More-Results"] = "1"
    return response


class EventFilterClientSearchView(AssistantOrAboveRequiredMixin, ClientsRequiredMixin, View):
    """JSON search of the people selectable in the contacts filter."""

    @method_decorator(ratelimit(key="user", rate="30/m", method="GET", block=True))
    def get(self, request):
        people, more = search_event_filter_clients(request.current_facility, request.GET.get("q", "").strip())
        return _choices_response(people, more, "pseudonym")


class EventFilterCaseSearchView(StaffRequiredMixin, CasesRequiredMixin, View):
    """JSON search of the cases selectable in the contacts filter."""

    @method_decorator(ratelimit(key="user", rate="30/m", method="GET", block=True))
    def get(self, request):
        query = request.GET.get("q", "").strip()
        cases, more = search_event_filter_cases(request.current_facility, request.user, query)
        return _choices_response(cases, more, "title")
