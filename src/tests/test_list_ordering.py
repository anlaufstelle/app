"""Ordering uses readable scalar values before pagination."""

import pytest
from django.core.exceptions import ValidationError
from django.test import RequestFactory

from core.constants import PERSON_LIST_COLLATION
from core.models import Client, DocumentTypeField, FieldTemplate
from core.services.list_ordering import apply_list_ordering, resolve_ordering

pytestmark = pytest.mark.django_db


def request_for(user, facility, sort):
    request = RequestFactory().get("/clients/", {"sort": sort})
    request.user, request.current_facility = user, facility
    return request


@pytest.mark.parametrize("sort", ["own:base:id", "-own:base:id"])
def test_editorial_list_does_not_accept_the_hidden_id_sort(client, lead_user, sort):
    from django.urls import reverse

    client.force_login(lead_user)
    response = client.get(reverse("core:knowledge_editorial"), {"sort": sort})
    assert response.status_code == 200
    assert response.wsgi_request.list_sort == ""
    assert resolve_ordering(lead_user.facility, lead_user, "knowledge", sort) == ""
    with pytest.raises(ValidationError):
        resolve_ordering(lead_user.facility, lead_user, "knowledge", sort, strict=True)
    assert resolve_ordering(lead_user.facility, lead_user, "knowledge", "own:base:title") == "own:base:title"


@pytest.mark.parametrize(
    "kind,values,expected",
    [
        ("number", [10, 2, None, "wrong", 0], [0, 2, 10]),
        ("date", ["2026-10-01", "2026-02-01", None, "2026-02-31", "wrong"], ["2026-02-01", "2026-10-01"]),
        ("text", ["Zulu", "Alpha", None, ["wrong"], ""], ["Alpha", "Zulu"]),
        ("boolean", [True, False, None, "wrong", []], [False, True]),
        ("select", ["z", "a", None, [], ""], ["a", "z"]),
    ],
)
def test_scalar_order_is_typed_and_nulls_last(facility, staff_user, doc_type_client_profile, kind, values, expected):
    field = FieldTemplate.objects.create(
        facility=facility,
        name="Order",
        field_type=kind,
        is_filterable=False,
        options_json=[{"slug": "z", "label": "Zulu"}, {"slug": "a", "label": "Alpha"}] if kind == "select" else [],
    )
    DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    rows = [
        Client.objects.create(
            facility=facility,
            pseudonym=f"Row {i}",
            document_type=doc_type_client_profile,
            data_json={field.slug: value},
        )
        for i, value in enumerate(values)
    ]
    qs = Client.objects.filter(pk__in=[row.pk for row in rows])
    key = f"own:field:{field.pk}"
    for direction, ordered in [("", expected), ("-", list(reversed(expected)))]:
        result = list(apply_list_ordering(qs, request_for(staff_user, facility, direction + key), "clients"))
        assert [row.data_json[field.slug] for row in result[: len(expected)]] == ordered
        assert [row.pk for row in result[len(expected) :]] == sorted(
            row.pk for row in rows if row.pk not in [r.pk for r in result[: len(expected)]]
        )


def test_invalid_and_forbidden_sort_falls_back(facility, staff_user, doc_type_client_profile):
    for attrs in [
        {"is_encrypted": True},
        {"show_in_read_views": False},
        {"sensitivity": "high"},
        {"field_type": "multi_select"},
    ]:
        field = FieldTemplate.objects.create(facility=facility, name=str(attrs), **attrs)
        DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
        key = f"own:field:{field.pk}"
        assert resolve_ordering(facility, staff_user, "clients", key) == ""
        with pytest.raises(ValidationError):
            resolve_ordering(facility, staff_user, "clients", key, strict=True)
    assert resolve_ordering(facility, staff_user, "clients", "data_json__secret") == ""


def test_current_assignment_and_type_guard_every_row(facility, staff_user, doc_type_client_profile):
    from core.models import DocumentType

    field = FieldTemplate.objects.create(
        facility=facility, name="Historical", field_type="number", is_active=False, sensitivity="elevated"
    )
    DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    doc_type_client_profile.is_active = False
    doc_type_client_profile.save()
    hidden_type = DocumentType.objects.create(facility=facility, name="High", entity_type="client", sensitivity="high")
    unassigned_type = DocumentType.objects.create(facility=facility, name="Other", entity_type="client")
    DocumentTypeField.objects.create(document_type=hidden_type, field_template=field)
    rows = [
        Client.objects.create(facility=facility, pseudonym=str(i), document_type=doc, data_json={field.slug: value})
        for i, (doc, value) in enumerate(
            [(hidden_type, -100), (unassigned_type, -50), (doc_type_client_profile, 10), (None, -10)]
        )
    ]
    key = f"own:field:{field.pk}"
    assert resolve_ordering(facility, staff_user, "clients", key, strict=True) == key
    qs = Client.objects.filter(pk__in=[row.pk for row in rows])
    for token in (key, "-" + key, key + ":" + str(doc_type_client_profile.pk)):
        result = list(apply_list_ordering(qs, request_for(staff_user, facility, token), "clients"))
        assert result[0].pk == rows[2].pk
        assert [row.pk for row in result[1:]] == sorted(row.pk for row in rows if row != rows[2])
    field.show_in_read_views = False
    field.save()
    assert resolve_ordering(facility, staff_user, "clients", key) == ""


def test_related_person_values_are_null_when_unreadable(
    facility, staff_user, doc_type_contact, doc_type_client_profile
):
    from django.utils import timezone

    from core.models import DocumentType, Event

    hidden_type = DocumentType.objects.create(facility=facility, name="High", entity_type="client", sensitivity="high")
    people = [
        Client.objects.create(facility=facility, pseudonym=name, document_type=doc)
        for name, doc in [("Alpha hidden", hidden_type), ("Zulu visible", doc_type_client_profile)]
    ]
    events = [
        Event.objects.create(
            facility=facility, document_type=doc_type_contact, client=person, occurred_at=timezone.now()
        )
        for person in people
    ]
    qs = Event.objects.filter(pk__in=[row.pk for row in events])
    key = "client:base:pseudonym"
    for value in (key, "-" + key):
        result = list(apply_list_ordering(qs, request_for(staff_user, facility, value), "events"))
        assert [row.pk for row in result] == [events[1].pk, events[0].pk]


def test_sorted_person_pages_are_complete_stable_and_preserve_state(client, facility, staff_user, monkeypatch):
    import re
    from html import unescape
    from urllib.parse import parse_qs, urlsplit

    from core.models import PersonalListColumns
    from core.views.clients import ClientListView

    monkeypatch.setattr(ClientListView, "page_size", 2)
    rows = [Client.objects.create(facility=facility, pseudonym=f"Person {i}") for i in range(5)]
    PersonalListColumns.objects.create(
        facility=facility, owner=staff_user, list_kind="clients", columns=["own:base:pseudonym"]
    )
    client.force_login(staff_user)
    params = {"sort": "-own:base:pseudonym", "q": "Person", "stage": "", "cols": "default"}
    first = client.get("/clients/", params)
    assert first.status_code == 200
    assert [row.pk for row in first.context["clients"]] == [rows[4].pk, rows[3].pk]
    assert parse_qs(first.context["pagination_params"])["sort"] == [params["sort"]]
    second = client.get("/clients/", {**params, "page": 2}, HTTP_HX_REQUEST="true")
    assert [row.pk for row in second.context["clients"]] == [rows[2].pk, rows[1].pk]
    html = second.content.decode()
    assert 'aria-sort="descending"' in html
    assert '<option value="-own:base:pseudonym" selected>' in html
    links = re.findall(r'href="([^"]+)"[^>]*data-testid="list-sort-header">Pseudonym', html)
    link = parse_qs(urlsplit(unescape(links[0])).query)
    # Refs #2946: the header cycles ascending, descending, default order.
    assert "sort" not in link
    assert "page" not in link
    assert link["q"] == ["Person"]
    assert link["cols"] == ["default"]


def test_equal_values_have_stable_unique_tiebreak(facility, staff_user):
    rows = [Client.objects.create(facility=facility, pseudonym=str(i)) for i in range(4)]
    qs = Client.objects.filter(pk__in=[row.pk for row in rows])
    for token in ("own:base:stage", "-own:base:stage"):
        result = apply_list_ordering(qs, request_for(staff_user, facility, token), "clients")
        assert list(result[:2].values_list("pk", flat=True)) + list(result[2:].values_list("pk", flat=True)) == sorted(
            row.pk for row in rows
        )


def test_default_does_not_query_catalogue(facility, staff_user, django_assert_num_queries):
    from core.services.list_ordering import ordering_context

    request = request_for(staff_user, facility, "")
    qs = Client.objects.order_by("pseudonym")
    with django_assert_num_queries(0):
        assert apply_list_ordering(qs, request, "clients") is qs
        assert ordering_context(request, "clients")["list_ordering"]["options"]


def test_contacts_sorted_across_days_keep_display_order(client, facility, staff_user, doc_type_contact):
    from datetime import timedelta

    from django.utils import timezone

    from core.models import Event

    people = [Client.objects.create(facility=facility, pseudonym=name) for name in ["Alpha", "Bravo", "Charlie"]]
    rows = [
        Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            client=person,
            occurred_at=timezone.now() - timedelta(days=i % 2),
        )
        for i, person in enumerate(people)
    ]
    client.force_login(staff_user)
    response = client.get("/events/", {"sort": "client:base:pseudonym", "range": "all"})
    assert response.status_code == 200
    assert [row.pk for row in response.context["events"]] == [row.pk for row in rows]
    assert [row.pk for group in response.context["day_groups"] for row in group["events"]] == [row.pk for row in rows]
    assert b"data-event-day=" not in response.content


@pytest.mark.parametrize(
    "kind,route,key",
    [("cases", "case_list", "own:base:title"), ("field_templates", "config_fieldtemplate_list", "own:base:name")],
)
def test_other_lists_apply_sorting(client, facility, admin_user, client_qualified, kind, route, key):
    from django.urls import reverse

    from core.models import Case

    if kind == "cases":
        rows = [
            Case.objects.create(facility=facility, client=client_qualified, title=name) for name in ["Alpha", "Zulu"]
        ]
    else:
        rows = [FieldTemplate.objects.create(facility=facility, name=name) for name in ["Alpha", "Zulu"]]
    client.force_login(admin_user)
    response = client.get(reverse("core:" + route), {"sort": "-" + key})
    assert response.status_code == 200
    assert [row.pk for row in response.context[kind]] == [row.pk for row in reversed(rows)]
    assert 'aria-sort="descending"' in response.content.decode()


def test_scalar_order_survives_filtering_projection_and_paging(
    client, facility, staff_user, doc_type_client_profile, monkeypatch
):
    from core.models import PersonalListColumns
    from core.views.clients import ClientListView

    monkeypatch.setattr(ClientListView, "page_size", 2)
    field = FieldTemplate.objects.create(facility=facility, name="Score", field_type="number", is_filterable=True)
    DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    rows = [
        Client.objects.create(
            facility=facility,
            pseudonym=f"Person {i}",
            document_type=doc_type_client_profile,
            data_json={field.slug: value},
        )
        for i, value in enumerate([100, 9, 3, 20])
    ]
    key = f"own:field:{field.pk}"
    PersonalListColumns.objects.create(facility=facility, owner=staff_user, list_kind="clients", columns=[key])
    client.force_login(staff_user)
    params = {"sort": key, "doc_type": str(doc_type_client_profile.pk), "f.score.min": "5"}
    response = client.get("/clients/", params)
    assert response.status_code == 200
    assert [row.pk for row in response.context["clients"]] == [rows[1].pk, rows[3].pk]
    response = client.get("/clients/", {**params, "page": 2})
    assert [row.pk for row in response.context["clients"]] == [rows[0].pk]


def test_saved_selection_and_sort_survive_chips_and_period_links(client, facility, staff_user):
    from urllib.parse import parse_qs, urlsplit

    from core.services.saved_list_filters import make_definition, mutate_saved_filter

    saved = mutate_saved_filter(
        facility,
        staff_user,
        "events",
        "create",
        name="Mine",
        definition=make_definition("events", {"mine": "1"}, facility, staff_user),
    )
    client.force_login(staff_user)
    params = {
        "mine": "1",
        "saved": str(saved.pk),
        "saved_revision": "1",
        "sort": "-own:base:occurred_at",
        "cols": "default",
    }
    response = client.get("/events/", params)
    assert response.status_code == 200
    links = [(chip["remove_url"]) for chip in response.context["active_filters"]]
    links += [item["url"] for item in response.context["period_segments"]]
    for link in links:
        query = parse_qs(urlsplit(link).query)
        assert query["sort"] == [params["sort"]]
        assert query["saved"] == [str(saved.pk)]
        assert query["cols"] == ["default"]


def test_assistant_has_no_case_sort_control(client, assistant_user):
    client.force_login(assistant_user)
    response = client.get("/events/")
    assert response.status_code == 200
    assert "case:base:title" not in response.content.decode()


def test_anonymous_contact_cannot_sort_by_linked_person(facility, staff_user, doc_type_contact):
    from django.utils import timezone

    from core.models import Event

    anonymous = Event.objects.create(
        facility=facility, document_type=doc_type_contact, is_anonymous=True, occurred_at=timezone.now()
    )
    person = Client.objects.create(facility=facility, pseudonym="Zulu")
    visible = Event.objects.create(
        facility=facility, document_type=doc_type_contact, client=person, occurred_at=timezone.now()
    )
    qs = Event.objects.filter(pk__in=[anonymous.pk, visible.pk])
    for token in ("client:base:pseudonym", "-client:base:pseudonym"):
        assert list(
            apply_list_ordering(qs, request_for(staff_user, facility, token), "events").values_list("pk", flat=True)
        ) == [visible.pk, anonymous.pk]


def test_select_sorts_visible_labels_not_slugs(facility, staff_user, doc_type_client_profile):
    field = FieldTemplate.objects.create(
        facility=facility,
        name="Choice",
        field_type="select",
        options_json=[{"slug": "a", "label": "Zulu"}, {"slug": "z", "label": "Alpha"}],
    )
    DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    rows = [
        Client.objects.create(
            facility=facility, pseudonym=value, document_type=doc_type_client_profile, data_json={field.slug: value}
        )
        for value in ["a", "z"]
    ]
    result = apply_list_ordering(
        Client.objects.filter(pk__in=[row.pk for row in rows]),
        request_for(staff_user, facility, f"own:field:{field.pk}"),
        "clients",
    )
    assert list(result.values_list("pk", flat=True)) == [rows[1].pk, rows[0].pk]


def test_base_choices_sort_visible_labels(facility, staff_user):
    rows = [
        Client.objects.create(facility=facility, pseudonym=stage, contact_stage=stage)
        for stage in ["identified", "qualified"]
    ]
    result = apply_list_ordering(
        Client.objects.filter(pk__in=[row.pk for row in rows]),
        request_for(staff_user, facility, "own:base:stage"),
        "clients",
    )
    assert list(result.values_list("pk", flat=True)) == [rows[1].pk, rows[0].pk]


def test_dynamic_sort_audits_whole_result_without_values_or_subject_ids(
    client, facility, staff_user, doc_type_client_profile, monkeypatch
):
    from core.models import AuditLog
    from core.views.clients import ClientListView

    monkeypatch.setattr(ClientListView, "page_size", 1)
    field = FieldTemplate.objects.create(facility=facility, name="Score", field_type="number")
    DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    rows = [
        Client.objects.create(
            facility=facility,
            pseudonym="PRIVATE SUBJECT " + str(i),
            document_type=doc_type_client_profile,
            data_json={field.slug: 90001 + i},
        )
        for i in range(2)
    ]
    client.force_login(staff_user)
    key = f"own:field:{field.pk}"
    response = client.get("/clients/", {"sort": key})
    assert response.status_code == 200
    log = AuditLog.objects.get(action=AuditLog.Action.LIST_COLUMN_READ)
    assert log.detail == {
        "list": "clients",
        "purpose": "ordering",
        "columns": [key],
        "column_sources": ["own:client"],
        "count": 2,
    }
    for row in rows:
        assert str(row.pk) not in str(log.detail)
        assert row.pseudonym not in str(log.detail)
        assert str(row.data_json[field.slug]) not in str(log.detail)
    client.head("/clients/", {"sort": key})
    client.get("/clients/", {"sort": key, "q": "No matching person"})
    assert AuditLog.objects.filter(action=AuditLog.Action.LIST_COLUMN_READ).count() == 1


def test_creator_sort_matches_visible_and_accessible_canonical_names(client, facility, staff_user, doc_type_contact):
    import re

    from django.utils import timezone

    from core.models import Event, User
    from tests.test_event_list_templates import Elements

    creators = [
        User.objects.create_user(username=username, first_name=first_name, last_name="Creator", facility=facility)
        for username, first_name in [("aaa", "Zulu"), ("zzz", "Alpha")]
    ]
    events = [
        Event.objects.create(
            facility=facility, document_type=doc_type_contact, created_by=creator, occurred_at=timezone.now()
        )
        for creator in creators
    ]
    client.force_login(staff_user)
    response = client.get("/events/", {"sort": "own:base:created_by"})
    assert response.status_code == 200
    assert [event.pk for event in response.context["events"]] == [events[1].pk, events[0].pk]
    names = re.findall(
        r'data-feed-column="by"[^>]*>\s*<span class="truncate">([^<]+)</span>', response.content.decode()
    )
    assert names == [str(creators[1]), str(creators[0])]

    grouped = Elements(client.get("/events/").content)
    for event, creator in zip(events, creators, strict=True):
        toggle = grouped.find("button", **{"aria-controls": f"event-detail-{event.pk}"})[0]
        assert "Erfasst von: " + str(creator) in toggle["aria-label"]


@pytest.mark.parametrize("source", ["client", "case"])
@pytest.mark.parametrize("unreadable", ["deleted", "inactive_person", "hidden_type", "foreign_facility"])
def test_joined_dynamic_sources_remain_null_without_removing_rows(
    facility, other_facility, staff_user, doc_type_contact, source, unreadable
):
    from django.utils import timezone

    from core.models import Case, DocumentType, Event

    document_type = DocumentType.objects.create(facility=facility, name="Source", entity_type=source)
    hidden_type = DocumentType.objects.create(facility=facility, name="Hidden", entity_type=source, sensitivity="high")
    field = FieldTemplate.objects.create(facility=facility, name="Number", field_type="number", sensitivity="elevated")
    for doc in (document_type, hidden_type):
        DocumentTypeField.objects.create(document_type=doc, field_template=field)
    people = [Client.objects.create(facility=facility, pseudonym=f"Person {i}") for i in range(2)]
    targets = []
    events = []
    for index, person in enumerate(people):
        if source == "client":
            person.document_type = document_type
            person.data_json = {field.slug: 1 if index == 0 else 10}
            person.save()
            target = person
            event = Event.objects.create(
                facility=facility, document_type=doc_type_contact, client=person, occurred_at=timezone.now()
            )
        else:
            target = Case.objects.create(
                facility=facility,
                client=person,
                document_type=document_type,
                title=f"Case {index}",
                data_json={field.slug: 1 if index == 0 else 10},
            )
            event = Event.objects.create(
                facility=facility,
                document_type=doc_type_contact,
                case=target,
                is_anonymous=True,
                occurred_at=timezone.now(),
            )
        targets.append(target)
        events.append(event)
    if unreadable == "deleted":
        type(targets[0]).objects.filter(pk=targets[0].pk).update(is_deleted=True)
    elif unreadable == "inactive_person":
        Client.objects.filter(pk=people[0].pk).update(is_active=False)
    elif unreadable == "foreign_facility":
        type(targets[0]).objects.filter(pk=targets[0].pk).update(facility=other_facility)
    else:
        type(targets[0]).objects.filter(pk=targets[0].pk).update(document_type=hidden_type)
    qs = Event.objects.filter(pk__in=[event.pk for event in events])
    try:
        for direction in ("", "-"):
            key = f"{direction}{source}:field:{field.pk}"
            result = apply_list_ordering(qs, request_for(staff_user, facility, key), "events")
            assert list(result.values_list("pk", flat=True)) == [events[1].pk, events[0].pk]
    finally:
        # Keep the deferred composite foreign keys valid at teardown.
        if unreadable == "foreign_facility":
            type(targets[0]).objects.filter(pk=targets[0].pk).update(facility=facility)


@pytest.mark.parametrize("source", ["own", "client"])
def test_sql_eligibility_rechecks_assignment_when_ordered_query_executes(
    facility, staff_user, doc_type_client_profile, doc_type_contact, source
):
    from django.utils import timezone

    from core.models import Event

    field = FieldTemplate.objects.create(facility=facility, name="Live assignment", field_type="number")
    assignment = DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    people = [
        Client.objects.create(facility=facility, pseudonym=f"P {index}", document_type=doc_type_client_profile)
        for index in range(2)
    ]
    rows = (
        people
        if source == "own"
        else [
            Event.objects.create(
                facility=facility, client=person, document_type=doc_type_contact, occurred_at=timezone.now()
            )
            for person in people
        ]
    )
    smallest, largest = sorted(rows, key=lambda row: row.pk)
    for row, person in zip(rows, people, strict=True):
        Client.objects.filter(pk=person.pk).update(data_json={field.slug: 10 if row == smallest else 2})
    kind = "clients" if source == "own" else "events"
    ordered = apply_list_ordering(
        type(rows[0]).objects.filter(pk__in=[row.pk for row in rows]),
        request_for(staff_user, facility, f"{source}:field:{field.pk}"),
        kind,
    )
    assert list(ordered.values_list("pk", flat=True)) == [largest.pk, smallest.pk]
    assignment.delete()
    assert list(ordered.values_list("pk", flat=True)) == [smallest.pk, largest.pk]


@pytest.mark.parametrize(
    ("kind", "route", "context_key"),
    [
        ("clients", "client_list", "clients"),
        ("events", "event_list", "events"),
        ("cases", "case_list", "cases"),
        ("field_templates", "config_fieldtemplate_list", "field_templates"),
    ],
)
def test_record_ids_order_all_filtered_rows_before_pagination(
    client, facility, admin_user, doc_type_contact, client_identified, monkeypatch, kind, route, context_key
):
    from datetime import timedelta
    from uuid import UUID

    from django.urls import resolve, reverse
    from django.utils import timezone

    from core.models import Case, Event

    view = resolve(reverse(f"core:{route}")).func.view_class
    monkeypatch.setattr(view, "page_size", 1)

    # Names and times run against the ID order. The highest record is outside the filter.
    ids = [UUID(f"{lead}0000000-0000-4000-8000-000000000000") for lead in "123f"]
    for index, pk in enumerate(ids):
        name = "Unrelated" if index == 3 else f"Match {2 - index}"
        if kind == "clients":
            Client.objects.create(id=pk, facility=facility, pseudonym=name)
        elif kind == "events":
            person = Client.objects.create(facility=facility, pseudonym=name)
            Event.objects.create(
                id=pk,
                facility=facility,
                document_type=doc_type_contact,
                client=person,
                occurred_at=timezone.now() - timedelta(minutes=index),
            )
        elif kind == "cases":
            Case.objects.create(id=pk, facility=facility, client=client_identified, title=name)
        else:
            FieldTemplate.objects.create(id=pk, facility=facility, name=name)

    client.force_login(admin_user)
    sort = "-own:base:id"
    for page, expected in enumerate(reversed(ids[:3]), 1):
        response = client.get(reverse(f"core:{route}"), {"q": "Match", "sort": sort, "page": page})
        assert response.status_code == 200
        assert [row.pk for row in response.context[context_key]] == [expected]
        assert f'data-record-id="{expected}"'.encode() in response.content

    ordering = response.context["list_ordering"]
    assert any(column["key"] == "own:base:id" for column in ordering["columns"])
    assert b'<option value="-own:base:id" selected>' in response.content


@pytest.mark.parametrize(
    ("sort", "collated"),
    [
        ("", True),
        ("own:base:pseudonym", True),
        ("-own:base:pseudonym", True),
        ("own:base:stage", True),
        ("-own:base:age", True),
        ("own:base:last_contact", False),
        ("own:base:created_at", False),
    ],
)
def test_client_list_sorts_text_columns_with_the_german_collation(client, facility, staff_user, sort, collated):
    """Refs #2796 (decision 6): the person list compares its text columns by German rules, as the device does."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    for name in ("Zora", "anna", "Ärger"):
        Client.objects.create(facility=facility, pseudonym=name)
    client.force_login(staff_user)
    with CaptureQueriesContext(connection) as queries:
        response = client.get("/clients/", {"sort": sort} if sort else {})
    assert response.status_code == 200
    listing = [
        q["sql"] for q in queries.captured_queries if 'FROM "core_client"' in q["sql"] and "ORDER BY" in q["sql"]
    ]
    assert listing
    order_clauses = [sql[sql.rindex("ORDER BY") :] for sql in listing]
    collation = f'COLLATE "{PERSON_LIST_COLLATION}"'
    assert any(collation in clause for clause in order_clauses) is collated
    assert not [clause for clause in order_clauses if 'COLLATE "C"' in clause]
    if sort in ("", "own:base:pseudonym"):
        assert [row.pseudonym for row in response.context["clients"]] == ["anna", "Ärger", "Zora"]
