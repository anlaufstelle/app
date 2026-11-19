"""Case-list type, structured-field, related-event and access-audit contracts."""

from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Case, DocumentType, DocumentTypeField, Event, FieldTemplate

pytestmark = pytest.mark.django_db


@pytest.fixture
def case_filter_type(facility):
    document_type = DocumentType.objects.create(
        facility=facility, name="Filterfall", entity_type=DocumentType.EntityType.CASE
    )
    for name, kind, options in [
        ("Freigabe", "boolean", []),
        (
            "Bereich",
            "select",
            [
                {"slug": "arbeit", "label": "Arbeit"},
                {"slug": "wohnen", "label": "Wohnen"},
                {"slug": "freizeit", "label": "Freizeit"},
            ],
        ),
        ("Fallumfang", "number", []),
        ("Termin", "date", []),
    ]:
        field = FieldTemplate.objects.create(
            facility=facility,
            name=name,
            field_type=kind,
            is_encrypted=False,
            sensitivity=DocumentType.Sensitivity.NORMAL,
            options_json=options,
        )
        DocumentTypeField.objects.create(document_type=document_type, field_template=field)
    return document_type


def filtered_case(facility, user, person, document_type, title, data):
    return Case.objects.create(
        facility=facility, created_by=user, client=person, document_type=document_type, title=title, data_json=data
    )


def response_ids(response):
    assert response.status_code == 200
    return {case.pk for case in response.context["cases"]}


@pytest.mark.parametrize(
    "params,matching,other",
    [
        ({"f.freigabe": "1"}, {"freigabe": True}, {"freigabe": False}),
        ({"f.freigabe": "0"}, {}, {"freigabe": True}),
        ({"f.bereich": ["arbeit", "wohnen"]}, {"bereich": "wohnen"}, {"bereich": "freizeit"}),
        ({"f.fallumfang.min": "1.5", "f.fallumfang.max": "2.5"}, {"fallumfang": 2.5}, {"fallumfang": 3}),
        ({"f.termin.from": "2026-01-01", "f.termin.to": "2026-01-31"}, {"termin": "2026-01-31"}, {}),
        ({"f.bereich": "-"}, {}, {"bereich": "arbeit"}),
    ],
)
def test_case_field_filters_keep_type_boundary_and_metadata(
    client, facility, staff_user, client_identified, case_filter_type, params, matching, other
):
    match = filtered_case(facility, staff_user, client_identified, case_filter_type, "Ziel", matching)
    filtered_case(facility, staff_user, client_identified, case_filter_type, "Ziel anderer", other)
    filtered_case(facility, staff_user, client_identified, None, "Ziel ohne Typ", {})
    filtered_case(facility, staff_user, client_identified, case_filter_type, "Falscher Titel", matching)
    client.force_login(staff_user)
    response = client.get(reverse("core:case_list"), {"doc_type": str(case_filter_type.pk), "q": "Ziel", **params})
    assert response_ids(response) == {match.pk}
    pagination = parse_qs(response.context["pagination_params"])
    for key, value in params.items():
        assert pagination[key] == (value if isinstance(value, list) else [value])


def test_case_field_access_is_audited_once_without_values_or_record_ids(
    client, facility, staff_user, client_identified, case_filter_type
):
    match = filtered_case(
        facility, staff_user, client_identified, case_filter_type, "Geheimer Fallname", {"bereich": "arbeit"}
    )
    client.force_login(staff_user)
    params = {"doc_type": str(case_filter_type.pk), "f.bereich": "arbeit"}
    for extra in ({}, {"page": "2"}, {}):
        assert client.get(reverse("core:case_list"), {**params, **extra}).status_code == 200
    logs = AuditLog.objects.filter(action="list_field_filter")
    assert logs.count() == 1
    log = logs.get()
    assert log.target_id == ""
    assert log.detail == {"list": "cases", "document_type": "Filterfall", "field_slugs": ["bereich"], "count": 1}
    assert "arbeit" not in str(log.detail)
    assert str(match.pk) not in str(log.detail)
    assert "arbeit" not in str(dict(client.session))
    client.get(reverse("core:case_list"), {"doc_type": str(case_filter_type.pk)})
    client.get(reverse("core:case_list"), {"doc_type": str(case_filter_type.pk), "f.unbekannt": "1"})
    assert logs.count() == 1


@pytest.mark.parametrize("boundary", ["high_type", "high_field", "encrypted", "foreign", "event_type", "inactive"])
def test_case_list_discards_inaccessible_filters_without_html_or_audit(
    client, facility, other_facility, staff_user, client_identified, case_filter_type, boundary
):
    match = filtered_case(facility, staff_user, client_identified, case_filter_type, "Fall", {"freigabe": True})
    field = case_filter_type.fields.get(field_template__slug="freigabe").field_template
    if boundary == "high_type":
        case_filter_type.sensitivity = DocumentType.Sensitivity.HIGH
        case_filter_type.save()
    elif boundary == "high_field":
        field.sensitivity = DocumentType.Sensitivity.HIGH
        field.save()
    elif boundary == "encrypted":
        field.is_encrypted = True
        field.save()
    elif boundary == "foreign":
        case_filter_type = DocumentType.objects.create(
            facility=other_facility, name="Fremder Typ", entity_type=DocumentType.EntityType.CASE
        )
    elif boundary == "event_type":
        case_filter_type = DocumentType.objects.create(facility=facility, name="Ereignistyp")
    else:
        case_filter_type.is_active = False
        case_filter_type.save()
    client.force_login(staff_user)
    baseline = client.get(reverse("core:case_list"), {"doc_type": str(case_filter_type.pk)})
    response = client.get(reverse("core:case_list"), {"doc_type": str(case_filter_type.pk), "f.freigabe": "1"})
    assert response_ids(response) == response_ids(baseline) == {match.pk}
    if boundary in {"high_type", "high_field", "encrypted", "inactive"}:
        assert b"Freigabe" not in response.content
    assert not AuditLog.objects.filter(action="list_field_filter").exists()


def test_case_type_chip_removes_own_fields_but_keeps_event_filter(
    client, facility, staff_user, client_identified, case_filter_type, doc_type_contact
):
    client.force_login(staff_user)
    response = client.get(
        reverse("core:case_list"),
        {"doc_type": str(case_filter_type.pk), "f.freigabe": "1", "e.doc_type": str(doc_type_contact.pk)},
    )
    chip = next(chip for chip in response.context["active_filters"] if chip["key"] == "doc_type")
    remaining = parse_qs(urlsplit(chip["remove_url"]).query)
    assert "doc_type" not in remaining
    assert "f.freigabe" not in remaining
    assert remaining["e.doc_type"] == [str(doc_type_contact.pk)]


def test_case_type_change_discards_previous_fields(client, staff_user, facility, case_filter_type):
    other = DocumentType.objects.create(facility=facility, name="Anderer Falltyp", entity_type="case")
    DocumentTypeField.objects.create(
        document_type=other, field_template=case_filter_type.fields.get(field_template__slug="freigabe").field_template
    )
    client.force_login(staff_user)
    response = client.get(
        reverse("core:case_list"),
        {"doc_type": str(other.pk), "f.doc_type_origin": str(case_filter_type.pk), "f.freigabe": "1"},
    )
    assert "f.freigabe" not in response.context["pagination_params"]
    assert not AuditLog.objects.filter(action="list_field_filter").exists()


def test_case_contact_filter_requires_same_visible_live_assigned_event(
    client, facility, staff_user, client_identified, case_filter_type, doc_type_contact
):
    now = timezone.now()
    match = filtered_case(facility, staff_user, client_identified, case_filter_type, "Ziel", {})
    split = filtered_case(facility, staff_user, client_identified, case_filter_type, "Ziel geteilt", {})
    unassigned = filtered_case(facility, staff_user, client_identified, case_filter_type, "Ziel ohne Eintrag", {})
    for case, duration, occurred, deleted in [
        (match, 20, now, False),
        (split, 20, now - timedelta(days=30), False),
        (split, 5, now, False),
        (None, 20, now, False),
        (unassigned, 20, now, True),
    ]:
        Event.objects.create(
            facility=facility,
            created_by=staff_user,
            client=client_identified,
            case=case,
            document_type=doc_type_contact,
            occurred_at=occurred,
            is_deleted=deleted,
            data_json={"dauer": duration},
        )
    client.force_login(staff_user)
    response = client.get(
        reverse("core:case_list"),
        {
            "e.doc_type": str(doc_type_contact.pk),
            "e.f.dauer.min": "10",
            "e.date_from": now.date().isoformat(),
            "q": "Ziel",
            "status": "open",
        },
    )
    assert response_ids(response) == {match.pk}
    log = AuditLog.objects.get(action="list_field_filter")
    assert log.detail["list"] == "cases"
    assert log.detail["count"] == 1
    assert log.detail["event_field_slugs"] == ["dauer"]
    assert "20" not in str(log.detail)


def test_case_filters_replace_panel_on_htmx_and_restore_full_history(client, staff_user, case_filter_type):
    client.force_login(staff_user)
    params = {"doc_type": str(case_filter_type.pk)}
    response = client.get(reverse("core:case_list"), params, HTTP_HX_REQUEST="true")
    assert b'id="case-filters"' in response.content
    assert b'hx-swap-oob="outerHTML"' in response.content
    restored = client.get(
        reverse("core:case_list"), params, HTTP_HX_REQUEST="true", HTTP_HX_HISTORY_RESTORE_REQUEST="true"
    )
    assert b"<html" in restored.content


def test_sole_case_type_hidden_control_only_qualifies_field_conditions(
    client, facility, staff_user, client_identified, case_filter_type
):
    typed = filtered_case(facility, staff_user, client_identified, case_filter_type, "Suche", {})
    untyped = filtered_case(facility, staff_user, client_identified, None, "Suche ohne Typ", {})
    client.force_login(staff_user)
    response = client.get(
        reverse("core:case_list"),
        {"q": "Suche", "doc_type": str(case_filter_type.pk), "f.doc_type_origin": str(case_filter_type.pk)},
    )
    assert response_ids(response) == {typed.pk, untyped.pk}
    assert "doc_type" not in parse_qs(response.context["pagination_params"])
    assert not AuditLog.objects.filter(action="list_field_filter").exists()


def test_case_list_field_filter_query_budget_is_independent_of_page_size(
    client, facility, staff_user, client_identified, case_filter_type, monkeypatch
):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from core.views.cases import CaseListView

    for title in ("Erster", "Zweiter", "Dritter"):
        filtered_case(facility, staff_user, client_identified, case_filter_type, title, {"freigabe": True})
    client.force_login(staff_user)
    params = {"doc_type": str(case_filter_type.pk), "f.freigabe": "1"}
    client.get(reverse("core:case_list"), params)
    counts = []
    for size in (1, 25):
        monkeypatch.setattr(CaseListView, "page_size", size)
        with CaptureQueriesContext(connection) as captured:
            response = client.get(reverse("core:case_list"), params)
        assert response.context["cases"].paginator.count == 3
        counts.append(len(captured))
    assert counts[0] == counts[1]
    assert counts[0] <= 25


@pytest.mark.parametrize("role", ["staff_user", "lead_user"])
def test_related_contact_type_visibility_prevents_membership_disclosure(
    client, request, facility, staff_user, client_identified, case_filter_type, role
):
    restricted = DocumentType.objects.create(
        facility=facility, name="Vertraulicher Eintrag", sensitivity=DocumentType.Sensitivity.HIGH
    )
    matching = filtered_case(facility, staff_user, client_identified, case_filter_type, "Mit Eintrag", {})
    other = filtered_case(facility, staff_user, client_identified, case_filter_type, "Ohne Eintrag", {})
    Event.objects.create(
        facility=facility,
        client=client_identified,
        case=matching,
        document_type=restricted,
        occurred_at=timezone.now(),
        created_by=staff_user,
    )
    client.force_login(request.getfixturevalue(role))
    response = client.get(reverse("core:case_list"), {"e.doc_type": str(restricted.pk)})
    expected = {matching.pk} if role == "lead_user" else {matching.pk, other.pk}
    assert response_ids(response) == expected
    assert ("Vertraulicher Eintrag" in response.content.decode()) == (role == "lead_user")
    assert AuditLog.objects.filter(action="list_field_filter").count() == (role == "lead_user")
