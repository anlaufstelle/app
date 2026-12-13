"""Write paths under a legal hold set after the page was opened (Refs #3169).

Each refused action is driven through its real route: the response refuses,
the database keeps its state and the action leaves no audit entry. The hold is
set after the page with the action was rendered, so the check happens on the
freshly held record.
"""

from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Activity, AuditLog, Case, Client, DeletionRequest, Event, LegalHold, WorkItem
from core.services.list_bulk_actions import perform_bulk_action, prepare_bulk_action

pytestmark = pytest.mark.django_db

HOLD_MESSAGE = "Aufbewahrungssperre"


def hold(facility, user, target):
    return LegalHold.objects.create(
        facility=facility, target_type=type(target).__name__, target_id=target.pk, created_by=user, reason="Sichern"
    )


def audit_count(*actions):
    return AuditLog.objects.filter(action__in=actions).count()


def opened(client, user, url, action):
    client.force_login(user)
    page = client.get(url)
    assert page.status_code == 200
    assert action in page.content.decode()


# --- Personen-Papierkorb ----------------------------------------------------


@pytest.mark.parametrize(
    ("route", "audit_action"),
    [("client_restore", AuditLog.Action.CLIENT_RESTORED), ("client_anonymize", AuditLog.Action.CLIENT_ANONYMIZED)],
)
def test_client_trash_actions_refuse_a_hold_set_after_opening(
    client, facility, admin_user, client_trashed, route, audit_action
):
    action = reverse(f"core:{route}", kwargs={"pk": client_trashed.pk})
    opened(client, admin_user, reverse("core:client_trash"), action)
    hold(facility, admin_user, client_trashed)

    response = client.post(action, follow=True)

    assert response.status_code == 200
    assert response.redirect_chain[0][1] == 302
    assert HOLD_MESSAGE in response.content.decode()
    client_trashed.refresh_from_db()
    assert client_trashed.is_deleted and client_trashed.anonymized_at is None
    assert client_trashed.pseudonym == "Trash-01"
    assert audit_count(audit_action) == 0


def test_unmerge_refuses_a_hold_on_the_kept_person(client, facility, admin_user, staff_user, client_identified):
    tombstone = Client.objects.create(
        facility=facility,
        contact_stage=Client.ContactStage.IDENTIFIED,
        pseudonym="Zusammengefuehrt-02",
        created_by=staff_user,
        is_deleted=True,
        deleted_at=timezone.now(),
        merged_into=client_identified,
    )
    action = reverse("core:client_unmerge", kwargs={"pk": tombstone.pk})
    opened(client, admin_user, reverse("core:client_trash"), action)
    hold(facility, admin_user, client_identified)

    response = client.post(action, follow=True)

    assert response.status_code == 200
    assert HOLD_MESSAGE in response.content.decode()
    tombstone.refresh_from_db()
    assert tombstone.merged_into_id == client_identified.pk and tombstone.is_deleted
    assert not Activity.objects.filter(context__action=Activity.Action.CLIENT_UNMERGED).exists()


@pytest.mark.parametrize("route", ["client_restore", "client_anonymize"])
def test_privacy_detail_trash_actions_refuse_a_late_hold(client, facility, admin_user, client_trashed, route):
    action = reverse(f"core:{route}", kwargs={"pk": client_trashed.pk})
    opened(client, admin_user, reverse("core:privacy_client_detail", kwargs={"pk": client_trashed.pk}), action)
    hold(facility, admin_user, client_trashed)

    response = client.post(action)

    assert response.status_code == 302
    client_trashed.refresh_from_db()
    assert client_trashed.is_deleted and client_trashed.anonymized_at is None
    assert audit_count(AuditLog.Action.CLIENT_RESTORED, AuditLog.Action.CLIENT_ANONYMIZED) == 0


# --- Fall-Papierkorb --------------------------------------------------------


@pytest.mark.parametrize("target", ["case", "person"])
@pytest.mark.parametrize(
    ("route", "audit_action"),
    [("case_restore", AuditLog.Action.CASE_RESTORED), ("case_anonymize", AuditLog.Action.CASE_ANONYMIZED)],
)
def test_case_trash_actions_refuse_a_hold_set_after_opening(
    client, facility, admin_user, case_trashed, route, audit_action, target
):
    action = reverse(f"core:{route}", kwargs={"pk": case_trashed.pk})
    opened(client, admin_user, reverse("core:case_trash"), action)
    hold(facility, admin_user, case_trashed if target == "case" else case_trashed.client)

    response = client.post(action, follow=True)

    assert response.status_code == 200
    assert response.redirect_chain[0][1] == 302
    case_trashed.refresh_from_db()
    assert case_trashed.is_deleted and case_trashed.anonymized_at is None
    assert case_trashed.title == "Fall im Papierkorb"
    assert audit_count(audit_action) == 0


# --- Aufgaben ---------------------------------------------------------------


@pytest.mark.parametrize("transport", ["htmx", "json"])
def test_task_status_refuses_a_person_hold_set_after_opening(
    client, facility, admin_user, staff_user, client_identified, sample_workitem, transport
):
    action = reverse("core:workitem_status_update", kwargs={"pk": sample_workitem.pk})
    opened(client, staff_user, reverse("core:workitem_inbox"), action)
    hold(facility, admin_user, client_identified)
    updated_at = sample_workitem.updated_at
    payload = {"status": WorkItem.Status.DONE, "expected_updated_at": updated_at.isoformat()}
    headers = {"HTTP_HX_REQUEST": "true"} if transport == "htmx" else {"HTTP_ACCEPT": "application/json"}

    response = client.post(action, payload, **headers)

    assert 400 <= response.status_code < 500
    sample_workitem.refresh_from_db()
    assert sample_workitem.status == WorkItem.Status.OPEN
    assert sample_workitem.updated_at == updated_at
    assert audit_count(AuditLog.Action.WORKITEM_UPDATE) == 0
    assert not Activity.objects.filter(context__action=Activity.Action.WORKITEM_COMPLETED).exists()
    if transport == "htmx":
        assert HOLD_MESSAGE in response.content.decode()


def test_task_bulk_status_refuses_the_whole_selection_under_a_person_hold(
    client, facility, admin_user, staff_user, client_identified, sample_workitem
):
    other = Client.objects.create(
        facility=facility, contact_stage=Client.ContactStage.IDENTIFIED, pseudonym="Frei-01", created_by=staff_user
    )
    free = WorkItem.objects.create(facility=facility, client=other, created_by=staff_user, title="Frei")
    opened(client, staff_user, reverse("core:workitem_inbox"), reverse("core:workitem_bulk_status"))
    hold(facility, admin_user, client_identified)

    response = client.post(
        reverse("core:workitem_bulk_status"),
        {"workitem_ids": [str(sample_workitem.pk), str(free.pk)], "status": WorkItem.Status.DONE},
        follow=True,
    )

    assert response.status_code == 200
    assert HOLD_MESSAGE in response.content.decode()
    assert set(WorkItem.objects.values_list("status", flat=True)) == {WorkItem.Status.OPEN}
    assert audit_count(AuditLog.Action.WORKITEM_UPDATE) == 0


# --- Sammelaktionen der Listen ----------------------------------------------


def _request(user):
    return SimpleNamespace(user=user, current_facility=user.facility)


@pytest.mark.parametrize(("action", "target"), [("close", "case"), ("assign", "case"), ("close", "event")])
def test_case_bulk_actions_refuse_a_hold_set_after_the_selection(
    facility, admin_user, lead_user, case_open, case_event, action, target
):
    prepared = prepare_bulk_action(_request(lead_user), "cases", action, [str(case_open.pk)])
    hold(facility, admin_user, case_open if target == "case" else case_event)
    lead_before = case_open.lead_user_id

    result = perform_bulk_action(
        _request(lead_user), prepared["token"], assignee_id=str(lead_user.pk) if action == "assign" else ""
    )

    assert [row["status"] for row in result] == ["error"]
    case_open.refresh_from_db()
    assert case_open.status == Case.Status.OPEN
    assert case_open.lead_user_id == lead_before
    assert audit_count(AuditLog.Action.CASE_CLOSE, AuditLog.Action.CASE_UPDATE) == 0


# --- Direkter Löschversuch und neuer Kontakt --------------------------------


def test_direct_event_delete_refuses_a_case_hold(client, facility, admin_user, staff_user, case_event):
    action = reverse("core:event_delete", kwargs={"pk": case_event.pk})
    opened(client, staff_user, action, action)
    hold(facility, admin_user, case_event.case)

    response = client.post(action, {"reason": "weg"}, follow=True)

    assert response.status_code == 200
    assert HOLD_MESSAGE in response.content.decode()
    case_event.refresh_from_db()
    assert not case_event.is_deleted
    assert audit_count(AuditLog.Action.DELETE) == 0


def test_new_contact_stays_possible_during_a_person_hold(
    client, facility, admin_user, staff_user, client_identified, doc_type_contact
):
    hold(facility, admin_user, client_identified)
    client.force_login(staff_user)
    payload = {
        "document_type": str(doc_type_contact.pk),
        "client": str(client_identified.pk),
        "occurred_at": timezone.now().strftime("%Y-%m-%dT%H:%M"),
        "dauer": "15",
        "notiz": "Neuer Kontakt trotz Sperre",
    }

    response = client.post(reverse("core:event_create"), payload)

    assert response.status_code == 302
    assert Event.objects.filter(client=client_identified, case__isnull=True, is_deleted=False).count() == 1


def test_new_contact_in_a_held_case_is_refused(client, facility, admin_user, staff_user, case_open, doc_type_contact):
    hold(facility, admin_user, case_open)
    client.force_login(staff_user)
    payload = {
        "document_type": str(doc_type_contact.pk),
        "client": str(case_open.client_id),
        "case": str(case_open.pk),
        "occurred_at": timezone.now().strftime("%Y-%m-%dT%H:%M"),
        "dauer": "15",
        "notiz": "Nicht anlegen",
    }

    response = client.post(reverse("core:event_create"), payload)

    assert response.status_code == 200
    assert HOLD_MESSAGE in response.content.decode()
    assert not Event.objects.filter(case=case_open).exists()


# --- Anträge: stellen bleibt erlaubt, die Entscheidung wartet ----------------


def test_rectification_request_waits_for_the_end_of_a_person_hold(
    client, facility, admin_user, lead_user, client_identified, rectification_request
):
    action = reverse("core:rectification_review", kwargs={"pk": rectification_request.pk})
    client.force_login(lead_user)
    assert client.get(action).status_code == 200
    held = hold(facility, admin_user, client_identified)
    data_before = dict(client_identified.data_json)

    response = client.post(action, {"action": "approve", "review_note": "ok"})

    assert response.status_code == 400
    assert HOLD_MESSAGE in response.content.decode()
    rectification_request.refresh_from_db()
    client_identified.refresh_from_db()
    assert rectification_request.status == rectification_request.Status.PENDING
    assert client_identified.data_json == data_before

    LegalHold.objects.filter(pk=held.pk).update(dismissed_at=timezone.now())
    client.post(action, {"action": "approve", "review_note": "ok"})
    rectification_request.refresh_from_db()
    assert rectification_request.status == rectification_request.Status.APPROVED


@pytest.mark.parametrize("target", ["event", "case", "person"])
def test_delete_form_of_a_held_contact_refuses_on_opening(client, facility, admin_user, staff_user, case_event, target):
    hold(facility, admin_user, {"event": case_event, "case": case_event.case, "person": case_event.client}[target])
    client.force_login(staff_user)

    response = client.get(reverse("core:event_delete", kwargs={"pk": case_event.pk}), follow=True)

    assert response.redirect_chain == [(reverse("core:event_detail", kwargs={"pk": case_event.pk}), 302)]
    assert HOLD_MESSAGE in response.content.decode()


def test_delete_form_of_a_qualified_contact_keeps_the_request_under_hold(
    client, facility, admin_user, staff_user, client_qualified, doc_type_contact
):
    # Four-eyes contacts only get a deletion request, which stays possible.
    event = Event.objects.create(
        facility=facility,
        client=client_qualified,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        created_by=staff_user,
    )
    hold(facility, admin_user, client_qualified)
    client.force_login(staff_user)
    url = reverse("core:event_delete", kwargs={"pk": event.pk})

    assert client.get(url).status_code == 200
    response = client.post(url, {"reason": "Bitte löschen"})

    assert response.status_code == 302
    event.refresh_from_db()
    assert not event.is_deleted
    assert DeletionRequest.objects.filter(target_id=event.pk, status=DeletionRequest.Status.PENDING).exists()
