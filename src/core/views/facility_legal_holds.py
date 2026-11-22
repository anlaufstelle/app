"""Read-only legal hold register for the current facility."""

from collections import defaultdict

from django.core.exceptions import PermissionDenied
from django.db.models import Case, Q, Value, When
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views import View

from core.models import Client, Event, KnowledgeArticle, LegalHold
from core.services.case import cases_with_live_client
from core.services.knowledge_holds import ARTICLE_HOLD, article_holds
from core.services.workitem_visibility import readable_person_filter
from core.views.mixins import FacilityAdminRequiredMixin
from core.views.standard_table import StandardTableMixin

TARGET_TYPES = {
    ARTICLE_HOLD: _("Artikel"),
    "Client": _("Person"),
    "Case": _("Fall"),
    "Event": _("Ereignis"),
    "Activity": _("Aktivität"),
}
STATUSES = {
    "active": _("Aktiv"),
    "expired": _("Abgelaufen"),
    "dismissed": _("Aufgehoben"),
    "all": _("Alle"),
}


def attach_hold_target_links(holds, request):
    facility = request.current_facility
    ids_by_type = defaultdict(list)
    for hold in holds:
        ids_by_type[hold.target_type].append(hold.target_id)

    targets = {}
    for target_type, model, route in (
        ("Client", Client.objects.for_facility(facility).filter(is_active=True), "client_legal_hold"),
        ("Case", cases_with_live_client(), "case_legal_hold"),
        (
            "Event",
            Event.objects.visible_to(request.user).filter(readable_person_filter()).select_related("document_type"),
            "event_legal_hold",
        ),
    ):
        if ids_by_type[target_type]:
            targets[target_type] = {
                record.pk: (str(record), reverse(f"core:{route}", args=[record.pk]))
                for record in model.filter(facility=facility, is_deleted=False, pk__in=ids_by_type[target_type])
            }

    if ids_by_type[ARTICLE_HOLD]:
        articles = KnowledgeArticle.objects.for_facility(facility).filter(pk__in=ids_by_type[ARTICLE_HOLD])
        held_ids = set(
            article_holds(facility).filter(target_id__in=ids_by_type[ARTICLE_HOLD]).values_list("target_id", flat=True)
        )
        # The protected article view audits content access. Keep titles on that view.
        targets[ARTICLE_HOLD] = {}
        for article in articles.only("id", "deleted_at", "archived_at", "published_revision"):
            if article.pk in held_ids:
                route = "knowledge_hold"
            elif article.deleted_at:
                continue
            elif article.archived_at or article.published_revision_id:
                route = "knowledge_detail"
            else:
                route = "knowledge_edit"
            targets[ARTICLE_HOLD][article.pk] = (article.pk, reverse(f"core:{route}", args=[article.pk]))

    for hold in holds:
        hold.target_type_label = TARGET_TYPES.get(hold.target_type, hold.target_type)
        hold.target_label, hold.target_url = targets.get(hold.target_type, {}).get(hold.target_id, (hold.target_id, ""))


class FacilityLegalHoldListView(FacilityAdminRequiredMixin, StandardTableMixin, View):
    http_method_names = ["get", "head", "options"]

    table_kind = "facility_holds"
    search_fields = ["target_type", "created_by__username"]

    def get(self, request):
        facility = request.current_facility
        if facility is None:
            raise PermissionDenied
        today = timezone.localdate()
        target_type = request.GET.get("target_type", "")
        if target_type not in TARGET_TYPES:
            target_type = ""
        status = request.GET.get("status", "active")
        if status == "":
            status = "all"
        elif status not in STATUSES:
            status = "active"

        active = Q(dismissed_at__isnull=True) & ~Q(expires_at__lt=today)
        overdue = active & Q(review_on__lt=today)
        holds = LegalHold.objects.for_facility(facility).select_related("created_by")
        if target_type:
            holds = holds.filter(target_type=target_type)
        if status == "active":
            holds = holds.filter(active)
        elif status == "expired":
            holds = holds.filter(dismissed_at__isnull=True, expires_at__lt=today)
        elif status == "dismissed":
            holds = holds.filter(dismissed_at__isnull=False)

        holds = holds.annotate(overdue=Case(When(overdue, then=Value(True)), default=Value(False))).order_by(
            "-overdue", Case(When(overdue, then="review_on")), "-created_at", "pk"
        )
        page = self.paginate(self.table_queryset(holds), request)
        attach_hold_target_links(page.object_list, request)
        return render(
            request,
            "core/retention/facility_legal_holds.html",
            {
                "page": page,
                **self.table_context(
                    page, {"target_type": target_type, "status": "all" if request.GET.get("status") == "" else status}
                ),
                "target_types": TARGET_TYPES,
                "statuses": STATUSES,
                "selected_type": target_type,
                "selected_status": status,
            },
        )
