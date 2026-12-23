"""Structured field filters preserve tenant, type and field visibility boundaries."""

import re
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.exceptions import ValidationError
from django.http import QueryDict
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, DocumentType, DocumentTypeField, Event, FieldTemplate
from core.services.events.list_filters import (
    event_list_active_filters,
    event_list_options,
    event_list_queryset,
    resolve_event_list_filters,
)
from core.services.field_filters import apply_field_filters, filterable_fields, resolve_field_filters
from core.services.saved_list_filters import make_definition, restore_definition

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


def test_excluding_options_keeps_empty_and_legacy_values_but_not_encrypted(field_setup, staff_user):
    _, fields, event = field_setup
    slug = fields["multi_select"].slug
    legacy = event({})
    Event.objects.filter(pk=legacy.pk).update(data_json={slug: ["legacy"]})
    expected = {legacy.pk, *(event(data).pk for data in ({}, {slug: None}, {slug: ""}, {slug: []}))}
    event({slug: ["a"]})
    event({slug: ["b"]})
    event({slug: {"__encrypted__": True, "value": "opaque"}})
    event({slug: [True]})
    assert matching(field_setup, staff_user, f"f.{slug}.not=a&f.{slug}.not=b") == expected
    assert not matching(field_setup, staff_user, f"f.{slug}=a&f.{slug}.not=a")


def test_excluding_empty_uses_the_typed_date_and_shows_individual_exclusion_chips(field_setup, staff_user):
    doc, fields, event = field_setup
    slug = fields["date"].slug
    expected = event({slug: "2026-11-16"})
    for value in (None, "", [], "invalid", "2026-99-99", {"__encrypted__": True}):
        event({slug: value})
    assert matching(field_setup, staff_user, f"f.{slug}.not=-") == {expected.pk}

    select = fields["select"]
    key = f"f.{select.slug}.not"
    chips = event_list_active_filters(
        {"doc_type": str(doc.pk), key: ["a", "b"]},
        event_list_options(doc.facility, staff_user),
        base_url=reverse("core:event_list"),
        fields=[select],
    )
    urls = [parse_qs(urlsplit(chip["remove_url"]).query).get(key) for chip in chips[1:]]
    assert urls == [["b"], ["a"]]


def test_exclusion_roundtrip_and_stale_option_cannot_broaden_list(field_setup, staff_user):
    doc, fields, _event = field_setup
    select = fields["select"]
    params = {"doc_type": str(doc.pk), f"f.{select.slug}.not": ["a"]}
    definition = make_definition("events", params, doc.facility, staff_user)
    assert restore_definition(definition, "events", doc.facility, staff_user) == (params, True)
    select.options_json = [option for option in select.options_json if option["slug"] != "a"]
    select.save()
    assert not restore_definition(definition, "events", doc.facility, staff_user)[1]


def test_contacts_fixed_exclusions_roundtrip_and_keep_contacts_without_creator(field_setup, staff_user, other_facility):
    doc, _, event = field_setup
    cancelled_type = DocumentType.objects.create(facility=doc.facility, name="Ausgeschlossen")
    inaccessible_type = DocumentType.objects.create(facility=other_facility, name="Fremder Typ")
    original = event({})
    without_creator = event({})
    Event.objects.filter(pk=without_creator.pk).update(created_by=None)
    cancelled = event({})
    Event.objects.filter(pk=cancelled.pk).update(document_type=cancelled_type, created_by=None)
    params = {"doc_type.not": [str(cancelled_type.pk)], "created_by.not": [str(staff_user.pk)]}
    # The list leaves an exclusion out that it cannot resolve; saving refuses it (#3354).
    with_foreign_type = {**params, "doc_type.not": [str(cancelled_type.pk), str(inaccessible_type.pk)]}
    assert resolve_event_list_filters(with_foreign_type, doc.facility, staff_user) == params
    with pytest.raises(ValidationError, match="Ausgeschlossener Dokumentationstyp"):
        make_definition("events", with_foreign_type, doc.facility, staff_user)
    definition = make_definition("events", params, doc.facility, staff_user)
    restored, valid = restore_definition(definition, "events", doc.facility, staff_user)
    assert valid and restored == params
    found = event_list_queryset(doc.facility, staff_user, restored).filter(
        pk__in=[original.pk, without_creator.pk, cancelled.pk]
    )
    assert list(found.values_list("pk", flat=True)) == [without_creator.pk]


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


def test_empty_type_marker_keeps_field_conditions_like_an_absent_one(field_setup, staff_user):
    """An empty marker names no other type; dropping the conditions showed the list unfiltered."""
    doc, fields, _ = field_setup
    slug = fields["number"].slug
    assert resolve_field_filters(QueryDict(f"f.doc_type_origin=&f.{slug}.min=1"), doc, staff_user) == {
        f"f.{slug}.min": "1"
    }


def test_event_list_applies_field_conditions_with_an_empty_type_marker(client, field_setup, staff_user):
    doc, fields, event = field_setup
    slug = fields["number"].slug
    wanted = event({slug: 2})
    event({slug: 0})
    client.force_login(staff_user)
    response = client.get(
        reverse("core:event_list"), {"doc_type": doc.pk, "f.doc_type_origin": "", f"f.{slug}.min": "1"}
    )
    assert [item.pk for item in response.context["events"]] == [wanted.pk]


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
