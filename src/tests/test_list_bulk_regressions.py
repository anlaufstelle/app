"""Individual workflows remain authoritative inside a mixed selection."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import connections
from django.utils import timezone

from core.models import AuditLog, Case, Client, DeletionRequest, Event, LegalHold, User
from core.services.list_bulk_actions import ASSIGN_NOBODY, bulk_actions, perform_bulk_action
from tests.test_list_bulk_actions import request_for, selection

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "target_type,fixture", [("Client", "client_identified"), ("Event", "sample_event"), ("Case", "case_open")]
)
def test_normal_requests_use_each_individual_approval_workflow(request, staff_user, lead_user, target_type, fixture):
    target = request.getfixturevalue(fixture)
    deletion_request = DeletionRequest.objects.create(
        facility=staff_user.facility,
        target_type=target_type,
        target_id=target.pk,
        requested_by=staff_user,
        reason="Antrag",
    )
    token = selection(lead_user, "deletion_requests", "approve", [deletion_request])["token"]
    result = perform_bulk_action(request_for(lead_user), token)
    target.refresh_from_db()
    deletion_request.refresh_from_db()
    assert target.is_deleted and deletion_request.status == "approved"
    assert result[0]["status"] == "done"
    audit_count = AuditLog.objects.count()
    repeated = perform_bulk_action(request_for(lead_user), token)
    assert repeated[0]["status"] == "error" and AuditLog.objects.count() == audit_count


@pytest.mark.parametrize(
    "target_type,fixture", [("Client", "client_identified"), ("Event", "sample_event"), ("Case", "case_open")]
)
def test_bulk_approval_cannot_trash_a_held_record(request, staff_user, lead_user, target_type, fixture):
    target = request.getfixturevalue(fixture)
    deletion_request = DeletionRequest.objects.create(
        facility=staff_user.facility,
        target_type=target_type,
        target_id=target.pk,
        requested_by=staff_user,
        reason="Antrag",
    )
    token = selection(lead_user, "deletion_requests", "approve", [deletion_request])["token"]
    LegalHold.objects.create(
        facility=staff_user.facility,
        target_type=target_type,
        target_id=target.pk,
        reason="Aufbewahren",
        created_by=staff_user,
    )
    result = perform_bulk_action(request_for(lead_user), token)
    target.refresh_from_db()
    deletion_request.refresh_from_db()
    assert deletion_request.status == DeletionRequest.Status.PENDING
    assert not target.is_deleted
    assert result[0]["status"] == "error"
    assert "Aufbewahrungssperre" in result[0]["message"]


def test_cases_can_be_assigned_cleared_closed_and_reopened(staff_user, lead_user, case_open):
    for assignee in (lead_user, None):
        token = selection(staff_user, "cases", "assign", [case_open])["token"]
        result = perform_bulk_action(
            request_for(staff_user), token, assignee_id=str(assignee.pk) if assignee else ASSIGN_NOBODY
        )
        case_open.refresh_from_db()
        assert case_open.lead_user_id == (assignee.pk if assignee else None)
        assert result[0]["status"] == "done"
    for action, status in (("close", Case.Status.CLOSED), ("reopen", Case.Status.OPEN)):
        token = selection(lead_user, "cases", action, [case_open])["token"]
        assert perform_bulk_action(request_for(lead_user), token)[0]["status"] == "done"
        case_open.refresh_from_db()
        assert case_open.status == status
        token = selection(lead_user, "cases", action, [case_open])["token"]
        audit_count = AuditLog.objects.count()
        assert perform_bulk_action(request_for(lead_user), token)[0]["status"] == "skipped"
        assert AuditLog.objects.count() == audit_count


@pytest.mark.parametrize("variant", ["merge", "stage_downgrade"])
def test_special_requests_remain_individual(staff_user, lead_user, client_identified, foreign_client, variant):
    deletion_request = DeletionRequest.objects.create(
        facility=staff_user.facility,
        target_type=DeletionRequest.TargetType.CLIENT,
        target_id=client_identified.pk,
        requested_by=staff_user,
        reason="Besondere Prüfung",
        **({"merge_into": foreign_client} if variant == "merge" else {"stage_downgrade": True}),
    )
    result = perform_bulk_action(
        request_for(lead_user), selection(lead_user, "deletion_requests", "reject", [deletion_request])["token"]
    )
    deletion_request.refresh_from_db()
    assert deletion_request.status == "pending" and result[0]["status"] == "error"


@pytest.mark.django_db(transaction=True)
@pytest.mark.postgres
def test_concurrent_submissions_create_one_request_and_one_audit(staff_user, client_identified):
    token = selection(staff_user, "clients", "request_delete", [client_identified])["token"]
    start = Barrier(2)

    def submit():
        try:
            start.wait(timeout=10)
            return perform_bulk_action(request_for(staff_user), token, reason="Gleichzeitiger Antrag")[0]["status"]
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        statuses = list(workers.map(lambda _: submit(), range(2)))
    assert sorted(statuses) == ["done", "skipped"]
    assert DeletionRequest.objects.filter(target_id=client_identified.pk, status="pending").count() == 1
    assert AuditLog.objects.filter(action=AuditLog.Action.DELETION_REQUESTED).count() == 1


PERSON_STATES = {
    "trashed": {"is_deleted": True, "deleted_at": timezone.now},
    "anonymized": {"is_active": False, "anonymized_at": timezone.now},
}


def _move_out_of_scope(person, state):
    """Put a person into the trash or anonymize it without running the workflow."""
    Client.objects.filter(pk=person.pk).update(
        **{field: value() if callable(value) else value for field, value in PERSON_STATES[state].items()}
    )


def _event(user, person, doc_type):
    return Event.objects.create(
        facility=user.facility, client=person, document_type=doc_type, created_by=user, occurred_at=timezone.now()
    )


@pytest.mark.parametrize("state", sorted(PERSON_STATES))
def test_trashed_or_anonymized_person_is_never_selectable_for_a_deletion_request(staff_user, client_identified, state):
    live = Client.objects.create(facility=staff_user.facility, pseudonym="Bulk lebende Person", created_by=staff_user)
    _move_out_of_scope(client_identified, state)

    prepared = selection(staff_user, "clients", "request_delete", [client_identified, live])
    hidden, control = prepared["rows"]
    assert hidden["eligible"] is False
    assert hidden["message"] == "Eintrag nicht verfügbar."
    assert hidden["label"] == "Nicht verfügbar"
    assert client_identified.pseudonym not in str(prepared)
    assert control["eligible"] is True and control["label"] == live.pseudonym

    result = perform_bulk_action(request_for(staff_user), prepared["token"], reason="Auf Wunsch löschen")
    assert [row["status"] for row in result] == ["error", "done"]
    assert not DeletionRequest.objects.filter(target_id=client_identified.pk).exists()
    assert DeletionRequest.objects.filter(target_id=live.pk, status="pending").count() == 1
    assert AuditLog.objects.filter(action=AuditLog.Action.DELETION_REQUESTED).count() == 1


@pytest.mark.parametrize("state", sorted(PERSON_STATES))
def test_contact_of_trashed_or_anonymized_person_cannot_be_deleted_in_bulk(
    staff_user, client_identified, doc_type_contact, state
):
    live = Client.objects.create(facility=staff_user.facility, pseudonym="Bulk lebende Person", created_by=staff_user)
    hidden = _event(staff_user, client_identified, doc_type_contact)
    control = _event(staff_user, live, doc_type_contact)
    _move_out_of_scope(client_identified, state)

    prepared = selection(staff_user, "events", "delete", [hidden, control])
    assert [row["eligible"] for row in prepared["rows"]] == [False, True]
    assert prepared["rows"][0]["message"] == "Eintrag nicht verfügbar."
    assert prepared["rows"][0]["label"] == "Nicht verfügbar"

    result = perform_bulk_action(request_for(staff_user), prepared["token"], reason="Fehleintrag")
    assert [row["status"] for row in result] == ["error", "done"]
    hidden.refresh_from_db()
    control.refresh_from_db()
    assert not hidden.is_deleted and control.is_deleted
    assert not DeletionRequest.objects.filter(target_id=hidden.pk).exists()


def test_contacts_of_live_people_are_not_selectable_while_the_person_module_is_off(
    staff_user, settings_obj, client_identified, doc_type_contact
):
    with_person = _event(staff_user, client_identified, doc_type_contact)
    personless = _event(staff_user, None, doc_type_contact)
    settings_obj.feature_clients = False
    settings_obj.save(update_fields=["feature_clients"])
    user = User.objects.select_related("facility__settings").get(pk=staff_user.pk)

    prepared = selection(user, "events", "delete", [with_person, personless])
    assert [row["eligible"] for row in prepared["rows"]] == [False, True]
    assert prepared["rows"][0]["message"] == "Eintrag nicht verfügbar."

    result = perform_bulk_action(request_for(user), prepared["token"], reason="Fehleintrag")
    assert [row["status"] for row in result] == ["error", "done"]
    with_person.refresh_from_db()
    personless.refresh_from_db()
    assert not with_person.is_deleted and personless.is_deleted
    assert not DeletionRequest.objects.filter(target_id=with_person.pk).exists()


def test_lead_keeps_case_assignment_next_to_closing_and_reopening(staff_user, lead_user, admin_user):
    assert [key for key, _label in bulk_actions(staff_user, "cases")] == ["assign"]
    for user in (lead_user, admin_user):
        assert [key for key, _label in bulk_actions(user, "cases")] == ["assign", "close", "reopen"]
