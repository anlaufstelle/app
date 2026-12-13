"""Look up retained personal records for data-subject requests."""

from urllib.parse import urlencode

from django.shortcuts import render
from django.utils.translation import gettext as _
from django.views import View

from core.models import AuditLog, Client
from core.retention.legal_holds import active_hold_client_ids, client_has_active_hold, legal_hold_entry_visible
from core.services.audit import log_audit_event
from core.services.dashboard.search import MIN_QUERY_LENGTH
from core.services.scoping import get_scoped_object
from core.views.mixins import LeadOrAdminRequiredMixin, PaginatedListMixin
from core.views.utils import object_back_link


def _retained_clients(facility):
    return Client.objects.for_facility(facility).filter(anonymized_at__isnull=True)


class PrivacyClientsView(LeadOrAdminRequiredMixin, PaginatedListMixin, View):
    def get(self, request):
        query = request.GET.get("q", "").strip()[:200]
        results = _retained_clients(request.current_facility).none()
        if len(query) >= MIN_QUERY_LENGTH:
            results = (
                _retained_clients(request.current_facility).filter(pseudonym__ilike=query).order_by("pseudonym", "pk")
            )
        page = self.paginate(results, request)
        return render(
            request,
            "core/hubs/privacy_clients.html",
            {
                "q": query,
                "page": page,
                "pagination_params": urlencode({"q": query}),
                # Refs #3169: effective holds of the page, fixed number of queries.
                "active_legal_hold_client_ids": active_hold_client_ids(request.current_facility, page),
            },
        )


class PrivacyClientDetailView(LeadOrAdminRequiredMixin, View):
    def get(self, request, pk):
        person = get_scoped_object(_retained_clients(request.current_facility), request, pk=pk)
        if person.contact_stage == Client.ContactStage.QUALIFIED:
            log_audit_event(request, AuditLog.Action.VIEW_QUALIFIED, target_obj=person)
        return render(
            request,
            "core/hubs/privacy_client_detail.html",
            {
                "client": person,
                "back_link": object_back_link("core:privacy_clients", _("Betroffenenrechte")),
                "restriction_reasons": Client.RestrictionReason.choices,
                "active_legal_hold": client_has_active_hold(person),
                "show_legal_hold_entry": legal_hold_entry_visible(
                    request.user, request.current_facility, "Client", person.pk
                ),
            },
        )
