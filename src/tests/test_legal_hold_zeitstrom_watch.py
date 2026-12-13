"""The Zeitstrom watch follows the legal hold status of shown rows (Refs #3169).

Feed cards and focus box tasks carry the shared status. A change of the
effective hold alone moves the validator of the section that shows the row,
so the open page reloads that section through the existing watch; an
unchanged status keeps ``304``. A hold of another facility moves nothing.
"""

import pytest
from django.utils import timezone

from core.models import Activity, Client, DocumentType, Event, LegalHold, WorkItem
from core.retention.legal_holds import dismiss_legal_hold
from core.services.dashboard import log_activity
from tests.test_legal_hold_list_marking import hold
from tests.test_zeitstrom_watch import _watch

pytestmark = pytest.mark.django_db


def _ban_type(facility):
    return DocumentType.objects.create(
        facility=facility,
        name="Hausverbot",
        system_type=DocumentType.SystemType.BAN,
        min_contact_stage=Client.ContactStage.IDENTIFIED,
    )


@pytest.fixture
def shown(facility, staff_user, client_identified, case_open, doc_type_contact):
    """One row of each kind, all of the held person: a contact in its case, a
    house ban, an activity and an urgent task (feed and focus box)."""

    def event(document_type):
        return Event.objects.create(
            facility=facility,
            client=client_identified,
            case=case_open,
            document_type=document_type,
            occurred_at=timezone.now(),
            created_by=staff_user,
        )

    contact = event(doc_type_contact)
    ban = event(_ban_type(facility))
    log_activity(
        facility=facility,
        actor=staff_user,
        verb=Activity.Verb.UPDATED,
        target=client_identified,
        action=Activity.Action.CLIENT_UPDATED,
    )
    task = WorkItem.objects.create(
        facility=facility,
        client=client_identified,
        created_by=staff_user,
        title="Aufgabe 3169",
        priority=WorkItem.Priority.URGENT,
    )
    return {"contact": contact, "ban": ban, "task": task}


def _changed(client, first, params):
    response = _watch(client, params=params, etag=first["ETag"], validators=first.json()["validators"])
    assert response.status_code == 200
    return sorted(response.json()["components"]), response


@pytest.mark.parametrize(
    ("params", "targets", "expected"),
    [
        # Direct on a shown contact or house ban, inherited from the case; the
        # second hold keeps the same rows protected. The events filter shows the
        # contact and the house ban of the case.
        ({"type": "events"}, ("contact", "case"), ["feed"]),
        ({"type": "events"}, ("case", "person"), ["feed", "focus_box"]),
        ({"type": "bans"}, ("ban", "person"), ["feed", "focus_box"]),
        # Inherited from the person: every feed kind and the focus box task.
        ({}, ("person",), ["feed", "focus_box"]),
        ({"type": "activities"}, ("person",), ["feed", "focus_box"]),
        ({"type": "workitems"}, ("person",), ["feed", "focus_box"]),
    ],
)
def test_watch_follows_setting_and_ending_the_last_hold(
    client, facility, admin_user, staff_user, client_identified, case_open, shown, params, targets, expected
):
    client.force_login(staff_user)
    first = _watch(client, params=params)
    assert first.status_code == 200
    assert _watch(client, params=params, etag=first["ETag"]).status_code == 304

    records = {"person": client_identified, "case": case_open, **shown}
    holds = [hold(facility, admin_user, records[target]) for target in targets]
    components, held = _changed(client, first, params)
    assert components == expected
    assert _watch(client, params=params, etag=held["ETag"]).status_code == 304

    # The status stays while one effective hold is left.
    for earlier in holds[:-1]:
        dismiss_legal_hold(earlier, admin_user)
        assert _watch(client, params=params, etag=held["ETag"]).status_code == 304

    dismiss_legal_hold(holds[-1], admin_user)
    released = _watch(client, params=params, etag=held["ETag"])
    assert released.status_code == 200
    assert released["ETag"] == first["ETag"]


def test_watch_ignores_an_unshown_record_and_another_facility(
    client, facility, second_facility, admin_user, staff_user, second_facility_user, client_identified, shown
):
    client.force_login(staff_user)
    first = _watch(client)
    # The same keys under another facility protect nothing here.
    for record in (client_identified, shown["contact"], shown["ban"]):
        LegalHold.objects.create(
            facility=second_facility, target_type=type(record).__name__, target_id=record.pk, created_by=admin_user
        )
    assert _watch(client, etag=first["ETag"]).status_code == 304

    # A hold here moves nothing on the other facility's open page.
    client.force_login(second_facility_user)
    other = _watch(client)
    hold(facility, admin_user, client_identified)
    assert _watch(client, etag=other["ETag"]).status_code == 304

    # A held person without a shown row changes no section.
    client.force_login(staff_user)
    first = _watch(client)
    unshown = Client.objects.create(
        facility=facility, contact_stage=Client.ContactStage.IDENTIFIED, pseudonym="Ohne-Zeile", created_by=staff_user
    )
    hold(facility, admin_user, unshown)
    assert _watch(client, etag=first["ETag"]).status_code == 304


@pytest.mark.parametrize("kind", ["contact", "task", "contact_without_case"])
def test_unrelated_hold_keeps_validator_for_rows_without_a_link(
    client, facility, admin_user, staff_user, client_identified, case_open, doc_type_contact, kind
):
    """Missing person or case links never turn an unrelated hold into a visible change."""
    if kind == "task":
        WorkItem.objects.create(
            facility=facility,
            created_by=staff_user,
            title="Aufgabe ohne Person",
            priority=WorkItem.Priority.URGENT,
        )
    else:
        Event.objects.create(
            facility=facility,
            client=client_identified if kind == "contact_without_case" else None,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            created_by=staff_user,
        )
    client.force_login(staff_user)
    params = {"time_filter": "all", "type": "workitems" if kind == "task" else "events"}
    first = _watch(client, params=params)
    assert first.status_code == 200
    unrelated = case_open if kind == "contact_without_case" else client_identified
    hold(facility, admin_user, unrelated)
    assert _watch(client, params=params, etag=first["ETag"]).status_code == 304
