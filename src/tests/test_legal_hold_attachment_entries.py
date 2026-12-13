"""Legal hold on files and their versions in record views (Refs #3169).

A file chain is protected under the owner rule of the purge service
(``owner_has_active_hold``): the record views mark the chain, its prior
versions included, and offer no permanent deletion; without a hold the purge
link stays for lead and admin.
"""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Client, DocumentType, Event
from tests.test_attachment_overview import _attach, _doc_type, _file_template
from tests.test_legal_hold_list_marking import EXPECTED, get, hold, markers

pytestmark = pytest.mark.django_db

PURGE = 'data-testid="owner-attachment-purge-link"'


def compact(content):
    return [text for text in markers(content) if text == EXPECTED]


def _with_prior_version(facility, owner, ft, user):
    first = _attach(facility, owner, ft, user, "erste.pdf")
    current = _attach(facility, owner, ft, user, "zweite.pdf")
    first.is_current = False
    first.superseded_by = current
    first.superseded_at = timezone.now()
    first.save(update_fields=["is_current", "superseded_by", "superseded_at"])
    return current


@pytest.fixture
def event_file(facility, staff_user, client_identified):
    ft = _file_template(facility, "Ereignis-Datei")
    dt = _doc_type(facility, "Ereignistyp mit Datei", DocumentType.EntityType.EVENT, file_field=ft)
    event = Event.objects.create(
        facility=facility,
        client=client_identified,
        document_type=dt,
        occurred_at=timezone.now(),
        data_json={},
        created_by=staff_user,
    )
    _with_prior_version(facility, event, ft, staff_user)
    return event


@pytest.mark.parametrize("held", ["other_event", "event", "person", None])
@pytest.mark.parametrize("role", ["lead_user", "staff_user"])
def test_event_files_follow_the_owner_rule(
    client, request, facility, admin_user, staff_user, client_identified, doc_type_contact, event_file, held, role
):
    user = request.getfixturevalue(role)
    url = reverse("core:event_detail", kwargs={"pk": event_file.pk})
    before = get(client, user, url)
    assert "attachment-prior-versions" in before
    assert compact(before) == []
    assert (PURGE in before) is (role == "lead_user")

    # A held contact of the same person protects this file, the contact itself stays unheld.
    other_event = Event.objects.create(
        facility=facility, client=client_identified, document_type=doc_type_contact, occurred_at=timezone.now()
    )
    target = {"other_event": other_event, "event": event_file, "person": client_identified}.get(held)
    if target is not None:
        hold(facility, admin_user, target)
    content = get(client, user, url)
    assert compact(content) == ([EXPECTED] if held else [])
    assert (PURGE in content) is (held is None and role == "lead_user")


@pytest.mark.parametrize("held", [True, False])
def test_person_files_follow_the_owner_rule(
    client, facility, admin_user, lead_user, staff_user, doc_type_contact, held
):
    ft = _file_template(facility, "Personen-Datei")
    dt = _doc_type(facility, "Personentyp mit Datei", DocumentType.EntityType.CLIENT, file_field=ft)
    person = Client.objects.create(
        facility=facility,
        contact_stage=Client.ContactStage.IDENTIFIED,
        pseudonym="Datei-3169",
        document_type=dt,
        created_by=staff_user,
    )
    _attach(facility, person, ft, staff_user, "ausweis.pdf")
    if held:
        event = Event.objects.create(
            facility=facility, client=person, document_type=doc_type_contact, occurred_at=timezone.now()
        )
        hold(facility, admin_user, event)
    content = get(client, lead_user, reverse("core:client_detail", kwargs={"pk": person.pk}))
    # The held contact row and the file chain each carry the status.
    assert compact(content) == ([EXPECTED] * 2 if held else [])
    assert (PURGE in content) is not held
