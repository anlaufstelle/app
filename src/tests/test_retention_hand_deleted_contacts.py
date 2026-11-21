"""Contacts deleted by hand must not make a person eligible for the anonymisation bridge."""

from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone

from core.models import Case, Client, Event
from core.retention.anonymization import anonymize_clients
from core.services.events import soft_delete_event

pytestmark = pytest.mark.django_db


def _contact(client, doc_type, user, *, days_ago=0):
    return Event.objects.create(
        facility=client.facility,
        client=client,
        document_type=doc_type,
        occurred_at=timezone.now() - timedelta(days=days_ago),
        data_json={"dauer": 20},
        is_anonymous=False,
        created_by=user,
    )


def _run_retention(facility, path):
    if path == "command":
        call_command("enforce_retention", facility=facility.name, stdout=StringIO())
    else:
        return anonymize_clients(facility, dry_run=path == "preview")


@pytest.mark.parametrize("path", ["service", "preview", "command"])
def test_hand_deleted_only_contact_does_not_anonymize_person(
    client_identified, settings_obj, doc_type_contact, staff_user, facility, path
):
    Case.objects.create(facility=facility, client=client_identified, title="Active case", created_by=staff_user)
    soft_delete_event(_contact(client_identified, doc_type_contact, staff_user), staff_user)

    result = _run_retention(facility, path)

    client_identified.refresh_from_db()
    assert client_identified.anonymized_at is None
    assert client_identified.pseudonym == "Test-ID-01"
    if result is not None:
        assert result["count"] == 0


def test_retention_deleted_contacts_still_anonymize_person_despite_hand_deleted_one(
    client_identified, settings_obj, doc_type_contact, staff_user, facility
):
    expired = _contact(client_identified, doc_type_contact, staff_user, days_ago=400)
    soft_delete_event(_contact(client_identified, doc_type_contact, staff_user), staff_user)

    call_command("enforce_retention", facility=facility.name, stdout=StringIO())

    expired.refresh_from_db()
    assert expired.is_deleted is True
    assert expired.deleted_by is None
    client_identified.refresh_from_db()
    assert client_identified.pseudonym.startswith("Gelöscht-")


def test_person_with_only_hand_deleted_contacts_follows_inactivity_rule(
    client_identified, settings_obj, doc_type_contact, staff_user, facility
):
    soft_delete_event(_contact(client_identified, doc_type_contact, staff_user), staff_user)
    assert anonymize_clients(facility, dry_run=False)["count"] == 0

    Client.objects.filter(pk=client_identified.pk).update(updated_at=timezone.now() - timedelta(days=400))
    assert anonymize_clients(facility, dry_run=False)["count"] == 1
