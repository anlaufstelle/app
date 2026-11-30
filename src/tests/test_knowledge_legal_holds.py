"""Article evidence, access boundaries and per-facility hold switches."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connections, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import (
    AuditLog,
    DocumentType,
    DocumentTypeField,
    FieldTemplate,
    KnowledgeArticle,
    KnowledgeArticleRevision,
    LegalHold,
    Settings,
)
from core.models.settings import LEGAL_HOLD_SETTINGS
from core.retention.legal_holds import create_hold_for_target, create_legal_hold
from core.services.knowledge import save_article
from core.services.knowledge_deletion import delete_article, purge_expired_articles
from core.services.knowledge_schema import assign_knowledge_core_fields
from core.services.system.settings import update_settings

pytestmark = pytest.mark.django_db

VALUES = {
    "artikel-titel": "Nur im gesicherten Artikel",
    "artikel-kategorie": "ablaeufe",
    "artikel-inhalt": "Interne Handlungsanweisung",
}


def _hold(article, admin):
    return create_hold_for_target(
        article.facility,
        target_type="KnowledgeArticle",
        target_id=article.pk,
        user=admin,
        reason="AZ 12",
        review_on=timezone.localdate(),
    )


@pytest.mark.parametrize("target_type", LEGAL_HOLD_SETTINGS)
def test_disabled_hold_refused_by_shared_service(facility, admin_user, settings_obj, target_type):
    field = LEGAL_HOLD_SETTINGS[target_type]
    update_settings(settings_obj, admin_user, **{field: not getattr(settings_obj, field)})
    audit = AuditLog.objects.get(action=AuditLog.Action.SETTINGS_CHANGE)
    assert audit.detail["changes"][field] == {
        "old": target_type != "KnowledgeArticle",
        "new": target_type == "KnowledgeArticle",
    }

    if target_type == "KnowledgeArticle":
        update_settings(settings_obj, admin_user, **{field: False})
    with pytest.raises(ValidationError, match="deaktiviert"):
        create_hold_for_target(facility, target_type=target_type, target_id=uuid4(), user=admin_user, reason="AZ 12")
    assert not LegalHold.objects.exists()


def test_event_switch_applies_to_proposals(facility, lead_user, settings_obj, retention_proposal):
    Settings.objects.filter(facility=facility).update(legal_hold_event_enabled=False)
    with pytest.raises(ValidationError, match="deaktiviert"):
        create_legal_hold(retention_proposal, lead_user, "AZ 12")
    retention_proposal.refresh_from_db()
    assert retention_proposal.status == retention_proposal.Status.PENDING


def test_snapshot_and_dismissal(client, facility, second_facility, admin_user, lead_user, settings_obj):
    document_type = DocumentType.objects.create(facility=facility, name="Ablaufblatt", entity_type="knowledge")
    assign_knowledge_core_fields(document_type)
    field = FieldTemplate.objects.create(
        facility=facility,
        name="Stationen",
        field_type="multi_select",
        options_json=[{"slug": "telefon", "label": "Telefonisch"}, {"slug": "vor-ort", "label": "Vor Ort"}],
    )
    DocumentTypeField.objects.create(document_type=document_type, field_template=field)
    article = save_article(
        facility, lead_user, {**VALUES, field.slug: ["telefon", "vor-ort"]}, document_type=document_type, publish=True
    )
    published = article.published_revision
    article = save_article(facility, lead_user, VALUES, article=article, expected_revision=published.pk)
    KnowledgeArticleRevision.objects.filter(pk=published.pk).update(
        data_json={**published.data_json, field.slug: ["telefon", "vor-ort", "alte-option"]}
    )

    url = reverse("core:knowledge_hold", args=[article.pk])
    Settings.objects.filter(facility=facility).update(legal_hold_article_enabled=True)
    assert not Settings.objects.filter(facility=second_facility, legal_hold_article_enabled=True).exists()
    client.force_login(lead_user)
    assert client.get(url).status_code == 403
    assert client.post(url, {"reason": "AZ 12", "review_on": timezone.localdate()}).status_code == 403
    client.force_login(admin_user)
    assert client.get(url).status_code == 200
    assert client.post(url, {"reason": "AZ 12", "review_on": timezone.localdate()}).status_code == 302
    hold = LegalHold.objects.get(target_id=article.pk)
    assert hold.article_schema["fields"][field.slug]["options"] == {"telefon": "Telefonisch", "vor-ort": "Vor Ort"}

    document_type.name = "Neuer Typname"
    document_type.save(update_fields=["name"])
    field.name = "Neue Feldbezeichnung"
    field.is_active = False
    field.options_json[0]["label"] = "Neuer Optionsname"
    field.save(update_fields=["name", "is_active", "options_json"])

    for route in ("knowledge_detail", "knowledge_edit", "knowledge_history", "knowledge_delete", "knowledge_archive"):
        assert client.get(reverse(f"core:{route}", args=[article.pk])).status_code == 404
    for route in ("knowledge_index", "knowledge_editorial"):
        assert VALUES["artikel-titel"] not in client.get(reverse(f"core:{route}")).content.decode()

    Settings.objects.filter(facility=facility).update(legal_hold_article_enabled=False)
    data = client.get(url, {"version": published.pk}).content.decode()
    assert 'data-testid="legal-hold-status"' in data
    assert "Schreibgeschützt" in data
    assert "AZ 12" not in data
    for value in ("Ablaufblatt", "Stationen", "Telefonisch", "Vor Ort", "alte-option", VALUES["artikel-titel"]):
        assert value in data
    assert "Neuer Optionsname" not in data
    assert AuditLog.objects.filter(target_id=str(article.pk), detail__category="legal_hold_version_read").exists()

    dismiss_url = reverse("core:knowledge_hold_dismiss", args=[article.pk, hold.pk])
    assert client.post(dismiss_url).status_code == 400
    assert client.post(dismiss_url, {"reason": "Verfahren abgeschlossen"}).status_code == 302
    article.refresh_from_db()
    assert article.archived_at
    assert not article.deleted_at
    assert article.revisions.count() == 2
    assert not LegalHold.objects.get(pk=hold.pk).is_active
    assert client.get(reverse("core:knowledge_detail", args=[article.pk])).status_code == 200


def test_trash_and_storage_remain_protected(facility, admin_user, settings_obj):
    update_settings(
        settings_obj, admin_user, legal_hold_article_enabled=True, knowledge_deletion_requires_approval=False
    )
    article = save_article(facility, admin_user, VALUES, publish=True)
    delete_article(article, admin_user, requires_approval=False)
    KnowledgeArticle.objects.filter(pk=article.pk).update(deleted_at=timezone.now() - timedelta(days=60))
    hold = _hold(article, admin_user)

    assert not purge_expired_articles(facility, settings_obj, timezone.now(), dry_run=True)
    assert not purge_expired_articles(facility, settings_obj, timezone.now(), dry_run=False)
    operations = [
        lambda: KnowledgeArticle.objects.filter(pk=article.pk).update(archived_at=timezone.now()),
        lambda: KnowledgeArticleRevision.objects.filter(article=article).update(data_json={}),
        lambda: KnowledgeArticleRevision.objects.create(article=article, facility=facility, data_json={}),
        lambda: article.delete(),
        lambda: LegalHold.objects.filter(pk=hold.pk).update(article_schema={}),
        lambda: hold.delete(),
        lambda: facility.delete(),
    ]
    for write in operations:
        with pytest.raises(IntegrityError), transaction.atomic():
            write()
    assert KnowledgeArticle.objects.filter(pk=article.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_save_waiting_for_article_lock_observes_committed_hold(facility, admin_user, settings_obj):
    update_settings(settings_obj, admin_user, legal_hold_article_enabled=True)
    article = save_article(facility, admin_user, VALUES, publish=True)
    waiting_for_article = Event()

    def signal_article_lock(execute, sql, params, many, context):
        if "FOR UPDATE" in sql and '"core_knowledgearticle"' in sql:
            waiting_for_article.set()
        return execute(sql, params, many, context)

    def try_to_save():
        try:
            with connections["default"].execute_wrapper(signal_article_lock):
                return save_article(
                    facility, admin_user, VALUES, article=article, expected_revision=article.latest_revision_id
                )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            _hold(article, admin_user)
            result = pool.submit(try_to_save)
            assert waiting_for_article.wait(10)
        with pytest.raises(ValidationError, match="Aufbewahrungssperre"):
            result.result(timeout=10)
    assert article.revisions.count() == 1


def test_protected_route_uses_facility_scope(client, admin_user, foreign_knowledge_article):
    client.force_login(admin_user)
    url = reverse("core:knowledge_hold", args=[foreign_knowledge_article.pk])
    assert client.get(url).status_code == 404
    assert client.post(url, {"reason": "AZ 12", "review_on": timezone.localdate()}).status_code == 404
