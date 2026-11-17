"""Structured field filters preserve tenant, type and field visibility boundaries."""

import re
from urllib.parse import parse_qs, urlsplit

import pytest
from django.http import QueryDict
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, DocumentType, DocumentTypeField, Event, FieldTemplate
from core.services.field_filters import apply_field_filters, filterable_fields, resolve_field_filters

pytestmark = pytest.mark.django_db


@pytest.fixture
def field_setup(facility, staff_user):
    doc = DocumentType.objects.create(facility=facility, name="Filtertyp")
    fields = {}
    for kind in ("boolean", "select", "multi_select", "number", "date", "text"):
        field = FieldTemplate.objects.create(
            facility=facility,
            name=f"Filter {kind}",
            field_type=kind,
            options_json=[
                {"slug": "a", "label": f"{kind} Option A"},
                {"slug": "b", "label": f"{kind} Option B", "is_active": False},
            ]
            if kind in ("select", "multi_select")
            else [],
        )
        DocumentTypeField.objects.create(document_type=doc, field_template=field)
        fields[kind] = field

    def event(data):
        return Event.objects.create(
            facility=facility,
            document_type=doc,
            data_json=data,
            occurred_at=timezone.now(),
            created_by=staff_user,
        )

    return doc, fields, event


def matching(field_setup, user, params):
    doc, fields, _ = field_setup
    query = QueryDict(params)
    normalized = resolve_field_filters(query, doc, user)
    return set(
        apply_field_filters(Event.objects.filter(document_type=doc), doc, user, normalized).values_list("pk", flat=True)
    )


def test_boolean_false_includes_only_false_null_and_missing(field_setup, staff_user):
    _, fields, event = field_setup
    slug = fields["boolean"].slug
    expected = {event({}).pk, event({slug: None}).pk, event({slug: False}).pk}
    event({slug: True})
    event({slug: "false"})
    event({slug: {"__encrypted__": True, "value": "opaque"}})
    assert matching(field_setup, staff_user, f"f.{slug}=0") == expected


def test_options_or_and_between_fields(field_setup, staff_user):
    _, fields, event = field_setup
    single, multi = fields["select"].slug, fields["multi_select"].slug
    expected = {event({single: "a", multi: ["b"]}).pk, event({single: "b", multi: ["a", "b"]}).pk}
    event({single: "a", multi: []})
    event({multi: ["b"]})
    assert matching(field_setup, staff_user, f"f.{single}=a&f.{single}=b&f.{multi}=b") == expected


@pytest.mark.parametrize(
    "kind,lower,upper,value", [("number", "min", "max", 1.5), ("date", "from", "to", "2026-11-16")]
)
def test_range_or_empty_never_matches_wrong_json_types(field_setup, staff_user, kind, lower, upper, value):
    _, fields, event = field_setup
    slug = fields[kind].slug
    expected = {event({slug: value}).pk}
    expected.update(event(data).pk for data in ({}, {slug: None}, {slug: ""}, {slug: []}))
    for invalid in (True, {"__encrypted__": True, "value": "opaque"}, [value], "invalid", "2026-99-99"):
        event({slug: invalid})
    assert (
        matching(field_setup, staff_user, f"f.{slug}.{lower}={value}&f.{slug}.{upper}={value}&f.{slug}=-") == expected
    )


def test_invalid_bounds_and_type_switch_are_discarded(field_setup, staff_user):
    doc, fields, _ = field_setup
    slug = fields["number"].slug
    for value in (
        f"f.{slug}.min=NaN",
        f"f.{slug}.min=2&f.{slug}.max=1",
        f"f.doc_type_origin=other&f.{slug}.min=1",
        "f.unknown=1",
    ):
        assert resolve_field_filters(QueryDict(value), doc, staff_user) == {}
    assert resolve_field_filters(QueryDict(f"f.{slug}.min=1"), None, staff_user) == {}


def test_protection_is_checked_again_when_query_executes(field_setup, staff_user):
    doc, fields, event = field_setup
    field = fields["boolean"]
    event({field.slug: True})
    normalized = resolve_field_filters(QueryDict(f"f.{field.slug}=1"), doc, staff_user)
    queryset = apply_field_filters(Event.objects.filter(document_type=doc), doc, staff_user, normalized)
    field.is_encrypted = True
    field.save()
    assert not queryset.exists()


@pytest.mark.parametrize("kind", ["date", "boolean"])
def test_field_type_change_between_resolution_and_application_fails_closed(field_setup, staff_user, kind):
    doc, fields, event = field_setup
    field = fields["number"]
    event({})
    normalized = resolve_field_filters(QueryDict(f"f.{field.slug}.min=1"), doc, staff_user)
    field.field_type = kind
    field.save()
    assert not apply_field_filters(Event.objects.filter(document_type=doc), doc, staff_user, normalized).exists()


@pytest.mark.parametrize("value", ["0e-1000000", "1e-16384", "1e131072", "NaN", "Infinity"])
def test_numeric_bound_outside_postgres_precision_is_discarded(field_setup, staff_user, value):
    doc, fields, _ = field_setup
    params = resolve_field_filters(QueryDict(f"f.{fields['number'].slug}.min={value}"), doc, staff_user)
    if value.startswith("0e"):
        assert list(params.values()) == ["0"]
    else:
        assert params == {}


def test_panel_chips_and_no_audit(client, field_setup, staff_user):
    doc, fields, event = field_setup
    event({fields["select"].slug: "a"})
    client.force_login(staff_user)
    before = AuditLog.objects.count()
    response = client.get(reverse("core:event_list"), {"doc_type": doc.pk, f"f.{fields['select'].slug}": ["a", "b"]})
    assert response.status_code == 200
    assert len(response.context["events"]) == 1
    assert response.context["active_filter_count"] == 2
    assert "Option B (deaktiviert)" in response.content.decode()
    params = parse_qs(response.context["pagination_params"])
    assert params[f"f.{fields['select'].slug}"] == ["a", "b"]
    type_chip = response.context["active_filters"][0]
    assert "doc_type" not in parse_qs(urlsplit(type_chip["remove_url"]).query)
    assert AuditLog.objects.count() == before


def test_forbidden_field_has_no_html_or_result_channel(client, field_setup, assistant_user):
    doc, fields, event = field_setup
    field = fields["select"]
    field.sensitivity = DocumentType.Sensitivity.ELEVATED
    field.save()
    event({field.slug: "a"})
    assert field not in filterable_fields(doc, assistant_user)
    client.force_login(assistant_user)
    baseline = client.get(reverse("core:event_list"), {"doc_type": doc.pk})
    supplied = client.get(reverse("core:event_list"), {"doc_type": doc.pk, f"f.{field.slug}": "a"})
    assert supplied.context["filters"] == baseline.context["filters"]
    assert {row.pk for row in supplied.context["events"]} == {row.pk for row in baseline.context["events"]}
    assert (
        re.search(rb'<form id="event-filters".*?</form>', supplied.content, re.S)[0]
        == re.search(rb'<form id="event-filters".*?</form>', baseline.content, re.S)[0]
    )
    assert field.name not in supplied.content.decode()
    assert "> select Option A<" not in supplied.content.decode()


def test_field_filters_preserve_period_and_tally_navigation(client, field_setup, staff_user):
    doc, fields, event = field_setup
    event({fields["select"].slug: "a"})
    client.force_login(staff_user)
    field_key = f"f.{fields['select'].slug}"
    response = client.get(
        reverse("core:event_list"),
        {"doc_type": doc.pk, field_key: ["a", "b"], "range": "today", "created_via": "standard"},
    )
    assert response.status_code == 200
    assert len(response.context["events"]) == 1
    assert response.context["day_groups"][0]["count"] == 1
    chips = {chip["key"]: chip for chip in response.context["active_filters"]}
    assert "period" in chips and "created_via" in chips
    for chip_key in ("period", "created_via"):
        params = parse_qs(urlsplit(chips[chip_key]["remove_url"]).query)
        assert params[field_key] == ["a", "b"]
    params = parse_qs(urlsplit(chips["doc_type"]["remove_url"]).query)
    assert "doc_type" not in params and field_key not in params
    assert params["range"] == ["today"]
    assert "date_from" not in params and "date_to" not in params
    for segment in response.context["period_segments"]:
        params = parse_qs(urlsplit(segment["url"]).query)
        assert params[field_key] == ["a", "b"]
        assert params["created_via"] == ["standard"]
