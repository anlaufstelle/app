import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import ProtectedError
from django.urls import reverse

from core.models import DocumentType, DocumentTypeField, FieldTemplate, KnowledgeArticle, KnowledgeArticleRevision
from core.services.knowledge_schema import (
    KNOWLEDGE_BODY,
    KNOWLEDGE_CATEGORY,
    KNOWLEDGE_TITLE,
    assign_knowledge_core_fields,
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


def _article_type_with_field(facility, field_type="text"):
    document_type = DocumentType.objects.create(facility=facility, name="Checkliste", entity_type="knowledge")
    assign_knowledge_core_fields(document_type)
    field = FieldTemplate.objects.create(facility=facility, name=f"Feld {field_type}", field_type=field_type)
    assignment = DocumentTypeField.objects.create(document_type=document_type, field_template=field, sort_order=9)
    return document_type, field, assignment


def _stored(document_type, user, values):
    """An article whose current revision holds ``values`` as written before empty values were dropped."""
    article = KnowledgeArticle.objects.create(facility=document_type.facility, document_type=document_type)
    revision = KnowledgeArticleRevision.objects.create(
        article=article,
        facility=document_type.facility,
        created_by=user,
        data_json={KNOWLEDGE_TITLE: "Aufnahme", KNOWLEDGE_CATEGORY: "ablaeufe", KNOWLEDGE_BODY: "Text", **values},
    )
    article.published_revision = revision
    article.save(update_fields=["published_revision"])
    return article


@pytest.mark.parametrize("empty", ["", "   ", None, [], False])
def test_empty_stored_values_do_not_protect_their_field(facility, lead_user, empty):
    """Refs #2994: an unticked checkbox is stored as ``False`` and is no content either."""
    ensure_knowledge_schema(facility)
    document_type, field, assignment = _article_type_with_field(facility)
    _stored(document_type, lead_user, {field.slug: empty})

    assignment.delete()

    assert not document_type.fields.filter(pk=assignment.pk).exists()


@pytest.mark.parametrize(("field_type", "value"), [("text", "Rathaus"), ("number", 0), ("boolean", True)])
def test_filled_values_still_protect_their_field(facility, lead_user, field_type, value):
    ensure_knowledge_schema(facility)
    document_type, field, assignment = _article_type_with_field(facility, field_type)
    _stored(document_type, lead_user, {field.slug: value})

    with pytest.raises(ProtectedError, match="gespeicherte Artikelwerte"), transaction.atomic():
        assignment.delete()


def test_article_type_edit_form_changes_sensitivity_and_keeps_active(client, admin_user, facility):
    from core.forms.config import ARTICLE_TYPE_FIXED_HINT

    ensure_knowledge_schema(facility)
    guide, field, _ = _article_type_with_field(facility)
    client.force_login(admin_user)
    update = reverse("core:config_doctype_update", args=[guide.pk])

    response = client.get(update)
    form = response.context["form"]
    assert not form.fields["sensitivity"].disabled
    assert form.fields["is_active"].disabled
    assert form.fields["is_active"].help_text == ARTICLE_TYPE_FIXED_HINT
    assert str(ARTICLE_TYPE_FIXED_HINT) in response.content.decode()

    changes = {"name": "Anleitungen", "sensitivity": "high", "description": "Schritt für Schritt"}
    response = client.post(update, changes)
    assert "nicht erben" in str(response.context["form"].errors["sensitivity"])
    field.sensitivity = "elevated"
    field.save(update_fields=["sensitivity"])
    response = client.post(update, changes)
    assert response.status_code == 302
    guide.refresh_from_db()
    assert (guide.name, guide.sensitivity, guide.is_active) == ("Anleitungen", "high", True)
