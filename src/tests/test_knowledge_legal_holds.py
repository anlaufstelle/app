"""Article evidence, access boundaries and per-facility hold switches."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connections, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from core.forms.legal_holds import HoldDismissalForm
from core.models import (
    AuditLog,
    Client,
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
from core.services.knowledge_holds import articles_without_hold, held_field_values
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


def test_hold_dismissal_reason_accepts_4000_characters_and_explains_the_limit():
    accepted = HoldDismissalForm({"reason": "x" * 4000})
    assert accepted.is_valid()
    assert len(accepted.cleaned_data["reason"]) == 4000

    rejected = HoldDismissalForm({"reason": "x" * 4001})
    with override("de"):
        assert rejected.errors.get("reason") == ["Bitte eine Begründung mit höchstens 4000 Zeichen angeben."]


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
    channel = FieldTemplate.objects.create(
        facility=facility,
        name="Kanal",
        field_type="select",
        options_json=[{"slug": "online", "label": "Online"}],
    )
    DocumentTypeField.objects.create(document_type=document_type, field_template=channel)
    article = save_article(
        facility,
        lead_user,
        {**VALUES, field.slug: ["telefon", "vor-ort"], channel.slug: "online"},
        document_type=document_type,
        publish=True,
    )
    published = article.published_revision
    article = save_article(facility, lead_user, VALUES, article=article, expected_revision=published.pk)
    # A decryption placeholder must not be captured as a selected legacy option.
    legacy_choice = FieldTemplate.objects.create(
        facility=facility,
        name="Alter Kanal",
        field_type="select",
        options_json=[{"slug": "[verschlüsselt]", "label": "Historische Option"}],
    )
    KnowledgeArticleRevision.objects.filter(pk=published.pk).update(
        data_json={
            **published.data_json,
            "a": "Alter Wert ohne Vorlage",
            field.slug: ["telefon", "vor-ort", "alte-option"],
            legacy_choice.slug: {"__encrypted__": True, "value": "invalid-token"},
        }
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
    assert hold.article_schema["fields"][channel.slug]["options"] == {"online": "Online"}
    assert hold.article_schema["fields"][legacy_choice.slug]["options"] == {}
    assert "a" not in hold.article_schema["fields"]
    assert hold.article_schema["document_type"] == {
        "id": str(document_type.pk),
        "slug": document_type.slug,
        "name": document_type.name,
        "sensitivity": document_type.sensitivity,
    }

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


def test_held_values_respect_historical_and_current_protection(facility, staff_user, admin_user):
    article = save_article(facility, admin_user, VALUES)
    normal = DocumentType.Sensitivity.NORMAL
    high = DocumentType.Sensitivity.HIGH
    fields = {
        "frueher-hoch": ("Früher hoch", "text", "Historischer Schutz", high, normal),
        "heute-hoch": ("Heute hoch", "text", "Heutiger Schutz", normal, high),
        "ohne-vorlage": ("Entfernte Vorlage", "text", "Alter Wert", normal, None),
        "ohne-metadaten": ("Ohne Metadaten", "text", "Unbekanntes Feld", None, normal),
        "auswahl": ("Auswahl", "select", "bekannt", normal, normal),
        "mehrfach": ("Mehrfach", "multi_select", ["bekannt", "entfallen"], normal, normal),
        "kennzeichen": ("Kennzeichen", "boolean", True, normal, normal),
        "defekt": ("Verschlüsselt", "text", {"__encrypted__": True, "value": "invalid-token"}, normal, normal),
    }
    schema = {"document_type": {"sensitivity": normal}, "fields": {}}
    for slug, (name, field_type, _, stored_sensitivity, current_sensitivity) in fields.items():
        if current_sensitivity is not None:
            FieldTemplate.objects.create(
                facility=facility,
                slug=slug,
                name=name,
                field_type=field_type,
                sensitivity=current_sensitivity,
                is_encrypted=current_sensitivity == high,
            )
        if stored_sensitivity is not None:
            schema["fields"][slug] = {
                "name": name,
                "field_type": field_type,
                "sensitivity": stored_sensitivity,
                "options": {"bekannt": "Bekannter Eintrag"},
            }
    revision = SimpleNamespace(data_json={slug: entry[2] for slug, entry in fields.items()})

    def displayed(user):
        values = held_field_values(schema, revision, user, article)
        return {name: (str(value), missing) for name, value, missing in values}

    expected = {
        "Auswahl": ("Bekannter Eintrag", False),
        "Mehrfach": ("Bekannter Eintrag\nentfallen", True),
        "Kennzeichen": ("Yes", False),
        "Verschlüsselt": ("[encrypted]", False),
    }
    with override("en"):
        assert displayed(staff_user) == expected
        assert displayed(admin_user) == {
            **expected,
            "Früher hoch": ("Historischer Schutz", False),
            "Heute hoch": ("Heutiger Schutz", False),
            "Entfernte Vorlage": ("Alter Wert", False),
            "ohne-metadaten": ("Unbekanntes Feld", True),
        }


def test_hold_of_a_client_with_the_same_id_does_not_hide_the_article(facility, admin_user):
    article = save_article(facility, admin_user, VALUES)
    person = Client.objects.create(pk=article.pk, facility=facility, pseudonym="Berg-45")
    create_hold_for_target(
        facility, target_type="Client", target_id=person.pk, user=admin_user, reason="Synthetischer Prüffall"
    )
    assert articles_without_hold(facility).filter(pk=article.pk).exists()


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
        with pytest.raises(ValidationError) as blocked:
            result.result(timeout=10)
        assert blocked.value.messages == ["Für diesen Artikel besteht eine aktive Aufbewahrungssperre."]
    assert article.revisions.count() == 1


def test_protected_route_uses_facility_scope(client, admin_user, foreign_knowledge_article):
    client.force_login(admin_user)
    url = reverse("core:knowledge_hold", args=[foreign_knowledge_article.pk])
    assert client.get(url).status_code == 404
    assert client.post(url, {"reason": "AZ 12", "review_on": timezone.localdate()}).status_code == 404
