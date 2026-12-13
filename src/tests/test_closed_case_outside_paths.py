"""Paths outside the case file leave a closed case unchanged (Refs #3202).

A closed case is read-only until it is reopened. Merging two persons, the
approval of a merge request and undoing a merge move the cases of a person;
they refuse as a whole when a live closed case would actually move, and leave
data and audit trail as they were. Cases that do not move (the target's own
cases) and cases in the trash (their lifecycle) do not stop them. Reopening
the case is the way back.
"""

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import Activity, AuditLog, Case, Client, Event, LegalHold
from core.models.workitem import DeletionRequest
from core.services.case import close_case, reopen_case
from core.services.client.merge import (
    approve_client_merge,
    create_or_get_client_merge_request,
    merge_clients,
    unmerge_client,
)

pytestmark = pytest.mark.django_db

CLOSED = "Der Fall ist geschlossen. Änderungen sind erst nach dem Wiedereröffnen möglich."
MERGE_HOLD = (
    "Für eine der beiden Personen besteht eine Aufbewahrungssperre (Legal Hold) — Zusammenführen nicht möglich."
)


def _person(facility, user, pseudonym, stage=Client.ContactStage.IDENTIFIED):
    return Client.objects.create(facility=facility, contact_stage=stage, pseudonym=pseudonym, created_by=user)


def _case(person, user, title):
    return Case.objects.create(facility=person.facility, client=person, title=title, created_by=user)


def _contact(person, doc_type, user, case=None):
    return Event.objects.create(
        facility=person.facility,
        client=person,
        case=case,
        document_type=doc_type,
        occurred_at=timezone.now(),
        data_json={},
        created_by=user,
    )


def _set_status(case, user, status):
    fresh = Case.objects.get(pk=case.pk)
    (close_case if status == Case.Status.CLOSED else reopen_case)(fresh, user)


def _merge_trace():
    """Every row a merge or its undo writes, plus the audit and timeline counts."""
    return {
        "clients": list(Client.objects.order_by("pk").values()),
        "cases": list(Case.objects.order_by("pk").values()),
        "events": list(Event.objects.order_by("pk").values("pk", "client_id", "case_id", "updated_at")),
        "requests": list(DeletionRequest.objects.order_by("pk").values("pk", "status", "reviewed_by_id")),
        "audit": AuditLog.objects.count(),
        "activity": Activity.objects.count(),
    }


@pytest.fixture
def persons(facility, staff_user, doc_type_contact):
    """A source with a filled case and a target, both identified (direct merge)."""
    source = _person(facility, staff_user, "Quelle")
    target = _person(facility, staff_user, "Ziel")
    case = _case(source, staff_user, "Fall der Quelle")
    linked = _contact(source, doc_type_contact, staff_user, case=case)
    free = _contact(source, doc_type_contact, staff_user)
    return source, target, case, linked, free


class TestMerge:
    def test_direct_merge_refuses_a_closed_case_that_would_move(self, persons, lead_user):
        source, target, case, _linked, _free = persons
        _set_status(case, lead_user, Case.Status.CLOSED)
        before = _merge_trace()

        with pytest.raises(ValidationError) as refused:
            merge_clients(Client.objects.get(pk=source.pk), Client.objects.get(pk=target.pk), lead_user)

        assert refused.value.messages == [CLOSED]
        assert _merge_trace() == before

    def test_direct_merge_moves_the_case_again_after_reopening(self, persons, lead_user):
        source, target, case, linked, free = persons
        _set_status(case, lead_user, Case.Status.CLOSED)
        _set_status(case, lead_user, Case.Status.OPEN)

        merge_clients(Client.objects.get(pk=source.pk), Client.objects.get(pk=target.pk), lead_user)

        assert Case.objects.get(pk=case.pk).client_id == target.pk
        assert set(Event.objects.filter(pk__in=[linked.pk, free.pk]).values_list("client_id", flat=True)) == {target.pk}
        assert Client.objects.get(pk=source.pk).merged_into_id == target.pk

    def test_closed_case_that_stays_does_not_stop_the_merge(self, persons, staff_user, lead_user):
        """Only cases that actually move count: the target's own closed case keeps its row."""
        source, target, case, _linked, _free = persons
        own = _case(target, staff_user, "Fall des Ziels")
        _set_status(own, lead_user, Case.Status.CLOSED)
        own_row = Case.objects.filter(pk=own.pk).values().get()

        merge_clients(Client.objects.get(pk=source.pk), Client.objects.get(pk=target.pk), lead_user)

        assert Case.objects.filter(pk=own.pk).values().get() == own_row
        assert Case.objects.get(pk=case.pk).client_id == target.pk

    def test_closed_case_in_the_trash_follows_its_person(self, persons, lead_user):
        """The deleted state comes first: a trashed case keeps the lifecycle of its person."""
        source, target, case, _linked, _free = persons
        _set_status(case, lead_user, Case.Status.CLOSED)
        Case.objects.filter(pk=case.pk).update(is_deleted=True, deleted_at=timezone.now())

        merge_clients(Client.objects.get(pk=source.pk), Client.objects.get(pk=target.pk), lead_user)

        assert Case.objects.get(pk=case.pk).client_id == target.pk

    def test_hold_message_wins_over_the_closed_case(self, persons, facility, lead_user, admin_user):
        source, target, case, _linked, _free = persons
        _set_status(case, lead_user, Case.Status.CLOSED)
        LegalHold.objects.create(
            facility=facility, target_type="Case", target_id=case.pk, reason="Sichern", created_by=admin_user
        )
        before = _merge_trace()

        with pytest.raises(ValidationError) as refused:
            merge_clients(Client.objects.get(pk=source.pk), Client.objects.get(pk=target.pk), lead_user)

        assert refused.value.messages == [MERGE_HOLD]
        assert _merge_trace() == before


class TestMergeRequest:
    @pytest.fixture
    def request_with_closed_case(self, facility, staff_user, lead_user, doc_type_contact):
        source = _person(facility, staff_user, "Quelle", stage=Client.ContactStage.QUALIFIED)
        target = _person(facility, staff_user, "Ziel")
        case = _case(source, staff_user, "Fall der Quelle")
        _contact(source, doc_type_contact, staff_user, case=case)
        merge_request, _created = create_or_get_client_merge_request(source, target, staff_user, reason="Doppelt")
        _set_status(case, lead_user, Case.Status.CLOSED)
        return merge_request, case, target

    def test_approval_refuses_a_closed_case_and_keeps_the_request_pending(self, request_with_closed_case, admin_user):
        merge_request, _case_row, _target = request_with_closed_case
        before = _merge_trace()

        with pytest.raises(ValidationError) as refused:
            approve_client_merge(DeletionRequest.objects.get(pk=merge_request.pk), admin_user)

        assert refused.value.messages == [CLOSED]
        assert _merge_trace() == before
        assert DeletionRequest.objects.get(pk=merge_request.pk).status == DeletionRequest.Status.PENDING

    def test_approval_merges_after_reopening(self, request_with_closed_case, lead_user, admin_user):
        merge_request, case, target = request_with_closed_case
        _set_status(case, lead_user, Case.Status.OPEN)

        approve_client_merge(DeletionRequest.objects.get(pk=merge_request.pk), admin_user)

        assert Case.objects.get(pk=case.pk).client_id == target.pk
        assert DeletionRequest.objects.get(pk=merge_request.pk).status == DeletionRequest.Status.APPROVED


class TestUnmerge:
    @pytest.fixture
    def merged(self, persons, lead_user):
        source, target, case, linked, free = persons
        merge_clients(source, target, lead_user)
        return Client.objects.get(pk=source.pk), target, case, linked, free

    def test_undo_refuses_a_closed_case_that_would_move_back(self, merged, lead_user):
        source, _target, case, _linked, _free = merged
        _set_status(case, lead_user, Case.Status.CLOSED)
        before = _merge_trace()

        with pytest.raises(ValidationError) as refused:
            unmerge_client(source, lead_user)

        assert refused.value.messages == [CLOSED]
        assert _merge_trace() == before

    def test_undo_moves_the_case_back_after_reopening(self, merged, lead_user):
        source, _target, case, linked, free = merged
        _set_status(case, lead_user, Case.Status.CLOSED)
        _set_status(case, lead_user, Case.Status.OPEN)

        unmerge_client(Client.objects.get(pk=source.pk), lead_user)

        assert Case.objects.get(pk=case.pk).client_id == source.pk
        assert set(Event.objects.filter(pk__in=[linked.pk, free.pk]).values_list("client_id", flat=True)) == {source.pk}

    def test_closed_case_of_the_target_does_not_stop_the_undo(self, merged, staff_user, lead_user):
        source, target, case, _linked, _free = merged
        own = _case(target, staff_user, "Fall des Ziels")
        _set_status(own, lead_user, Case.Status.CLOSED)
        own_row = Case.objects.filter(pk=own.pk).values().get()

        unmerge_client(source, lead_user)

        assert Case.objects.filter(pk=own.pk).values().get() == own_row
        assert Case.objects.get(pk=case.pk).client_id == source.pk
