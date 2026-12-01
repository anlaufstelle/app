from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from time import monotonic, sleep

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import Activity, DocumentTypeField, LegalHold, WorkItem
from core.retention.legal_holds import ActiveLegalHoldError, create_hold_for_target, dismiss_legal_hold
from core.services.attachments import apply_attachment_changes, replace_upload_key
from core.services.case import assign_event_to_case, soft_delete_case, update_case
from core.services.case.deletion import anonymize_case
from core.services.case.workitems import bulk_update_workitem_priority
from core.services.client import update_client
from core.services.client.main import approve_client_deletion, create_or_get_client_deletion_request
from core.services.dashboard import log_activity
from core.services.events import soft_delete_event, update_event
from core.services.file_vault import (
    commit_staged_upload,
    get_attachment_path,
    prepare_encrypted_upload,
    soft_delete_attachment_chain,
)
from tests._retention_race_helpers import backend_pid, waits_for_a_lock
from tests.conftest import PDF_MINIMAL

pytestmark = pytest.mark.django_db

# A short reason such as "AZ" can occur by chance in a CSRF token of the page;
# the refusal check below looks for the reason in the whole response.
_UNIQUE_HOLD_REASON = "hold-reason-3123"


@pytest.mark.parametrize(
    ("owner", "target"),
    [
        ("client_identified", "client_identified"),
        ("client_identified", "case_event"),
        ("case_open", "case_open"),
        ("case_open", "case_event"),
        ("case_event", "case_event"),
        ("case_event", "case_open"),
        ("case_event", "client_identified"),
    ],
)
def test_late_hold_blocks_record_write_until_released(owner, target, facility, admin_user, request):
    record = request.getfixturevalue(owner)
    protected = request.getfixturevalue(target)
    hold = LegalHold.objects.create(
        facility=facility,
        target_type=type(protected).__name__,
        target_id=protected.pk,
        created_by=admin_user,
        reason="Sichern",
    )
    updated_at = record.updated_at
    if owner == "client_identified":
        update, values = update_client, {"pseudonym": "Neues Pseudonym"}
    elif owner == "case_open":
        update, values = update_case, {"title": "Neuer Titel"}
    else:
        update, values = update_event, {"data_json": record.data_json}

    with pytest.raises(ValidationError, match="Aufbewahrungssperre"):
        update(record, admin_user, **values)
    record.refresh_from_db()
    assert record.updated_at == updated_at

    LegalHold.objects.filter(pk=hold.pk).update(expires_at=timezone.localdate() - timedelta(days=1))
    update(record, admin_user, **values)
    record.refresh_from_db()
    assert record.updated_at != updated_at


def test_held_case_rejects_new_event_assignment(facility, admin_user, staff_user, sample_event, case_open):
    LegalHold.objects.create(
        facility=facility,
        target_type="Case",
        target_id=case_open.pk,
        created_by=admin_user,
        reason="Sichern",
    )

    with pytest.raises(ValidationError, match="Aufbewahrungssperre"):
        assign_event_to_case(case_open, sample_event, staff_user)
    sample_event.refresh_from_db()
    assert sample_event.case_id is None


def test_case_form_submitted_after_hold_shows_the_reason(client, facility, admin_user, staff_user, case_open):
    client.force_login(staff_user)
    url = reverse("core:case_update", kwargs={"pk": case_open.pk})
    form = client.get(url)
    assert form.status_code == 200
    title = case_open.title
    create_hold_for_target(facility, target_type="Case", target_id=case_open.pk, user=admin_user, reason="Sichern")

    response = client.post(
        url,
        {"client": str(case_open.client_id), "title": "Nicht speichern", "expected_updated_at": case_open.updated_at},
    )

    assert "Aufbewahrungssperre" in response.content.decode()
    assert "Nicht speichern" in response.content.decode()
    case_open.refresh_from_db()
    assert case_open.title == title


def test_linked_hold_blocks_trash_without_changes(facility, admin_user, staff_user, client_identified, case_event):
    deletion, _ = create_or_get_client_deletion_request(client_identified, staff_user, reason="Löschen")
    hold = create_hold_for_target(
        facility, target_type="Case", target_id=case_event.case_id, user=admin_user, reason="Sichern"
    )

    for trash, record, actor in (
        (approve_client_deletion, deletion, admin_user),
        (soft_delete_case, case_event.case, staff_user),
        (soft_delete_event, case_event, staff_user),
    ):
        with pytest.raises(ValidationError, match="Aufbewahrungssperre|Legal Hold"):
            trash(record, actor)

    client_identified.refresh_from_db()
    case_event.case.refresh_from_db()
    case_event.refresh_from_db()
    assert not client_identified.is_deleted
    assert not case_event.case.is_deleted
    assert not case_event.is_deleted
    deletion.refresh_from_db()
    assert deletion.status == deletion.Status.PENDING

    dismiss_legal_hold(hold, admin_user)
    soft_delete_case(case_event.case, staff_user)
    assert case_event.case.is_deleted


def test_case_anonymization_preserves_directly_held_activity(facility, admin_user, staff_user, case_trashed):
    activity = log_activity(
        facility=facility,
        actor=staff_user,
        verb=Activity.Verb.UPDATED,
        target=case_trashed,
        action=Activity.Action.CASE_CLOSED,
    )
    create_hold_for_target(facility, target_type="Activity", target_id=activity.pk, user=admin_user, reason="Sichern")

    anonymize_case(case_trashed, trigger="retention")

    case_trashed.refresh_from_db()
    activity.refresh_from_db()
    assert case_trashed.anonymized_at is not None
    assert activity.context["action"] == Activity.Action.CASE_CLOSED


def test_hold_preserves_attachment_version_and_cleans_rejected_upload(
    facility, admin_user, staff_user, case_event, authz_attachment
):
    field = authz_attachment.field_template
    DocumentTypeField.objects.create(document_type=case_event.document_type, field_template=field, sort_order=0)
    case_event.data_json[field.slug] = {"__files__": True, "entries": [{"id": str(authz_attachment.pk), "sort": 0}]}
    case_event.save(update_fields=["data_json"])
    staged = prepare_encrypted_upload(
        facility,
        SimpleUploadedFile("ersatz.pdf", PDF_MINIMAL, content_type="application/pdf"),
        staff_user,
        owner=case_event,
    )
    existing_path = get_attachment_path(authz_attachment)
    original = existing_path.read_bytes()
    original_data = case_event.data_json.copy()
    hold = create_hold_for_target(
        facility, target_type="Case", target_id=case_event.case_id, user=admin_user, reason="Sichern"
    )

    with pytest.raises(ActiveLegalHoldError):
        commit_staged_upload(case_event, field, staged, staff_user, supersedes=authz_attachment)
    assert not staged.output_path.exists()
    with pytest.raises(ActiveLegalHoldError):
        soft_delete_attachment_chain(case_event, authz_attachment.entry_id, staff_user)

    before = set(existing_path.parent.iterdir())
    with pytest.raises(ActiveLegalHoldError):
        apply_attachment_changes(
            case_event,
            staff_user,
            {f"{field.slug}__remove": str(authz_attachment.entry_id)},
            {
                replace_upload_key(field.slug, authz_attachment.entry_id): SimpleUploadedFile(
                    "ersatz.pdf", PDF_MINIMAL, content_type="application/pdf"
                )
            },
            {},
            case_event.document_type,
        )
    assert set(existing_path.parent.iterdir()) == before
    authz_attachment.refresh_from_db()
    case_event.refresh_from_db()
    assert case_event.data_json == original_data
    assert authz_attachment.deleted_at is None
    assert case_event.attachments.count() == 1
    assert existing_path.read_bytes() == original

    dismiss_legal_hold(hold, admin_user)
    assert soft_delete_attachment_chain(case_event, authz_attachment.entry_id, staff_user) == 1


def test_held_workitem_refuses_whole_batch(facility, admin_user, client_identified):
    held = WorkItem.objects.create(
        facility=facility, client=client_identified, title="Geschützt", created_by=admin_user
    )
    free = WorkItem.objects.create(facility=facility, title="Frei", created_by=admin_user)
    original_priorities = (held.priority, free.priority)
    create_hold_for_target(
        facility, target_type="Client", target_id=client_identified.pk, user=admin_user, reason="Sichern"
    )

    with pytest.raises(ActiveLegalHoldError):
        bulk_update_workitem_priority([free, held], admin_user, WorkItem.Priority.URGENT)
    held.refresh_from_db()
    free.refresh_from_db()
    assert (held.priority, free.priority) == original_priorities


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
def test_update_waiting_on_hold_placement_uses_committed_hold(facility, admin_user, client_identified):
    worker_pid = Queue()
    original = client_identified.pseudonym

    def update_in_separate_connection():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '8s'")
            worker_pid.put(backend_pid())
            update_client(client_identified, admin_user, pseudonym="Verworfen")
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            create_hold_for_target(
                facility, target_type="Client", target_id=client_identified.pk, user=admin_user, reason="Sichern"
            )
            writer = executor.submit(update_in_separate_connection)
            pid = worker_pid.get(timeout=5)
            deadline = monotonic() + 5
            while not waits_for_a_lock(pid) and monotonic() < deadline:
                sleep(0.01)
            assert waits_for_a_lock(pid)

        with pytest.raises(ActiveLegalHoldError):
            writer.result(timeout=8)

    client_identified.refresh_from_db()
    assert client_identified.pseudonym == original


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
def test_person_hold_placement_locks_the_events_of_the_person(facility, admin_user, client_identified, sample_event):
    """The merge source redaction reads event holds under the event locks (Refs #3123).

    A person hold takes the person's event rows before it writes (in
    ``_lock_hold_proposals``), like the case hold, so a redaction that already
    locked a moved event sees the committed hold or makes the placement wait.
    """
    assert sample_event.client_id == client_identified.pk
    worker_pid = Queue()

    def lock_event_in_separate_connection():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '8s'")
            worker_pid.put(backend_pid())
            with transaction.atomic():
                return list(type(sample_event).objects.filter(pk=sample_event.pk).select_for_update())
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            create_hold_for_target(
                facility, target_type="Client", target_id=client_identified.pk, user=admin_user, reason="Sichern"
            )
            locker = executor.submit(lock_event_in_separate_connection)
            pid = worker_pid.get(timeout=5)
            deadline = monotonic() + 5
            while not waits_for_a_lock(pid) and monotonic() < deadline:
                sleep(0.01)
            assert waits_for_a_lock(pid)
        assert len(locker.result(timeout=8)) == 1


@pytest.mark.parametrize(
    ("fixture", "update_route", "detail_route", "target_type"),
    [
        ("case_open", "case_update", "case_detail", "Case"),
        ("client_identified", "client_update", "client_detail", "Client"),
        ("case_event", "event_update", "event_detail", "Case"),
    ],
)
def test_held_edit_links_open_the_read_only_record(
    client, request, facility, admin_user, staff_user, fixture, update_route, detail_route, target_type
):
    record = request.getfixturevalue(fixture)
    target_id = record.case_id if fixture == "case_event" else record.pk
    hold = create_hold_for_target(
        facility, target_type=target_type, target_id=target_id, user=admin_user, reason="Sichern"
    )
    client.force_login(staff_user)

    update_url = reverse(f"core:{update_route}", args=[record.pk])
    detail_url = reverse(f"core:{detail_route}", args=[record.pk])
    response = client.get(update_url)
    assert response.status_code == 302
    assert response.url == detail_url

    dismiss_legal_hold(hold, admin_user)
    assert client.get(update_url).status_code == 200


def _held_form_route(name, records):
    """Form URL, expected redirect and hold target of each form a hold refuses on opening."""
    case, person, event, episode, workitem = (
        records[key] for key in ("case_open", "client_identified", "case_event", "episode", "sample_workitem")
    )
    case_detail = reverse("core:case_detail", args=[case.pk])
    person_detail = reverse("core:client_detail", args=[person.pk])
    return {
        "case_update": (reverse("core:case_update", args=[case.pk]), case_detail, ("Case", case.pk)),
        "client_update": (reverse("core:client_update", args=[person.pk]), person_detail, ("Event", event.pk)),
        "event_update": (
            reverse("core:event_update", args=[event.pk]),
            reverse("core:event_detail", args=[event.pk]),
            ("Client", person.pk),
        ),
        "episode_create": (reverse("core:episode_create", args=[case.pk]), case_detail, ("Case", case.pk)),
        "episode_update": (
            reverse("core:episode_update", args=[case.pk, episode.pk]),
            case_detail,
            ("Client", person.pk),
        ),
        "workitem_update": (
            reverse("core:workitem_update", args=[workitem.pk]),
            reverse("core:workitem_detail", args=[workitem.pk]),
            ("Client", person.pk),
        ),
        "case_create": (f"{reverse('core:case_create')}?client={person.pk}", person_detail, ("Client", person.pk)),
        "workitem_create": (
            f"{reverse('core:workitem_create')}?client={person.pk}",
            person_detail,
            ("Client", person.pk),
        ),
    }[name]


@pytest.mark.parametrize(
    "route",
    [
        "case_update",
        "client_update",
        "event_update",
        "episode_create",
        "episode_update",
        "workitem_update",
        "case_create",
        "workitem_create",
    ],
)
def test_held_forms_refuse_on_opening_with_the_hold_message(
    client, request, facility, admin_user, staff_user, route, case_open, client_identified, case_event, episode
):
    """A form under hold is refused before any input, not only on saving (Refs #3123)."""
    workitem = WorkItem.objects.create(
        facility=facility, client=client_identified, created_by=staff_user, title="Aufgabe unter Sperre"
    )
    records = {
        "case_open": case_open,
        "client_identified": client_identified,
        "case_event": case_event,
        "episode": episode,
        "sample_workitem": workitem,
    }
    url, target_url, (target_type, target_id) = _held_form_route(route, records)
    client.force_login(staff_user)
    assert client.get(url).status_code == 200

    hold = create_hold_for_target(
        facility, target_type=target_type, target_id=target_id, user=admin_user, reason=_UNIQUE_HOLD_REASON
    )
    response = client.get(url, follow=True)
    assert response.redirect_chain == [(target_url, 302)]
    assert [str(message) for message in response.context["messages"]] == [
        "Für diesen Datensatz besteht eine aktive Aufbewahrungssperre."
    ]
    assert _UNIQUE_HOLD_REASON not in response.content.decode()

    dismiss_legal_hold(hold, admin_user)
    assert client.get(url).status_code == 200


@pytest.mark.parametrize("route", ["workitem_update", "case_create", "workitem_create"])
def test_forms_for_new_linked_records_ignore_holds_on_other_records(
    client, facility, admin_user, staff_user, route, case_open, client_identified, case_event, episode
):
    """Only a direct person hold blocks tasks and new cases; a case or event hold does not."""
    workitem = WorkItem.objects.create(
        facility=facility, client=client_identified, created_by=staff_user, title="Aufgabe ohne Sperre"
    )
    records = {
        "case_open": case_open,
        "client_identified": client_identified,
        "case_event": case_event,
        "episode": episode,
        "sample_workitem": workitem,
    }
    url, _target_url, _target = _held_form_route(route, records)
    create_hold_for_target(
        facility, target_type="Case", target_id=case_open.pk, user=admin_user, reason=_UNIQUE_HOLD_REASON
    )
    create_hold_for_target(
        facility, target_type="Event", target_id=case_event.pk, user=admin_user, reason=_UNIQUE_HOLD_REASON
    )
    client.force_login(staff_user)
    assert client.get(url).status_code == 200


def test_hold_refreshes_offline_edit_permission_and_refuses_the_stale_replay(
    client, facility, admin_user, staff_user, case_event
):
    client.force_login(staff_user)
    bundle_url = reverse("core:offline_bundle", args=[case_event.client_id])
    before = client.get(bundle_url)
    cases_url = reverse("core:cases_for_client")
    params = {"client": str(case_event.client_id)}
    case_pk = str(case_event.case_id)
    assert any(case["id"] == case_pk for case in client.get(cases_url, params).json())
    pk = str(case_event.pk)
    assert next(event for event in before.json()["events"] if event["pk"] == pk)["can_edit"]
    hold = create_hold_for_target(
        facility, target_type="Case", target_id=case_event.case_id, user=admin_user, reason="Sichern"
    )

    after = client.get(bundle_url, headers={"If-None-Match": before["ETag"]})
    assert after.status_code == 200
    assert next(event for event in after.json()["events"] if event["pk"] == pk)["can_edit"] is False
    assert next(case for case in after.json()["cases"] if case["pk"] == case_pk)["active_legal_hold"]
    assert all(case["id"] != case_pk for case in client.get(cases_url, params).json())
    updated_at = case_event.updated_at
    replay = client.post(
        reverse("core:event_update", args=[case_event.pk]),
        {"expected_updated_at": updated_at.isoformat()},
        headers={"Accept": "application/json", "X-Offline-Replay": "1"},
    )
    assert replay.status_code == 422
    assert "Aufbewahrungssperre" in replay.content.decode()
    assert replay.get("X-Offline-Replay-Result") is None
    case_event.refresh_from_db()
    assert case_event.updated_at == updated_at

    dismiss_legal_hold(hold, admin_user)
    latest = client.get(bundle_url, headers={"If-None-Match": after["ETag"]})
    assert latest.status_code == 200
    assert next(event for event in latest.json()["events"] if event["pk"] == pk)["can_edit"]
