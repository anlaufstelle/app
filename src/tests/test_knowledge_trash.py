"""Article deletion, restoration and expiry through the existing workflows."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from threading import Event
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.db import connections
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, DeletionRequest, KnowledgeArticle, KnowledgeArticleRevision, Settings
from core.retention.legal_holds import create_hold_for_target
from core.services import knowledge_deletion
from core.services.knowledge import archive_article, save_article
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
    restore = reverse("core:knowledge_restore", args=[article.pk])
    assert client.post(restore, {"deleted_at": article.deleted_at.isoformat()}).status_code == 303
    archived_at = article.archived_at
    article.refresh_from_db()
    assert article.deleted_at is None
    assert article.archived_at == archived_at
    assert revision_ids == (article.draft_revision_id, article.published_revision_id)
    assert article.revisions.count() == (1 if state == "draft" else 2)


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
    call_command("enforce_retention", "--facility", facility.name, stdout=StringIO())
    assert not KnowledgeArticleRevision.objects.filter(article=old).exists()
    assert KnowledgeArticleRevision.objects.filter(article=recent).exists()
    assert AuditLog.objects.filter(
        target_id=str(old.pk), action="knowledge_purged", detail__trigger="trash_days_expired"
    ).exists()

    client.force_login(admin_user)
    assert _action(client, "purge", recent).status_code == 303
    assert not KnowledgeArticleRevision.objects.filter(article=recent).exists()


def test_trash_urls_scope_to_facility(client, admin_user, foreign_knowledge_article):
    client.force_login(admin_user)
    for route in ("delete", "restore", "purge"):
        url = reverse(f"core:knowledge_{route}", args=[foreign_knowledge_article.pk])
        assert client.post(url).status_code == 404


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_bulk_decision_for_article(client, lead_user, admin_user, action):
    article = save_article(lead_user.facility, lead_user, VALUES)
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
    assert (article.deleted_at is not None) == (action == "approve")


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
