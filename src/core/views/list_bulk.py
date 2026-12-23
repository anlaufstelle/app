"""POST-only preview and execution of bounded list selections."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View

from core.constants import RATELIMIT_BULK_ACTION
from core.forms.list_bulk import ListBulkActionForm, ListBulkConfirmForm
from core.services.list_bulk_actions import (
    LIST_ROUTES,
    bulk_actions,
    perform_bulk_action,
    prepare_bulk_action,
    review_bulk_action,
)
from core.utils.ratelimit import ratelimit
from core.views.mixins import AssistantOrAboveRequiredMixin


@method_decorator(ratelimit(key="user", rate=RATELIMIT_BULK_ACTION, method="POST", block=True), name="post")
class ListBulkReviewView(AssistantOrAboveRequiredMixin, View):
    def post(self, request, list_kind):
        if list_kind in {"clients", "cases"} and list_kind not in request.user.facility_features:
            raise Http404
        actions = bulk_actions(request.user, list_kind)
        if not actions:
            raise PermissionDenied
        form = ListBulkActionForm(request.POST, actions=actions)
        if form.is_valid():
            try:
                prepared = prepare_bulk_action(
                    request,
                    list_kind,
                    form.cleaned_data["action"],
                    request.POST.getlist("selected"),
                    return_to=request.POST.get("return_to", ""),
                )
            except ValidationError as error:
                form.add_error(None, error)
            else:
                confirm = ListBulkConfirmForm(
                    facility=request.current_facility,
                    initial={"token": prepared["token"]},
                    needs_reason=prepared["needs_reason"],
                    needs_assignee=prepared["needs_assignee"],
                )
                return render(request, "core/list_bulk/review.html", {"bulk": prepared, "form": confirm})
        return render(
            request,
            "core/list_bulk/error.html",
            {"form": form, "return_to": reverse("core:" + LIST_ROUTES[list_kind])},
            status=400,
        )


@method_decorator(ratelimit(key="user", rate=RATELIMIT_BULK_ACTION, method="POST", block=True), name="post")
class ListBulkExecuteView(AssistantOrAboveRequiredMixin, View):
    def post(self, request, list_kind):
        if list_kind in {"clients", "cases"} and list_kind not in request.user.facility_features:
            raise Http404
        try:
            prepared = review_bulk_action(request, request.POST.get("token", ""))
        except ValidationError as error:
            return render(
                request,
                "core/list_bulk/error.html",
                {"errors": error.messages, "return_to": reverse("core:" + LIST_ROUTES.get(list_kind, "home"))},
                status=400,
            )
        if prepared["list_kind"] != list_kind:
            raise PermissionDenied
        form = ListBulkConfirmForm(
            request.POST,
            facility=request.current_facility,
            needs_reason=prepared["needs_reason"],
            needs_assignee=prepared["needs_assignee"],
        )
        if form.is_valid():
            assignee = form.cleaned_data.get("assignee", "")
            try:
                rows = perform_bulk_action(
                    request,
                    form.cleaned_data["token"],
                    reason=form.cleaned_data.get("reason", ""),
                    assignee_id=str(getattr(assignee, "pk", assignee)),
                )
            except ValidationError as error:
                form.add_error(None, error)
            else:
                return render(
                    request,
                    "core/list_bulk/result.html",
                    {
                        "bulk": prepared,
                        "rows": rows,
                        "done_count": sum(row["status"] == "done" for row in rows),
                        "skipped_count": sum(row["status"] == "skipped" for row in rows),
                        "error_count": sum(row["status"] == "error" for row in rows),
                    },
                )
        return render(request, "core/list_bulk/review.html", {"bulk": prepared, "form": form})
