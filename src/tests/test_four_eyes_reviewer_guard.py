"""Refs #3029: one four-eyes reviewer guard for every approve/reject path.

The eight decision services (event, case, person, merge — approve and reject)
each carried their own copy of the reviewer guards, and the copies had drifted:
the event and person paths raised the messages without ``gettext``, the event
paths lacked the explicit "no facility" refusal, and the person reject wrote no
audit row.
"""

import uuid

import pytest
from django.core.exceptions import ValidationError
from django.utils import translation
from django.utils.translation import gettext

from core.models import AuditLog, DeletionRequest, User
from core.services.case.deletion import approve_case_deletion, reject_case_deletion
from core.services.client.main import (
    approve_client_deletion,
    create_or_get_client_deletion_request,
    reject_client_deletion,
)
from core.services.client.merge import approve_client_merge, reject_client_merge
from core.services.events.deletion import approve_deletion, reject_deletion

pytestmark = pytest.mark.django_db

SELF_REVIEW = "Reviewer darf nicht der Antragsteller sein (Vier-Augen-Prinzip)."
MISSING_RIGHT = "Reviewer benötigt das Recht 'Löschbestätigung' (Vier-Augen-Prinzip)."
FOREIGN_FACILITY = "Antrag gehört zu einer anderen Einrichtung."
NOT_PENDING = "Löschantrag wurde bereits bearbeitet (nicht mehr ausstehend)."

EVENT, CASE, CLIENT = (
    DeletionRequest.TargetType.EVENT,
    DeletionRequest.TargetType.CASE,
    DeletionRequest.TargetType.CLIENT,
)
DECISIONS = [
    pytest.param(approve_deletion, EVENT, False, id="event-approve"),
    pytest.param(reject_deletion, EVENT, False, id="event-reject"),
    pytest.param(approve_case_deletion, CASE, False, id="case-approve"),
    pytest.param(reject_case_deletion, CASE, False, id="case-reject"),
    pytest.param(approve_client_deletion, CLIENT, False, id="client-approve"),
    pytest.param(reject_client_deletion, CLIENT, False, id="client-reject"),
    pytest.param(approve_client_merge, CLIENT, True, id="merge-approve"),
    pytest.param(reject_client_merge, CLIENT, True, id="merge-reject"),
]


@pytest.fixture
def foreign_reviewer(second_facility):
    return User.objects.create_user(
        username="fremdeleitung",
        role=User.Role.LEAD,
        facility=second_facility,
        is_staff=True,
        can_confirm_deletion=True,
    )


def _request(facility, requester, target_type, *, merge_into=None):
    return DeletionRequest.objects.create(
        facility=facility,
        target_type=target_type,
        target_id=uuid.uuid4(),
        merge_into=merge_into,
        status=DeletionRequest.Status.PENDING,
        requested_by=requester,
        reason="Pruefsonde",
    )


def _english_refusal(decide, deletion_request, reviewer):
    with translation.override("en"):
        with pytest.raises(ValidationError) as excinfo:
            decide(deletion_request, reviewer)
        # Read like the view does: while the request language is still active.
        return excinfo.value.messages[0]


def _english(msgid):
    with translation.override("en"):
        translated = gettext(msgid)
    assert translated != msgid, "the English catalogue must carry this message"
    return translated


@pytest.mark.parametrize(("decide", "target_type", "merge"), DECISIONS)
class TestReviewerGuardMessagesAreTranslated:
    def test_self_review(self, decide, target_type, merge, facility, lead_user, client_identified):
        dr = _request(facility, lead_user, target_type, merge_into=client_identified if merge else None)
        assert _english_refusal(decide, dr, lead_user) == _english(SELF_REVIEW)

    def test_missing_right(self, decide, target_type, merge, facility, staff_user, assistant_user, client_identified):
        dr = _request(facility, staff_user, target_type, merge_into=client_identified if merge else None)
        assert _english_refusal(decide, dr, assistant_user) == _english(MISSING_RIGHT)

    def test_foreign_facility(
        self, decide, target_type, merge, facility, staff_user, foreign_reviewer, client_identified
    ):
        dr = _request(facility, staff_user, target_type, merge_into=client_identified if merge else None)
        assert _english_refusal(decide, dr, foreign_reviewer) == _english(FOREIGN_FACILITY)


class TestAlreadyDecidedMessageIsTranslated:
    def test_event_reject(self, facility, staff_user, lead_user, admin_user):
        dr = _request(facility, staff_user, EVENT)
        reject_deletion(dr, lead_user)
        assert _english_refusal(reject_deletion, dr, admin_user) == _english(NOT_PENDING)

    def test_event_approve(self, facility, staff_user, lead_user, admin_user):
        dr = _request(facility, staff_user, EVENT)
        reject_deletion(dr, lead_user)
        assert _english_refusal(approve_deletion, dr, admin_user) == _english(NOT_PENDING)

    def test_client_approve(self, client_identified, staff_user, lead_user, admin_user):
        dr = create_or_get_client_deletion_request(client_identified, staff_user, "Grund")[0]
        reject_client_deletion(dr, lead_user)
        assert _english_refusal(approve_client_deletion, dr, admin_user) == _english(NOT_PENDING)


@pytest.mark.parametrize(("decide", "target_type", "merge"), DECISIONS)
def test_reviewer_without_facility_is_refused_before_any_lookup(decide, target_type, merge, staff_user, lead_user):
    """Fail-closed on the reviewer alone — not only because the request has a facility."""
    lead_user.facility = None
    dr = DeletionRequest(target_type=target_type, target_id=uuid.uuid4(), requested_by=staff_user)
    with pytest.raises(ValidationError) as excinfo:
        decide(dr, lead_user)
    assert excinfo.value.messages == [FOREIGN_FACILITY]


class TestClientRejectIsAudited:
    def test_reject_writes_the_deletion_rejected_row(self, client_identified, staff_user, lead_user):
        dr = create_or_get_client_deletion_request(client_identified, staff_user, "Grund")[0]

        reject_client_deletion(dr, lead_user)

        row = AuditLog.objects.get(action=AuditLog.Action.DELETION_REJECTED)
        assert row.user_id == lead_user.pk
        assert row.facility_id == client_identified.facility_id
        assert row.target_type == "DeletionRequest"
        assert row.target_id == str(dr.pk)
        assert row.detail == {"target_client": str(client_identified.pk)}

    def test_refused_reject_writes_no_row(self, client_identified, staff_user):
        dr = create_or_get_client_deletion_request(client_identified, staff_user, "Grund")[0]

        with pytest.raises(ValidationError):
            reject_client_deletion(dr, staff_user)

        assert not AuditLog.objects.filter(action=AuditLog.Action.DELETION_REJECTED).exists()
