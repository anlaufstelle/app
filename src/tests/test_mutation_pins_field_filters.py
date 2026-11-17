"""Small pins for registry coverage and fail-closed field eligibility."""

from types import SimpleNamespace

import pytest

from core.services.compliance.sensitivity import field_is_filterable
from core.services.system.field_types import get_spec


@pytest.mark.parametrize("kind", ["boolean", "select", "multi_select", "number", "date"])
def test_filter_kinds_live_in_registry(kind):
    assert get_spec(kind).filter_kind == kind


@pytest.mark.parametrize("kind", ["text", "textarea", "time", "file", "unknown"])
def test_other_field_kinds_fail_closed(kind):
    assert get_spec(kind).filter_kind is None


@pytest.mark.parametrize("role,allowed", [("assistant", False), ("staff", True), ("lead", True)])
def test_effective_field_level_controls_filterability(role, allowed):
    field = SimpleNamespace(
        is_active=True, is_filterable=True, is_encrypted=False, field_type="boolean", sensitivity="elevated"
    )
    user = SimpleNamespace(role=role)
    assert field_is_filterable(user, "normal", field) is allowed
    field.is_encrypted = True
    assert not field_is_filterable(user, "normal", field)
    field.is_encrypted = False
    field.is_active = False
    assert not field_is_filterable(user, "normal", field)


def test_type_level_always_applies_to_lower_field_level():
    field = SimpleNamespace(
        is_active=True, is_filterable=True, is_encrypted=False, field_type="number", sensitivity="normal"
    )
    assert not field_is_filterable(SimpleNamespace(role="staff"), "high", field)
    assert field_is_filterable(SimpleNamespace(role="lead"), "high", field)
    assert not field_is_filterable(SimpleNamespace(role="lead"), "unknown", field)
