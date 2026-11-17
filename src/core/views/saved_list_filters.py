"""Explicit, CSRF-protected personal-filter actions, usable without JavaScript."""

from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.cache import patch_cache_control
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views import View
from django.views.decorators.http import require_http_methods

from core.constants import RATELIMIT_MUTATION
from core.forms.saved_list_filters import SavedListFilterForm
from core.models import AuditLog
from core.services.audit import log_audit_event
from core.services.saved_list_filters import (
    SavedFilterConflictError,
    decode_definition,
    list_url,
    make_definition,
    mutate_saved_filter,
    personal_filters,
    read_saved_filter,
    resolve_list_filter_state,
    restore_definition,
    saved_filter_name,
    saved_filter_preview,
)
from core.utils.ratelimit import ratelimit
from core.views.mixins import AssistantOrAboveRequiredMixin


@method_decorator(
    [
        require_http_methods(["GET", "HEAD", "POST", "OPTIONS"]),
        ratelimit(
            key="user",
            rate=RATELIMIT_MUTATION,
            method="POST",
            block=True,
            group="core.views.saved_list_filters.SavedFilterView.post",
        ),
    ],
    name="dispatch",
)
class SavedFilterView(AssistantOrAboveRequiredMixin, View):
    mode = "manage"

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        patch_cache_control(response, private=True, no_store=True)
        return response

    def _context(self, request, list_kind, pk=None):
        facility, user = request.current_facility, request.user
        personal_filters(facility, user, list_kind)
        saved = read_saved_filter(facility, user, list_kind, pk) if pk else None
        current_filters = resolve_list_filter_state(list_kind, request.GET, facility, user)
        back_url = list_url(list_kind, current_filters)
        context = {
            "list_kind": list_kind,
            "mode": self.mode,
            "saved": saved,
            "saved_name": saved_filter_name(saved) if saved else "",
            "back_url": back_url,
            "back_link": {"url": back_url, "label": _("Zurück zur Liste")},
            "return_query": urlencode(current_filters, doseq=True),
            "valid": True,
        }
        if self.mode == "manage":
            context["saved_filters"] = [
                {"saved": item, "name": saved_filter_name(item)} for item in personal_filters(facility, user, list_kind)
            ]
            return context
        if self.mode in ("create", "edit"):
            try:
                context["definition"] = make_definition(list_kind, request.GET, facility, user)
                context["state"], context["valid"] = restore_definition(
                    context["definition"], list_kind, facility, user
                )
            except ValidationError as exc:
                context["error"] = exc.messages[0]
                context["valid"] = False
                context["state"] = {}
        elif saved:
            context["definition"] = decode_definition(saved)
            context["state"], context["valid"] = restore_definition(context["definition"], list_kind, facility, user)
        state = context.get("state", {})
        context["preview"] = saved_filter_preview(list_kind, state, facility, user)
        context["adjust_url"] = list_url(
            list_kind, state, saved=saved.pk if saved else None, revision=saved.revision if saved else None
        )
        context["form"] = SavedListFilterForm(
            initial={
                "name": context["saved_name"],
                "revision": request.GET.get("saved_revision", saved.revision if saved else None),
            }
        )
        return context

    def get(self, request, list_kind, pk=None):
        context = self._context(request, list_kind, pk)
        if self.mode == "load":
            if context["valid"]:
                return redirect(context["adjust_url"])
            return redirect("core:saved_filter_detail", list_kind=list_kind, pk=pk)
        return render(request, "core/saved_filters/page.html", context)

    @transaction.atomic
    def post(self, request, list_kind, pk=None):
        context = self._context(request, list_kind, pk)
        operation = request.POST.get("operation")
        allowed = {
            "create": ("create",),
            "edit": ("overwrite", "create"),
            "detail": ("rename", "copy", "delete", "adjust"),
        }[self.mode]
        if operation not in allowed:
            raise Http404
        saved = context["saved"]
        if operation == "adjust":
            # Deliberate removal is a preview only; the original is retained until Save.
            return redirect(
                list_url(
                    list_kind, {**context["state"], "adjust_saved": str(pk), "saved_revision": str(saved.revision)}
                )
            )
        form = SavedListFilterForm(request.POST)
        context["form"] = form
        if operation == "delete":
            form.fields["name"].required = False
        status = 200
        if form.is_valid():
            try:
                if operation in ("create", "overwrite") and not context["valid"]:
                    raise ValidationError(context.get("error", _("Dieser Filter muss angepasst werden.")))
                result = mutate_saved_filter(
                    request.current_facility,
                    request.user,
                    list_kind,
                    operation,
                    pk=pk,
                    revision=form.cleaned_data["revision"],
                    name=form.cleaned_data["name"],
                    definition=context.get("definition"),
                )
                log_audit_event(
                    request,
                    AuditLog.Action.SETTINGS_CHANGE,
                    target_type="saved_list_filter",
                    target_id=str(result.pk or pk),
                    detail={"list": list_kind, "operation": operation},
                )
                messages.success(request, _("Filter gelöscht.") if operation == "delete" else _("Filter gespeichert."))
                if operation == "delete":
                    return redirect(context["back_url"])
                if operation in ("rename", "copy"):
                    return redirect("core:saved_filter_detail", list_kind=list_kind, pk=result.pk)
                state, _valid = restore_definition(
                    decode_definition(result), list_kind, request.current_facility, request.user
                )
                return redirect(list_url(list_kind, state, saved=result.pk, revision=result.revision))
            except SavedFilterConflictError:
                context["conflict"] = True
                form.add_error(
                    None,
                    _(
                        "Dieser Filter wurde inzwischen geändert. "
                        "Laden Sie den aktuellen Stand, bevor Sie erneut speichern."
                    ),
                )
                status = 409
            except ValidationError as exc:
                form.add_error(None, exc)
                status = 400
        return render(request, "core/saved_filters/page.html", context, status=status)
