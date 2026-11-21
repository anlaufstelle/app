"""Personal columns: explicit save/reset, with keyboard and no-JavaScript ordering."""

from urllib.parse import urlsplit, urlunsplit

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views import View

from core.constants import RATELIMIT_MUTATION
from core.forms.list_columns import ListColumnsForm
from core.models import AuditLog
from core.services.audit import log_audit_event
from core.services.list_columns import (
    CREATOR_ONLY_LISTS,
    DEFAULT_KEYS,
    IDENTIFIER_COLUMN,
    LIST_ROUTES,
    ColumnsConflictError,
    column_configuration,
    editorial_linked_columns,
    save_columns,
)
from core.services.saved_list_filters import SavedFilterConflictError, saved_filter_guard, set_view_columns
from core.utils.ratelimit import ratelimit
from core.views.mixins import AssistantOrAboveRequiredMixin


@method_decorator(
    ratelimit(
        key="user",
        rate=RATELIMIT_MUTATION,
        method="POST",
        block=True,
        group="core.views.list_columns.ListColumnsView.post",
    ),
    name="post",
)
class ListColumnsView(AssistantOrAboveRequiredMixin, View):
    def _context(self, request, list_kind, *, columns=None, form=None):
        config = column_configuration(request, list_kind, editor=True)
        catalogue = config["catalogue"]
        selected = columns if columns is not None else [item["key"] for item in config["columns"]]
        entry_key = None if list_kind in CREATOR_ONLY_LISTS else DEFAULT_KEYS[list_kind][0]
        selected = sorted((key for key in selected if key != IDENTIFIER_COLUMN), key=lambda key: key != entry_key)
        stored = config["preference"].columns if config["preference"] else []
        choose_links = list_kind == "knowledge"
        if form is None:
            form = ListColumnsForm(
                catalogue=catalogue,
                stored_columns=stored,
                choose_links=choose_links,
                initial={
                    "columns": selected,
                    "linked_columns": config["linked_columns"],
                    "preference_id": config["preference"].pk if config["preference"] else None,
                    "revision": config["revision"],
                },
            )
        query = request.POST.get("search", request.GET.get("q", "")).strip()
        search = query.casefold()
        groups = {}
        for key, item in catalogue.items():
            if key == IDENTIFIER_COLUMN or key in selected:
                continue
            matches = search in str(item["label"]).casefold() or search in str(item["group"]).casefold()
            groups.setdefault(item["group"], []).append({**item, "matches_query": matches})
        fallback = reverse("core:" + LIST_ROUTES[list_kind])
        back = request.GET.get("back", fallback + "?no_default=1")
        parsed = urlsplit(back)
        if parsed.netloc or parsed.scheme or parsed.path != fallback:
            back = fallback + "?no_default=1"
        elif not parsed.query:
            back = urlunsplit(parsed._replace(query="no_default=1"))
        return {
            "form": form,
            "list_kind": list_kind,
            "linked_columns": form["linked_columns"].value() if choose_links else [],
            "entry_key": entry_key,
            "selected": [catalogue.get(key, {"key": key, "label": _("Nicht verfügbar")}) for key in selected],
            "groups": groups.items(),
            "visible_groups": {
                group for group, items in groups.items() if any(item["matches_query"] for item in items)
            },
            "available_count": sum(item["matches_query"] for items in groups.values() for item in items),
            "catalogue_count_formats": [
                ngettext("%(n)s Angabe verfügbar.", "%(n)s Angaben verfügbar.", count) for count in (1, 2)
            ],
            "q": query,
            "back_url": back,
            "back_link": {"url": back, "label": _("Zurück zur Liste")},
            "draft_keys": selected,
            "revision": config["revision"],
            "active_view": config.get("active_view"),
            "editor_url": request.get_full_path(),
        }

    def get(self, request, list_kind):
        if list_kind not in CREATOR_ONLY_LISTS and (response := saved_filter_guard(request, list_kind)):
            return response
        return render(request, "core/list_columns/edit.html", self._context(request, list_kind))

    @transaction.atomic
    def post(self, request, list_kind):
        if list_kind not in CREATOR_ONLY_LISTS and (response := saved_filter_guard(request, list_kind)):
            return response
        config = column_configuration(request, list_kind, editor=True)
        stored = config["preference"].columns if config["preference"] else []
        choose_links = list_kind == "knowledge"
        form = ListColumnsForm(
            request.POST, catalogue=config["catalogue"], stored_columns=stored, choose_links=choose_links
        )
        columns = [item["key"] for item in config["columns"]]
        linked_columns = config["linked_columns"]
        entry_key = None if list_kind in CREATOR_ONLY_LISTS else DEFAULT_KEYS[list_kind][0]
        status = 200
        if form.is_valid():
            columns = [key for key in form.cleaned_data["columns"] if key != IDENTIFIER_COLUMN]
            operation = request.POST.get("operation", "")
            if choose_links and request.POST.get("linked_columns_present") == "1":
                linked_columns = editorial_linked_columns(columns, form.cleaned_data["linked_columns"])
            try:
                if operation in ("save", "reset") and config.get("active_view"):
                    set_view_columns(
                        request,
                        list_kind,
                        columns
                        if operation == "save"
                        else [key for key in DEFAULT_KEYS[list_kind] if key in config["catalogue"]],
                        form.cleaned_data["revision"],
                        linked_columns=linked_columns if operation == "save" else None,
                    )
                    messages.success(
                        request, _("Spalten übernommen. Speichern Sie die Änderungen an Ihrer benannten Ansicht.")
                    )
                    return redirect(self._context(request, list_kind)["back_url"])
                if operation in ("save", "reset"):
                    save_columns(
                        request.current_facility,
                        request.user,
                        list_kind,
                        columns,
                        preference_id=form.cleaned_data["preference_id"],
                        revision=form.cleaned_data["revision"],
                        reset=operation == "reset",
                        linked_columns=linked_columns
                        if choose_links and request.POST.get("linked_columns_present") == "1"
                        else None,
                    )
                    log_audit_event(
                        request,
                        AuditLog.Action.SETTINGS_CHANGE,
                        detail={"list": list_kind, "operation": "list_columns_" + operation, "count": len(columns)},
                    )
                    messages.success(
                        request,
                        _("Ansicht gespeichert.") if operation == "save" else _("Standardansicht wiederhergestellt."),
                    )
                    return redirect(self._context(request, list_kind)["back_url"])
                if operation.startswith("add:"):
                    # Each catalogue entry carries its own button; column keys contain colons themselves.
                    key = operation.removeprefix("add:")
                    if key == IDENTIFIER_COLUMN or key not in config["catalogue"]:
                        raise ValidationError(_("Ungültige Aktion."))
                    if key not in columns:
                        columns.append(key)
                elif ":" in operation:
                    direction, index = operation.split(":", 1)
                    if direction not in ("up", "down", "remove") or index not in map(str, range(len(columns))):
                        raise ValidationError(_("Ungültige Aktion."))
                    index = int(index)
                    if direction == "remove":
                        columns.pop(index)
                    elif direction == "up" and index > 0:
                        columns[index - 1], columns[index] = columns[index], columns[index - 1]
                    elif direction == "down" and index + 1 < len(columns):
                        columns[index + 1], columns[index] = columns[index], columns[index + 1]
                elif operation != "search":
                    raise ValidationError(_("Ungültige Aktion."))
            except (ColumnsConflictError, SavedFilterConflictError):
                form.add_error(None, _("Die Ansicht wurde inzwischen geändert. Laden Sie den aktuellen Stand erneut."))
                status = 409
            except ValidationError as exc:
                form.add_error(None, exc)
                status = 400
        else:
            status = 400
        if form.is_valid():
            columns.sort(key=lambda key: key != entry_key)
            form = ListColumnsForm(
                catalogue=config["catalogue"],
                stored_columns=stored,
                choose_links=choose_links,
                initial={
                    "columns": columns,
                    "linked_columns": linked_columns,
                    "preference_id": form.cleaned_data["preference_id"],
                    "revision": form.cleaned_data["revision"],
                },
            )
        context = self._context(request, list_kind, columns=columns, form=form)
        return render(request, "core/list_columns/edit.html", context, status=status)
