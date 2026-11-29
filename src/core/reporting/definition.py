"""Validated vocabulary for count-based report definitions (Refs #2892)."""

from dataclasses import dataclass

from core.reporting.data_source import ALL_EVENTS


class DefinitionError(ValueError):
    """Invalid report definition with all validation errors and their paths."""


@dataclass(frozen=True)
class CountGrouping:
    identifier: str
    fields: tuple[tuple[str, str], ...]
    order_by: str


@dataclass(frozen=True)
class ReportDefinition:
    grouping: CountGrouping
    columns: tuple[str, ...]


_GROUPINGS = {
    "document_type": CountGrouping(
        identifier="document_type_id",
        fields=(("document_type", "document_type__name"), ("system_type", "document_type__system_type")),
        order_by="document_type__name",
    ),
}
_KEYS = {"population", "group_by", "measure", "columns"}


def parse_report_definition(raw: object) -> ReportDefinition:
    if not isinstance(raw, dict):
        raise DefinitionError("$: expected a mapping")

    errors = [f"$.{key}: required" for key in sorted(_KEYS - raw.keys())]
    errors.extend(f"$.{key}: unsupported key" for key in sorted(raw.keys() - _KEYS, key=str))
    if "population" in raw and raw["population"] != ALL_EVENTS:
        errors.append(f"$.population: expected {ALL_EVENTS!r}")
    if "measure" in raw and raw["measure"] != "count":
        errors.append("$.measure: expected 'count'")

    group_name = raw.get("group_by")
    grouping = _GROUPINGS.get(group_name) if isinstance(group_name, str) else None
    if "group_by" in raw and grouping is None:
        errors.append(f"$.group_by: expected one of {', '.join(_GROUPINGS)}")

    columns = raw.get("columns")
    if isinstance(columns, list):
        groupings = (grouping,) if grouping else _GROUPINGS.values()
        allowed = {name for entry in groupings for name, _field in entry.fields} | {"count"}
        seen = set()
        for index, column in enumerate(columns):
            if not isinstance(column, str) or column not in allowed:
                errors.append(f"$.columns[{index}]: expected one of {', '.join(sorted(allowed))}")
            elif column in seen:
                errors.append(f"$.columns[{index}]: duplicate column {column!r}")
            else:
                seen.add(column)
        if "count" not in seen:
            errors.append("$.columns: missing 'count' column")
    elif "columns" in raw:
        errors.append("$.columns: expected a list")

    if errors:
        raise DefinitionError("\n".join(errors))
    return ReportDefinition(grouping=_GROUPINGS[raw["group_by"]], columns=tuple(raw["columns"]))
