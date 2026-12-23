"""Views for audit log."""

import logging

from django.shortcuts import render
from django.views import View

from core.constants import AUDIT_PAGE_SIZE
from core.models import AuditLog
from core.services.account_labels import visible_account_q
from core.services.audit.filters import day_bounds
from core.services.scoping import get_scoped_object
from core.services.user_access import manageable_users
from core.utils.formatting import parse_date
from core.views.mixins import FacilityAdminRequiredMixin, HTMXPartialMixin
from core.views.standard_table import StandardTableMixin

logger = logging.getLogger(__name__)


class AuditLogListView(FacilityAdminRequiredMixin, StandardTableMixin, HTMXPartialMixin, View):
    """Audit log list for admins with filters and pagination.

    Refs #1164: Equality-Filter (action, user) und ``pagination_params``
    laufen ueber ``FilteredPaginatedListMixin``. Das Datums-Parsing
    (``date_from``/``date_to`` via ``parse_date``) bleibt bewusst custom
    und wird ueber ``extra_params`` an den Querystring-Rebuild gereicht.
    """

    template_name = "core/audit/list.html"
    partial_template_name = "core/audit/partials/table.html"
    page_size = AUDIT_PAGE_SIZE
    filter_fields = {"action": "action", "user": "user_id"}

    table_kind = "audit"
    search_fields = ["user__username", "target_type"]

    def get(self, request):
        facility = request.current_facility
        queryset = AuditLog.objects.for_facility(facility).select_related("user", "actor").order_by("-timestamp", "-pk")

        queryset = self.apply_filters(queryset, request)

        # Filter: date_from / date_to — custom (Datums-Parsing, Refs #1164).
        date_from_str = request.GET.get("date_from", "")
        date_from = parse_date(date_from_str)
        if date_from:
            start, _ = day_bounds(date_from)
            queryset = queryset.filter(timestamp__gte=start)

        date_to_str = request.GET.get("date_to", "")
        date_to = parse_date(date_to_str)
        if date_to:
            _, end = day_bounds(date_to)
            queryset = queryset.filter(timestamp__lt=end)

        page = self.paginate(self.table_queryset(queryset), request)

        # Users of the facility for dropdown
        facility_users = manageable_users(facility).order_by("last_name", "first_name", "username")

        filters = {
            "action": request.GET.get("action", ""),
            "user": request.GET.get("user", ""),
            "date_from": date_from_str if date_from else "",
            "date_to": date_to_str if date_to else "",
        }

        context = {
            "page_obj": page,
            "action_choices": AuditLog.Action.choices,
            "facility_users": facility_users,
            "filter_action": request.GET.get("action", ""),
            "filter_user": request.GET.get("user", ""),
            "filter_date_from": date_from_str,
            "filter_date_to": date_to_str,
            **self.table_context(page, filters),
        }

        return self.render_htmx_or_full(context)

    def apply_filters(self, queryset, request):
        queryset = super().apply_filters(queryset, request)
        if request.GET.get("user"):
            # A hidden account filters like an unknown one (Refs #3316).
            queryset = queryset.filter(visible_account_q("user__", request.current_facility))
        return queryset


class AuditLogDetailView(FacilityAdminRequiredMixin, View):
    """Detail view for a single audit log entry."""

    def get(self, request, pk):
        entry = get_scoped_object(AuditLog.objects.select_related("user", "actor"), request, pk=pk)
        return render(request, "core/audit/detail.html", {"entry": entry})
