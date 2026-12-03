"""Article deletion, restoration and expiry through the existing workflows."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from threading import Event
from types import SimpleNamespace

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import connections
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Client, DeletionRequest, KnowledgeArticle, KnowledgeArticleRevision, Settings, User
from core.retention.legal_holds import create_hold_for_target
from core.services import knowledge_deletion
from core.services.knowledge import KnowledgeConflictError, archive_article, save_article
from core.services.list_bulk_actions import perform_bulk_action, prepare_bulk_action

pytestmark = pytest.mark.django_db
VALUES = {"artikel-titel": "Rufbereitschaft", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Ablauf für das Team"}


def _action(client, route, article, **data):
    url = reverse(f"core:knowledge_{route}", args=[article.pk])
    response = client.get(url)
    assert response.status_code == 200
    token = response.context["action_token"]
    return client.post(url, {"token": token, **data})


@pytest.mark.parametrize("state", ["draft", "published", "archived"])
def test_direct_trash_and_restore(client, facility, lead_user, admin_user, settings_obj, state):
    Settings.objects.filter(facility=facility).update(knowledge_deletion_requires_approval=False)
    article = save_article(facility, lead_user, VALUES, publish=state != "draft")
    if state != "draft":
        article = save_article(
            facility, lead_user, VALUES, article=article, expected_revision=article.latest_revision_id
        )
    if state == "archived":
        article = archive_article(article, lead_user, expected_revision=article.latest_revision_id)
    revision_ids = (article.draft_revision_id, article.published_revision_id)

    client.force_login(lead_user)
    assert _action(client, "delete", article).status_code == 303
    assert client.get(reverse("core:knowledge_trash")).status_code == 403
    for route in ("detail", "edit", "history", "reactivate", "archive"):
        assert client.get(reverse(f"core:knowledge_{route}", args=[article.pk])).status_code == 404
    for route in ("knowledge_index", "knowledge_editorial"):
        assert VALUES["artikel-titel"] not in client.get(reverse(f"core:{route}")).content.decode()

    client.force_login(admin_user)
    assert VALUES["artikel-titel"] in client.get(reverse("core:knowledge_trash")).content.decode()
    article.refresh_from_db()
    assert article.deleted_by_id == lead_user.pk
    restore = reverse("core:knowledge_restore", args=[article.pk])
    assert client.post(restore, {"deleted_at": article.deleted_at.isoformat()}).status_code == 303
    archived_at = article.archived_at
    article.refresh_from_db()
    assert article.deleted_at is None
    assert article.archived_at == archived_at
    assert revision_ids == (article.draft_revision_id, article.published_revision_id)
    assert article.revisions.count() == (1 if state == "draft" else 2)
    history = AuditLog.objects.filter(
        facility=facility,
        target_type=DeletionRequest.TargetType.ARTICLE,
        target_id=str(article.pk),
        action__in=(AuditLog.Action.KNOWLEDGE_TRASHED, AuditLog.Action.KNOWLEDGE_RESTORED),
    ).order_by("timestamp", "pk")
    assert list(history.values_list("action", "user_id", "detail")) == [
        (AuditLog.Action.KNOWLEDGE_TRASHED, lead_user.pk, {"trigger": "manual"}),
        (AuditLog.Action.KNOWLEDGE_RESTORED, admin_user.pk, {"trigger": "manual"}),
    ]


def test_pending_request_survives_mode_switch(client, facility, lead_user, admin_user):
    article = save_article(facility, lead_user, VALUES, publish=True)
    client.force_login(lead_user)
    assert _action(client, "delete", article, reason="Der Ablauf wurde ersetzt.").status_code == 303
    deletion = DeletionRequest.objects.get(target_id=article.pk)
    detail = reverse("core:knowledge_detail", args=[article.pk])
    review = reverse("core:deletion_review", args=[deletion.pk])
    assert client.get(detail).status_code == 200
    client.post(review, {"action": "approve"})
    deletion.refresh_from_db()
    assert deletion.status == DeletionRequest.Status.PENDING

    Settings.objects.filter(facility=facility).update(knowledge_deletion_requires_approval=False)
    assert _action(client, "delete", article).status_code == 400
    assert DeletionRequest.objects.filter(target_id=article.pk).count() == 1
    assert client.get(detail).status_code == 200
    client.force_login(admin_user)
    page = client.get(review)
    assert page.status_code == 200
    client.post(review, {"action": "approve", "article_review_version": page.context["article_review_version"]})
    deletion.refresh_from_db()
    assert deletion.status == DeletionRequest.Status.APPROVED
    assert client.get(detail).status_code == 404


@pytest.mark.parametrize("change", ["revision", "archived", "deleted", "approval"])
def test_delete_rejects_changes_since_review(facility, lead_user, settings_obj, change):
    settings_obj.knowledge_deletion_requires_approval = False
    settings_obj.save(update_fields=["knowledge_deletion_requires_approval"])
    article = save_article(facility, lead_user, VALUES)
    if change == "revision":
        fresh = KnowledgeArticle.objects.get(pk=article.pk)
        save_article(facility, lead_user, VALUES, article=fresh, expected_revision=fresh.latest_revision_id)
    elif change == "approval":
        Settings.objects.for_facility(facility).update(knowledge_deletion_requires_approval=True)
    else:
        field = "archived_at" if change == "archived" else "deleted_at"
        KnowledgeArticle.objects.filter(pk=article.pk).update(**{field: timezone.now()})

    with pytest.raises(KnowledgeConflictError) as changed:
        knowledge_deletion.delete_article(article, lead_user, requires_approval=False)
    assert changed.value.messages == ["Die Löschbedingungen haben sich geändert. Öffnen Sie den Artikel erneut."]


def test_article_deletion_request_checks_the_reason_and_records_the_requester(
    facility, lead_user, admin_user, settings_obj
):
    settings_obj.knowledge_deletion_requires_approval = True
    settings_obj.save(update_fields=["knowledge_deletion_requires_approval"])
    article = save_article(facility, lead_user, VALUES)
    for data in ({}, {"reason": "  "}, {"reason": "x" * 4001}):
        with pytest.raises(ValidationError) as rejected:
            knowledge_deletion.delete_article(article, lead_user, requires_approval=True, **data)
        assert rejected.value.messages == ["Bitte eine Begründung mit höchstens 4000 Zeichen angeben."]
    assert not DeletionRequest.objects.filter(target_id=article.pk).exists()

    reason = "x" * 4000
    knowledge_deletion.delete_article(article, lead_user, requires_approval=True, reason=f" {reason} ")
    request = DeletionRequest.objects.get(target_id=article.pk)
    assert request.reason == reason
    assert request.requested_by_id == lead_user.pk
    with pytest.raises(ValidationError) as duplicate:
        knowledge_deletion.delete_article(article, admin_user, requires_approval=True, reason="Zweiter Antrag")
    assert duplicate.value.messages == ["Für diesen Artikel ist bereits ein Löschantrag offen."]


def test_requester_does_not_count_as_the_second_confirmer(facility, admin_user, settings_obj):
    settings_obj.knowledge_deletion_requires_approval = True
    settings_obj.save(update_fields=["knowledge_deletion_requires_approval"])
    article = save_article(facility, admin_user, VALUES)
    assert admin_user.can_confirm_deletion
    with pytest.raises(ValidationError) as rejected:
        knowledge_deletion.delete_article(article, admin_user, requires_approval=True, reason="Entfernen")
    assert rejected.value.messages == ["Für diesen Löschantrag fehlt eine zweite Person mit Löschbestätigung."]
    assert not DeletionRequest.objects.filter(target_id=article.pk).exists()


def test_pending_article_request_ignores_other_targets_and_closed_requests(facility, lead_user):
    article = save_article(facility, lead_user, VALUES)
    other = save_article(facility, lead_user, VALUES)
    person = Client.objects.create(pk=article.pk, facility=facility, pseudonym="Berg-53")
    for kind, pk, status in (
        (DeletionRequest.TargetType.CLIENT, person.pk, DeletionRequest.Status.PENDING),
        (DeletionRequest.TargetType.ARTICLE, other.pk, DeletionRequest.Status.PENDING),
        (DeletionRequest.TargetType.ARTICLE, article.pk, DeletionRequest.Status.REJECTED),
    ):
        DeletionRequest.objects.create(
            facility=facility,
            target_type=kind,
            target_id=pk,
            status=status,
            requested_by=lead_user,
            reason="Synthetischer Prüffall",
        )
    assert knowledge_deletion.pending_article_request(article) is None


@pytest.mark.parametrize(
    "state,message",
    [
        ("self", "Eigene Anträge benötigen eine andere berechtigte Person."),
        ("closed", "Dieser Antrag ist nicht mehr offen."),
        ("missing", "Der Artikel ist nicht mehr verfügbar."),
        ("stale", "Der Eintrag wurde inzwischen geändert. Bitte erneut prüfen."),
        ("other_type", "Dieser Antrag betrifft keinen Artikel."),
    ],
)
def test_article_review_explains_why_the_request_cannot_be_approved(facility, lead_user, admin_user, state, message):
    article = save_article(facility, lead_user, VALUES)
    if state == "missing":
        KnowledgeArticle.objects.filter(pk=article.pk).update(deleted_at=timezone.now())
    kind = DeletionRequest.TargetType.ARTICLE
    if state == "other_type":
        Client.objects.create(pk=article.pk, facility=facility, pseudonym="Berg-56")
        kind = DeletionRequest.TargetType.CLIENT
    request = DeletionRequest.objects.create(
        facility=facility,
        target_type=kind,
        target_id=article.pk,
        requested_by=admin_user if state == "self" else lead_user,
        status=DeletionRequest.Status.REJECTED if state == "closed" else DeletionRequest.Status.PENDING,
        reason="Synthetischer Prüffall",
    )
    with pytest.raises(ValidationError) as rejected:
        knowledge_deletion.review_article_deletion(
            request, admin_user, approve=True, expected_version="veraltet" if state == "stale" else None
        )
    assert rejected.value.messages == [message]


def test_article_review_requires_confirmation_rights_in_the_same_facility(
    facility, staff_user, lead_user, second_facility_user
):
    article = save_article(facility, lead_user, VALUES)
    request = DeletionRequest.objects.create(
        facility=facility,
        target_type=DeletionRequest.TargetType.ARTICLE,
        target_id=article.pk,
        requested_by=lead_user,
        reason="Synthetischer Prüffall",
    )
    second_facility_user.can_confirm_deletion = True
    second_facility_user.save(update_fields=["can_confirm_deletion"])
    for unauthorized in (staff_user, second_facility_user):
        with pytest.raises(PermissionDenied):
            knowledge_deletion.review_article_deletion(request, unauthorized, approve=True)
    request.refresh_from_db()
    article.refresh_from_db()
    assert request.status == DeletionRequest.Status.PENDING
    assert article.deleted_at is None


@pytest.mark.parametrize("publish", [False, True])
def test_deletion_review_rejects_an_updated_article(client, facility, lead_user, admin_user, publish):
    article = save_article(facility, lead_user, VALUES, publish=True)
    client.force_login(lead_user)
    assert _action(client, "delete", article, reason="Der Ablauf wurde ersetzt.").status_code == 303
    deletion = DeletionRequest.objects.get(target_id=article.pk)
    review_url = reverse("core:deletion_review", args=[deletion.pk])
    client.force_login(admin_user)
    review = client.get(review_url)
    old_version = review.context.get("article_review_version", "")
    updated = {**VALUES, "artikel-titel": "Aktualisierte Rufbereitschaft"}
    save_article(
        facility, lead_user, updated, article=article, publish=publish, expected_revision=article.latest_revision_id
    )

    response = client.post(review_url, {"action": "approve", "article_review_version": old_version}, follow=True)

    deletion.refresh_from_db()
    article.refresh_from_db()
    assert deletion.status == DeletionRequest.Status.PENDING
    assert article.deleted_at is None
    assert "Bitte erneut prüfen" in response.content.decode()
    fresh_review = client.get(review_url)
    version = fresh_review.context["article_review_version"]
    assert version != old_version
    assert f'name="article_review_version" value="{version}"' in fresh_review.content.decode()

    client.post(review_url, {"action": "approve", "article_review_version": version})

    deletion.refresh_from_db()
    article.refresh_from_db()
    assert deletion.status == DeletionRequest.Status.APPROVED
    assert article.deleted_at is not None


def test_retention_dry_run_and_purge(client, facility, lead_user, admin_user, settings_obj):
    Settings.objects.filter(facility=facility).update(
        knowledge_deletion_requires_approval=False, knowledge_trash_days=5
    )
    old = save_article(facility, lead_user, VALUES)
    recent = save_article(facility, lead_user, VALUES)
    client.force_login(lead_user)
    for article in (old, recent):
        assert _action(client, "delete", article).status_code == 303
        article.refresh_from_db()
    KnowledgeArticle.objects.filter(pk=old.pk).update(deleted_at=timezone.now() - timedelta(days=6))

    output = StringIO()
    call_command("enforce_retention", "--facility", facility.name, "--dry-run", stdout=output)
    assert "Would hard-delete 1 trash-expired article(s)" in output.getvalue()
    assert KnowledgeArticleRevision.objects.filter(article=old).exists()
    output = StringIO()
    call_command("enforce_retention", "--facility", facility.name, stdout=output)
    assert "Hard-deleted 1 trash-expired article(s)" in output.getvalue()
    assert not KnowledgeArticleRevision.objects.filter(article=old).exists()
    assert KnowledgeArticleRevision.objects.filter(article=recent).exists()
    automated = AuditLog.objects.get(facility=facility, target_id=str(old.pk), action=AuditLog.Action.KNOWLEDGE_PURGED)
    assert automated.user_id is None
    assert automated.detail == {"trigger": "trash_days_expired"}

    client.force_login(admin_user)
    assert _action(client, "purge", recent).status_code == 303
    assert not KnowledgeArticleRevision.objects.filter(article=recent).exists()
    manual = AuditLog.objects.get(facility=facility, target_id=str(recent.pk), action=AuditLog.Action.KNOWLEDGE_PURGED)
    assert manual.user_id == admin_user.pk
    assert manual.detail == {"trigger": "manual"}


def test_article_expiry_accepts_one_day_and_rejects_an_unrepresentable_cutoff(facility, lead_user):
    now = timezone.now()
    expired = save_article(facility, lead_user, VALUES)
    just_fresh = save_article(facility, lead_user, VALUES)
    cutoff = now - timedelta(days=1)
    KnowledgeArticle.objects.filter(pk=expired.pk).update(deleted_at=cutoff)
    KnowledgeArticle.objects.filter(pk=just_fresh.pk).update(deleted_at=cutoff + timedelta(seconds=1))

    candidates = knowledge_deletion._expired_articles(facility, now, days=1)
    assert set(candidates.values_list("pk", flat=True)) == {expired.pk}
    assert not knowledge_deletion._expired_articles(facility, now, days=now.toordinal()).exists()


def test_trash_urls_scope_to_facility(client, admin_user, foreign_knowledge_article):
    client.force_login(admin_user)
    for route in ("delete", "restore", "purge"):
        url = reverse(f"core:knowledge_{route}", args=[foreign_knowledge_article.pk])
        assert client.post(url).status_code == 404


def test_trash_service_requires_an_admin_from_the_article_facility(
    facility, staff_user, lead_user, second_facility_user
):
    article = save_article(facility, lead_user, VALUES)
    article.deleted_at = timezone.now()
    article.save(update_fields=["deleted_at"])
    second_facility_user.role = User.Role.FACILITY_ADMIN
    second_facility_user.save(update_fields=["role"])

    for unauthorized in (lead_user, second_facility_user):
        with pytest.raises(PermissionDenied):
            knowledge_deletion.restore_article(article, unauthorized, expected_deleted_at=article.deleted_at)
    for unauthorized in (staff_user, second_facility_user):
        with pytest.raises(PermissionDenied):
            knowledge_deletion.delete_article(article, unauthorized, requires_approval=False)
    article.refresh_from_db()
    assert article.deleted_at is not None


def test_trash_service_restores_only_the_selected_current_entry(facility, lead_user, admin_user):
    other, entry = sorted(
        (save_article(facility, lead_user, VALUES), save_article(facility, lead_user, VALUES)),
        key=lambda article: article.pk,
    )
    deleted_at = timezone.now()
    KnowledgeArticle.objects.filter(pk__in=[entry.pk, other.pk]).update(deleted_at=deleted_at)
    message = "Der Papierkorbeintrag hat sich geändert. Öffnen Sie den Papierkorb erneut."

    with pytest.raises(KnowledgeConflictError) as stale:
        knowledge_deletion.restore_article(entry, admin_user, expected_deleted_at=deleted_at - timedelta(seconds=1))
    assert stale.value.messages == [message]
    restored = knowledge_deletion.restore_article(entry, admin_user, expected_deleted_at=deleted_at)
    assert restored.pk == entry.pk
    assert restored.deleted_at is None
    audit = AuditLog.objects.get(facility=facility, target_id=str(entry.pk), action=AuditLog.Action.KNOWLEDGE_RESTORED)
    assert audit.user_id == admin_user.pk
    assert audit.detail == {"trigger": "manual"}
    other.refresh_from_db()
    assert other.deleted_at == deleted_at
    with pytest.raises(KnowledgeConflictError) as active:
        knowledge_deletion.restore_article(entry, admin_user, expected_deleted_at=None)
    assert active.value.messages == [message]


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_bulk_decision_for_article(client, lead_user, admin_user, action):
    other, article = sorted(
        (save_article(lead_user.facility, lead_user, VALUES), save_article(lead_user.facility, lead_user, VALUES)),
        key=lambda item: item.pk,
    )
    client.force_login(lead_user)
    assert _action(client, "delete", article, reason="Der Ablauf wurde ersetzt.").status_code == 303
    deletion = DeletionRequest.objects.get(target_id=article.pk)
    request = SimpleNamespace(user=admin_user, current_facility=admin_user.facility)
    prepared = prepare_bulk_action(request, "deletion_requests", action, [deletion.pk])
    assert prepared["rows"][0]["label"] == VALUES["artikel-titel"]
    assert perform_bulk_action(request, prepared["token"])[0]["status"] == "done"
    deletion.refresh_from_db()
    article.refresh_from_db()
    assert deletion.status == (
        DeletionRequest.Status.APPROVED if action == "approve" else DeletionRequest.Status.REJECTED
    )
    assert deletion.reviewed_by_id == admin_user.pk
    assert deletion.reviewed_at is not None
    assert (article.deleted_at is not None) == (action == "approve")
    other.refresh_from_db()
    assert other.deleted_at is None
    if action == "approve":
        assert article.deleted_by_id == admin_user.pk
        trashed = AuditLog.objects.get(action=AuditLog.Action.KNOWLEDGE_TRASHED, target_id=str(article.pk))
        assert trashed.detail == {"trigger": "deletion_approved"}
    log = AuditLog.objects.filter(
        facility=article.facility,
        target_type="DeletionRequest",
        target_id=str(deletion.pk),
    ).order_by("timestamp", "pk")
    detail = {"target_article": str(article.pk)}
    outcome = AuditLog.Action.DELETION_APPROVED if action == "approve" else AuditLog.Action.DELETION_REJECTED
    assert list(log.values_list("action", "user_id", "detail")) == [
        (AuditLog.Action.DELETION_REQUESTED, lead_user.pk, detail),
        (outcome, admin_user.pk, detail),
    ]


@pytest.mark.django_db(transaction=True)
def test_retention_rechecks_article_restored_after_selection(
    monkeypatch, facility, lead_user, admin_user, settings_obj
):
    now = timezone.now()
    article = save_article(facility, lead_user, VALUES)
    article.deleted_at = now - timedelta(days=settings_obj.knowledge_trash_days)
    article.save(update_fields=["deleted_at"])
    purge = knowledge_deletion._purge_expired_article
    candidate_selected = Event()
    restored = Event()

    def wait_for_restore(facility, article_id, now):
        candidate_selected.set()
        assert restored.wait(10)
        return purge(facility, article_id, now)

    def run_retention():
        try:
            return knowledge_deletion.purge_expired_articles(facility, settings_obj, now, dry_run=False)
        finally:
            connections.close_all()

    monkeypatch.setattr(knowledge_deletion, "_purge_expired_article", wait_for_restore)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(run_retention)
        try:
            assert candidate_selected.wait(10)
            knowledge_deletion.restore_article(article, admin_user, expected_deleted_at=article.deleted_at)
        finally:
            restored.set()
        assert result.result(timeout=10) == 0

    article.refresh_from_db()
    assert article.deleted_at is None
    assert article.revisions.count() == 1


def test_retention_reports_zero_when_settings_disappear(monkeypatch, facility, lead_user, settings_obj):
    now = timezone.now()
    article = save_article(facility, lead_user, VALUES)
    deleted_at = now - timedelta(days=settings_obj.knowledge_trash_days)
    KnowledgeArticle.objects.filter(pk=article.pk).update(deleted_at=deleted_at)

    monkeypatch.setattr(knowledge_deletion, "lock_current_settings", lambda facility: None)
    assert knowledge_deletion.purge_expired_articles(facility, settings_obj, now, dry_run=False) == 0
    assert KnowledgeArticle.objects.filter(pk=article.pk, deleted_at=deleted_at).exists()


def test_active_hold_blocks_manual_and_automatic_purge(client, facility, lead_user, admin_user, settings_obj):
    now = timezone.now()
    article = save_article(facility, lead_user, VALUES)
    article.deleted_at = now - timedelta(days=settings_obj.knowledge_trash_days)
    article.save(update_fields=["deleted_at"])
    Settings.objects.for_facility(facility).update(legal_hold_article_enabled=True)
    create_hold_for_target(
        facility,
        target_type=DeletionRequest.TargetType.ARTICLE,
        target_id=article.pk,
        user=admin_user,
        reason="Aufbewahrungssperre",
        review_on=timezone.localdate(),
    )

    client.force_login(admin_user)
    purge_url = reverse("core:knowledge_purge", args=[article.pk])
    assert client.get(purge_url).status_code == 404
    assert client.post(purge_url).status_code == 404
    assert knowledge_deletion.purge_expired_articles(facility, settings_obj, now, dry_run=True) == 0
    assert knowledge_deletion.purge_expired_articles(facility, settings_obj, now, dry_run=False) == 0
    assert article.revisions.count() == 1
