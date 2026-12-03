"""Bulk actions use the same individual workflows and retain their boundaries."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client as BrowserClient
from django.urls import reverse
from django.utils import timezone, translation

from core.models import AuditLog, Case, Client, DeletionRequest, Event, LegalHold, User
from core.services.knowledge import save_article
from core.services.list_bulk_actions import perform_bulk_action, prepare_bulk_action, review_bulk_action

pytestmark = pytest.mark.django_db


def request_for(user):
    return SimpleNamespace(user=user, current_facility=user.facility)


def selection(user, kind, action, objects):
    return prepare_bulk_action(request_for(user), kind, action, [str(obj.pk) for obj in objects])


def test_article_bulk_action_keeps_scope_and_checks_reviewed_revision(lead_user, staff_user, foreign_knowledge_article):
    values = {"artikel-titel": "Geprüfter Artikel", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Ablauf"}
    published = save_article(lead_user.facility, lead_user, values, publish=True)
    changed = save_article(lead_user.facility, lead_user, values)
    request = request_for(lead_user)

    with pytest.raises(PermissionDenied):
        selection(staff_user, "knowledge", "archive", [published])

    prepared = prepare_bulk_action(
        request, "knowledge", "archive", [published.pk, changed.pk, foreign_knowledge_article.pk, uuid4()]
    )
    assert [row["eligible"] for row in prepared["rows"]] == [True, True, False, False]
    assert prepared["rows"][2]["label"] == prepared["rows"][3]["label"] == "Nicht verfügbar"
    assert not prepared["rows"][2]["url"]
    assert published.archived_at is None
    save_article(lead_user.facility, lead_user, values, article=changed, expected_revision=changed.latest_revision_id)
    assert review_bulk_action(request, prepared["token"])["token"] == prepared["token"]

    rows = perform_bulk_action(request, prepared["token"])
    assert [row["status"] for row in rows] == ["done", "error", "error", "error"]
    assert rows[0]["url"] == reverse("core:knowledge_detail", kwargs={"pk": published.pk})
    published.refresh_from_db()
    changed.refresh_from_db()
    assert published.archived_at is not None
    assert changed.archived_at is None

    prepared = selection(lead_user, "knowledge", "reactivate", [published, changed])
    assert [row["eligible"] for row in prepared["rows"]] == [True, False]
    rows = perform_bulk_action(request, prepared["token"])
    assert [row["status"] for row in rows] == ["done", "error"]
    assert rows[0]["url"] == reverse("core:knowledge_edit", kwargs={"pk": published.pk})
    published.refresh_from_db()
    assert published.archived_at is None and published.published_revision_id is not None


def test_article_bulk_review_and_execute_use_editorial_role(client, lead_user, staff_user, authz_knowledge_article):
    review_url = reverse("core:list_bulk_review", kwargs={"list_kind": "knowledge"})
    execute_url = reverse("core:list_bulk_execute", kwargs={"list_kind": "knowledge"})
    return_to = reverse("core:knowledge_editorial") + "?status=published"
    data = {"action": "archive", "selected": [authz_knowledge_article.pk], "return_to": return_to}

    client.force_login(staff_user)
    assert client.post(review_url, data).status_code == 403
    client.force_login(lead_user)
    assert client.get(review_url).status_code == 405
    assert client.get(execute_url).status_code == 405
    preview = client.post(review_url, data)

    assert preview.status_code == 200
    bulk = preview.context["bulk"]
    assert bulk["return_to"] == return_to
    assert not bulk["needs_reason"] and not bulk["needs_assignee"]
    assert authz_knowledge_article.archived_at is None

    User.objects.filter(pk=lead_user.pk).update(role=User.Role.STAFF)
    assert client.post(execute_url, {"token": bulk["token"]}).status_code == 403
    authz_knowledge_article.refresh_from_db()
    assert authz_knowledge_article.archived_at is None

    User.objects.filter(pk=lead_user.pk).update(role=User.Role.LEAD)
    result = client.post(execute_url, {"token": bulk["token"]})
    assert result.status_code == 200
    assert result.context["done_count"] == 1
    assert client.get(result.context["rows"][0]["url"]).status_code == 200
    authz_knowledge_article.refresh_from_db()
    assert authz_knowledge_article.archived_at is not None


def test_person_requests_are_individual_and_repeated_submit_is_idempotent(staff_user, client_identified):
    second = Client.objects.create(facility=staff_user.facility, pseudonym="Bulk zweite Person", created_by=staff_user)
    prepared = selection(staff_user, "clients", "request_delete", [client_identified, second])
    rows = perform_bulk_action(request_for(staff_user), prepared["token"], reason="Auf Wunsch löschen")
    assert [row["status"] for row in rows] == ["done", "done"]
    assert DeletionRequest.objects.filter(status="pending").count() == 2
    audit_count = AuditLog.objects.count()
    repeated = perform_bulk_action(request_for(staff_user), prepared["token"], reason="Auf Wunsch löschen")
    assert all(row["status"] == "skipped" for row in repeated)
    assert DeletionRequest.objects.filter(status="pending").count() == 2
    assert AuditLog.objects.count() == audit_count
    client_identified.refresh_from_db()
    assert not client_identified.is_deleted


def test_foreign_or_missing_objects_do_not_reveal_labels(staff_user, client_identified, foreign_client):
    prepared = prepare_bulk_action(
        request_for(staff_user),
        "clients",
        "request_delete",
        [str(client_identified.pk), str(foreign_client.pk), str(uuid4())],
    )
    assert prepared["rows"][1]["label"] == prepared["rows"][2]["label"]
    assert foreign_client.pseudonym not in str(prepared)
    result = perform_bulk_action(request_for(staff_user), prepared["token"], reason="Bitte prüfen")
    assert [row["status"] for row in result] == ["done", "error", "error"]
    assert DeletionRequest.objects.filter(facility=staff_user.facility).count() == 1


def test_event_labels_use_localized_local_time_in_review_and_result(staff_user, doc_type_contact):
    event = Event.objects.create(
        facility=staff_user.facility,
        document_type=doc_type_contact,
        created_by=staff_user,
        occurred_at=datetime(2026, 7, 1, 12, 5, tzinfo=UTC),
    )
    with timezone.override("Europe/Berlin"), translation.override("de"):
        prepared = selection(staff_user, "events", "delete", [event])
        expected = f"{doc_type_contact.name} · 01.07.2026 14:05"
        assert prepared["rows"][0]["label"] == expected
        result = perform_bulk_action(request_for(staff_user), prepared["token"], reason="Fehleintrag")
        assert result[0]["status"] == "done"
        assert result[0]["label"] == expected


def test_event_selection_preserves_owner_permission(staff_user, admin_user, doc_type_contact):
    own = Event.objects.create(
        facility=staff_user.facility, document_type=doc_type_contact, created_by=staff_user, occurred_at=timezone.now()
    )
    other = Event.objects.create(
        facility=staff_user.facility, document_type=doc_type_contact, created_by=admin_user, occurred_at=timezone.now()
    )
    prepared = selection(staff_user, "events", "delete", [own, other])
    result = perform_bulk_action(request_for(staff_user), prepared["token"], reason="Fehleinträge")
    own.refresh_from_db()
    other.refresh_from_db()
    assert own.is_deleted and not other.is_deleted
    assert [row["status"] for row in result] == ["done", "error"]


def test_event_qualified_person_still_needs_second_person(staff_user, client_identified, doc_type_contact):
    client_identified.contact_stage = Client.ContactStage.QUALIFIED
    client_identified.save()
    event = Event.objects.create(
        facility=staff_user.facility,
        document_type=doc_type_contact,
        client=client_identified,
        created_by=staff_user,
        occurred_at=timezone.now(),
    )
    result = perform_bulk_action(
        request_for(staff_user), selection(staff_user, "events", "delete", [event])["token"], reason="Antrag"
    )
    event.refresh_from_db()
    assert not event.is_deleted
    assert result[0]["status"] == "done"
    assert DeletionRequest.objects.filter(target_id=event.pk, status="pending").exists()


def test_request_review_rejects_own_but_processes_valid_selection(staff_user, lead_user, client_identified):
    lead_user.can_confirm_deletion = True
    lead_user.save(update_fields=["can_confirm_deletion"])
    other = DeletionRequest.objects.create(
        facility=staff_user.facility,
        target_type=DeletionRequest.TargetType.CLIENT,
        target_id=client_identified.pk,
        requested_by=staff_user,
        reason="Auf Antrag",
    )
    own_client = Client.objects.create(facility=staff_user.facility, pseudonym="Eigener Antrag", created_by=lead_user)
    own = DeletionRequest.objects.create(
        facility=staff_user.facility,
        target_type=DeletionRequest.TargetType.CLIENT,
        target_id=own_client.pk,
        requested_by=lead_user,
        reason="Eigener Antrag",
    )
    prepared = selection(lead_user, "deletion_requests", "reject", [own, other])
    result = perform_bulk_action(request_for(lead_user), prepared["token"])
    own.refresh_from_db()
    other.refresh_from_db()
    assert own.status == "pending" and other.status == "rejected"
    assert [row["status"] for row in result] == ["error", "done"]


def test_changed_case_is_refused_and_valid_case_closes(lead_user, client_identified):
    first = Case.objects.create(
        facility=lead_user.facility, client=client_identified, title="Geändert", created_by=lead_user
    )
    second = Case.objects.create(
        facility=lead_user.facility, client=client_identified, title="Unverändert", created_by=lead_user
    )
    prepared = selection(lead_user, "cases", "close", [first, second])
    first.title = "Inzwischen geändert"
    first.save()
    result = perform_bulk_action(request_for(lead_user), prepared["token"])
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.status == Case.Status.OPEN and second.status == Case.Status.CLOSED
    assert [row["status"] for row in result] == ["error", "done"]


def test_legal_hold_between_review_and_submit_is_respected(staff_user, doc_type_contact):
    event = Event.objects.create(
        facility=staff_user.facility, document_type=doc_type_contact, created_by=staff_user, occurred_at=timezone.now()
    )
    prepared = selection(staff_user, "events", "delete", [event])
    LegalHold.objects.create(
        facility=staff_user.facility,
        target_type="Event",
        target_id=event.pk,
        reason="Aufbewahren",
        created_by=staff_user,
    )
    result = perform_bulk_action(request_for(staff_user), prepared["token"], reason="Bitte löschen")
    event.refresh_from_db()
    assert not event.is_deleted and result[0]["status"] == "error"


def test_bulk_token_is_bound_to_actor_and_facility(staff_user, lead_user, client_identified):
    token = selection(staff_user, "clients", "request_delete", [client_identified])["token"]
    with pytest.raises(PermissionDenied):
        perform_bulk_action(request_for(lead_user), token, reason="Fremde Auswahl")
    assert not DeletionRequest.objects.exists()


@pytest.mark.parametrize(
    "ids,message",
    [
        ([], "Bitte zwischen 1 und 200 Einträgen auswählen."),
        (["not-a-uuid"], "Die Auswahl ist ungültig."),
        ([str(uuid4())] * 201, "Bitte zwischen 1 und 200 Einträgen auswählen."),
    ],
)
def test_invalid_or_unbounded_selection_is_rejected(staff_user, ids, message):
    with pytest.raises(ValidationError) as rejected:
        prepare_bulk_action(request_for(staff_user), "clients", "request_delete", ids)
    assert rejected.value.messages == [message]


def test_full_selection_keeps_one_row_for_repeated_ids(staff_user, client_identified):
    prepared = selection(staff_user, "clients", "request_delete", [client_identified] * 200)
    assert [row["label"] for row in prepared["rows"]] == [client_identified.pseudonym]


def test_assistant_has_no_person_deletion_bulk_action(assistant_user, client_identified):
    with pytest.raises(PermissionDenied):
        selection(assistant_user, "clients", "request_delete", [client_identified])


def test_review_and_execution_are_separate_posts(client, staff_user, client_identified):
    client.force_login(staff_user)
    response = client.post(
        reverse("core:list_bulk_review", kwargs={"list_kind": "clients"}),
        {
            "action": "request_delete",
            "selected": [str(client_identified.pk)],
            "return_to": "/clients/?stage=identified",
        },
    )
    assert response.status_code == 200
    assert client_identified.pseudonym in response.content.decode()
    assert not DeletionRequest.objects.exists()
    token = response.context["bulk"]["token"]
    endpoint = reverse("core:list_bulk_execute", kwargs={"list_kind": "clients"})
    rejected = client.post(endpoint, {"token": token, "reason": ""})
    assert rejected.status_code == 200 and rejected.context["form"].errors
    assert not DeletionRequest.objects.exists()
    result = client.post(endpoint, {"token": token, "reason": "Auf eigenen Wunsch"})
    assert result.status_code == 200
    assert result.context["done_count"] == 1
    assert result.context["bulk"]["return_to"] == "/clients/?stage=identified"
    assert DeletionRequest.objects.filter(target_id=client_identified.pk).count() == 1


def test_confirmation_token_cannot_be_used_for_another_list(client, staff_user, client_identified):
    token = selection(staff_user, "clients", "request_delete", [client_identified])["token"]
    client.force_login(staff_user)
    result = client.post(
        reverse("core:list_bulk_execute", kwargs={"list_kind": "events"}), {"token": token, "reason": "Falsche Liste"}
    )
    assert result.status_code == 403 and not DeletionRequest.objects.exists()


def test_bulk_endpoints_require_csrf_and_offer_no_get_mutation(staff_user, client_identified):
    browser = BrowserClient(enforce_csrf_checks=True)
    browser.force_login(staff_user)
    endpoint = reverse("core:list_bulk_review", kwargs={"list_kind": "clients"})
    assert browser.get(endpoint).status_code == 405
    assert (
        browser.post(endpoint, {"action": "request_delete", "selected": [str(client_identified.pk)]}).status_code == 403
    )
    assert not DeletionRequest.objects.exists()


def test_external_return_address_is_not_preserved(staff_user, client_identified):
    prepared = prepare_bulk_action(
        request_for(staff_user),
        "clients",
        "request_delete",
        [str(client_identified.pk)],
        return_to="https://example.org/",
    )
    assert prepared["return_to"] == reverse("core:client_list")


def test_invalid_assignment_is_a_validation_error(staff_user, case_open):
    token = selection(staff_user, "cases", "assign", [case_open])["token"]
    with pytest.raises(ValidationError):
        perform_bulk_action(request_for(staff_user), token, assignee_id="not-a-user-id")


def test_missing_request_target_is_reported_without_stopping_other_approvals(staff_user, lead_user, client_identified):
    missing = DeletionRequest.objects.create(
        facility=staff_user.facility,
        target_type=DeletionRequest.TargetType.EVENT,
        target_id=uuid4(),
        requested_by=staff_user,
        reason="Ziel nicht mehr vorhanden",
    )
    valid = DeletionRequest.objects.create(
        facility=staff_user.facility,
        target_type=DeletionRequest.TargetType.CLIENT,
        target_id=client_identified.pk,
        requested_by=staff_user,
        reason="Person löschen",
    )
    token = selection(lead_user, "deletion_requests", "approve", [missing, valid])["token"]
    result = perform_bulk_action(request_for(lead_user), token)
    assert [row["status"] for row in result] == ["error", "done"]
    assert result[0]["message"]
    missing.refresh_from_db()
    valid.refresh_from_db()
    client_identified.refresh_from_db()
    assert missing.status == "pending" and valid.status == "approved" and client_identified.is_deleted


def test_request_target_changed_after_review_is_refused_while_other_approval_succeeds(
    staff_user, lead_user, client_identified, case_open
):
    changed = DeletionRequest.objects.create(
        facility=staff_user.facility,
        target_type=DeletionRequest.TargetType.CASE,
        target_id=case_open.pk,
        requested_by=staff_user,
        reason="Fall löschen",
    )
    valid = DeletionRequest.objects.create(
        facility=staff_user.facility,
        target_type=DeletionRequest.TargetType.CLIENT,
        target_id=client_identified.pk,
        requested_by=staff_user,
        reason="Person löschen",
    )
    token = selection(lead_user, "deletion_requests", "approve", [changed, valid])["token"]
    case_open.title = "Nach der Prüfung geändert"
    case_open.save()
    result = perform_bulk_action(request_for(lead_user), token)
    changed.refresh_from_db()
    valid.refresh_from_db()
    case_open.refresh_from_db()
    assert [row["status"] for row in result] == ["error", "done"]
    assert changed.status == "pending" and not case_open.is_deleted
    assert valid.status == "approved"


def test_event_person_stage_change_cannot_turn_reviewed_request_into_direct_deletion(
    staff_user, client_qualified, doc_type_contact
):
    event = Event.objects.create(
        facility=staff_user.facility,
        client=client_qualified,
        document_type=doc_type_contact,
        created_by=staff_user,
        occurred_at=timezone.now(),
    )
    token = selection(staff_user, "events", "delete", [event])["token"]
    client_qualified.contact_stage = Client.ContactStage.IDENTIFIED
    client_qualified.save()
    result = perform_bulk_action(request_for(staff_user), token, reason="Geprüfter Antrag")
    event.refresh_from_db()
    assert not event.is_deleted and result[0]["status"] == "error"
    assert not DeletionRequest.objects.filter(target_id=event.pk).exists()


def test_event_lost_from_scope_while_locking_does_not_keep_its_old_label(staff_user, sample_event, monkeypatch):
    from core.services import list_bulk_actions

    token = selection(staff_user, "events", "delete", [sample_event])["token"]
    lock_event = list_bulk_actions._lock_event_row

    def removed_before_lock(event):
        Event.objects.filter(pk=event.pk).update(is_deleted=True)
        return lock_event(event)

    monkeypatch.setattr(list_bulk_actions, "_lock_event_row", removed_before_lock)
    result = perform_bulk_action(request_for(staff_user), token, reason="Nicht mehr verfügbar")
    assert result[0]["status"] == "error" and result[0]["label"] == "Nicht verfügbar"
    assert sample_event.document_type.name not in result[0]["label"]


def test_mixed_contacts_report_review_requirement_and_actual_result(staff_user, client_qualified, doc_type_contact):
    events = [
        Event.objects.create(
            facility=staff_user.facility,
            client=person,
            document_type=doc_type_contact,
            created_by=staff_user,
            occurred_at=timezone.now(),
        )
        for person in (None, client_qualified)
    ]
    prepared = selection(staff_user, "events", "delete", events)
    assert prepared["rows"][0]["effect"] != prepared["rows"][1]["effect"]
    result = perform_bulk_action(request_for(staff_user), prepared["token"], reason="Gemischte Auswahl")
    assert [row["status"] for row in result] == ["done", "done"]
    assert result[0]["message"] != result[1]["message"]
    assert "Löschantrag" in result[1]["message"]


def test_invalid_selection_offers_a_direct_return_to_the_owning_list(client, staff_user):
    client.force_login(staff_user)
    response = client.post(
        reverse("core:list_bulk_review", kwargs={"list_kind": "clients"}), {"action": "request_delete"}
    )
    assert response.status_code == 400
    assert response.context["return_to"] == reverse("core:client_list")
    assert 'data-testid="bulk-error-return"' in response.content.decode()


def test_invalid_token_for_an_unknown_list_returns_to_the_home_address(client, staff_user):
    client.force_login(staff_user)
    response = client.post(reverse("core:list_bulk_execute", kwargs={"list_kind": "unknown"}), {"token": ""})
    assert response.status_code == 400
    assert response.context["return_to"] == reverse("core:home")
