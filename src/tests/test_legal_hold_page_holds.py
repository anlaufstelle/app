"""Page-wide effective holds for lists (Refs #3169).

The list helpers answer with the same rule as the single-record checks and
with a fixed number of queries per page.
"""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import Activity, Attachment, Case, Client, Event, LegalHold, WorkItem
from core.retention.legal_holds import (
    active_hold_activity_ids,
    active_hold_attachment_ids,
    active_hold_client_ids,
    active_hold_event_ids,
    active_hold_workitem_ids,
    case_has_active_hold,
    client_has_active_hold,
    event_has_active_hold,
    owner_has_active_hold,
)
from core.services.dashboard import log_activity
from tests.conftest import _make_attachment

pytestmark = pytest.mark.django_db


def hold(facility, user, target_type, target_id, **fields):
    return LegalHold.objects.create(
        facility=facility, target_type=target_type, target_id=target_id, created_by=user, reason="Sichern", **fields
    )


@pytest.fixture
def person(facility, staff_user):
    def make(name):
        return Client.objects.create(
            facility=facility, contact_stage=Client.ContactStage.IDENTIFIED, pseudonym=name, created_by=staff_user
        )

    return make


@pytest.fixture
def contact(facility, doc_type_contact, staff_user):
    def make(client=None, case=None):
        return Event.objects.create(
            facility=facility,
            client=client,
            case=case,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            created_by=staff_user,
        )

    return make


@pytest.mark.parametrize("target_kind", ["Client", "Case", "Event"])
def test_people_follow_the_single_person_rule(facility, admin_user, staff_user, person, contact, target_kind):
    held, free = person("P-1"), person("P-2")
    case = Case.objects.create(facility=facility, client=held, title="F", created_by=staff_user)
    event = contact(held, case)
    contact(free)
    target_id = {"Client": held.pk, "Case": case.pk, "Event": event.pk}[target_kind]
    hold(facility, admin_user, target_kind, target_id)

    assert active_hold_client_ids(facility, [held, free]) == {held.pk}
    assert {client_has_active_hold(held), client_has_active_hold(free)} == {True, False}


def test_hold_boundaries_and_facility_are_respected(
    facility, second_facility, admin_user, foreign_staff, person, contact
):
    first, second, third = person("P-1"), person("P-2"), person("P-3")
    hold(facility, admin_user, "Client", first.pk, expires_at=timezone.localdate())
    hold(facility, admin_user, "Client", second.pk, expires_at=timezone.localdate() - timedelta(days=1))
    hold(facility, admin_user, "Client", third.pk, dismissed_at=timezone.now())
    # A hold of another facility with the same target id must not count.
    hold(second_facility, foreign_staff, "Client", second.pk)
    events = [contact(first), contact(second), contact(third)]

    assert active_hold_client_ids(facility, [first, second, third]) == {first.pk}
    assert active_hold_event_ids(facility, events) == {events[0].pk}
    assert active_hold_client_ids(facility, []) == set()
    assert active_hold_event_ids(facility, []) == set()


@pytest.mark.parametrize("target_kind", ["Client", "Case", "Event"])
def test_events_follow_the_single_event_rule(facility, admin_user, staff_user, person, contact, target_kind):
    owner, other = person("P-1"), person("P-2")
    case = Case.objects.create(facility=facility, client=owner, title="F", created_by=staff_user)
    held = contact(owner, case)
    sibling = contact(owner)  # same person, no case
    free = contact(other)
    anonymous = contact()
    target_id = {"Client": owner.pk, "Case": case.pk, "Event": held.pk}[target_kind]
    hold(facility, admin_user, target_kind, target_id)

    expected = {held.pk, sibling.pk} if target_kind == "Client" else {held.pk}
    assert active_hold_event_ids(facility, [held, sibling, free, anonymous]) == expected
    single = {
        event.pk
        for event in (held, sibling, free, anonymous)
        if event_has_active_hold(event, client_id=event.client_id, case_id=event.case_id)
    }
    assert single == expected


def test_tasks_follow_the_person_hold_only(facility, admin_user, staff_user, person, contact):
    held, free = person("P-1"), person("P-2")
    case = Case.objects.create(facility=facility, client=free, title="F", created_by=staff_user)
    event = contact(free, case)
    items = [
        WorkItem.objects.create(facility=facility, client=client, created_by=staff_user, title=title)
        for client, title in ((held, "A"), (free, "B"), (None, "C"))
    ]
    hold(facility, admin_user, "Client", held.pk)
    hold(facility, admin_user, "Case", case.pk)
    hold(facility, admin_user, "Event", event.pk)

    assert active_hold_workitem_ids(facility, items) == {items[0].pk}


@pytest.mark.parametrize("owner_kind", ["event", "client", "case"])
@pytest.mark.parametrize("target_kind", ["Client", "Case", "Event", None])
def test_attachments_follow_the_owner_rule(
    facility,
    admin_user,
    staff_user,
    authz_attachment,
    authz_client_attachment,
    authz_case_attachment,
    owner_kind,
    target_kind,
):
    attachment = {"event": authz_attachment, "client": authz_client_attachment, "case": authz_case_attachment}[
        owner_kind
    ]
    event = authz_attachment.event
    case = authz_case_attachment.case
    event.case = case
    event.save(update_fields=["case"])
    if target_kind:
        target_id = {"Client": case.client_id, "Case": case.pk, "Event": event.pk}[target_kind]
        hold(facility, admin_user, target_kind, target_id)
    rows = list(Attachment.objects.filter(pk__in=[attachment.pk]).select_related("event", "client", "case"))

    expected = {attachment.pk} if owner_has_active_hold(attachment.owner) else set()
    assert active_hold_attachment_ids(facility, rows) == expected
    assert bool(expected) is (target_kind is not None)


@pytest.mark.parametrize(
    ("target_kind", "held_rows"),
    [
        ("Activity", {"event"}),
        ("Event", {"event"}),
        ("Case", {"event", "case"}),
        ("Client", {"event", "case", "client", "task"}),
    ],
)
def test_activities_follow_the_retention_rule(
    facility, admin_user, staff_user, person, contact, target_kind, held_rows
):
    owner, other = person("P-1"), person("P-2")
    case = Case.objects.create(facility=facility, client=owner, title="F", created_by=staff_user)
    event = contact(owner, case)
    task = WorkItem.objects.create(facility=facility, client=owner, created_by=staff_user, title="T")

    def log(target, action):
        return log_activity(
            facility=facility, actor=staff_user, verb=Activity.Verb.CREATED, target=target, action=action
        )

    rows = {
        "event": log(event, Activity.Action.EVENT_CREATED),
        "case": log(case, Activity.Action.CASE_CREATED),
        "client": log(owner, Activity.Action.CLIENT_CREATED),
        "task": log(task, Activity.Action.WORKITEM_CREATED),
        "other": log(other, Activity.Action.CLIENT_CREATED),
    }
    target_id = {"Activity": rows["event"].pk, "Event": event.pk, "Case": case.pk, "Client": owner.pk}[target_kind]
    hold(facility, admin_user, target_kind, target_id)

    held = active_hold_activity_ids(facility, rows.values())
    assert {name for name, row in rows.items() if row.pk in held} == held_rows


def test_case_rule_is_unchanged_for_reference(facility, admin_user, case_open, case_event):
    hold(facility, admin_user, "Event", case_event.pk)
    assert case_has_active_hold(case_open)


# --- Abfragezahl je Seite ---------------------------------------------------


def _queries(client, url, **extra):
    with CaptureQueriesContext(connection) as context:
        response = client.get(url, **extra)
    assert response.status_code == 200
    return len(context.captured_queries)


@pytest.mark.parametrize(
    ("route", "role"),
    [
        ("client_list", "staff_user"),
        ("event_list", "staff_user"),
        ("case_list", "staff_user"),
        ("workitem_inbox", "staff_user"),
        ("attachment_list", "staff_user"),
        ("activity_list", "staff_user"),
        ("client_trash", "admin_user"),
        ("case_trash", "admin_user"),
    ],
)
def test_list_pages_need_no_query_per_held_row(
    client, request, facility, admin_user, staff_user, doc_type_contact, route, role
):
    trashed = route in ("client_trash", "case_trash")

    def add_row(index):
        person = Client.objects.create(
            facility=facility,
            contact_stage=Client.ContactStage.IDENTIFIED,
            pseudonym=f"Seite-{index}",
            created_by=staff_user,
            is_deleted=route == "client_trash",
            deleted_at=timezone.now() if route == "client_trash" else None,
        )
        case = Case.objects.create(
            facility=facility,
            client=person,
            title=f"Fall-{index}",
            created_by=staff_user,
            is_deleted=route == "case_trash",
            deleted_at=timezone.now() if route == "case_trash" else None,
        )
        event = Event.objects.create(
            facility=facility,
            client=person,
            case=None if trashed else case,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            created_by=staff_user,
        )
        WorkItem.objects.create(facility=facility, client=person, created_by=staff_user, title=f"Aufgabe-{index}")
        log_activity(
            facility=facility,
            actor=staff_user,
            verb=Activity.Verb.CREATED,
            target=event,
            action=Activity.Action.EVENT_CREATED,
        )
        if route == "attachment_list":
            _make_attachment(facility, event, staff_user, ft_name=f"Anhang-{index}")
        hold(facility, admin_user, "Client", person.pk)

    add_row(0)
    client.force_login(request.getfixturevalue(role))
    url = reverse(f"core:{route}")
    client.get(url)  # warm caches (content types, settings)
    one = _queries(client, url)
    for index in range(1, 4):
        add_row(index)
    assert _queries(client, url) == one
