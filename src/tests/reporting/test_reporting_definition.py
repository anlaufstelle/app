"""Validation of the small count-only report definition."""

import pytest

from core.reporting.definition import DefinitionError, parse_report_definition
from core.reporting.definition_engine import build_definition_dataset

BASE = {
    "population": "all_events",
    "group_by": "document_type",
    "measure": "count",
    "columns": ["document_type", "system_type", "count"],
}


def test_report_definition_accepts_known_columns_in_definition_order():
    parsed = parse_report_definition(BASE | {"columns": ["count", "document_type"]})
    assert parsed.columns == ("count", "document_type")
    assert parsed.grouping.identifier == "document_type_id"


def test_report_definition_collects_errors_with_paths():
    invalid = {
        "population": "clients",
        "group_by": {"key": "document_type", "order": "count"},
        "measure": "sum",
        "columns": ["client__pseudonym", {"field": "system_type"}, "count", "count"],
        "order": "-count",
        "margin": "total",
        "suppression": False,
        "threshold": 1,
    }
    with pytest.raises(DefinitionError) as error:
        parse_report_definition(invalid)
    errors = str(error.value).splitlines()
    paths = {line.split(":")[0] for line in errors}
    assert paths == {
        "$.population",
        "$.group_by",
        "$.measure",
        "$.columns[0]",
        "$.columns[1]",
        "$.columns[3]",
        "$.order",
        "$.margin",
        "$.suppression",
        "$.threshold",
    }
    assert "$.columns[0]: expected one of count, document_type, system_type" in errors


def test_report_definition_reports_unknown_keys_with_different_types():
    with pytest.raises(DefinitionError) as error:
        parse_report_definition(BASE | {7: "unexpected", "suppression": False})
    assert str(error.value).splitlines() == ["$.7: unsupported key", "$.suppression: unsupported key"]


@pytest.mark.parametrize("key", BASE)
def test_report_definition_requires_each_key(key):
    with pytest.raises(DefinitionError, match=rf"^\$\.{key}: required$"):
        parse_report_definition({name: value for name, value in BASE.items() if name != key})


@pytest.mark.parametrize(
    ("value", "path"),
    [(None, "$"), (BASE | {"columns": "count"}, "$.columns"), (BASE | {"columns": ["system_type"]}, "$.columns")],
)
def test_report_definition_rejects_bad_shape_and_missing_measure_column(value, path):
    with pytest.raises(DefinitionError) as error:
        parse_report_definition(value)
    assert str(error.value).startswith(f"{path}: ")


@pytest.mark.django_db
def test_engine_outputs_only_the_defined_columns_in_order(facility, sample_event, date_range):
    result = build_definition_dataset(BASE | {"columns": ["count", "document_type"]}, facility, *date_range)
    assert len(result.records) == 1
    assert list(result.records[0].items()) == [("count", 1), ("document_type", sample_event.document_type.name)]


@pytest.mark.django_db
def test_engine_rejects_unknown_column_before_querying(facility, date_range, django_assert_num_queries):
    with django_assert_num_queries(0), pytest.raises(DefinitionError, match=r"\$\.columns\[0\]:"):
        build_definition_dataset(BASE | {"columns": ["count__gt", "count"]}, facility, *date_range)
