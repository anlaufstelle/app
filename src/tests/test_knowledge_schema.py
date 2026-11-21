import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import ProtectedError
from django.urls import reverse

from core.models import DocumentType, DocumentTypeField, FieldTemplate
from core.services.knowledge_schema import (
    KNOWLEDGE_BODY,
    KNOWLEDGE_CATEGORY,
    KNOWLEDGE_TITLE,
    ensure_knowledge_schema,
    knowledge_field_templates,
)

pytestmark = pytest.mark.django_db


def test_knowledge_schema_is_read_only_until_first_article(facility, doc_type_contact):
    expected_slugs = [KNOWLEDGE_TITLE, KNOWLEDGE_CATEGORY, KNOWLEDGE_BODY]
    contact_field_ids = set(doc_type_contact.fields.values_list("field_template_id", flat=True))
    defaults = knowledge_field_templates(facility)
    assert [field.slug for field in defaults] == expected_slugs
    assert all(field._state.adding for field in defaults)
    assert not DocumentType.objects.for_facility(facility).filter(entity_type="knowledge").exists()

    knowledge_type = ensure_knowledge_schema(facility)
    assert ensure_knowledge_schema(facility) == knowledge_type
    stored = knowledge_field_templates(facility)
    assert [field.slug for field in stored] == expected_slugs
    assert [field.field_type for field in stored] == ["text", "select", "textarea"]
    assert all(not field._state.adding for field in stored)
    assert set(doc_type_contact.fields.values_list("field_template_id", flat=True)) == contact_field_ids


def test_core_field_labels_editable_but_schema_protected(facility):
    knowledge_type = ensure_knowledge_schema(facility)
    title, category, body = knowledge_field_templates(facility)
    title.name = "Überschrift im Teamhandbuch"
    title.save(update_fields=["name"])
    assert knowledge_field_templates(facility)[0].name == title.name

    body.field_type = FieldTemplate.FieldType.TEXT
    with pytest.raises(ValidationError):
        body.save(update_fields=["field_type"])
    with pytest.raises(ValidationError):
        FieldTemplate.objects.filter(pk=body.pk).update(is_active=False)
    category.options_json = []
    with pytest.raises(ValidationError):
        category.save(update_fields=["options_json"])
    with pytest.raises(ProtectedError), transaction.atomic():
        DocumentTypeField.objects.filter(document_type=knowledge_type, field_template=title).delete()
    with pytest.raises(ProtectedError), transaction.atomic():
        FieldTemplate.objects.filter(pk=title.pk).delete()


def test_existing_field_collision_keeps_other_catalogue_intact(facility, doc_type_contact):
    unrelated = FieldTemplate.objects.create(
        facility=facility, name="Kontakt: Artikeltitel", slug=KNOWLEDGE_TITLE, field_type="number"
    )
    DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=unrelated)

    with pytest.raises(ValidationError):
        ensure_knowledge_schema(facility)

    unrelated.refresh_from_db()
    assert unrelated.field_type == "number"
    assert not DocumentType.objects.for_facility(facility).filter(entity_type="knowledge").exists()


def test_knowledge_schema_keeps_existing_catalogue_labels(facility):
    document_type = DocumentType.objects.create(facility=facility, name="Wissensartikel")
    existing_field = FieldTemplate.objects.create(
        facility=facility, name="Artikeltitel", slug="bisheriger-artikeltitel"
    )

    knowledge_type = ensure_knowledge_schema(facility)
    title = knowledge_field_templates(facility)[0]
    document_type.refresh_from_db()
    existing_field.refresh_from_db()

    assert document_type.name == "Wissensartikel"
    assert existing_field.name == "Artikeltitel"
    assert knowledge_type.name != document_type.name
    assert title.name != existing_field.name
    assert title.slug == KNOWLEDGE_TITLE


def test_knowledge_document_type_config_shows_the_protected_templates(client, admin_user, facility):
    client.force_login(admin_user)
    knowledge_type = ensure_knowledge_schema(facility)
    detail = reverse("core:config_doctype_detail", args=[knowledge_type.pk])
    response = client.get(detail)
    assert response.status_code == 200
    body = response.content.decode()
    assert 'data-testid="config-preview"' not in body
    assert 'data-testid="doctype-delete-link"' not in body
    for field in knowledge_field_templates(facility):
        assert reverse("core:config_fieldtemplate_update", args=[field.pk]) in body

    response = client.post(reverse("core:config_doctype_delete", args=[knowledge_type.pk]))
    assert response.url == detail
    assert DocumentType.objects.filter(pk=knowledge_type.pk).exists()


def test_config_creates_second_article_type_with_shared_core_fields(client, admin_user, facility):
    first_type = ensure_knowledge_schema(facility)
    client.force_login(admin_user)
    response = client.post(
        reverse("core:config_doctype_create"),
        {"name": "Checkliste", "entity_type": "knowledge", "sensitivity": "normal", "is_active": "on"},
    )
    assert response.status_code == 302
    second_type = DocumentType.objects.for_facility(facility).get(name="Checkliste")
    assert second_type.entity_type == DocumentType.EntityType.KNOWLEDGE
    assert set(first_type.fields.values_list("field_template_id", flat=True)) == set(
        second_type.fields.values_list("field_template_id", flat=True)
    )
