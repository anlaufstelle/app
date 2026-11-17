"""Individual workflows remain authoritative inside a mixed selection."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import connections

from core.models import AuditLog, Case, DeletionRequest, LegalHold
from core.services.list_bulk_actions import perform_bulk_action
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
    "target_type,fixture,expected_status",
    [
        ("Client", "client_identified", "approved"),
        ("Event", "sample_event", "pending"),
        ("Case", "case_open", "approved"),
    ],
)
def test_approval_hold_policy_matches_individual_workflow(
    request, staff_user, lead_user, target_type, fixture, expected_status
):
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
    assert deletion_request.status == expected_status
    assert target.is_deleted == (expected_status == "approved")
    assert result[0]["status"] == ("done" if expected_status == "approved" else "error")
    assert result[0]["message"]


def test_cases_can_be_assigned_cleared_closed_and_reopened(staff_user, lead_user, case_open):
    for assignee in (lead_user, None):
        token = selection(staff_user, "cases", "assign", [case_open])["token"]
        result = perform_bulk_action(request_for(staff_user), token, assignee_id=str(assignee.pk) if assignee else "")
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
