import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import ProtectedError
from django.urls import reverse
from django.utils.translation import override

from core.forms.knowledge import KnowledgeArticleForm
from core.models import (
    DocumentType,
    DocumentTypeField,
    FieldCondition,
    FieldGroup,
    FieldTemplate,
    KnowledgeArticle,
    KnowledgeArticleRevision,
)
from core.models.report_key import EXCLUDED
from core.services.knowledge_schema import (
    KNOWLEDGE_BODY,
    KNOWLEDGE_CATEGORY,
    KNOWLEDGE_TITLE,
    assign_knowledge_core_fields,
    ensure_knowledge_schema,
    knowledge_category_label,
    knowledge_field_templates,
)

pytestmark = pytest.mark.django_db


def test_seeded_category_labels_translate_and_custom_categories_keep_their_label():
    with override("en"):
        assert knowledge_category_label("ablaeufe", "Abläufe") == "Procedures"
        assert knowledge_category_label("eigene-kategorie", "Abläufe") == "Abläufe"


def test_knowledge_schema_is_read_only_until_first_article(facility, doc_type_contact):
    expected_slugs = [KNOWLEDGE_TITLE, KNOWLEDGE_CATEGORY, KNOWLEDGE_BODY]
    contact_field_ids = set(doc_type_contact.fields.values_list("field_template_id", flat=True))
    defaults = knowledge_field_templates(facility)
    assert [field.slug for field in defaults] == expected_slugs
    assert [field.name for field in defaults] == ["Artikeltitel", "Artikelkategorie", "Artikelinhalt"]
    assert all(field.facility_id == facility.pk for field in defaults)
    assert defaults[0].options_json == defaults[2].options_json == []
    assert defaults[1].options_json
    assert all(field._state.adding for field in defaults)
    assert not DocumentType.objects.for_facility(facility).filter(entity_type="knowledge").exists()

    knowledge_type = ensure_knowledge_schema(facility)
    assert ensure_knowledge_schema(facility) == knowledge_type
    assert knowledge_type.report_key == EXCLUDED
    stored = knowledge_field_templates(facility)
    assert [field.slug for field in stored] == expected_slugs
    assert [field.field_type for field in stored] == ["text", "select", "textarea"]
    assert [field.slug for field in knowledge_field_templates(facility, knowledge_type)] == expected_slugs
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
    title = knowledge_field_templates(facility)[0]
    assert (title.slug, title.field_type, title._state.adding) == (KNOWLEDGE_TITLE, "text", True)

    with override("de"), pytest.raises(ValidationError) as error:
        ensure_knowledge_schema(facility)

    assert error.value.messages == ["Eine vorhandene Feldvorlage verwendet eine Kennung der Wissensdatenbank."]
    unrelated.refresh_from_db()
    assert unrelated.field_type == "number"
    assert not DocumentType.objects.for_facility(facility).filter(entity_type="knowledge").exists()


def test_knowledge_schema_keeps_existing_catalogue_labels(facility):
    document_type = DocumentType.objects.create(facility=facility, name="Wissensartikel")
    DocumentType.objects.create(facility=facility, name="Wissensartikel (2)")
    existing_field = FieldTemplate.objects.create(
        facility=facility, name="Artikeltitel", slug="bisheriger-artikeltitel"
    )

    knowledge_type = ensure_knowledge_schema(facility)
    title = knowledge_field_templates(facility)[0]
    document_type.refresh_from_db()
    existing_field.refresh_from_db()

    assert document_type.name == "Wissensartikel"
    assert existing_field.name == "Artikeltitel"
    assert knowledge_type.name == "Wissensartikel (3)"
    assert title.name == "Artikeltitel (2)"
    assert title.slug == KNOWLEDGE_TITLE


def test_core_article_field_cannot_be_added_to_a_contact_type(facility, doc_type_contact):
    ensure_knowledge_schema(facility)
    title = FieldTemplate.objects.for_facility(facility).get(slug=KNOWLEDGE_TITLE)

    with pytest.raises(ValidationError):
        DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=title)

    assert not doc_type_contact.fields.filter(field_template=title).exists()


@pytest.mark.parametrize(("slug", "field_type"), [("attachment", "file"), ("action", "text")])
def test_unsupported_field_cannot_be_assigned_to_an_article_type(facility, slug, field_type):
    article_type = ensure_knowledge_schema(facility)
    field = FieldTemplate.objects.create(facility=facility, name="Zusatzfeld", slug=slug, field_type=field_type)

    with pytest.raises(ValidationError):
        DocumentTypeField.objects.create(document_type=article_type, field_template=field)

    assert not article_type.fields.filter(field_template=field).exists()


@pytest.mark.parametrize(
    "invalid",
    [{"field_type": "number"}, {"is_required": False}, {"is_encrypted": True}, {"sensitivity": "elevated"}],
)
def test_article_type_rejects_an_invalid_core_template(facility, invalid):
    article_type = DocumentType.objects.create(facility=facility, name="Anleitung", entity_type="knowledge")
    options = {"field_type": "text", "is_required": True, **invalid}
    title = FieldTemplate.objects.create(facility=facility, name="Titel", slug=KNOWLEDGE_TITLE, **options)

    with pytest.raises(ValidationError):
        DocumentTypeField.objects.create(document_type=article_type, field_template=title)

    assert not article_type.fields.exists()


def test_article_fields_with_the_same_position_are_ordered_by_slug(facility):
    article_type = ensure_knowledge_schema(facility)
    for slug in ("zweites-feld", "erstes-feld"):
        template = FieldTemplate.objects.create(facility=facility, name=slug)
        DocumentTypeField.objects.create(document_type=article_type, field_template=template, sort_order=9)

    assert [field.slug for field in knowledge_field_templates(facility, article_type)][-2:] == [
        "erstes-feld",
        "zweites-feld",
    ]


def test_knowledge_document_type_config_shows_the_protected_templates(client, admin_user, facility):
    client.force_login(admin_user)
    knowledge_type = ensure_knowledge_schema(facility)
    detail = reverse("core:config_doctype_detail", args=[knowledge_type.pk])
    response = client.get(detail)
    assert response.status_code == 200
    body = response.content.decode()
    assert 'data-testid="config-preview"' in body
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


def test_article_field_assignment_can_be_reordered_but_cannot_be_moved(facility):
    ensure_knowledge_schema(facility)
    article_type, _, assignment = _article_type_with_field(facility)
    another_type = DocumentType.objects.create(facility=facility, name="Anleitung", entity_type="knowledge")
    assignment.sort_order = 10
    assignment.save(update_fields=["sort_order"])

    assignment.document_type = another_type
    with pytest.raises(ValidationError):
        assignment.save(update_fields=["document_type"])

    assignment.refresh_from_db()
    assert (assignment.document_type_id, assignment.sort_order) == (article_type.pk, 10)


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


def test_article_core_field_controls_the_group_and_server_required_check(client, admin_user, facility):
    article_type = ensure_knowledge_schema(facility)
    group = FieldGroup.objects.create(document_type=article_type, name="Rückruf")
    source = article_type.fields.get(field_template__slug=KNOWLEDGE_CATEGORY)
    field = FieldTemplate.objects.create(facility=facility, name="Rückrufdatum", field_type="date", is_required=True)
    target = DocumentTypeField.objects.create(document_type=article_type, field_template=field, field_group=group)
    FieldCondition.objects.create(
        target_field=target, depends_on_field=source, operator=FieldCondition.Operator.EQUALS, value="ablaeufe"
    )

    visible = {KNOWLEDGE_TITLE: "Anleitung", KNOWLEDGE_CATEGORY: "ablaeufe", KNOWLEDGE_BODY: "Inhalt"}
    hidden = {**visible, KNOWLEDGE_CATEGORY: "checklisten"}
    form = KnowledgeArticleForm(hidden, facility=facility, document_type=article_type)
    assert form.is_valid(), form.errors
    assert [block["group"] for block in form.grouped_blocks()] == [group]
    assert field.slug in KnowledgeArticleForm(visible, facility=facility, document_type=article_type).errors

    client.force_login(admin_user)
    create = reverse("core:knowledge_create")
    assert b"field-conditions" in client.get(create).content
    assert client.post(create, {**visible, "action": "publish"}).status_code == 400
    assert client.post(create, {**hidden, "action": "publish"}).status_code == 303

    preview = client.get(
        reverse("core:config_doctype_detail", args=[article_type.pk]),
        {"preview_role": admin_user.role},
        HTTP_HX_REQUEST="true",
    )
    assert preview.status_code == 200
    assert b"field-conditions" in preview.content
    assert f'name="{field.slug}"'.encode() in preview.content


def test_article_core_fields_cannot_be_grouped_or_targeted(facility):
    article_type = ensure_knowledge_schema(facility)
    group = FieldGroup.objects.create(document_type=article_type, name="Zusatzfelder")
    title = article_type.fields.get(field_template__slug=KNOWLEDGE_TITLE)
    title.field_group = group
    with pytest.raises(ValidationError):
        title.save(update_fields=["field_group"])
    category = article_type.fields.get(field_template__slug=KNOWLEDGE_CATEGORY)
    with pytest.raises(ValidationError):
        FieldCondition.objects.create(
            target_field=title, depends_on_field=category, operator=FieldCondition.Operator.EQUALS, value="ablaeufe"
        )


def test_article_type_load_uses_the_shared_fragment_and_keeps_no_js_defaults_quiet(client, admin_user, facility):
    first = ensure_knowledge_schema(facility)
    second = DocumentType.objects.create(facility=facility, entity_type="knowledge", name="Weitere Anleitung")
    assign_knowledge_core_fields(second)
    default = FieldTemplate.objects.create(facility=facility, name="Antwortweg", default_value="Telefon")
    next_field = FieldTemplate.objects.create(facility=facility, name="Nächster Abschnitt")
    DocumentTypeField.objects.create(document_type=first, field_template=default)
    DocumentTypeField.objects.create(document_type=second, field_template=next_field)

    client.force_login(admin_user)
    url = reverse("core:knowledge_create")
    response = client.get(url, {"document_type": second.pk}, HTTP_HX_REQUEST="true", HTTP_HX_TARGET="knowledge-fields")
    assert response.status_code == 200
    assert f'name="__article_fields_type" value="{second.pk}"'.encode() in response.content
    assert f'name="{next_field.slug}"'.encode() in response.content
    assert f'name="{KNOWLEDGE_TITLE}"'.encode() not in response.content

    post = {
        "document_type": second.pk,
        "__article_fields_type": first.pk,
        "action": "load_fields",
        KNOWLEDGE_TITLE: "Eingetragener Titel",
        default.slug: "Telefon",
    }
    response = client.post(url, post)
    assert response.status_code == 200
    assert b"__article_type_confirmation" not in response.content
    assert b"Eingetragener Titel" in response.content
    assert f'name="{next_field.slug}"'.encode() in response.content

    response = client.post(url, {**post, "__article_fields_prefilled": "1"})
    assert b"__article_type_confirmation" in response.content
    assert b"Antwortweg" in response.content


def _article_values(**overrides):
    return {KNOWLEDGE_TITLE: "Anleitung", KNOWLEDGE_CATEGORY: "ablaeufe", KNOWLEDGE_BODY: "Inhalt", **overrides}


@pytest.mark.parametrize(
    "slug,limit,extra_attrs",
    [(KNOWLEDGE_TITLE, 200, {}), (KNOWLEDGE_BODY, 100_000, {"rows": 14})],
)
def test_article_core_text_fields_enforce_their_length_limit(facility, slug, limit, extra_attrs):
    article_type = ensure_knowledge_schema(facility)
    at_limit = KnowledgeArticleForm(
        _article_values(**{slug: "a" * limit}), facility=facility, document_type=article_type
    )
    assert at_limit.is_valid(), at_limit.errors
    attrs = at_limit.fields[slug].widget.attrs
    assert attrs["maxlength"] == limit
    assert {key: attrs[key] for key in extra_attrs} == extra_attrs
    over = KnowledgeArticleForm(
        _article_values(**{slug: "a" * (limit + 1)}), facility=facility, document_type=article_type
    )
    assert not over.is_valid()
    assert slug in over.errors
