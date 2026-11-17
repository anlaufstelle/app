"""Allowlisted SQL ordering over the complete, authorized list queryset."""

from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from django.core.exceptions import ValidationError
from django.db.models import Case, CharField, Exists, F, Func, OuterRef, Q, Subquery, Value, When
from django.db.models.fields.json import KeyTextTransform, KeyTransform
from django.db.models.functions import Coalesce, Concat, NullIf, Trim
from django.db.models.lookups import Exact
from django.http import QueryDict
from django.utils.translation import gettext as _

from core.models import AuditLog, Client, DocumentTypeField, FieldTemplate
from core.services.audit import log_audit_event
from core.services.case import cases_with_live_client
from core.services.compliance.sensitivity import allowed_sensitivities_for_user
from core.services.dynamic_data import option_label_map
from core.services.events.feed import events_for_feed_read
from core.services.field_filters import _TypedFieldValue
from core.services.list_columns import BASE_FIELDS, DEFAULT_KEYS, ENTITY, _sources, column_catalogue

SCALAR_TYPES = {"text", "textarea", "number", "date", "boolean", "select"}
BASE_LOOKUPS = {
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


def sortable(column):
    if column.get("kind") == "field":
        field = column["field"]
        return not field.is_encrypted and field.field_type in SCALAR_TYPES
    return column.get("kind") == "base" and (column["base"] in BASE_LOOKUPS or column["base"] == "last_contact")


def resolve_ordering(facility, user, kind, value, *, strict=False):
    """Return a canonical sort token; an empty token means the existing default."""
    if value == "":
        return ""
    catalogue = column_catalogue(facility, user, kind)
    column = catalogue.get(value.removeprefix("-")) if isinstance(value, str) else None
    if column is not None and sortable(column):
        return value
    if strict:
        raise ValidationError(_("Diese Sortierung ist nicht verfügbar."))
    return ""


def _scalar_value(field):
    if field.field_type in ("number", "date"):
        return _TypedFieldValue(field.slug, field.field_type)
    expected = "boolean" if field.field_type == "boolean" else "string"
    text_value = NullIf(KeyTextTransform(field.slug, "data_json"), Value(""))
    if field.field_type == "select":
        text_value = Case(
            *[
                When(Exact(KeyTextTransform(field.slug, "data_json"), Value(slug)), then=Value(str(label)))
                for slug, label in option_label_map(field.options_json).items()
            ],
            default=text_value,
            output_field=CharField(),
        )
    return Case(
        When(
            Exact(
                Func(KeyTransform(field.slug, "data_json"), function="jsonb_typeof", output_field=CharField()),
                Value(expected),
            ),
            then=text_value,
        ),
        output_field=CharField(),
    )


def _base_value(model, key):
    lookup = BASE_LOOKUPS[key]
    expression = F(lookup)
    if "__" not in lookup:
        field = model._meta.get_field(lookup)
        choices = dict(field.flatchoices)
        if key == "sensitivity":
            choices[""] = _("wie Typ")
        if choices:
            return Case(
                *[When(**{lookup: value}, then=Value(str(label))) for value, label in choices.items()],
                default=NullIf(expression, Value("")),
                output_field=CharField(),
            )
        if field.blank and field.get_internal_type() in ("CharField", "TextField", "SlugField"):
            return NullIf(expression, Value(""))
    return expression


def _value_queryset(facility, user, column):
    entity = column["entity"]
    if entity == "client":
        qs = Client.objects.for_facility(facility).filter(is_deleted=False, is_active=True)
    elif entity == "case":
        qs = cases_with_live_client().for_facility(facility)
    elif entity == "event":
        qs = events_for_feed_read(facility, user)
    else:
        qs = FieldTemplate.objects.for_facility(facility)
    source = column["source"]
    qs = qs.filter(pk=OuterRef("pk" if source == "own" else source + "_id"))
    allowed = allowed_sensitivities_for_user(user)
    if source != "own":
        qs = qs.filter(
            Q(document_type__isnull=True) | Q(document_type__facility=facility, document_type__sensitivity__in=allowed)
        )
    if column["kind"] == "field":
        field = column["field"]
        assignments = DocumentTypeField.objects.filter(
            document_type_id=OuterRef("document_type_id"),
            document_type__facility=facility,
            document_type__entity_type=entity,
            document_type__sensitivity__in=allowed,
            field_template=field,
            field_template__facility=facility,
            field_template__show_in_read_views=True,
            field_template__is_encrypted=False,
            field_template__field_type=field.field_type,
        ).filter(Q(field_template__sensitivity="") | Q(field_template__sensitivity__in=allowed))
        qs = qs.filter(Exists(assignments))
        if column["type_id"]:
            qs = qs.filter(document_type_id=column["type_id"])
        expression = _scalar_value(field)
    else:
        key = column["base"]
        if key == "last_contact":
            contacts = events_for_feed_read(facility, user).filter(client_id=OuterRef("pk")).order_by("-occurred_at")
            expression = Subquery(contacts.values("occurred_at")[:1])
        else:
            expression = _base_value(qs.model, key)
            if key == "document_type":
                qs = qs.filter(document_type__facility=facility, document_type__sensitivity__in=allowed)
            elif key in ("created_by", "lead_user"):
                qs = qs.filter(**{key + "__facility": facility})
                expression = Coalesce(
                    NullIf(F(key + "__display_name"), Value("")),
                    NullIf(Trim(Concat(F(key + "__first_name"), Value(" "), F(key + "__last_name"))), Value("")),
                    F(key + "__username"),
                    output_field=CharField(),
                )
    return qs.order_by().annotate(_sort_value=expression).values("_sort_value")[:1]


def apply_list_ordering(qs, request, kind):
    value = request.GET.get("sort", "")
    if not value:
        request.list_sort = ""
        return qs
    catalogue = column_catalogue(request.current_facility, request.user, kind)
    column = catalogue.get(value.removeprefix("-"))
    request.list_sort = value if column is not None and sortable(column) else ""
    if not request.list_sort:
        return qs
    request.list_sort_column = column
    if (
        column["source"] == "own"
        and column["kind"] == "base"
        and column["base"] not in ("document_type", "created_by", "lead_user", "last_contact")
    ):
        expression = _base_value(qs.model, column["base"])
    else:
        expression = Subquery(_value_queryset(request.current_facility, request.user, column))
    if kind == "events" and column["source"] == "client":
        expression = Case(When(is_anonymous=False, then=expression))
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
    if columns is None:
        labels = {f"own:base:{key}": label for key, label in BASE_FIELDS[ENTITY[kind]]}
        labels.update({"client:base:pseudonym": _("Person"), "case:base:title": _("Fall")})
        sources = _sources(kind, request.user)
        columns = [
            {
                "key": key,
                "label": labels[key],
                "kind": "base" if key.split(":")[0] in sources else "unavailable",
                "base": key.split(":")[-1],
            }
            for key in DEFAULT_KEYS[kind]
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
            log_audit_event(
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
            column["sort_url"] = "?" + urlencode(
                {**dict(params.lists()), "sort": "-" + key if value == key else key}, doseq=True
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
