"""User profile page."""

import logging
from datetime import datetime, time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views.generic import TemplateView

from core.constants import RATELIMIT_MUTATION
from core.models import Case as CaseModel
from core.models import Event, RecentClientVisit, User, WorkItem
from core.services.case import cases_with_live_client
from core.services.workitem_visibility import readable_person_filter, workitems_for_read
from core.utils.ratelimit import ratelimit

logger = logging.getLogger(__name__)


class AccountProfileView(LoginRequiredMixin, TemplateView):
    """Profile page for the logged-in user with events and tasks.

    Jede:r authentifizierte Nutzer:in sieht das eigene Profil — inkl.
    super_admin (Refs #975). The widgets on facility records stay empty for that
    role, also when the account is assigned to a facility (Refs #3330).
    """

    template_name = "core/account/profile.html"

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, *args, **kwargs):
        value = request.POST.get("show_quick_exit_button")
        if value not in {"on", "off"}:
            return HttpResponseBadRequest()
        show_button = value == "on"
        if getattr(settings, "DEMO_MODE", False):
            request.session["show_quick_exit_button"] = show_button
        else:
            User.objects.filter(pk=request.user.pk).update(show_quick_exit_button=show_button)
        messages.success(request, _("Einstellungen wurden gespeichert."))
        return redirect("core:account_profile")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        # Tasks, contacts and persons are closed to system accounts; here they would
        # show without an entry in the read log.
        facility = None if user.is_super_admin else self.request.current_facility
        today = timezone.localdate()

        # Stats widget (from dashboard)
        start_dt = timezone.make_aware(datetime.combine(today, time.min))
        end_dt = timezone.make_aware(datetime.combine(today, time.max))
        context["stats"] = {
            "events_today": Event.objects.visible_to(user)
            .filter(readable_person_filter(facility))
            .filter(
                facility=facility,
                is_deleted=False,
                occurred_at__gte=start_dt,
                occurred_at__lte=end_dt,
            )
            .count(),
            # Refs #1818: derselbe Choke-Point wie Fallliste und Personenakte
            # (``cases_with_live_client``). Ohne ihn zaehlte die Kennzahl Faelle
            # im Papierkorb und die einer widerrufenen Person mit — Zahl und
            # Liste widersprechen sich dann ab dem ersten geloeschten Fall.
            "open_cases": cases_with_live_client().filter(facility=facility, status=CaseModel.Status.OPEN).count(),
            "my_open_tasks": workitems_for_read(facility)
            .filter(assigned_to=user, status__in=[WorkItem.Status.OPEN, WorkItem.Status.IN_PROGRESS])
            .count(),
            "total_open_tasks": workitems_for_read(facility)
            .filter(status__in=[WorkItem.Status.OPEN, WorkItem.Status.IN_PROGRESS])
            .count(),
        }

        # Recent clients widget (from dashboard)
        if "clients" in user.facility_features:
            context["recent_clients"] = (
                RecentClientVisit.objects.filter(
                    user=user, facility=facility, client__is_deleted=False, client__is_active=True
                )
                .select_related("client")
                .order_by("-is_favorite", "-visited_at", "-pk")[:8]
            )

        # Last 10 created events (read-only)
        context["recent_events"] = (
            Event.objects.visible_to(user)
            .filter(readable_person_filter(facility))
            .filter(created_by=user, is_deleted=False, facility=facility)
            .select_related("document_type", "client")
            .order_by("-occurred_at", "-pk")[:10]
        )

        # Open tasks (assigned to the user)
        context["open_workitems"] = (
            workitems_for_read(facility)
            .filter(assigned_to=user, status__in=[WorkItem.Status.OPEN, WorkItem.Status.IN_PROGRESS])
            .select_related("client")
            .order_by("-created_at", "-pk")[:10]
        )

        # Recently completed tasks
        context["done_workitems"] = (
            workitems_for_read(facility)
            .filter(assigned_to=user, status__in=[WorkItem.Status.DONE, WorkItem.Status.DISMISSED])
            .select_related("client")
            .order_by("-completed_at", "-pk")[:5]
        )

        return context
