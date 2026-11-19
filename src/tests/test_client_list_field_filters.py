"""Person-list field and related-contact filters share the case query boundary."""

from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.http import QueryDict
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Client, DocumentType, DocumentTypeField, Event, FieldTemplate

pytestmark = pytest.mark.django_db


@pytest.fixture
def person_filter_type(facility):
    document_type = DocumentType.objects.create(facility=facility, name="Personenfilter", entity_type="client")
    options = [{"slug": value, "label": value.upper()} for value in ("a", "b", "c")]
    for name, kind in [
        ("Versichert", "boolean"),
        ("Wohnform", "select"),
        ("Hilfen", "multi_select"),
        ("Anzahl", "number"),
        ("Stichtag", "date"),
    ]:
        field = FieldTemplate.objects.create(
            facility=facility,
            name=name,
            field_type=kind,
            sensitivity="normal",
            is_encrypted=False,
            options_json=options if kind in {"select", "multi_select"} else [],
        )
        DocumentTypeField.objects.create(document_type=document_type, field_template=field)
    return document_type


def test_person_adapter_uses_the_shared_field_contract(facility, staff_user, person_filter_type):
    from core.services.entity_list_filters import apply_entity_list_filters, resolve_entity_list_filters

    matching = Client.objects.create(
        facility=facility,
        pseudonym="Treffer",
        document_type=person_filter_type,
        data_json={"versichert": True},
        contact_stage="qualified",
    )
    Client.objects.create(facility=facility, pseudonym="Ohne Typ")
    params = QueryDict(f"doc_type={person_filter_type.pk}&f.versichert=1")
    context = resolve_entity_list_filters(params, facility, staff_user, DocumentType.EntityType.CLIENT)
    assert context["filters"] == {"doc_type": str(person_filter_type.pk), "f.versichert": "1"}
    filtered = apply_entity_list_filters(Client.objects.for_facility(facility), facility, staff_user, context)
    assert list(filtered.values_list("pk", flat=True)) == [matching.pk]


def test_own_and_contact_chips_distinguish_the_same_reused_field(
    facility, staff_user, person_filter_type, doc_type_contact
):
    from core.services.entity_list_filters import entity_list_active_filters, resolve_entity_list_filters

    field = person_filter_type.fields.get(field_template__slug="versichert").field_template
    DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=field)
    state = resolve_entity_list_filters(
        {
            "doc_type": str(person_filter_type.pk),
            "f.versichert": "1",
            "e.doc_type": str(doc_type_contact.pk),
            "e.f.versichert": "1",
        },
        facility,
        staff_user,
        DocumentType.EntityType.CLIENT,
    )
    chips = {chip["key"]: chip for chip in entity_list_active_filters(state)}
    assert chips["f.versichert"]["label"] != chips["e.f.versichert"]["label"]
    assert "Kontakt-Eintrag" in chips["e.f.versichert"]["label"]
    remaining = parse_qs(urlsplit(chips["e.f.versichert"]["remove_url"]).query)
    assert remaining["f.versichert"] == ["1"] and "e.f.versichert" not in remaining


def person(facility, document_type, name, data=None, **kwargs):
    return Client.objects.create(
        facility=facility,
        pseudonym=name,
        document_type=document_type,
        data_json=data or {},
        contact_stage="qualified",
        **kwargs,
    )


def person_ids(response):
    assert response.status_code == 200
    return {entry.pk for entry in response.context["clients"]}


@pytest.mark.parametrize(
    "params,matching,other",
    [
        ({"f.versichert": "1"}, {"versichert": True}, {"versichert": False}),
        ({"f.versichert": "0"}, {}, {"versichert": True}),
        ({"f.wohnform": ["a", "b"]}, {"wohnform": "b"}, {"wohnform": "c"}),
        ({"f.hilfen": ["a"]}, {"hilfen": ["a", "c"]}, {"hilfen": ["b"]}),
        ({"f.anzahl.min": "1.5", "f.anzahl.max": "2.5"}, {"anzahl": 2.5}, {"anzahl": 4}),
        ({"f.stichtag.from": "2026-01-01", "f.stichtag.to": "2026-01-31"}, {"stichtag": "2026-01-31"}, {}),
        ({"f.wohnform": "-"}, {"wohnform": None}, {"wohnform": "a"}),
    ],
)
def test_person_list_filters_preserve_type_and_existing_metadata(
    client, facility, staff_user, person_filter_type, params, matching, other
):
    match = person(facility, person_filter_type, "Ziel", matching)
    person(facility, person_filter_type, "Ziel anderer", other)
    person(facility, None, "Ziel ohne Typ")
    person(facility, person_filter_type, "Andere Suche", matching)
    person(facility, person_filter_type, "Ziel falsches Alter", matching, age_cluster="u18")
    client.force_login(staff_user)
    response = client.get(
        reverse("core:client_list"),
        {"doc_type": str(person_filter_type.pk), "q": "Ziel", "stage": "qualified", "age": "unknown", **params},
    )
    assert person_ids(response) == {match.pk}
    canonical = parse_qs(response.context["pagination_params"])
    for key, value in params.items():
        assert canonical[key] == (value if isinstance(value, list) else [value])


@pytest.mark.parametrize("boundary", ["type", "field", "encrypted", "filter_switch", "foreign", "case", "inactive"])
def test_person_list_discards_forbidden_fields_and_types_without_audit(
    client, facility, other_facility, staff_user, person_filter_type, boundary
):
    match = person(facility, person_filter_type, "Ziel", {"versichert": True})
    field = person_filter_type.fields.get(field_template__slug="versichert").field_template
    if boundary == "type":
        person_filter_type.sensitivity = "high"
        person_filter_type.save()
    elif boundary == "field":
        field.sensitivity = "high"
        field.save()
    elif boundary == "encrypted":
        field.is_encrypted = True
        field.save()
    elif boundary == "filter_switch":
        field.is_filterable = False
        field.save()
    elif boundary == "foreign":
        person_filter_type = DocumentType.objects.create(facility=other_facility, name="Fremd", entity_type="client")
    elif boundary == "case":
        person_filter_type = DocumentType.objects.create(facility=facility, name="Falsche Entität", entity_type="case")
    else:
        person_filter_type.is_active = False
        person_filter_type.save()
    client.force_login(staff_user)
    baseline = client.get(reverse("core:client_list"), {"doc_type": str(person_filter_type.pk)})
    response = client.get(reverse("core:client_list"), {"doc_type": str(person_filter_type.pk), "f.versichert": "1"})
    assert person_ids(response) == person_ids(baseline) == {match.pk}
    assert not AuditLog.objects.filter(action="list_field_filter").exists()
    if boundary not in {"foreign", "case"}:
        assert b"Versichert" not in response.content


def test_person_filter_audits_all_states_once_without_values_or_record_ids(
    client, facility, staff_user, person_filter_type
):
    entry = person(facility, person_filter_type, "Ziel", {"wohnform": "a"})
    client.force_login(staff_user)
    for value, page in [("a", ""), ("a", "2"), ("b", ""), ("a", "")]:
        response = client.get(
            reverse("core:client_list"), {"doc_type": str(person_filter_type.pk), "f.wohnform": value, "page": page}
        )
        assert response.status_code == 200
    logs = list(AuditLog.objects.filter(action="list_field_filter"))
    assert len(logs) == 2
    assert all(log.target_id == "" and log.detail["list"] == "clients" for log in logs)
    assert all(log.detail["field_slugs"] == ["wohnform"] for log in logs)
    assert str(entry.pk) not in str([log.detail for log in logs])
    assert "wohnform" not in str(dict(client.session))
    assert all("a" not in log.detail.values() for log in logs)


def test_person_related_contact_conditions_apply_to_one_visible_live_entry(
    client, facility, staff_user, person_filter_type, doc_type_contact
):
    now = timezone.now()
    match = person(facility, person_filter_type, "Ziel")
    split = person(facility, person_filter_type, "Ziel geteilt")
    deleted = person(facility, person_filter_type, "Ziel gelöscht")
    for entry, duration, occurred, is_deleted in [
        (match, 20, now, False),
        (split, 20, now - timedelta(days=90), False),
        (split, 5, now, False),
        (deleted, 20, now, True),
        (None, 20, now, False),
    ]:
        Event.objects.create(
            facility=facility,
            client=entry,
            document_type=doc_type_contact,
            created_by=staff_user,
            occurred_at=occurred,
            is_deleted=is_deleted,
            data_json={"dauer": duration},
        )
    client.force_login(staff_user)
    response = client.get(
        reverse("core:client_list"),
        {
            "e.doc_type": str(doc_type_contact.pk),
            "e.f.dauer.min": "10",
            "e.date_from": now.date().isoformat(),
            "q": "Ziel",
        },
    )
    assert person_ids(response) == {match.pk}
    log = AuditLog.objects.get(action="list_field_filter")
    assert log.detail["event_field_slugs"] == ["dauer"]
    assert log.detail["event_document_type"] == doc_type_contact.name
    assert log.detail["count"] == 1


def test_contact_field_exclusion_still_requires_a_matching_visible_contact(
    client, facility, staff_user, person_filter_type, doc_type_contact
):
    field = person_filter_type.fields.get(field_template__slug="wohnform").field_template
    DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=field)
    match = person(facility, person_filter_type, "Ziel")
    excluded = person(facility, person_filter_type, "Nicht passend")
    person(facility, person_filter_type, "Ohne Kontakt")
    for entry, value, deleted in ((match, "b", False), (excluded, "a", False), (excluded, "b", True)):
        Event.objects.create(
            facility=facility,
            client=entry,
            document_type=doc_type_contact,
            created_by=staff_user,
            occurred_at=timezone.now(),
            is_deleted=deleted,
            data_json={"wohnform": value},
        )
    client.force_login(staff_user)
    response = client.get(
        reverse("core:client_list"), {"e.doc_type": str(doc_type_contact.pk), "e.f.wohnform.not": "a"}
    )
    assert person_ids(response) == {match.pk}
    log = AuditLog.objects.get(action="list_field_filter")
    assert log.detail["event_field_slugs"] == ["wohnform"] and log.detail["count"] == 1


@pytest.mark.parametrize("role", ["assistant_user", "staff_user", "lead_user", "admin_user"])
def test_person_ban_switch_is_identical_to_badges_for_every_role(
    client, request, facility, staff_user, person_filter_type, role
):
    active = person(facility, person_filter_type, "Gültig")
    expired = person(facility, person_filter_type, "Abgelaufen")
    off = person(facility, person_filter_type, "Inaktiv")
    ban_type = DocumentType.objects.create(
        facility=facility, name="Hausverbot", system_type="ban", sensitivity="elevated", min_contact_stage="identified"
    )
    today = timezone.localdate()
    for entry, enabled, expiry in [
        (active, True, today),
        (expired, True, today - timedelta(days=1)),
        (off, False, today),
    ]:
        Event.objects.create(
            facility=facility,
            client=entry,
            document_type=ban_type,
            created_by=staff_user,
            occurred_at=timezone.now(),
            data_json={"aktiv": enabled, "bis": expiry.isoformat()},
        )
    client.force_login(request.getfixturevalue(role))
    ordinary = client.get(reverse("core:client_list"))
    assert ordinary.context["banned_client_ids"] == {active.pk}
    assert ordinary.content.count(b'data-testid="client-row-ban-badge"') == 1
    filtered = client.get(reverse("core:client_list"), {"active_bans": "1"})
    assert person_ids(filtered) == {active.pk}
    assert not AuditLog.objects.filter(action="list_field_filter").exists()
    ban_type.is_active = False
    ban_type.save()
    unavailable = client.get(reverse("core:client_list"), {"active_bans": "1"})
    assert person_ids(unavailable) == {active.pk, expired.pk, off.pk}
    assert b'name="active_bans"' not in unavailable.content


def test_person_chips_and_panel_restore_full_history(
    client, facility, staff_user, person_filter_type, doc_type_contact
):
    client.force_login(staff_user)
    params = {"doc_type": str(person_filter_type.pk), "f.versichert": "1", "e.doc_type": str(doc_type_contact.pk)}
    response = client.get(reverse("core:client_list"), params, HTTP_HX_REQUEST="true")
    assert response.status_code == 200
    assert b'id="client-filters"' in response.content
    # Refs #2946: the loading indicator stays beside the heading, outside the swapped parts.
    assert b'id="client-table-spinner"' not in response.content
    assert b'id="client-field-filters" data-filter-panel-state' in response.content
    assert b'hx-swap-oob="outerHTML"' in response.content
    chip = next(item for item in response.context["active_filters"] if item["key"] == "doc_type")
    remaining = parse_qs(urlsplit(chip["remove_url"]).query)
    assert "doc_type" not in remaining and "f.versichert" not in remaining
    assert remaining["e.doc_type"] == [str(doc_type_contact.pk)]
    restored = client.get(
        reverse("core:client_list"), params, HTTP_HX_REQUEST="true", HTTP_HX_HISTORY_RESTORE_REQUEST="true"
    )
    assert b"<html" in restored.content


@pytest.mark.parametrize(
    "role,type_level,field_level,allowed",
    [
        ("assistant_user", "normal", "elevated", False),
        ("staff_user", "normal", "elevated", True),
        ("staff_user", "high", "normal", False),
        ("lead_user", "high", "normal", True),
    ],
)
def test_person_field_panel_and_results_follow_effective_role_level(
    client, request, facility, person_filter_type, role, type_level, field_level, allowed
):
    yes = person(facility, person_filter_type, "Ja", {"versichert": True})
    no = person(facility, person_filter_type, "Nein", {"versichert": False})
    field = person_filter_type.fields.get(field_template__slug="versichert").field_template
    field.sensitivity = field_level
    field.save()
    person_filter_type.sensitivity = type_level
    person_filter_type.save()
    client.force_login(request.getfixturevalue(role))
    response = client.get(reverse("core:client_list"), {"doc_type": str(person_filter_type.pk), "f.versichert": "1"})
    assert person_ids(response) == ({yes.pk} if allowed else {yes.pk, no.pk})
    assert (b"Versichert" in response.content) == allowed
    assert AuditLog.objects.filter(action="list_field_filter").count() == int(allowed)


def test_person_list_filter_query_count_is_independent_of_page_size(
    client, facility, staff_user, person_filter_type, monkeypatch
):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from core.views.clients import ClientListView

    for name in ("Erste", "Zweite", "Dritte"):
        person(facility, person_filter_type, name, {"versichert": True})
    client.force_login(staff_user)
    params = {"doc_type": str(person_filter_type.pk), "f.versichert": "1"}
    client.get(reverse("core:client_list"), params)
    counts = []
    for size in (1, 25):
        monkeypatch.setattr(ClientListView, "page_size", size)
        with CaptureQueriesContext(connection) as queries:
            response = client.get(reverse("core:client_list"), params)
        assert response.context["clients"].paginator.count == 3
        counts.append(len(queries))
    assert counts[0] == counts[1]
    assert counts[0] <= 30


def test_saved_person_definition_resolution_reads_configuration_only(
    facility, staff_user, person_filter_type, monkeypatch
):
    from core.services import entity_list_filters

    DocumentType.objects.create(facility=facility, name="Hausverbot", system_type="ban", min_contact_stage="identified")

    def forbidden_query(_facility):
        raise AssertionError("Resolving a saved definition must not read domain rows")

    monkeypatch.setattr(entity_list_filters, "active_ban_client_ids", forbidden_query)
    context = entity_list_filters.resolve_entity_list_filters(
        QueryDict("active_bans=1"), facility, staff_user, DocumentType.EntityType.CLIENT
    )
    assert context["filters"] == {"active_bans": "1"}


def test_entity_filter_audit_session_history_is_bounded(facility, staff_user, person_filter_type):
    from django.test import RequestFactory

    from core.services.entity_list_filters import audit_entity_list_filters, resolve_entity_list_filters

    request = RequestFactory().get("/clients/")
    request.user = staff_user
    request.current_facility = facility
    previous = [f"{value:064x}" for value in range(256)]
    request.session = {"client_field_filter_audits": previous}
    context = resolve_entity_list_filters(
        QueryDict(f"doc_type={person_filter_type.pk}&f.versichert=1"), facility, staff_user, "client"
    )
    audit_entity_list_filters(request, context, 0)
    history = request.session["client_field_filter_audits"]
    assert len(history) == 256
    assert history[:-1] == previous[1:]
    assert all(len(fingerprint) == 64 for fingerprint in history)


def test_ban_filter_reuses_candidate_ids_while_ordinary_badges_stay_page_bounded(
    client, facility, staff_user, person_filter_type, monkeypatch
):
    from core.services import entity_list_filters
    from core.services.system.bans import active_ban_client_ids
    from core.views import clients as client_views

    entries = [person(facility, person_filter_type, name) for name in ("Ziel A", "Ziel B", "Andere")]
    ban_type = DocumentType.objects.create(
        facility=facility, name="Hausverbot", system_type="ban", min_contact_stage="identified"
    )
    for entry in entries:
        Event.objects.create(
            facility=facility,
            client=entry,
            document_type=ban_type,
            created_by=staff_user,
            occurred_at=timezone.now(),
            data_json={"aktiv": True},
        )
    calls = []

    def tracked_bans(facility, candidates):
        candidates = list(candidates)
        calls.append({entry.pk for entry in candidates})
        return active_ban_client_ids(facility, candidates)

    monkeypatch.setattr(client_views.ClientListView, "page_size", 1)
    monkeypatch.setattr(client_views, "active_ban_client_ids", tracked_bans)
    monkeypatch.setattr(entity_list_filters, "active_ban_client_ids", tracked_bans)
    client.force_login(staff_user)
    ordinary = client.get(reverse("core:client_list"), {"q": "Ziel"})
    assert person_ids(ordinary) == {entries[0].pk}
    assert calls == [{entries[0].pk}]
    calls.clear()
    filtered = client.get(reverse("core:client_list"), {"q": "Ziel", "active_bans": "1"})
    assert person_ids(filtered) == {entries[0].pk}
    assert calls == [{entries[0].pk, entries[1].pk}]
