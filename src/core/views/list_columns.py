"""Personal columns: explicit save/reset, with keyboard and no-JavaScript ordering."""

from urllib.parse import urlsplit, urlunsplit

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.cache import patch_cache_control
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views import View
from django.views.decorators.http import require_http_methods

from core.constants import RATELIMIT_MUTATION
from core.forms.list_columns import ListColumnsForm
from core.models import AuditLog
from core.services.audit import log_audit_event
from core.services.extended_list_tables import EXTENDED_LISTS, list_facility, table_layout
from core.services.list_columns import (
    CREATOR_ONLY_LISTS,
    DEFAULT_KEYS,
    IDENTIFIER_COLUMN,
    LEGACY_CREATOR_LISTS,
    LIST_ROUTES,
    RECORD_LINK_LISTS,
    ColumnsConflictError,
    column_configuration,
    default_column_keys,
    editorial_linked_columns,
    hidden_budget_columns,
    record_link_layout,
    save_columns,
)
from core.services.saved_list_filters import (
    SavedFilterConflictError,
    personal_filters,
    restore_saved_definition,
    saved_filter_guard,
    saved_filter_name,
    set_view_columns,
)
from core.utils.ratelimit import ratelimit


@method_decorator(
    [
        require_http_methods(["GET", "HEAD", "OPTIONS", "POST"]),
        ratelimit(
            key="user",
            rate=RATELIMIT_MUTATION,
            method="POST",
            block=True,
            group="core.views.list_columns.ListColumnsView.post",
        ),
    ],
    name="dispatch",
)
class ListColumnsView(LoginRequiredMixin, View):
    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        patch_cache_control(response, private=True, no_store=True)
        return response

    def _form(self, request, list_kind, config, *args, initial=None):
        quick_choices = None
        pin_choices = None
        if list_kind in EXTENDED_LISTS:
            quick_choices = [(key, control.label) for key, control in EXTENDED_LISTS[list_kind].filters.items()]
            if not config["active_view"]:
                pins = personal_filters(list_facility(request, list_kind), request.user, list_kind).filter(
                    is_view=False
                )
                pin_choices = [
                    (str(pin.pk), saved_filter_name(pin))
                    for pin in pins
                    if restore_saved_definition(pin, list_kind, list_facility(request, list_kind), request.user)[1]
                ]
        hidden = hidden_budget_columns(list_kind, request.user)
        return ListColumnsForm(
            *args,
            catalogue=config["catalogue"],
            stored_columns=[
                key for key in (config["preference"].columns if config["preference"] else []) if key not in hidden
            ],
            quick_choices=quick_choices,
            pin_choices=pin_choices,
            choose_links=list_kind == "knowledge"
            or any(column.get("linkable") for column in config["catalogue"].values()),
            initial={**(config["layout"] or {}), **(initial or {})},
        )

    def _context(self, request, list_kind, *, columns=None, form=None):
        config = column_configuration(request, list_kind, editor=True)
        catalogue = config["catalogue"]
        selected = columns if columns is not None else [item["key"] for item in config["columns"]]
        entry_key = DEFAULT_KEYS["knowledge"][0] if list_kind == "knowledge" else None
        selected = sorted(
            (key for key in selected if list_kind != "knowledge" or key != IDENTIFIER_COLUMN),
            key=lambda key: key != entry_key,
        )
        choose_links = list_kind == "knowledge" or any(
            column.get("linkable") for column in config["catalogue"].values()
        )
        if form is None:
            form = self._form(
                request,
                list_kind,
                config,
                initial={
                    "columns": selected,
                    **({"linked_columns": config["linked_columns"]} if list_kind == "knowledge" else {}),
                    "preference_id": config["preference"].pk if config["preference"] else None,
                    "revision": config["revision"],
                },
            )
        if list_kind in EXTENDED_LISTS:
            widgets = {widget.data["value"]: widget for widget in form["quick_filters"]}
            catalogue = {
                key: {**item, "quick_filter": widgets.pop(item["base"], None)} for key, item in catalogue.items()
            }
            catalogue.update(
                {
                    f"filter:{key}": {
                        "key": f"filter:{key}",
                        "group": _("Filter"),
                        "label": EXTENDED_LISTS[list_kind].filters[key].label,
                        "filter_only": True,
                        "quick_filter": widget,
                    }
                    for key, widget in widgets.items()
                }
            )
        if "linked_columns" in form.fields:
            link_widgets = {widget.data["value"]: widget for widget in form["linked_columns"]}
            catalogue = {key: {**item, "link_option": link_widgets.get(key)} for key, item in catalogue.items()}
        if choose_links and list_kind != "knowledge" and "linked_columns" in form.fields:
            link_widgets = {widget.data["value"]: widget for widget in form["linked_columns"]}
            catalogue = {key: {**item, "link_option": link_widgets.get(key)} for key, item in catalogue.items()}
        query = request.POST.get("search", request.GET.get("q", "")).strip()
        search = query.casefold()
        groups = {}
        for key, item in catalogue.items():
            if (list_kind == "knowledge" and key == IDENTIFIER_COLUMN) or key in selected:
                continue
            matches = search in str(item["label"]).casefold() or search in str(item["group"]).casefold()
            groups.setdefault(item["group"], []).append({**item, "matches_query": matches})
        fallback = reverse("core:" + LIST_ROUTES[list_kind])
        back = request.GET.get("back", fallback + "?no_default=1")
        parsed = urlsplit(back)
        if parsed.netloc or parsed.scheme or parsed.path != fallback:
            back = fallback + "?no_default=1"
        else:
            back = urlunsplit(("", "", fallback, parsed.query or "no_default=1", parsed.fragment))
        return {
            "form": form,
            "list_kind": list_kind,
            "choose_links": "linked_columns" in form.fields,
            "linked_columns": form["linked_columns"].value() if "linked_columns" in form.fields else [],
            "entry_key": entry_key,
            "extended_list": list_kind in EXTENDED_LISTS,
            "system_list": list_kind in EXTENDED_LISTS and EXTENDED_LISTS[list_kind].is_system,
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
        choose_links = list_kind == "knowledge" or any(
            column.get("linkable") for column in config["catalogue"].values()
        )
        form = self._form(request, list_kind, config, request.POST)
        columns = [item["key"] for item in config["columns"]]
        linked_columns = config["linked_columns"]
        layout = None
        entry_key = DEFAULT_KEYS["knowledge"][0] if list_kind == "knowledge" else None
        status = 200
        if form.is_valid():
            columns = [
                key for key in form.cleaned_data["columns"] if list_kind != "knowledge" or key != IDENTIFIER_COLUMN
            ]
            operation = request.POST.get("operation", "")
            linked = (
                [key for key in form.cleaned_data.get("linked_columns", []) if key in columns]
                if request.POST.get("linked_columns_present") == "1"
                else (config["layout"] or {}).get("linked_columns")
            )
            if list_kind == "knowledge" and request.POST.get("linked_columns_present") == "1":
                linked_columns = editorial_linked_columns(columns, linked)
            if list_kind in EXTENDED_LISTS and request.POST.get("layout_present") == "1":
                layout = table_layout(list_kind, {**form.cleaned_data, "linked_columns": linked})
            if list_kind in RECORD_LINK_LISTS and request.POST.get("linked_columns_present") == "1":
                layout = record_link_layout({"linked_columns": linked})
            try:
                legacy_creator = list_kind in LEGACY_CREATOR_LISTS and layout is None
                if list_kind in EXTENDED_LISTS and operation == "save" and not columns and not legacy_creator:
                    raise ValidationError(_("Wählen Sie mindestens eine Spalte."))
                if operation in ("save", "reset") and config.get("active_view"):
                    set_view_columns(
                        request,
                        list_kind,
                        columns
                        if operation == "save"
                        else [key for key in default_column_keys(list_kind) if key in config["catalogue"]],
                        form.cleaned_data["revision"],
                        linked_columns=linked_columns if operation == "save" else None,
                        layout=(
                            table_layout(list_kind)
                            if operation == "reset" and list_kind in EXTENDED_LISTS
                            else record_link_layout()
                            if operation == "reset" and list_kind in RECORD_LINK_LISTS
                            else layout
                        ),
                    )
                    messages.success(
                        request, _("Spalten übernommen. Speichern Sie die Änderungen an Ihrer benannten Ansicht.")
                    )
                    return redirect(self._context(request, list_kind)["back_url"])
                if operation in ("save", "reset"):
                    save_columns(
                        list_facility(request, list_kind),
                        request.user,
                        list_kind,
                        columns,
                        preference_id=form.cleaned_data["preference_id"],
                        revision=form.cleaned_data["revision"],
                        reset=operation == "reset",
                        linked_columns=linked_columns
                        if choose_links and request.POST.get("linked_columns_present") == "1"
                        else None,
                        layout=layout,
                    )
                    log_audit_event(
                        request,
                        AuditLog.Action.SETTINGS_CHANGE,
                        facility=list_facility(request, list_kind),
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
                    if (list_kind == "knowledge" and key == IDENTIFIER_COLUMN) or key not in config["catalogue"]:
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
            form = self._form(
                request,
                list_kind,
                config,
                initial={
                    "columns": columns,
                    **(layout or {}),
                    **({"linked_columns": linked_columns} if list_kind == "knowledge" else {}),
                    "preference_id": form.cleaned_data["preference_id"],
                    "revision": form.cleaned_data["revision"],
                },
            )
        context = self._context(request, list_kind, columns=columns, form=form)
        return render(request, "core/list_columns/edit.html", context, status=status)
