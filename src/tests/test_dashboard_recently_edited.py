"""Own recent changes on the dashboard use live, readable labels."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Activity, AuditLog, Client, DocumentType, Event, EventHistory
from core.services.audit import audit_event
from core.services.case.cases import create_case, update_case
from core.services.client import create_client, update_client
from core.services.dashboard.activity import log_activity
from core.services.dashboard.recently_edited import dashboard_recently_edited
from core.services.events.crud import create_event, update_event

pytestmark = pytest.mark.django_db


def test_standard_creates_and_edits_are_deduplicated(facility, staff_user, lead_user, doc_type_contact):
    now = timezone.now()
    person = create_client(facility, staff_user, pseudonym="Damals", contact_stage=Client.ContactStage.IDENTIFIED)
    case = create_case(facility, staff_user, person, "Erster Falltitel")
    event = create_event(facility, staff_user, doc_type_contact, now, {"dauer": 15}, client=person)

    update_event(event, staff_user, {"dauer": 20, "notiz": "Nur im Ereignis sichtbar"})
    update_case(case, staff_user, title="Aktueller Falltitel")
    update_case(case, staff_user, title="Endgültiger Falltitel")
    update_client(person, lead_user, pseudonym="Aktueller Personenname")
    create_case(facility, lead_user, person, "Nur von der Leitung bearbeitet")

    items = dashboard_recently_edited(facility, staff_user)
    assert [item["url"] for item in items] == [
        reverse("core:case_detail", args=[case.pk]),
        reverse("core:event_detail", args=[event.pk]),
        reverse("core:client_detail", args=[person.pk]),
    ]
    assert [item["label"] for item in items] == ["Endgültiger Falltitel", "Kontakt", "Aktueller Personenname"]


def test_current_read_access_applies_before_ranked_limit(
    facility, other_facility, assistant_user, staff_user, case_open, doc_type_contact, client_identified
):
    now = timezone.now()
    recent_people = [
        Client.objects.create(facility=facility, pseudonym=f"Person {index}", created_by=staff_user)
        for index in range(6)
    ]
    for index, person in enumerate(recent_people):
        Activity.objects.create(
            facility=facility,
            actor=assistant_user,
            verb=Activity.Verb.UPDATED,
            target=person,
            occurred_at=now - timedelta(seconds=index + 10),
        )
    for index in range(8):
        Activity.objects.create(
            facility=facility,
            actor=assistant_user,
            verb=Activity.Verb.UPDATED,
            target=recent_people[0],
            occurred_at=now + timedelta(seconds=index),
        )

    removed = Client.objects.create(facility=facility, pseudonym="Gelöscht", created_by=staff_user)
    inactive = Client.objects.create(facility=facility, pseudonym="Inaktiv", is_active=False, created_by=staff_user)
    other_person = Client.objects.create(facility=other_facility, pseudonym="Fremd")
    restricted_type = DocumentType.objects.create(
        facility=facility, name="Geschützter Typ", sensitivity=DocumentType.Sensitivity.HIGH
    )
    restricted = Event.objects.create(
        facility=facility,
        document_type=restricted_type,
        client=client_identified,
        occurred_at=now,
        created_by=staff_user,
    )
    removed_event = Event.objects.create(
        facility=facility, document_type=doc_type_contact, client=removed, occurred_at=now, created_by=staff_user
    )
    removed.is_deleted = True
    removed.save(update_fields=["is_deleted"])
    for target in (case_open, removed, inactive, other_person, restricted, removed_event):
        log_activity(
            facility=facility,
            actor=assistant_user,
            verb=Activity.Verb.UPDATED,
            target=target,
            action=Activity.Action.CLIENT_UPDATED,
        )
    audit_event(
        AuditLog.Action.CLIENT_UPDATE,
        user=assistant_user,
        facility=facility,
        target_type="Client",
        target_id="legacy-invalid-id",
    )

    items = dashboard_recently_edited(facility, assistant_user)
    assert [item["label"] for item in items] == [person.pseudonym for person in recent_people[:5]]
    assert dashboard_recently_edited(other_facility, assistant_user) == []


def test_contact_history_without_current_audit_is_a_source(facility, assistant_user, sample_event):
    EventHistory.objects.create(event=sample_event, changed_by=assistant_user, action=EventHistory.Action.UPDATE)

    items = dashboard_recently_edited(facility, assistant_user)

    assert [item["url"] for item in items] == [reverse("core:event_detail", args=[sample_event.pk])]
