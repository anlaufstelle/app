from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from queue import Queue
from time import monotonic, sleep

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, connection, connections, transaction
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import DeletionRequest, DocumentType, DocumentTypeField, FieldTemplate, Settings
from core.retention.legal_holds import create_hold_for_target, dismiss_legal_hold
from core.services.deletion import annotate_deletion_targets
from core.services.file_vault.encryption import generate_key, is_encrypted_value, safe_decrypt
from core.services.file_vault.rotation import rotate_all
from core.services.knowledge import archive_article, editorial_fields, save_article
from core.services.knowledge_schema import assign_knowledge_core_fields
from core.services.list_columns import save_columns
from tests._retention_race_helpers import backend_pid, waits_for_a_lock

pytestmark = pytest.mark.django_db
ARTICLE_VALUES = {"artikel-titel": "Fachhandbuch", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Dienstplan"}


@pytest.mark.parametrize(
    ("level", "visible_roles"),
    [("elevated", {"staff_user", "lead_user", "admin_user"}), ("high", {"lead_user", "admin_user"})],
)
def test_article_type_restricts_publication_and_search(client, facility, lead_user, request, level, visible_roles):
    article_type = DocumentType.objects.create(
        facility=facility, name="Teamwissen", entity_type="knowledge", sensitivity=level
    )
    assign_knowledge_core_fields(article_type)
    article = save_article(
        facility,
        lead_user,
        ARTICLE_VALUES,
        document_type=article_type,
        publish=True,
    )
    index = reverse("core:knowledge_index")
    detail = reverse("core:knowledge_detail", args=[article.pk])
    deletion = DeletionRequest(facility=facility, target_type=DeletionRequest.TargetType.ARTICLE, target_id=article.pk)
    for role in ("assistant_user", "staff_user", "lead_user", "admin_user"):
        actor = request.getfixturevalue(role)
        client.force_login(actor)
        assert (b"Fachhandbuch" in client.get(index).content) == (role in visible_roles)
        assert (b"Fachhandbuch" in client.get(index, {"q": "Dienstplan"}).content) == (role in visible_roles)
        assert (b"Fachhandbuch" in client.get(index, {"q": "Abläufe"}).content) == (role in visible_roles)
        assert client.get(detail).status_code == (200 if role in visible_roles else 404)
        annotate_deletion_targets([deletion], facility, actor)
        assert deletion.target_label == ("Fachhandbuch" if role in visible_roles else "Artikel")
        assert deletion.target_url == (detail if role in visible_roles else "")


def test_encrypted_high_extra_is_available_only_to_its_role(client, facility, lead_user, staff_user):
    article_type = DocumentType.objects.create(facility=facility, name="Merkblatt", entity_type="knowledge")
    assign_knowledge_core_fields(article_type)
    extra = FieldTemplate.objects.create(facility=facility, name="Vertrauliche Angabe", sensitivity="high")
    DocumentTypeField.objects.create(document_type=article_type, field_template=extra)
    article = save_article(
        facility,
        lead_user,
        {
            "artikel-titel": "Dienstübergabe",
            "artikel-kategorie": "ablaeufe",
            "artikel-inhalt": "Lesbarer Artikel",
            extra.slug: "Vertraulicher Fachwert",
        },
        document_type=article_type,
        publish=True,
    )

    assert article.published_revision.data_json[extra.slug] != "Vertraulicher Fachwert"
    assert article.published_revision.title == "Dienstübergabe"
    detail = reverse("core:knowledge_detail", args=[article.pk])
    client.force_login(staff_user)
    response = client.get(detail)
    assert response.status_code == 200
    assert b"Vertraulicher Fachwert" not in response.content
    assert b"Vertrauliche Angabe" not in response.content
    client.force_login(lead_user)
    assert b"Vertraulicher Fachwert" in client.get(detail).content
    form = client.get(reverse("core:knowledge_edit", args=[article.pk])).context["form"]
    assert form[extra.slug].value() == "Vertraulicher Fachwert"
    column = f"own:field:{extra.pk}"
    save_columns(facility, lead_user, "knowledge", ["own:base:title", column], preference_id=None, revision=0)
    assert not editorial_fields(article_type, lead_user)
    editorial = client.get(reverse("core:knowledge_editorial"), {"doc_type": article_type.pk, "sort": column})
    assert b"Vertraulicher Fachwert" in editorial.content
    assert b"__encrypted__" not in editorial.content
    assert column not in {c["key"] for c in editorial.context["list_columns"]["columns"] if c.get("sortable")}

    archive_article(article, lead_user, expected_revision=article.published_revision_id)
    editorial = client.get(reverse("core:knowledge_editorial"), {"status": "archived"})
    assert b"Vertraulicher Fachwert" in editorial.content
    assert b"__encrypted__" not in editorial.content
    assert b"Vertraulicher Fachwert" in client.get(detail).content


def test_high_type_requires_explicit_protection_for_extra_fields(facility):
    article_type = DocumentType.objects.create(
        facility=facility, name="Teamwissen", entity_type="knowledge", sensitivity="high"
    )
    assign_knowledge_core_fields(article_type)
    assert article_type.fields.count() == 3
    assert not article_type.fields.filter(field_template__is_encrypted=True).exists()
    inherited = FieldTemplate.objects.create(facility=facility, name="Erbende Zusatzangabe")

    with pytest.raises(ValidationError, match="nicht erben"):
        DocumentTypeField.objects.create(document_type=article_type, field_template=inherited)
    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentType.objects.filter(pk=article_type.pk).update(is_active=False)


def test_held_revisions_are_skipped_by_rewrite_and_rotation(client, facility, admin_user, settings_obj, monkeypatch):
    from core.management.commands import reencrypt_fields

    Settings.objects.filter(pk=settings_obj.pk).update(legal_hold_article_enabled=True)
    article_type = DocumentType.objects.create(facility=facility, name="Anleitung", entity_type="knowledge")
    assign_knowledge_core_fields(article_type)
    choices = FieldTemplate.objects.create(
        facility=facility,
        name="Stichworte",
        field_type="multi_select",
        options_json=[{"slug": "intern", "label": "Interner Einsatz"}],
    )
    DocumentTypeField.objects.create(document_type=article_type, field_template=choices)
    values = {**ARTICLE_VALUES, choices.slug: ["intern"]}
    free = save_article(facility, admin_user, values, document_type=article_type, publish=True)
    save_article(facility, admin_user, values, article=free, expected_revision=free.published_revision_id)
    held_plain = save_article(facility, admin_user, values, document_type=article_type, publish=True)

    def hold(article):
        return create_hold_for_target(
            facility,
            target_type="KnowledgeArticle",
            target_id=article.pk,
            user=admin_user,
            reason="Verfahren",
            review_on=timezone.localdate(),
        )

    plain_hold = hold(held_plain)
    old_key, new_key = generate_key(), generate_key()
    with override_settings(ENCRYPTION_KEYS=old_key):
        choices.is_encrypted = True
        choices.save(update_fields=["is_encrypted"])
        free_tokens = list(free.revisions.values_list("data_json", flat=True))
        assert len(free_tokens) == 2
        assert all(is_encrypted_value(payload[choices.slug]) for payload in free_tokens)
        assert held_plain.revisions.get().data_json[choices.slug] == ["intern"]
        held_encrypted = save_article(facility, admin_user, values, document_type=article_type, publish=True)
        encrypted_hold = hold(held_encrypted)
    held_token = held_encrypted.published_revision.data_json[choices.slug]
    assert encrypted_hold.article_schema["fields"][choices.slug]["options"] == {"intern": "Interner Einsatz"}

    with override_settings(ENCRYPTION_KEYS=f"{new_key},{old_key}"):
        client.force_login(admin_user)
        response = client.get(
            reverse("core:knowledge_hold", args=[held_encrypted.pk]),
            {"version": held_encrypted.published_revision_id},
        )
        assert b"Interner Einsatz" in response.content
        assert held_token["value"].encode() not in response.content

        monkeypatch.setattr(reencrypt_fields, "_has_rls_bypass_context", lambda: True)
        output, warning = StringIO(), StringIO()
        call_command("reencrypt_fields", dry_run=True, stdout=output, stderr=warning)
        assert "2 article revisions" in output.getvalue()
        assert "2 Zeilen" in warning.getvalue()
        assert list(free.revisions.values_list("data_json", flat=True)) == free_tokens
        counts = rotate_all(dry_run=False)
        assert (counts["article_revisions"], counts["contended"]) == (2, 2)
        assert held_encrypted.revisions.get().data_json[choices.slug] == held_token
        assert held_plain.revisions.get().data_json[choices.slug] == ["intern"]
        dismiss_legal_hold(plain_hold, admin_user, reason="Abgeschlossen")
        dismiss_legal_hold(encrypted_hold, admin_user, reason="Abgeschlossen")
        counts = rotate_all(dry_run=False)
        assert (counts["article_revisions"], counts["contended"]) == (4, 0)

    with override_settings(ENCRYPTION_KEYS=new_key):
        for article in (free, held_plain, held_encrypted):
            for revision in article.revisions.all():
                assert is_encrypted_value(revision.data_json[choices.slug])
                assert safe_decrypt(revision.data_json[choices.slug]) == ["intern"]
                assert revision.title == ARTICLE_VALUES["artikel-titel"]


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
def test_rotation_waits_for_concurrent_hold_placement(facility, admin_user, settings_obj):
    Settings.objects.filter(pk=settings_obj.pk).update(legal_hold_article_enabled=True)
    article_type = DocumentType.objects.create(facility=facility, name="Vorlage", entity_type="knowledge")
    assign_knowledge_core_fields(article_type)
    extra = FieldTemplate.objects.create(facility=facility, name="Zusatzangabe", is_encrypted=True)
    DocumentTypeField.objects.create(document_type=article_type, field_template=extra)
    article = save_article(
        facility, admin_user, {**ARTICLE_VALUES, extra.slug: "Zusatzwert"}, document_type=article_type, publish=True
    )
    original = article.published_revision.data_json
    worker_pid = Queue()

    def rotate_in_separate_connection():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '12s'")
            worker_pid.put(backend_pid())
            return rotate_all(dry_run=False)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            create_hold_for_target(
                facility,
                target_type="KnowledgeArticle",
                target_id=article.pk,
                user=admin_user,
                reason="Verfahren",
                review_on=timezone.localdate(),
            )
            writer = executor.submit(rotate_in_separate_connection)
            pid = worker_pid.get(timeout=8)
            deadline = monotonic() + 8
            while not waits_for_a_lock(pid) and monotonic() < deadline:
                sleep(0.01)
            assert waits_for_a_lock(pid)
        counts = writer.result(timeout=12)

    assert (counts["article_revisions"], counts["contended"]) == (0, 1)
    assert article.revisions.get().data_json == original
