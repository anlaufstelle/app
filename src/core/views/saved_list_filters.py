"""Explicit, CSRF-protected personal-filter actions, usable without JavaScript."""

from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.cache import patch_cache_control
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views import View
from django.views.decorators.http import require_http_methods

from core.constants import RATELIMIT_MUTATION
from core.forms.saved_list_filters import SavedListFilterForm
from core.models import AuditLog
from core.services.audit import log_audit_event
from core.services.extended_list_tables import list_facility
from core.services.list_ordering import resolve_ordering
from core.services.saved_list_filters import (
    DASHBOARD_PIN_ACTIONS,
    DASHBOARD_PINNABLE_KINDS,
    MissingConditionsError,
    SavedFilterConflictError,
    carried_params,
    check_definition,
    check_saved_definition,
    decode_definition,
    list_url,
    lost_columns,
    lost_saved_conditions,
    lost_saved_view_parts,
    lost_view_parts,
    make_definition,
    make_view_definition,
    merge_missing,
    missing_condition_names,
    mutate_saved_filter,
    personal_filters,
    read_saved_filter,
    repair_view_columns,
    repair_view_sort,
    resolve_list_filter_state,
    restore_definition,
    restore_saved_definition,
    saved_filter_guard,
    saved_filter_name,
    saved_filter_preview,
    with_query,
    without_conditions,
)
from core.utils.ratelimit import ratelimit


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
class SavedFilterView(LoginRequiredMixin, View):
    mode = "manage"

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        patch_cache_control(response, private=True, no_store=True)
        return response

    def _definition(self, request, list_kind, params, is_view):
        facility, user = list_facility(request, list_kind), request.user
        if not is_view:
            return make_definition(list_kind, params, facility, user)
        from core.services.list_columns import column_configuration

        config = column_configuration(request, list_kind, editor=True)
        return make_view_definition(
            list_kind,
            params,
            facility,
            user,
            config["column_keys"],
            linked_columns=config["linked_columns"],
            layout=config["layout"],
        )

    def _context(self, request, list_kind, pk=None, refused=None):
        """What the page shows; *refused* is the definition that became unusable while it was written."""
        facility, user = list_facility(request, list_kind), request.user
        personal_filters(facility, user, list_kind)
        saved = read_saved_filter(facility, user, list_kind, pk) if pk else None
        is_view = saved.is_view if saved else request.GET.get("definition_kind") == "view"
        lost = lost_saved_conditions(request, list_kind) if self.mode in ("create", "edit") else None
        if lost is None and refused and request.GET.get("saved"):
            loaded = read_saved_filter(facility, user, list_kind, request.GET["saved"])
            if not restore_saved_definition(loaded, list_kind, facility, user)[1]:
                # The loaded view lost none of its conditions, but a column.
                lost = {}
        lost_parts = []
        if lost is not None:
            query = request.GET.copy()
            if is_view and not refused:
                lost_parts = lost_saved_view_parts(request, list_kind)
            # From here on the loaded filter is one under repair, as after "adjust" on its page.
            query["adjust_saved"] = query.pop("saved")[-1]
            request.GET = query
        if is_view and refused:
            lost_parts = lost_columns(request, list_kind, refused)
        if is_view and (lost is not None or refused):
            sort = request.GET.get("sort")
            if sort and not resolve_ordering(facility, user, list_kind, sort):
                # The remaining view could not be saved with it.
                lost_parts.append(_("Sortierung"))
                query = request.GET.copy()
                del query["sort"]
                request.GET = query
        current_filters = resolve_list_filter_state(list_kind, request.GET, facility, user)
        current_params = dict(current_filters)
        if request.GET.get("sort"):
            current_params["sort"] = request.GET["sort"]
        for key in ("saved", "adjust_saved", "saved_revision"):
            if request.GET.get(key):
                current_params[key] = request.GET[key]
        carry = carried_params(request, list_kind)
        # Carried names only travel back to the list; a definition is built from the rest.
        definition_params = request.GET.copy()
        for key in carry:
            definition_params.pop(key)
        back_url = list_url(list_kind, current_params, carry=carry)
        context = {
            "list_kind": list_kind,
            "dashboard_pinning": list_kind in DASHBOARD_PINNABLE_KINDS,
            "mode": self.mode,
            "saved": saved,
            "is_view": is_view,
            "saved_name": saved_filter_name(saved) if saved else "",
            "back_url": back_url,
            "back_link": {"url": back_url, "label": _("Zurück zur Liste")},
            "return_query": urlencode({**current_params, **carry}, doseq=True),
            "carry_query": urlencode(carry, doseq=True),
            "valid": True,
            # Set when chosen conditions are gone: the form then sends the rest (#3354).
            "retry_query": None,
        }
        if self.mode == "manage":
            context["saved_filters"] = [
                {"saved": item, "name": saved_filter_name(item)} for item in personal_filters(facility, user, list_kind)
            ]
            return context
        if self.mode in ("create", "edit"):
            try:
                definition = self._definition(request, list_kind, definition_params, is_view)
                context["state"], context["valid"], missing = check_definition(definition, list_kind, facility, user)
                if missing or lost or lost_parts:
                    raise MissingConditionsError(list_kind, missing)
                context["definition"] = definition
            except MissingConditionsError as exc:
                missing = merge_missing(exc.missing, lost or {})
                context["error"] = MissingConditionsError(list_kind, missing, lost_parts).messages[0]
                context["valid"] = False
                context["lost_view_parts"] = lost_parts
                rest = without_conditions(definition_params, missing)
                context["state"] = resolve_list_filter_state(list_kind, rest, facility, user)
                try:
                    # Shown on the page only; the refused request stores nothing.
                    context["definition"] = self._definition(request, list_kind, rest, is_view)
                    context["retry_query"] = without_conditions(request.GET, missing).urlencode()
                except ValidationError as unusable:
                    # What is left cannot be saved either, so the page does not offer it.
                    context["error"] = f"{unusable.messages[0]} {context['error']}"
            except ValidationError as exc:
                context["error"] = exc.messages[0]
                if lost or lost_parts:
                    # The way back to the list leaves them out, so they are named here or never.
                    context["error"] += " " + MissingConditionsError(list_kind, lost or {}, lost_parts).messages[0]
                context["valid"] = False
                context["state"] = {}
        elif saved:
            context["definition"] = decode_definition(saved)
            context["state"], context["valid"], missing = check_saved_definition(saved, list_kind, facility, user)
            context["missing_conditions"] = missing_condition_names(list_kind, missing)
            if missing:
                lost_parts = lost_view_parts(saved, list_kind, facility, user)
                definition = context["definition"]
                if is_view and definition.get("sort") and not repair_view_sort(definition, list_kind, facility, user):
                    lost_parts.append(_("Sortierung"))
                context["lost_view_parts"] = ", ".join(lost_parts)
        state = context.get("state", {})
        context["preview"] = saved_filter_preview(list_kind, state, facility, user)
        definition = context.get("definition")
        restored = {**state, **({"sort": definition["sort"]} if context["valid"] and is_view else {})}
        if is_view:
            from core.services.list_columns import column_catalogue

            catalogue = column_catalogue(facility, user, list_kind)
            context["view_columns"] = [
                catalogue[key]["label"]
                for key in repair_view_columns(definition, list_kind, facility, user)
                if key in catalogue
            ]
            sort = (
                definition.get("sort", "")
                if context["valid"]
                else repair_view_sort(definition, list_kind, facility, user)
            )
            context["repair_sort"] = sort
            label = catalogue.get(sort.lstrip("-"), {}).get("label", "")
            context["view_sort"] = (
                (
                    _("%(column)s · %(direction)s")
                    % {"column": label, "direction": _("Absteigend") if sort.startswith("-") else _("Aufsteigend")}
                )
                if sort
                else ""
            )
        context["adjust_url"] = list_url(
            list_kind,
            restored,
            saved=saved.pk if saved else None,
            revision=saved.revision if saved else None,
            carry=carry,
        )
        if is_view and saved and self.mode == "detail" and context["valid"]:
            context["adjust_url"] = with_query(
                reverse("core:saved_filter_load", kwargs={"list_kind": list_kind, "pk": saved.pk}), carry
            )
        context["form"] = SavedListFilterForm(
            initial={
                "name": context["saved_name"],
                "revision": request.GET.get("saved_revision", saved.revision if saved else None),
            }
        )
        return context

    def get(self, request, list_kind, pk=None):
        if self.mode == "load":
            facility, user = list_facility(request, list_kind), request.user
            saved = read_saved_filter(facility, user, list_kind, pk)
            state, valid = restore_saved_definition(saved, list_kind, facility, user)
            if not valid:
                return redirect(
                    with_query(
                        reverse("core:saved_filter_detail", kwargs={"list_kind": list_kind, "pk": pk}),
                        carried_params(request, list_kind),
                    )
                )
            if saved.is_view:
                state["sort"] = decode_definition(saved)["sort"]
                drafts = request.session.get("list_view_columns", {})
                drafts.pop(list_kind, None)
                request.session["list_view_columns"] = drafts
            return redirect(
                list_url(
                    list_kind,
                    state,
                    saved=saved.pk,
                    revision=saved.revision,
                    carry=carried_params(request, list_kind),
                )
            )
        if self.mode in ("create", "edit") and (response := saved_filter_guard(request, list_kind, names_missing=True)):
            return response
        return render(request, "core/saved_filters/page.html", self._context(request, list_kind, pk))

    @transaction.atomic
    def post(self, request, list_kind, pk=None):
        if self.mode in ("create", "edit") and (response := saved_filter_guard(request, list_kind, names_missing=True)):
            return response
        context = self._context(request, list_kind, pk)
        carry = carried_params(request, list_kind)
        operation = request.POST.get("operation")
        allowed = {
            "create": ("create",),
            "edit": ("overwrite", "create"),
            "detail": (
                "rename",
                "copy",
                "delete",
                "adjust",
                "set_default",
                "unset_default",
                "set_pin",
                "unset_pin",
                *DASHBOARD_PIN_ACTIONS,
            ),
        }[self.mode]
        if operation not in allowed:
            raise Http404
        saved = context["saved"]
        if operation == "adjust":
            if saved.is_view:
                drafts = request.session.get("list_view_columns", {})
                drafts.pop(list_kind, None)
                request.session["list_view_columns"] = drafts
            # Deliberate removal is a preview only; the original is retained until Save.
            return redirect(
                list_url(
                    list_kind,
                    {
                        **context["state"],
                        **({"sort": context["repair_sort"]} if context.get("repair_sort") else {}),
                        "adjust_saved": str(pk),
                        "saved_revision": str(saved.revision),
                    },
                    carry=carry,
                )
            )
        form = SavedListFilterForm(request.POST)
        context["form"] = form
        if operation in ("delete", "set_default", "unset_default", "set_pin", "unset_pin", *DASHBOARD_PIN_ACTIONS):
            form.fields["name"].required = False
        status = 200
        if form.is_valid():
            try:
                if operation in ("create", "overwrite") and not context["valid"]:
                    raise ValidationError(context.get("error", _("Dieser Filter muss angepasst werden.")))
                result = mutate_saved_filter(
                    list_facility(request, list_kind),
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
                    facility=list_facility(request, list_kind),
                    detail={"list": list_kind, "operation": operation},
                )
                if operation in DASHBOARD_PIN_ACTIONS:
                    messages.success(
                        request,
                        _("Auf der Startseite angeheftet.")
                        if result.is_dashboard_pinned
                        else _("Von der Startseite gelöst."),
                    )
                    return redirect(request.get_full_path())
                if operation in ("set_default", "unset_default"):
                    message = (
                        _("Standardansicht festgelegt.")
                        if operation == "set_default"
                        else _("Standardansicht entfernt.")
                    )
                elif operation in ("set_pin", "unset_pin"):
                    message = _("Filter angeheftet.") if operation == "set_pin" else _("Anheftung gelöst.")
                elif context["is_view"]:
                    message = _("Ansicht gelöscht.") if operation == "delete" else _("Ansicht gespeichert.")
                else:
                    message = _("Filter gelöscht.") if operation == "delete" else _("Filter gespeichert.")
                messages.success(request, message)
                if operation == "delete":
                    if result.is_default:
                        return redirect(list_url(list_kind, carry=carry))
                    state = resolve_list_filter_state(
                        list_kind, request.GET, list_facility(request, list_kind), request.user
                    )
                    if request.GET.get("sort"):
                        state["sort"] = request.GET["sort"]
                    return redirect(list_url(list_kind, state, carry=carry))
                if operation in ("rename", "copy", "set_default", "unset_default", "set_pin", "unset_pin"):
                    return redirect(
                        with_query(
                            reverse("core:saved_filter_detail", kwargs={"list_kind": list_kind, "pk": result.pk}), carry
                        )
                    )
                state, _valid = restore_definition(
                    decode_definition(result), list_kind, list_facility(request, list_kind), request.user
                )
                definition = decode_definition(result)
                if result.is_view:
                    state["sort"] = definition["sort"]
                    drafts = request.session.get("list_view_columns", {})
                    drafts.pop(list_kind, None)
                    request.session["list_view_columns"] = drafts
                return redirect(list_url(list_kind, state, saved=result.pk, revision=result.revision, carry=carry))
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
                error = exc
                saving = operation in ("create", "overwrite") and context["valid"]
                if saving or isinstance(exc, MissingConditionsError):
                    # Gone since the check above: name all of it and offer the rest, as if it had failed there.
                    refused = context["definition"] if saving else None
                    context = {**self._context(request, list_kind, pk, refused), "form": form}
                    error = context.get("error") or exc
                form.add_error(None, error)
                status = 400
        return render(request, "core/saved_filters/page.html", context, status=status)
