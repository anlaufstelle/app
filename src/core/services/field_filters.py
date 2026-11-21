"""Validated, role-visible JSON field conditions shared by entity lists."""

from datetime import date
from decimal import Decimal, InvalidOperation

from django.db.models import BooleanField, CharField, DateField, DecimalField, Exists, Func, JSONField, Q, Value
from django.db.models.fields.json import KeyTextTransform, KeyTransform
from django.db.models.lookups import Exact
from django.utils.translation import gettext as _

from core.models import DocumentTypeField, FieldTemplate
from core.services.compliance.sensitivity import allowed_sensitivities_for_user, field_is_filterable
from core.services.config.block_order import block_ordered_dtf_queryset
from core.services.system.field_types import get_spec


def filterable_fields(document_type, user):
    if document_type is None or not document_type.is_active:
        return []
    return [
        assignment.field_template
        for assignment in block_ordered_dtf_queryset(document_type)
        if assignment.field_template.facility_id == document_type.facility_id
        and field_is_filterable(user, document_type.sensitivity, assignment.field_template)
    ]


def _values(params, name):
    if hasattr(params, "getlist"):
        return params.getlist(name)
    value = params.get(name, [])
    return value if isinstance(value, list) else [value]


def _bound(value, kind):
    if kind == "number":
        parsed = Decimal(value)
        if not parsed.is_finite():
            raise ValueError
        if not parsed:
            return Decimal(0)
        if not -16383 <= parsed.adjusted() < 131072 or parsed.as_tuple().exponent < -16383:
            raise ValueError
        return parsed
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError
    return parsed


def resolve_field_filters(params, document_type, user, *, prefix="f.", fields=None):
    """Discard unknown and forbidden conditions without an existence signal."""
    # An empty marker names no other type and counts like an absent one.
    if document_type is None or params.get(prefix + "doc_type_origin") not in (None, "", str(document_type.pk)):
        return {}
    fields = filterable_fields(document_type, user) if fields is None else fields
    result = {}
    for field in fields:
        name = prefix + field.slug
        values = _values(params, name)
        excluded = _values(params, name + ".not")
        kind = get_spec(field.field_type).filter_kind
        if kind == "boolean":
            if len(set(values)) == 1 and values[0] in ("0", "1"):
                result[name] = values[0]
            continue
        if kind in ("number", "date"):
            if "-" in excluded:
                result[name + ".not"] = ["-"]
            low, high = ("min", "max") if kind == "number" else ("from", "to")
            bounds = {}
            try:
                for suffix in (low, high):
                    value = params.get(name + "." + suffix, "")
                    if value:
                        bounds[suffix] = _bound(value, kind)
                if low in bounds and high in bounds and bounds[low] > bounds[high]:
                    continue
            except (ValueError, InvalidOperation, TypeError):
                continue
            result.update({name + "." + suffix: str(value) for suffix, value in bounds.items()})
            if "-" in values:
                result[name] = ["-"]
        elif kind in ("select", "multi_select"):
            allowed = [option["slug"] for option in field.options_json] + ["-"]
            selected = [value for value in allowed if value in values]
            if selected:
                result[name] = selected
            excluded_options = [value for value in allowed if value in excluded]
            if excluded_options:
                result[name + ".not"] = excluded_options
    return result


class _TypedFieldValue(Func):
    """Compile through Django so nested Exists queries retain their aliases."""

    def __init__(self, slug, kind, source="data_json"):
        self.kind = kind
        super().__init__(
            KeyTransform(slug, source),
            KeyTextTransform(slug, source),
            output_field=DecimalField() if kind == "number" else DateField(),
        )

    def as_sql(self, compiler, connection, **extra_context):
        json_sql, json_params = compiler.compile(self.source_expressions[0])
        text_sql, text_params = compiler.compile(self.source_expressions[1])
        guard = f"jsonb_typeof({json_sql}) = %s"
        params = [*json_params, "number" if self.kind == "number" else "string"]
        if self.kind == "date":
            guard += f" AND {text_sql} ~ %s AND pg_input_is_valid({text_sql}, 'date')"
            params.extend([*text_params, r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", *text_params])
        cast = "numeric" if self.kind == "number" else "date"
        return f"CASE WHEN {guard} THEN {text_sql}::{cast} END", [*params, *text_params]


def _json_equals(slug, value):
    return Q(Exact(KeyTransform(slug, "data_json"), Value(value, output_field=JSONField())))


def _empty_value(slug):
    return ~Q(data_json__has_key=slug) | _json_equals(slug, None) | _json_equals(slug, "") | _json_equals(slug, [])


def _option_value(slug, *, multiple):
    source = KeyTransform(slug, "data_json")
    json_type = Func(source, function="jsonb_typeof", output_field=CharField())
    typed = Q(Exact(json_type, Value("array" if multiple else "string")))
    if multiple:
        typed &= ~Q(
            Func(
                source,
                template="jsonb_path_exists(%(expressions)s, '$[*] ? (@.type() != \"string\")'::jsonpath)",
                output_field=BooleanField(),
            )
        )
    return typed


def apply_field_filters(queryset, document_type, user, filters, *, prefix="f."):
    if document_type is None or not filters:
        return queryset
    allowed = allowed_sensitivities_for_user(user)
    slugs = {key[len(prefix) :].split(".")[0] for key in filters if key.startswith(prefix)}
    fields = list(FieldTemplate.objects.for_facility(document_type.facility_id).filter(slug__in=slugs))
    if len(fields) != len(slugs):
        return queryset.none()
    for field in fields:
        name = prefix + field.slug
        supplied = {key: value for key, value in filters.items() if key == name or key.startswith(name + ".")}
        if (
            not field_is_filterable(user, document_type.sensitivity, field)
            or resolve_field_filters(supplied, document_type, user, prefix=prefix, fields=[field]) != supplied
        ):
            return queryset.none()
        values = _values(filters, name)
        excluded = _values(filters, name + ".not")
        bounds = {
            suffix: filters[name + "." + suffix]
            for suffix in ("min", "max", "from", "to")
            if name + "." + suffix in filters
        }
        if not values and not bounds and not excluded:
            continue
        if set(values).intersection(excluded):
            return queryset.none()
        kind = get_spec(field.field_type).filter_kind
        if kind is None:
            return queryset.none()
        eligible = DocumentTypeField.objects.filter(
            document_type_id=document_type.pk,
            document_type__facility_id=document_type.facility_id,
            document_type__is_active=True,
            document_type__sensitivity__in=allowed,
            field_template_id=field.pk,
            field_template__facility_id=document_type.facility_id,
            field_template__is_active=True,
            field_template__is_filterable=True,
            field_template__is_encrypted=False,
            field_template__field_type=field.field_type,
        ).filter(Q(field_template__sensitivity="") | Q(field_template__sensitivity__in=allowed))
        if kind in ("select", "multi_select"):
            for value in set(values + excluded) - {"-"}:
                eligible = eligible.filter(field_template__options_json__contains=[{"slug": value}])
        condition = Q()
        if kind == "boolean":
            condition = _json_equals(field.slug, values[0] == "1")
            if values[0] == "0":
                condition |= _json_equals(field.slug, None) | ~Q(data_json__has_key=field.slug)
        else:
            if "-" in values:
                condition = _empty_value(field.slug)
            for value in values:
                if value != "-":
                    stored = [value] if kind == "multi_select" else value
                    selected = Q(data_json__contains={field.slug: stored})
                    selected &= Q(
                        Exact(
                            Func(
                                KeyTransform(field.slug, "data_json"), function="jsonb_typeof", output_field=CharField()
                            ),
                            Value("array" if kind == "multi_select" else "string"),
                        )
                    )
                    condition |= selected
            if bounds or (excluded and kind in ("number", "date")):
                queryset = queryset.alias(_field_filter_value=_TypedFieldValue(field.slug, kind))
                range_condition = Q()
                for suffix, bound in bounds.items():
                    comparison = "gte" if suffix in ("min", "from") else "lte"
                    range_condition &= Q(**{"_field_filter_value__" + comparison: _bound(bound, kind)})
                condition |= range_condition
            if excluded:
                if kind in ("number", "date"):
                    condition &= Q(_field_filter_value__isnull=False)
                else:
                    multiple = kind == "multi_select"
                    populated = _option_value(field.slug, multiple=multiple) & ~_empty_value(field.slug)
                    for value in excluded:
                        if value != "-":
                            stored = [value] if multiple else value
                            populated &= ~Q(data_json__contains={field.slug: stored})
                    condition &= populated if "-" in excluded else populated | _empty_value(field.slug)
        queryset = queryset.filter(document_type_id=document_type.pk, facility_id=document_type.facility_id)
        queryset = queryset.filter(Exists(eligible)).filter(condition)
    return queryset


def field_filter_controls(fields, filters, *, prefix="f."):
    controls = []
    for field in fields:
        name = prefix + field.slug
        kind = get_spec(field.field_type).filter_kind
        lower, upper = ("min", "max") if kind == "number" else ("from", "to")
        values = _values(filters, name)
        excluded = _values(filters, name + ".not")
        options = []
        for option in field.options_json or []:
            label = option["label"]
            if not option.get("is_active", True):
                label = _("%(label)s (deaktiviert)") % {"label": label}
            options.append(
                {
                    "value": option["slug"],
                    "label": label,
                    "checked": option["slug"] in values,
                    "excluded": option["slug"] in excluded,
                }
            )
        controls.append(
            {
                "field": field,
                "kind": kind,
                "name": name,
                "id": name.replace(".", "-"),
                "values": values,
                "lower_name": name + "." + lower,
                "upper_name": name + "." + upper,
                "lower": filters.get(name + "." + lower, ""),
                "upper": filters.get(name + "." + upper, ""),
                "options": options,
                "empty": "-" in values,
                "exclusions": excluded,
                "exclude_empty": "-" in excluded,
            }
        )
    return controls


def field_filter_chips(fields, filters, *, prefix="f."):
    chips = []
    for control in field_filter_controls(fields, filters, prefix=prefix):
        labels = []
        if control["kind"] == "boolean" and control["values"]:
            labels.append(_("Ja") if control["values"] == ["1"] else _("Nein"))
        else:
            labels.extend(option["label"] for option in control["options"] if option["checked"])
            if control["lower"]:
                labels.append(_("ab %(value)s") % {"value": control["lower"]})
            if control["upper"]:
                labels.append(_("bis %(value)s") % {"value": control["upper"]})
            if control["empty"]:
                labels.append(_("ohne Datum") if control["kind"] == "date" else _("nicht ausgefüllt"))
        if labels:
            chips.append(
                {
                    "label": f"{control['field'].name}: {', '.join(labels)}",
                    "keys": [
                        key for key in (control["name"], control["lower_name"], control["upper_name"]) if key in filters
                    ],
                }
            )
        key = control["name"] + ".not"
        for option in control["options"]:
            if option["excluded"]:
                label = _("%(field)s ohne: %(value)s") % {"field": control["field"].name, "value": option["label"]}
                chips.append({"label": label, "keys": [key], "value": option["value"]})
        if control["exclude_empty"]:
            label = _("mit Datum") if control["kind"] == "date" else _("ausgefüllt")
            chips.append({"label": f"{control['field'].name}: {label}", "keys": [key], "value": "-"})
    return chips


def without_chip(filters, keys, value=None):
    remaining = {key: item for key, item in filters.items() if key not in keys}
    if value is not None:
        key = keys[0]
        values = [item for item in filters[key] if item != value]
        if values:
            remaining[key] = values
    return remaining
