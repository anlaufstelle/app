"""Role-specific entry point at / and its second address /start/."""

from __future__ import annotations

from itertools import groupby

from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views.generic import TemplateView

from core.constants import RATELIMIT_MUTATION
from core.services.dashboard import lead_dashboard_context
from core.services.dashboard.layout import dashboard_widgets
from core.services.dashboard.widgets import dashboard_widget_context
from core.services.review_counts import PendingReviewCounts
from core.services.system import can_filter_active_bans, get_active_bans
from core.services.zeitstrom_filters import ZEITSTROM_FILTER_KEYS
from core.utils.ratelimit import ratelimit
from core.views.zeitstrom import OperationalDashboardView, legacy_handover_redirect


class RoleDashboardView(LoginRequiredMixin, TemplateView):
    """Operational start page, lead work centre or redirect to the system area."""

    template_name = "core/dashboard/role_lead.html"

    def get(self, request, *args, **kwargs):
        user = request.user
        if user.is_super_admin:
            # F5: der Systembereich IST der Einstieg dieser Rolle. Nebenwirkung
            # (bewusst): /system/-Views tragen SystemAuditMixin, jede Landung
            # schreibt also einen SYSTEM_VIEW-Eintrag. Fachlich richtig — sie
            # betritt den Systembereich —, erhöht aber das Audit-Volumen.
            return redirect("core:system_dashboard")
        facility = request.current_facility
        if facility is None or facility.pk != user.facility_id:
            raise PermissionDenied
        if user.sees_operational_dashboard:
            return OperationalDashboardView.as_view()(request, *args, **kwargs)
        return super().get(request, *args, **kwargs)

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, *args, **kwargs):
        facility = request.current_facility
        if not request.user.sees_operational_dashboard or facility is None or facility.pk != request.user.facility_id:
            raise PermissionDenied
        return OperationalDashboardView.as_view()(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        facility = self.request.current_facility
        widgets = dashboard_widgets(user, facility)
        # Keep the storage status as a full-width row in the selected order.
        context["lead_widget_groups"] = [
            (is_storage, tuple(group)) for is_storage, group in groupby(widgets, key=lambda widget: widget == "storage")
        ]
        if {"deletion_requests", "retention", "statistics", "storage"}.intersection(widgets):
            pending = PendingReviewCounts.for_request(self.request, facility)
            context.update(lead_dashboard_context(user, facility, pending=pending))
        context.update(dashboard_widget_context(widgets, self.request))
        if facility is not None:
            context["active_bans"] = get_active_bans(facility, user=user)
            context["can_filter_active_bans"] = can_filter_active_bans(facility, user)
        return context


class HomeView(RoleDashboardView):
    """Home entry point and compatibility for saved, filtered Zeitstrom links."""

    def get_login_url(self):
        if getattr(settings, "DEMO_MODE", False):
            return reverse("demo_scenario_select")
        return super().get_login_url()

    def get_redirect_field_name(self):
        if not self.request.GET and not getattr(settings, "DEMO_MODE", False):
            return None
        return super().get_redirect_field_name()

    def get(self, request, *args, **kwargs):
        if request.user.is_assistant_or_above and any(key in request.GET for key in ZEITSTROM_FILTER_KEYS):
            # An old handover link goes straight to /handover/, not via /timeline/ (Refs #2791).
            return legacy_handover_redirect(request) or redirect(reverse("core:zeitstrom", query=request.GET))
        return super().get(request, *args, **kwargs)
