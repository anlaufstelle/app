"""Pins for exact case erasure guards and pending event-request lookup.

Source: surviving variants of the release-0.99.12 checkpoint in
``core.services.case.deletion`` and ``core.services.events.deletion``
(Refs #3100).
"""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone, translation

from core.models import Case, Client, DeletionRequest, Event, Settings
from core.services.case import deletion as case_deletion
from core.services.case.deletion import anonymize_case, anonymize_eligible_soft_deleted_cases
from core.services.events.deletion import get_pending_event_deletion_request

pytestmark = pytest.mark.django_db


def _person(facility, user, pseudonym):
    return Client.objects.create(
        facility=facility, pseudonym=pseudonym, contact_stage=Client.ContactStage.IDENTIFIED, created_by=user
    )


@pytest.mark.parametrize("mismatch", ["other_person", "other_facility"])
def test_direct_erasure_refuses_a_stale_case_reference(case_trashed, staff_user, other_facility, mismatch):
    """x_anonymize_case__mutmut_6, _9."""
    stale = Case.objects.get(pk=case_trashed.pk)
    if mismatch == "other_person":
        stale.client_id = _person(case_trashed.facility, staff_user, "Other person").pk
    else:
        stale.facility_id = other_facility.pk

    with translation.override("de"), pytest.raises(ValidationError) as refused:
        anonymize_case(stale, trigger="manual")

    assert refused.value.messages == ["Fall gehört zu einer anderen Einrichtung."]
    case_trashed.refresh_from_db()
    assert case_trashed.anonymized_at is None
    assert case_trashed.title == "Fall im Papierkorb"


def test_case_exactly_at_the_tightened_trash_deadline_is_kept(facility, staff_user, monkeypatch):
    """x_anonymize_eligible_soft_deleted_cases__mutmut_68.

    The run selects with the stale 30-day period. Under the lock the stored
    40-day period applies and the case sits exactly on its cutoff.
    """
    frozen = timezone.now()
    monkeypatch.setattr(case_deletion.timezone, "now", lambda: frozen)
    Settings.objects.create(facility=facility, client_trash_days=40)
    stale_settings = Settings(facility=facility, client_trash_days=30)
    person = _person(facility, staff_user, "Deadline person")
    case = Case.objects.create(
        facility=facility, client=person, title="Deadline case", status=Case.Status.OPEN, created_by=staff_user
    )
    Case.objects.filter(pk=case.pk).update(is_deleted=True, deleted_at=frozen - timedelta(days=40))

    assert anonymize_eligible_soft_deleted_cases(facility, stale_settings) == 0

    case.refresh_from_db()
    assert case.anonymized_at is None
    assert case.title == "Deadline case"

    Case.objects.filter(pk=case.pk).update(deleted_at=frozen - timedelta(days=40, microseconds=1))
    assert anonymize_eligible_soft_deleted_cases(facility, stale_settings) == 1

    case.refresh_from_db()
    assert case.anonymized_at == frozen
    assert case.title == f"[Anonymisiert {case.created_at:%Y-%m-%d}]"


@pytest.mark.parametrize("decoy", ["closed_same_event", "pending_other_event"])
def test_pending_event_request_lookup_returns_exactly_the_open_request(
    facility, staff_user, sample_event, doc_type_contact, decoy
):
    """x_get_pending_event_deletion_request__mutmut_1-3, _5-10."""
    hit = DeletionRequest.objects.create(
        facility=facility,
        target_type=DeletionRequest.TargetType.EVENT,
        target_id=sample_event.pk,
        reason="Open request",
        requested_by=staff_user,
    )
    if decoy == "closed_same_event":
        target_id, status = sample_event.pk, DeletionRequest.Status.REJECTED
    else:
        other = Event.objects.create(
            facility=facility,
            client=sample_event.client,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        target_id, status = other.pk, DeletionRequest.Status.PENDING
    newer = DeletionRequest.objects.create(
        facility=facility,
        target_type=DeletionRequest.TargetType.EVENT,
        target_id=target_id,
        reason="Decoy",
        requested_by=staff_user,
        status=status,
    )
    DeletionRequest.objects.filter(pk=newer.pk).update(created_at=hit.created_at + timedelta(seconds=1))

    assert get_pending_event_deletion_request(sample_event).pk == hit.pk
