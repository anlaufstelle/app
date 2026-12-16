"""Wire standalone lists into the existing list frame without changing their scope."""

from collections.abc import Mapping
from urllib.parse import urlencode

from django.db.models import Q
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods

from core.services.account_labels import account_name_relation, visible_account_q
from core.services.extended_list_tables import EXTENDED_LISTS, list_facility
from core.services.list_columns import CREATOR_COLUMN, LEGACY_CREATOR_LISTS, column_configuration, list_column_context
from core.services.list_ordering import apply_list_ordering, preserve_ordering
from core.services.saved_list_filters import (
    list_url,
    preserve_saved_selection,
    saved_filter_context,
    saved_filter_guard,
)
from core.views.mixins import FilteredPaginatedListMixin


@method_decorator(require_http_methods(["GET", "HEAD", "OPTIONS"]), name="dispatch")
class StandardTableMixin(FilteredPaginatedListMixin):
    table_kind: str
    table_search_paths: tuple[str, ...] = ()
    table_has_search = False
    # Request parameters a list does not evaluate itself but must hand on through
    # its paging, sorting, search and filter links. Empty for every list by default.
    table_carry_params: tuple[str, ...] = ()

    @cached_property
    def table_spec(self):
        return EXTENDED_LISTS[self.table_kind]

    @cached_property
    def table_configuration(self):
        return column_configuration(self.request, self.table_kind, editor=True)

    def dispatch(self, request, *args, **kwargs):
        if request.method in ("GET", "HEAD") and (
            response := saved_filter_guard(request, self.table_kind, load_default=True)
        ):
            return response
        return super().dispatch(request, *args, **kwargs)

    def is_htmx(self):
        # These controls select a complete frame, including its toolbar and result status.
        return self.request.headers.get("HX-Target") != "standard-table" and super().is_htmx()

    def table_queryset(self, queryset):
        term = self.get_search_term(self.request)
        if term and self.search_fields:
            condition = Q()
            for field in self.search_fields:
                match = Q(**{f"{field}__icontains": term})
                relation = account_name_relation(queryset.model, field)
                if relation and not self.table_spec.is_system:
                    # A hidden account's name finds nothing, as an unknown one (Refs #3316).
                    match &= visible_account_q(relation, self.request.current_facility)
                condition |= match
            queryset = queryset.filter(condition)
        return apply_list_ordering(queryset, self.request, self.table_kind)

    def table_row_page(self, rows):
        """Sort data already materialized by a scoped list service."""
        request = self.request
        term = self.get_search_term(request).casefold()
        if term:
            rows = [
                row
                for row in rows
                if any(term in str(_row_value(row, path) or "").casefold() for path in self.table_search_paths)
            ]
        value = request.GET.get("sort", "")
        key = value.removeprefix("-")
        column = self.table_configuration["catalogue"].get(key)
        request.list_sort = ""
        if column and column["order_by"]:
            request.list_sort = value
            request.list_sort_column = column
            resolved = [(_row_value(row, column["order_by"]), row) for row in rows]
            present = [(key, row) for key, row in resolved if key is not None]
            present.sort(
                key=lambda pair: pair[0].casefold() if isinstance(pair[0], str) else pair[0],
                reverse=value.startswith("-"),
            )
            rows = [row for _, row in present] + [row for key, row in resolved if key is None]
        return self.paginate(rows, request)

    def table_context(self, page, filters=()):
        request, kind = self.request, self.table_kind
        q = self.get_search_term(request)
        control_values = {key: value for key, value in dict(filters).items() if value and key != "q"}
        active = {**control_values, **({"q": q} if q else {})}
        params = preserve_ordering(request, preserve_saved_selection(request, active))
        # Carried after the saved-selection step and kept out of ``active``: they must
        # neither count as a filter nor make a saved view look changed.
        params = {**params, **{key: request.GET[key] for key in self.table_carry_params if request.GET.get(key)}}
        request.list_ordering_params = params
        controls = []
        chips = []
        for key, field in self.table_spec.filters.items():
            choices = (
                None
                if field.date
                else [(str(value), label) for value, label in field.options(list_facility(request, kind), request.user)]
            )
            selected = str(control_values.get(key, ""))
            controls.append(
                {
                    "key": key,
                    "label": field.label,
                    "choices": choices,
                    "date": field.date,
                    "selected": selected or field.default,
                    "required": bool(field.default),
                    "quick": key in self.table_configuration["layout"].get("quick_filters", []),
                }
            )
            if selected:
                label = dict(choices or ()).get(selected, selected)
                chips.append(self.table_chip(key, field.label, label, params))
        if q:
            chips.insert(0, self.table_chip("q", _("Suche"), q, params))
        hidden = {
            key: value for key, value in params.items() if key not in {"q", "sort", "client", *self.table_spec.filters}
        }
        extra_labels = getattr(self, "table_extra_filter_labels", {})
        for key, label in extra_labels.items():
            selected = control_values.get(key, "")
            if selected:
                chips.append(self.table_chip(key, label, selected, params))
            if key == "client":
                controls.append({"key": key, "label": label, "choices": None, "selected": selected})
        columns = list_column_context(request, kind, page, configuration=self.table_configuration)
        columns["list_columns"]["show_open"] = bool(self.table_spec.linkable_columns) and not any(
            column["linked"] and not self.table_spec.columns[column["base"]].value_optional
            for column in columns["list_columns"]["columns"]
        )
        legacy_creator = {}
        if kind in LEGACY_CREATOR_LISTS:
            editor_url = reverse("core:list_columns", kwargs={"list_kind": kind})
            legacy_creator = {
                "show_creator": any(column["key"] == CREATOR_COLUMN for column in columns["list_columns"]["columns"]),
                "creator_columns_url": editor_url + "?" + urlencode({"back": request.get_full_path()}),
            }
        return {
            **columns,
            **legacy_creator,
            **saved_filter_context(request, kind, active, configuration=self.table_configuration),
            "list_search_url": reverse(f"core:{self.table_spec.route}"),
            "standard_table_page": page,
            "standard_table_controls": controls,
            "standard_table_hidden": hidden,
            "standard_table_search": bool(self.search_fields or self.table_search_paths or self.table_has_search),
            "standard_table_search_params": [(key, value) for key, value in params.items() if key != "q"],
            "q": q,
            "active_filter_count": len(chips) - bool(q),
            "active_filters": chips,
            "pagination_params": urlencode(params, doseq=True),
        }

    def table_chip(self, key, label, value, params):
        remaining = {param: item for param, item in params.items() if param != key}
        return {
            "key": key,
            "label": _("%(filter)s: %(value)s") % {"filter": label, "value": value},
            "remove_url": list_url(self.table_kind, remaining),
        }


def _row_value(row, path):
    for field in path.split("."):
        row = row.get(field) if isinstance(row, Mapping) else getattr(row, field, None)
    return row
