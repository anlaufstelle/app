"""Legal hold in bulk previews and selection (Refs #3169).

The preview refuses a held row for every action its service refuses, with the
hold message, and keeps the actions a hold allows (deletion requests and their
rejection). Case and task rows whose every bulk action is refused cannot be
selected. A refused execution changes nothing and writes no audit entry.
"""

import re
from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Case, Client, DeletionRequest, Event, WorkItem
from core.services.list_bulk_actions import perform_bulk_action, prepare_bulk_action
from tests.test_legal_hold_list_marking import get, hold

pytestmark = pytest.mark.django_db

HOLD_MESSAGE = "Für diesen Datensatz besteht eine aktive Aufbewahrungssperre."


def _request(user):
    return SimpleNamespace(user=user, current_facility=user.facility)


def _rows(prepared):
    return {row["object_id"]: (row["eligible"], row["message"]) for row in prepared["rows"]}


def _free_person(facility, user, pseudonym="Frei-3169", stage=Client.ContactStage.IDENTIFIED):
    return Client.objects.create(facility=facility, contact_stage=stage, pseudonym=pseudonym, created_by=user)


# --- Fälle ------------------------------------------------------------------


@pytest.mark.parametrize("action", ["close", "assign", "reopen"])
@pytest.mark.parametrize("kind", ["Case", "Client", "Event"])
def test_case_preview_refuses_held_cases(
    facility, admin_user, lead_user, staff_user, client_identified, case_open, case_event, action, kind
):
    free = Case.objects.create(
        facility=facility, client=_free_person(facility, staff_user), title="Frei", created_by=staff_user
    )
    ids = [str(case_open.pk), str(free.pk)]
    before = _rows(prepare_bulk_action(_request(lead_user), "cases", action, ids))
    assert before[str(case_open.pk)] == before[str(free.pk)]

    hold(facility, admin_user, {"Case": case_open, "Client": client_identified, "Event": case_event}[kind])
    rows = _rows(prepare_bulk_action(_request(lead_user), "cases", action, ids))
    assert rows[str(case_open.pk)] == (False, HOLD_MESSAGE)
    assert rows[str(free.pk)] == before[str(free.pk)]


def test_case_preview_ignores_a_hold_of_another_facility(facility, second_facility, admin_user, lead_user, case_open):
    from core.models import LegalHold

    LegalHold.objects.create(
        facility=second_facility, target_type="Case", target_id=case_open.pk, created_by=admin_user
    )
    rows = _rows(prepare_bulk_action(_request(lead_user), "cases", "close", [str(case_open.pk)]))
    assert rows[str(case_open.pk)] == (True, "")


@pytest.mark.parametrize("role", ["staff_user", "lead_user"])
@pytest.mark.parametrize("customized", [False, True])
def test_case_list_offers_no_selection_for_held_cases(
    client, request, facility, admin_user, staff_user, case_open, role, customized
):
    from core.models import PersonalListColumns

    user = request.getfixturevalue(role)
    if customized:
        PersonalListColumns.objects.create(facility=facility, owner=user, list_kind="cases", columns=["own:base:title"])
    free = Case.objects.create(
        facility=facility, client=_free_person(facility, staff_user), title="Frei", created_by=staff_user
    )
    url = reverse("core:case_list")

    def disabled(content, case):
        boxes = re.findall(rf'<input id="bulk-cases-{case.pk}-[^"]*"[^>]*>', content)
        assert boxes
        return {"disabled" in box for box in boxes}

    before = get(client, user, url)
    assert disabled(before, case_open) == {False}
    hold(facility, admin_user, case_open)
    content = get(client, user, url)
    assert disabled(content, case_open) == {True}
    assert HOLD_MESSAGE in content
    assert disabled(content, free) == {False}


# --- Kontakte ---------------------------------------------------------------


@pytest.mark.parametrize("kind", ["Event", "Case", "Client"])
def test_event_preview_refuses_direct_deletion_of_held_contacts(
    facility, admin_user, staff_user, client_identified, case_event, doc_type_contact, kind
):
    free = Event.objects.create(
        facility=facility,
        client=_free_person(facility, staff_user),
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        created_by=staff_user,
    )
    case_event.created_by = staff_user
    case_event.save(update_fields=["created_by"])
    hold(facility, admin_user, {"Event": case_event, "Case": case_event.case, "Client": client_identified}[kind])

    rows = _rows(prepare_bulk_action(_request(staff_user), "events", "delete", [str(case_event.pk), str(free.pk)]))

    assert rows[str(case_event.pk)] == (False, HOLD_MESSAGE)
    assert rows[str(free.pk)] == (True, "")


def test_event_preview_keeps_the_deletion_request_of_a_held_qualified_contact(
    facility, admin_user, staff_user, doc_type_contact
):
    person = _free_person(facility, staff_user, "Qualifiziert-3169", Client.ContactStage.QUALIFIED)
    event = Event.objects.create(
        facility=facility,
        client=person,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        created_by=staff_user,
    )
    hold(facility, admin_user, person)
    rows = _rows(prepare_bulk_action(_request(staff_user), "events", "delete", [str(event.pk)]))
    assert rows[str(event.pk)] == (True, "")


def test_refused_direct_deletion_changes_nothing(facility, admin_user, staff_user, case_event):
    case_event.created_by = staff_user
    case_event.save(update_fields=["created_by"])
    prepared = prepare_bulk_action(_request(staff_user), "events", "delete", [str(case_event.pk)])
    hold(facility, admin_user, case_event.case)

    result = perform_bulk_action(_request(staff_user), prepared["token"], reason="weg")

    assert [row["status"] for row in result] == ["error"]
    case_event.refresh_from_db()
    assert not case_event.is_deleted
    assert not AuditLog.objects.filter(action=AuditLog.Action.DELETE).exists()


# --- Löschanträge -----------------------------------------------------------


@pytest.mark.parametrize(("target", "held"), [("client", "event"), ("case", "client"), ("event", "case")])
def test_request_preview_refuses_approval_and_keeps_rejection(
    facility, admin_user, staff_user, client_identified, case_open, case_event, target, held
):
    records = {"client": client_identified, "case": case_open, "event": case_event}
    requested = DeletionRequest.objects.create(
        facility=facility,
        target_type=type(records[target]).__name__,
        target_id=records[target].pk,
        reason="Antrag",
        requested_by=staff_user,
    )
    free_person = _free_person(facility, staff_user)
    free = DeletionRequest.objects.create(
        facility=facility, target_type="Client", target_id=free_person.pk, reason="Antrag", requested_by=staff_user
    )
    ids = [str(requested.pk), str(free.pk)]
    hold(facility, admin_user, records[held])

    approve = _rows(prepare_bulk_action(_request(admin_user), "deletion_requests", "approve", ids))
    reject = _rows(prepare_bulk_action(_request(admin_user), "deletion_requests", "reject", ids))

    assert approve[str(requested.pk)] == (False, HOLD_MESSAGE)
    assert approve[str(free.pk)] == (True, "")
    assert reject[str(requested.pk)] == (True, "")


def test_refused_request_approval_changes_nothing(facility, admin_user, staff_user, case_event):
    requested = DeletionRequest.objects.create(
        facility=facility, target_type="Event", target_id=case_event.pk, reason="Antrag", requested_by=staff_user
    )
    prepared = prepare_bulk_action(_request(admin_user), "deletion_requests", "approve", [str(requested.pk)])
    hold(facility, admin_user, case_event)

    result = perform_bulk_action(_request(admin_user), prepared["token"])

    assert [row["status"] for row in result] == ["error"]
    requested.refresh_from_db()
    case_event.refresh_from_db()
    assert requested.status == DeletionRequest.Status.PENDING
    assert not case_event.is_deleted
    assert not AuditLog.objects.filter(action=AuditLog.Action.DELETE).exists()


# --- Aufgaben-Eingang -------------------------------------------------------


@pytest.mark.parametrize("role", ["assistant_user", "staff_user"])
def test_inbox_offers_no_selection_for_held_tasks(
    client, request, facility, admin_user, staff_user, client_identified, sample_workitem, role
):
    free = WorkItem.objects.create(
        facility=facility, client=_free_person(facility, staff_user), created_by=staff_user, title="Frei"
    )
    user = request.getfixturevalue(role)
    url = reverse("core:workitem_inbox")

    def box(content, item):
        found = re.findall(rf'<input type="checkbox"\s+name="workitem_ids"\s+value="{item.pk}"[^>]*>', content)
        return found[0] if found else None

    before = get(client, user, url)
    assert "disabled" not in box(before, sample_workitem)

    hold(facility, admin_user, client_identified)
    content = get(client, user, url)
    assert "disabled" in box(content, sample_workitem)
    assert "disabled" not in box(content, free)
