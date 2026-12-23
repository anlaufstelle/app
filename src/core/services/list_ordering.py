"""Allowlisted SQL ordering over the complete, authorized list queryset."""

from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from django.core.exceptions import ValidationError
from django.db.models import Case, CharField, F, Func, Q, Value, When
from django.db.models.functions import Coalesce, Collate, Concat, NullIf, Trim
from django.db.models.lookups import Exact
from django.http import QueryDict
from django.utils.translation import gettext as _

from core.constants import PERSON_LIST_COLLATION
from core.models import AuditLog, DocumentTypeField
from core.services.account_labels import visible_account_q
from core.services.audit import log_audit_after_read
from core.services.compliance.sensitivity import allowed_sensitivities_for_user
from core.services.dynamic_data import option_label_map
from core.services.events.feed import last_contact_time
from core.services.extended_list_tables import EXTENDED_LISTS, list_facility
from core.services.field_filters import _TypedFieldValue
from core.services.json_keys import ObjectKey, ObjectKeyText
from core.services.list_columns import (
    BASE_FIELDS,
    DEFAULT_KEYS,
    ENTITY,
    IDENTIFIER_COLUMN,
    RECORD_LINK_LISTS,
    _sources,
    column_catalogue,
)

SCALAR_TYPES = {"text", "textarea", "number", "date", "boolean", "select"}
BASE_LOOKUPS = {
    "id": "id",
    "pseudonym": "pseudonym",
    "stage": "contact_stage",
    "age": "age_cluster",
    "created_at": "created_at",
    "occurred_at": "occurred_at",
    "title": "title",
    "status": "status",
    "is_anonymous": "is_anonymous",
    "name": "name",
    "slug": "slug",
    "field_type": "field_type",
    "sensitivity": "sensitivity",
    "is_active": "is_active",
    "show_in_read_views": "show_in_read_views",
    "is_searchable": "is_searchable",
    "is_filterable": "is_filterable",
    "document_type": "document_type__name",
    "created_by": "created_by__username",
    "lead_user": "lead_user__username",
}
KNOWLEDGE_BASE_LOOKUPS = {
    "title": "editorial_title",
    "category": "editorial_category",
    "status": "editorial_status",
    "updated_at": "editorial_updated_at",
}
LOCAL_CLIENT_SORT_KEYS = tuple(DEFAULT_KEYS["clients"])


def sortable(column):
    if "order_by" in column:
        return bool(column["order_by"])
    if column.get("kind") == "field":
        field = column["field"]
        return not field.is_encrypted and field.field_type in SCALAR_TYPES
    if column.get("kind") == "base" and column.get("entity") == "knowledge" and column["base"] == "id":
        # The editorial list hides the ID, so it must not be offered or accepted as a sort.
        return False
    return column.get("kind") == "base" and (
        column["base"] in BASE_LOOKUPS
        or column["base"] == "last_contact"
        or column.get("entity") == "knowledge"
        and column["base"] in KNOWLEDGE_BASE_LOOKUPS
    )


def resolve_ordering(facility, user, kind, value, *, strict=False):
    """Return a canonical sort token; an empty token means the existing default."""
    if value == "":
        return ""
    return catalogue_ordering(column_catalogue(facility, user, kind), value, strict=strict)


def catalogue_ordering(catalogue, value, *, strict=False):
    if value == "":
        return ""
    column = catalogue.get(value.removeprefix("-")) if isinstance(value, str) else None
    if column is not None and sortable(column):
        return value
    if strict:
        raise ValidationError(_("Diese Sortierung ist nicht verfügbar."))
    return ""


def _scalar_value(field, source="data_json"):
    if field.field_type in ("number", "date"):
        return _TypedFieldValue(field.slug, field.field_type, source)
    expected = "boolean" if field.field_type == "boolean" else "string"
    text_value = NullIf(ObjectKeyText(field.slug, source), Value(""))
    if field.field_type == "select":
        text_value = Case(
            *[
                When(Exact(ObjectKeyText(field.slug, source), Value(slug)), then=Value(str(label)))
                for slug, label in option_label_map(field.options_json).items()
            ],
            default=text_value,
            output_field=CharField(),
        )
    return Case(
        When(
            Exact(
                Func(ObjectKey(field.slug, source), function="jsonb_typeof", output_field=CharField()),
                Value(expected),
            ),
            then=text_value,
        ),
        output_field=CharField(),
    )


def _base_value(model, key, prefix=""):
    lookup = BASE_LOOKUPS[key]
    expression = F(prefix + lookup)
    if "__" not in lookup:
        field = model._meta.get_field(lookup)
        choices = dict(field.flatchoices)
        if key == "sensitivity":
            choices[""] = _("wie Typ")
        if choices:
            return Case(
                *[When(**{prefix + lookup: value}, then=Value(str(label))) for value, label in choices.items()],
                default=NullIf(expression, Value("")),
                output_field=CharField(),
            )
        if field.blank and field.get_internal_type() in ("CharField", "TextField", "SlugField"):
            return NullIf(expression, Value(""))
    return expression


def _field_condition(facility, user, column, prefix):
    field = column["field"]
    allowed = allowed_sensitivities_for_user(user)
    assignments = DocumentTypeField.objects.filter(
        document_type__facility=facility,
        document_type__entity_type=column["entity"],
        document_type__sensitivity__in=allowed,
        field_template=field,
        field_template__facility=facility,
        field_template__show_in_read_views=True,
        field_template__is_encrypted=False,
        field_template__field_type=field.field_type,
    ).filter(Q(field_template__sensitivity="") | Q(field_template__sensitivity__in=allowed))
    condition = Q(**{prefix + "document_type_id__in": assignments.values("document_type_id")})
    if column["type_id"]:
        condition &= Q(**{prefix + "document_type_id": column["type_id"]})
    return condition


def _source_condition(facility, user, column, prefix):
    if column["source"] == "own":
        return Q()
    condition = Q(**{prefix + "facility": facility, prefix + "is_deleted": False})
    if column["source"] == "client":
        condition &= Q(**{prefix + "is_active": True})
    else:
        condition &= Q(
            **{
                prefix + "client__facility": facility,
                prefix + "client__is_deleted": False,
                prefix + "client__is_active": True,
            }
        )
    if column["kind"] == "field":
        return condition
    return condition & (
        Q(**{prefix + "document_type__isnull": True})
        | Q(
            **{
                prefix + "document_type__facility": facility,
                prefix + "document_type__sensitivity__in": allowed_sensitivities_for_user(user),
            }
        )
    )


def apply_list_ordering(qs, request, kind):
    value = request.GET.get("sort", "")
    if not value:
        request.list_sort = ""
        return qs
    catalogue = column_catalogue(list_facility(request, kind), request.user, kind)
    column = catalogue.get(value.removeprefix("-"))
    request.list_sort = value if column is not None and sortable(column) else ""
    if not request.list_sort:
        return qs
    request.list_sort_column = column
    if kind in EXTENDED_LISTS:
        path = column["order_by"]
        ordering: F | Case = F(path)
        if not EXTENDED_LISTS[kind].is_system and path.endswith("__username"):
            # Every account column of a facility list sorts hidden names last (Refs #3316).
            relation = path.removesuffix("username")
            ordering = Case(When(visible_account_q(relation, request.current_facility), then=ordering))
        return qs.order_by(
            ordering.desc(nulls_last=True) if value.startswith("-") else ordering.asc(nulls_last=True), "pk"
        )
    facility, user = list_facility(request, kind), request.user
    prefix = "" if column["source"] == "own" else column["source"] + "__"
    condition = _source_condition(facility, user, column, prefix)
    if column["kind"] == "field":
        condition &= _field_condition(facility, user, column, prefix)
        expression = _scalar_value(column["field"], prefix + "data_json")
    else:
        key = column["base"]
        model = qs.model if not prefix else qs.model._meta.get_field(column["source"]).related_model
        if key == "last_contact":
            expression = last_contact_time(facility, user)
        elif kind == "knowledge" and key in KNOWLEDGE_BASE_LOOKUPS:
            from core.services.knowledge import EDITORIAL_STATUSES, category_choices

            alias = KNOWLEDGE_BASE_LOOKUPS[key]
            labels = category_choices(facility) if key == "category" else EDITORIAL_STATUSES if key == "status" else {}
            expression = (
                Case(
                    *[When(**{alias: item, "then": Value(str(label))}) for item, label in labels.items()],
                    default=F(alias),
                )
                if labels
                else F(alias)
            )
        else:
            expression = _base_value(model, key, prefix)
            if key == "document_type":
                condition &= Q(
                    **{
                        prefix + "document_type__facility": facility,
                        prefix + "document_type__sensitivity__in": allowed_sensitivities_for_user(user),
                    }
                )
            elif key in ("created_by", "lead_user"):
                relation = prefix + key + "__"
                condition &= visible_account_q(relation, facility)
                expression = Coalesce(
                    NullIf(F(relation + "display_name"), Value("")),
                    NullIf(Trim(Concat(F(relation + "first_name"), Value(" "), F(relation + "last_name"))), Value("")),
                    F(relation + "username"),
                    output_field=CharField(),
                )
    if kind == "events" and column["source"] == "client":
        condition &= Q(is_anonymous=False)
    if condition:
        expression = Case(When(condition, then=expression))
    if kind == "clients" and column["key"] in LOCAL_CLIENT_SORT_KEYS and column["base"] != "last_contact":
        # The offline person list sorts these text columns with the same rules.
        expression = Collate(expression, PERSON_LIST_COLLATION)
    return qs.alias(_list_sort_value=expression).order_by(
        F("_list_sort_value").desc(nulls_last=True)
        if value.startswith("-")
        else F("_list_sort_value").asc(nulls_last=True),
        "pk",
    )


def preserve_ordering(request, params):
    result = dict(params)
    if getattr(request, "list_sort", ""):
        result["sort"] = request.list_sort
    if request.GET.get("cols"):
        result["cols"] = request.GET["cols"]
    return result


def ordering_context(request, kind, columns=None, *, page_rows=None):
    """Decorate displayed columns without querying the catalogue on default lists."""
    if columns is None and kind in EXTENDED_LISTS:
        columns = list(column_catalogue(list_facility(request, kind), request.user, kind).values())
    if columns is None:
        labels = {f"own:base:{key}": label for key, label in BASE_FIELDS[ENTITY[kind]]}
        labels.update({IDENTIFIER_COLUMN: _("ID"), "client:base:pseudonym": _("Person"), "case:base:title": _("Fall")})
        sources = _sources(kind, request.user)
        # The default tables show the record ID inside their first cell; its sort link comes last.
        keys = [*DEFAULT_KEYS[kind], IDENTIFIER_COLUMN] if kind in RECORD_LINK_LISTS else DEFAULT_KEYS[kind]
        columns = [
            {
                "key": key,
                "label": labels[key],
                "kind": "base" if key.split(":")[0] in sources else "unavailable",
                "base": key.split(":")[-1],
                "entity": ENTITY[kind],
            }
            for key in keys
        ]
    value = getattr(request, "list_sort", "")
    params = QueryDict(
        urlencode(getattr(request, "list_ordering_params", dict(request.GET.lists())), doseq=True), mutable=True
    )
    for key in ("page", "sort"):
        params.pop(key, None)
    options = []
    active = getattr(request, "list_sort_column", None)
    if (
        active
        and active["kind"] == "field"
        and active["entity"] in ("client", "case")
        and request.method != "HEAD"
        and page_rows is not None
    ):
        count = page_rows.paginator.count if hasattr(page_rows, "paginator") else len(page_rows)
        if count:
            log_audit_after_read(
                request,
                AuditLog.Action.LIST_COLUMN_READ,
                detail={
                    "list": kind,
                    "purpose": "ordering",
                    "columns": [active["key"]],
                    "column_sources": [active["source"] + ":" + active["entity"]],
                    "count": count,
                },
            )
    offered = columns if active is None or any(c["key"] == active["key"] for c in columns) else [*columns, active]
    for column in offered:
        key = column["key"]
        column["sortable"] = sortable(column)
        column["aria_sort"] = (
            ("descending" if value.startswith("-") else "ascending") if value.removeprefix("-") == key else "none"
        )
        if column["sortable"]:
            # Header cycle: ascending, descending, back to the default order.
            following = {key: "-" + key, "-" + key: ""}.get(value, key)
            column["sort_url"] = "?" + urlencode(
                {**dict(params.lists()), **({"sort": following} if following else {})}, doseq=True
            )
            options.extend(
                [
                    {"value": key, "label": str(column["label"]) + " · " + _("aufsteigend")},
                    {"value": "-" + key, "label": str(column["label"]) + " · " + _("absteigend")},
                ]
            )
    return {
        "list_ordering": {
            "value": value,
            "columns": columns,
            "options": options,
            "hidden": [(key, item) for key, values in params.lists() for item in values],
        }
    }


def preserve_ordering_links(request, links, *, url_key="remove_url"):
    for link in links:
        url = urlsplit(link[url_key])
        params = preserve_ordering(request, parse_qs(url.query, keep_blank_values=True))
        link[url_key] = urlunsplit(url._replace(query=urlencode(params, doseq=True)))
    return links
