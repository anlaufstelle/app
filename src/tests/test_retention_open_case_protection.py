"""An open case keeps the person when the retention run deletes their last contact (Refs #3443)."""

from datetime import timedelta
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.utils import timezone

from core.models import Case, Client, Event, WorkItem
from core.retention import anonymization
from core.retention.anonymization import anonymize_clients
from core.retention.proposals import build_retention_dashboard_context
from core.services.compliance import k_anonymize_client

pytestmark = pytest.mark.django_db

STAGES = [Client.ContactStage.IDENTIFIED, Client.ContactStage.QUALIFIED]


def _expired_contact(person, doc_type, user, *, case=None, deleted_by_run=False):
    return Event.objects.create(
        facility=person.facility,
        client=person,
        case=case,
        document_type=doc_type,
        occurred_at=timezone.now() - timedelta(days=400),
        data_json={"dauer": 20},
        is_anonymous=False,
        created_by=user,
        **({"is_deleted": True, "deleted_at": timezone.now()} if deleted_by_run else {}),
    )


def _case(person, user, **values):
    return Case.objects.create(
        facility=person.facility, client=person, title="Housing support", created_by=user, **values
    )


def test_run_deletes_expired_contact_but_keeps_person_case_and_task(
    client_identified, settings_obj, doc_type_contact, staff_user, facility
):
    case = _case(client_identified, staff_user)
    task = WorkItem.objects.create(
        facility=facility, client=client_identified, title="Call the landlord", created_by=staff_user
    )
    in_case = _expired_contact(client_identified, doc_type_contact, staff_user, case=case)
    without_case = _expired_contact(client_identified, doc_type_contact, staff_user)
    before = Client.objects.filter(pk=client_identified.pk).values().get()

    call_command("enforce_retention", facility=facility.name, stdout=StringIO())

    for contact in (in_case, without_case):
        contact.refresh_from_db()
        assert contact.is_deleted is True
        assert contact.data_json == {}
    assert Client.objects.filter(pk=client_identified.pk).values().get() == before
    case.refresh_from_db()
    assert (case.title, case.status, case.anonymized_at) == ("Housing support", Case.Status.OPEN, None)
    task.refresh_from_db()
    assert task.title == "Call the landlord"


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("dry_run", [False, True])
def test_open_case_protects_person_whose_contacts_are_all_deleted(
    client_identified, settings_obj, doc_type_contact, staff_user, facility, stage, dry_run
):
    Client.objects.filter(pk=client_identified.pk).update(contact_stage=stage)
    _case(client_identified, staff_user)
    _expired_contact(client_identified, doc_type_contact, staff_user, deleted_by_run=True)

    assert anonymize_clients(facility, dry_run=dry_run)["count"] == 0
    client_identified.refresh_from_db()
    assert client_identified.pseudonym == "Test-ID-01"


def test_open_case_protects_person_in_a_facility_without_settings(
    client_identified, doc_type_contact, staff_user, facility
):
    """The person bridge itself needs no periods, so the protection must not depend on them."""
    _case(client_identified, staff_user)
    _expired_contact(client_identified, doc_type_contact, staff_user, deleted_by_run=True)

    assert anonymize_clients(facility, dry_run=False)["count"] == 0


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("other_case", ["none", "closed", "in_trash", "other_person"])
def test_person_without_open_case_is_anonymized_as_before(
    client_identified, client_qualified, settings_obj, doc_type_contact, staff_user, facility, stage, other_case
):
    Client.objects.filter(pk=client_identified.pk).update(contact_stage=stage)
    if other_case == "closed":
        _case(client_identified, staff_user, status=Case.Status.CLOSED, closed_at=timezone.now())
    elif other_case == "in_trash":
        _case(client_identified, staff_user, is_deleted=True, deleted_at=timezone.now())
    elif other_case == "other_person":
        _case(client_qualified, staff_user)
    _expired_contact(client_identified, doc_type_contact, staff_user, deleted_by_run=True)

    assert anonymize_clients(facility, dry_run=True)["count"] == 1
    assert anonymize_clients(facility, dry_run=False)["count"] == 1
    client_identified.refresh_from_db()
    assert client_identified.pseudonym.startswith("Gelöscht-")
    client_qualified.refresh_from_db()
    assert client_qualified.anonymized_at is None


def test_next_run_anonymizes_person_after_the_last_open_case_is_closed(
    client_identified, settings_obj, doc_type_contact, staff_user, facility
):
    first, second = _case(client_identified, staff_user), _case(client_identified, staff_user)
    _expired_contact(client_identified, doc_type_contact, staff_user, deleted_by_run=True)
    closed = {"status": Case.Status.CLOSED, "closed_at": timezone.now()}

    Case.objects.filter(pk=first.pk).update(**closed)
    assert anonymize_clients(facility, dry_run=False)["count"] == 0
    Case.objects.filter(pk=second.pk).update(**closed)
    assert anonymize_clients(facility, dry_run=False)["count"] == 1


@pytest.mark.parametrize("change", ["new_case", "reopened_case"])
def test_case_opened_during_the_run_protects_the_person(
    client_identified, settings_obj, doc_type_contact, staff_user, facility, change
):
    closed = _case(client_identified, staff_user, status=Case.Status.CLOSED, closed_at=timezone.now())
    _expired_contact(client_identified, doc_type_contact, staff_user, deleted_by_run=True)
    original = anonymization.lock_current_settings

    def open_case_before_the_person_is_locked(locked_facility):
        if change == "new_case":
            _case(client_identified, staff_user)
        else:
            Case.objects.filter(pk=closed.pk).update(status=Case.Status.OPEN, closed_at=None)
        return original(locked_facility)

    with patch.object(anonymization, "lock_current_settings", side_effect=open_case_before_the_person_is_locked):
        result = anonymize_clients(facility, dry_run=False)

    assert result["count"] == 0
    client_identified.refresh_from_db()
    assert client_identified.anonymized_at is None


@pytest.mark.parametrize("stage", STAGES)
def test_overview_lists_dormant_open_cases_for_both_contact_stages(
    client_identified, settings_obj, staff_user, facility, stage
):
    settings_obj.retention_open_case_inactive_days = 30
    settings_obj.save(update_fields=["retention_open_case_inactive_days"])
    Client.objects.filter(pk=client_identified.pk).update(contact_stage=stage)
    dormant, active, closed = (_case(client_identified, staff_user) for _ in range(3))
    long_ago = timezone.now() - timedelta(days=31)
    Case.objects.filter(pk=dormant.pk).update(last_activity_at=long_ago)
    Case.objects.filter(pk=active.pk).update(last_activity_at=timezone.now() - timedelta(days=29))
    Case.objects.filter(pk=closed.pk).update(
        last_activity_at=long_ago, status=Case.Status.CLOSED, closed_at=timezone.now()
    )

    listed = build_retention_dashboard_context(facility)["inactive_cases"]

    assert [(case.pk, case.inactive_days) for case in listed] == [(dormant.pk, 31)]


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("gone", ["person_anonymized", "person_k_anonymized", "person_in_trash", "case_in_trash"])
def test_overview_leaves_out_open_cases_that_no_longer_protect_a_person(
    client_identified, settings_obj, staff_user, facility, stage, gone
):
    Client.objects.filter(pk=client_identified.pk).update(contact_stage=stage)
    case = _case(client_identified, staff_user)
    Case.objects.filter(pk=case.pk).update(last_activity_at=timezone.now() - timedelta(days=400))
    client_identified.refresh_from_db()
    assert len(build_retention_dashboard_context(facility)["inactive_cases"]) == 1

    if gone == "person_anonymized":
        client_identified.anonymize()
    elif gone == "person_k_anonymized":
        k_anonymize_client(client_identified)
    elif gone == "person_in_trash":
        Client.objects.filter(pk=client_identified.pk).update(is_deleted=True, deleted_at=timezone.now())
    else:
        Case.objects.filter(pk=case.pk).update(is_deleted=True, deleted_at=timezone.now())

    assert build_retention_dashboard_context(facility)["inactive_cases"] == []
