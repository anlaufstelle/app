"""Number fields that can be summed up, and the sums themselves (Refs #3032).

Neutral on purpose: the callers hand in document types and a JSON source, so
article and event statistics share the rule and the calculation.
"""

from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Count, Expression, Sum
from django.utils.formats import number_format

from core.models import DocumentType, DocumentTypeField, FieldTemplate
from core.services.compliance.sensitivity import field_is_filterable
from core.services.field_filters import _TypedFieldValue

NO_VALUE = "—"


def measure_fields(document_types: Iterable[DocumentType], user) -> list[FieldTemplate]:
    """Number fields of ``document_types`` that ``field_is_filterable`` offers to ``user``, once per slug.

    Whether a type is active does not matter: its records are still counted.
    """
    assignments = DocumentTypeField.objects.filter(
        document_type__in=list(document_types), field_template__field_type=FieldTemplate.FieldType.NUMBER
    ).select_related("field_template", "document_type")
    fields: dict[str, FieldTemplate] = {}
    for assignment in assignments:
        template = assignment.field_template
        if template.facility_id == assignment.document_type.facility_id and field_is_filterable(
            user, assignment.document_type.sensitivity, template
        ):
            fields.setdefault(template.slug, template)
    return sorted(fields.values(), key=lambda template: (template.name.casefold(), template.slug))


def measure_aggregates(field: FieldTemplate, source: str = "data_json") -> dict[str, Expression]:
    """``measure_sum`` and ``measure_count`` (records with a number) of ``field`` read from the JSON at ``source``.

    Values that are no JSON number read as nothing: they are neither summed nor counted.
    """
    value = _TypedFieldValue(field.slug, "number", source)
    return {"measure_sum": Sum(value), "measure_count": Count(value)}


def format_measure_value(value: Decimal | int | None) -> str:
    """Whole numbers as such, anything else with one decimal, in the format of the active language."""
    if value is None:
        return NO_VALUE
    rounded = Decimal(value).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return number_format(rounded, decimal_pos=0 if rounded == rounded.to_integral_value() else 1, force_grouping=True)
