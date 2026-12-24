"""WorkItem-Inbox und Detail (Refs #605).

Einzel-Aktionen (Create/Update/Status) liegen in
:file:`views/workitem_actions.py`, Bulk-Endpoints in
:file:`views/workitem_bulk.py`.
"""

import logging
from copy import copy
from urllib.parse import urlencode, urlsplit

from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponseBadRequest, QueryDict
from django.shortcuts import render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views import View

from core.retention.legal_holds import active_hold_workitem_ids, has_active_hold
from core.services.case import (
    DEFAULT_ASSIGNED_SCOPE,
    InvalidAssignedFilterError,
    build_inbox_sections,
    can_user_mutate_workitem,  # Übergangs-Reexport, Abbau nach #1891 (Refs #1837).
)
from core.services.list_bulk_actions import ASSIGN_NOBODY
from core.services.list_columns import column_configuration, list_column_context
from core.services.saved_list_filters import preserve_saved_selection, saved_filter_context, saved_filter_guard
from core.services.scoping import get_scoped_object
from core.services.workitem_visibility import workitems_for_read
from core.views.mixins import AssistantOrAboveRequiredMixin, HTMXPartialMixin, WorkItemsRequiredMixin

logger = logging.getLogger(__name__)

LIST_KIND = "workitems"


def workitem_card_context(request, configuration=None):
    if configuration is None:
        request = copy(request)
        current_url = request.headers.get("HX-Current-URL", "")
        request.GET = QueryDict()
        if url_has_allowed_host_and_scheme(current_url, allowed_hosts={request.get_host()}):
            current = urlsplit(current_url)
            if current.path == reverse("core:workitem_inbox"):
                request.GET = QueryDict(current.query)
        try:
            configuration = column_configuration(request, LIST_KIND, editor=True)
        except (Http404, ValidationError):
            # Status changes may finish after a saved view was removed or edited.
            request.GET = QueryDict()
            configuration = column_configuration(request, LIST_KIND, editor=True)
    selection = preserve_saved_selection(request, {})
    return {
        **list_column_context(request, LIST_KIND, [], configuration=configuration),
        "workitem_view_query": urlencode(selection) if selection.keys() & {"saved", "adjust_saved"} else "",
    }


class WorkItemInboxView(AssistantOrAboveRequiredMixin, WorkItemsRequiredMixin, HTMXPartialMixin, View):
    """Personal WorkItem inbox with filtering by type, priority, assignment and due date."""

    template_name = "core/workitems/inbox.html"
    partial_template_name = "core/workitems/partials/inbox_content.html"

    def get(self, request):
        if response := saved_filter_guard(request, LIST_KIND, load_default=True):
            return response
        try:
            context = build_inbox_sections(request.current_facility, request.user, request.GET)
        except InvalidAssignedFilterError:
            return HttpResponseBadRequest(_("Ungültiger Zuweisungsfilter"))
        filters = {
            key: context[f"selected_{key}"]
            for key in ("item_type", "priority", "due", "status")
            if context[f"selected_{key}"]
        }
        if context["selected_assigned_to"] != DEFAULT_ASSIGNED_SCOPE:
            filters["assigned_to"] = context["selected_assigned_to"] or "all"
        if context["show_done_full"]:
            filters["done_period"] = context["selected_done_period"]
        request.list_ordering_params = preserve_saved_selection(request, filters)
        configuration = column_configuration(request, LIST_KIND, editor=True)
        context.update(workitem_card_context(request, configuration))
        context.update(saved_filter_context(request, LIST_KIND, filters, configuration=configuration))
        context["saved_oob"] = self.is_htmx()
        context["assign_nobody"] = ASSIGN_NOBODY
        # Refs #3169: effective legal holds of the shown tasks, fixed number of queries.
        shown = ("open_items", "in_progress_items", "done_items_preview", "done_items_extra", "done_full_items")
        context["active_legal_hold_workitem_ids"] = active_hold_workitem_ids(
            request.current_facility, [item for key in shown for item in context.get(key) or ()]
        )
        return self.render_htmx_or_full(context)


class WorkItemDetailView(AssistantOrAboveRequiredMixin, WorkItemsRequiredMixin, View):
    """WorkItem detail view."""

    def get(self, request, pk):
        workitem = get_scoped_object(
            workitems_for_read(request.current_facility).select_related("client", "created_by", "assigned_to"),
            request,
            pk=pk,
        )
        # Edit-Button-Sichtbarkeit folgt derselben Policy wie WorkItemUpdateView
        # (StaffRequiredMixin + can_user_mutate_workitem). Refs #753.
        active_legal_hold = workitem.client_id is not None and has_active_hold(
            workitem.facility_id, "Client", workitem.client_id
        )
        can_edit = (
            not active_legal_hold
            and request.user.is_staff_or_above
            and can_user_mutate_workitem(request.user, workitem)
        )
        return render(
            request,
            "core/workitems/detail.html",
            {"workitem": workitem, "can_edit": can_edit, "active_legal_hold": active_legal_hold},
        )
