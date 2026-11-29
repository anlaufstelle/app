"""Facility-scoped field usage and confirmation views."""

import pytest
from django.urls import reverse

from core.models import DocumentType, DocumentTypeField, FieldCondition, FieldTemplate

pytestmark = pytest.mark.django_db


def test_usage_links_on_edit_delete_and_both_confirmations(client, admin_user, lead_user, facility, doc_type_contact):
    template = FieldTemplate.objects.create(facility=facility, name="Erreichbar", field_type="boolean")
    target = FieldTemplate.objects.create(facility=facility, name="Rückrufnummer")
    source_assignment = DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=template)
    target_assignment = DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=target)
    condition = FieldCondition.objects.create(
        target_field=target_assignment,
        depends_on_field=source_assignment,
        operator=FieldCondition.Operator.EQUALS,
        value=True,
    )
    type_url = reverse("core:config_doctype_detail", args=[doc_type_contact.pk])
    remove = reverse("core:config_doctype_field_remove", args=[doc_type_contact.pk, source_assignment.pk])
    deactivate = reverse("core:config_fieldtemplate_toggle", args=[template.pk])

    client.force_login(admin_user)
    for url in (
        reverse("core:config_fieldtemplate_update", args=[template.pk]),
        reverse("core:config_fieldtemplate_delete", args=[template.pk]),
        deactivate,
        remove,
    ):
        response = client.get(url)
        assert response.status_code == 200
        body = response.content.decode()
        assert f'href="{type_url}"' in body
        assert f'href="{type_url}#condition-rule-{condition.pk}"' in body
        assert "Rückrufnummer" in body

    template.refresh_from_db()
    assert template.is_active
    assert FieldCondition.objects.filter(pk=condition.pk).exists()

    client.force_login(lead_user)
    for url in (deactivate, remove):
        assert client.get(url).status_code == 403


def test_foreign_template_and_assignment_confirmations_return_404(
    client, admin_user, second_facility, doc_type_contact
):
    template = FieldTemplate.objects.create(facility=second_facility, name="Fremd")
    foreign_type = DocumentType.objects.create(facility=second_facility, name="Fremdtyp")
    assignment = DocumentTypeField.objects.create(document_type=foreign_type, field_template=template)
    client.force_login(admin_user)

    assert client.get(reverse("core:config_fieldtemplate_toggle", args=[template.pk])).status_code == 404
    for doc_type in (foreign_type, doc_type_contact):
        url = reverse("core:config_doctype_field_remove", args=[doc_type.pk, assignment.pk])
        assert client.get(url).status_code == 404


ARTICLE_CORE = {"artikel-titel": "Titel", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Text"}


def _article_type_with_note(facility):
    from core.services.knowledge_schema import ensure_knowledge_schema

    article_type = ensure_knowledge_schema(facility)
    note = FieldTemplate.objects.create(facility=facility, name="Hinweis", field_type="text")
    assignment = DocumentTypeField.objects.create(document_type=article_type, field_template=note)
    return article_type, note, assignment


def test_article_removal_confirmation_shows_the_block_the_post_enforces(client, admin_user, lead_user, facility):
    """Refs #3043: the confirmation counts current article values with the rule that blocks the removal."""
    from core.services.knowledge import save_article

    article_type, note, assignment = _article_type_with_note(facility)
    save_article(facility, lead_user, {**ARTICLE_CORE, note.slug: "Wert eins"}, publish=True)
    save_article(facility, lead_user, {**ARTICLE_CORE, "artikel-titel": "Zwei", note.slug: "Wert zwei"})
    url = reverse("core:config_doctype_field_remove", args=[article_type.pk, assignment.pk])
    toggle = reverse("core:config_fieldtemplate_toggle", args=[note.pk])
    client.force_login(admin_user)

    body = client.get(url).content.decode()

    assert "2 Artikel haben in diesem Feld gespeicherte Werte." in body
    assert "behält" not in body and "behalten" not in body
    assert 'data-testid="field-remove-confirm"' not in body
    assert 'data-testid="field-remove-blocked"' in body
    assert f'href="{toggle}"' in body
    assert "Wert eins" not in body and "Wert zwei" not in body

    client.post(url)
    assert DocumentTypeField.objects.filter(pk=assignment.pk).exists()


def test_article_removal_confirmation_counts_one_article_in_the_singular(client, admin_user, lead_user, facility):
    from core.services.knowledge import save_article

    article_type, note, assignment = _article_type_with_note(facility)
    save_article(facility, lead_user, {**ARTICLE_CORE, note.slug: "Wert"}, publish=True)
    client.force_login(admin_user)

    body = client.get(reverse("core:config_doctype_field_remove", args=[article_type.pk, assignment.pk])).content
    assert "Ein Artikel hat in diesem Feld einen gespeicherten Wert." in body.decode()


def test_article_removal_ignores_values_only_older_revisions_hold(client, admin_user, lead_user, facility):
    """An older publication keeps its value, but neither the block nor the count looks at it."""
    from core.services.config import count_field_removal_impact
    from core.services.knowledge import save_article

    article_type, note, assignment = _article_type_with_note(facility)
    article = save_article(facility, lead_user, {**ARTICLE_CORE, note.slug: "Alt"}, publish=True)
    save_article(
        facility,
        lead_user,
        {**ARTICLE_CORE, note.slug: ""},
        article=article,
        expected_revision=article.latest_revision_id,
        publish=True,
    )
    assert article.revisions.filter(data_json__has_key=note.slug).exists()
    assert count_field_removal_impact(assignment) == 0
    url = reverse("core:config_doctype_field_remove", args=[article_type.pk, assignment.pk])
    client.force_login(admin_user)

    body = client.get(url).content.decode()

    assert 'data-testid="field-remove-confirm"' in body
    assert 'data-testid="field-remove-blocked"' not in body
    assert "Feldwert" not in body and "gespeicherte Werte" not in body
    client.post(url)
    assert not DocumentTypeField.objects.filter(pk=assignment.pk).exists()


def test_article_removal_count_stays_inside_the_facility(admin_user, lead_user, facility, second_facility):
    from core.models import User
    from core.services.config import count_field_removal_impact
    from core.services.knowledge import save_article

    article_type, note, assignment = _article_type_with_note(facility)
    foreign_type, foreign_note, foreign_assignment = _article_type_with_note(second_facility)
    foreign_lead = User.objects.create_user(
        username="lead-second", role=User.Role.LEAD, facility=second_facility, password="x"
    )
    save_article(second_facility, foreign_lead, {**ARTICLE_CORE, foreign_note.slug: "Fremd"}, publish=True)

    assert count_field_removal_impact(assignment) == 0
    assert count_field_removal_impact(foreign_assignment) == 1


SOURCE_HINT = "Bedingungen, die von dieser Feldvorlage abhängen, entfallen dann."


def _conditioned_contact_type(facility):
    doc_type = DocumentType.objects.create(facility=facility, name="Bedingter Kontakt")
    source = FieldTemplate.objects.create(facility=facility, name="Dauer", field_type="number")
    target = FieldTemplate.objects.create(facility=facility, name="Notiz", field_type="textarea", is_required=True)
    source_assignment = DocumentTypeField.objects.create(document_type=doc_type, field_template=source, sort_order=0)
    target_assignment = DocumentTypeField.objects.create(document_type=doc_type, field_template=target, sort_order=1)
    FieldCondition.objects.create(
        target_field=target_assignment,
        depends_on_field=source_assignment,
        operator=FieldCondition.Operator.GREATER_THAN,
        value=10,
    )
    return doc_type, source, target


def test_an_inactive_source_makes_its_required_target_always_visible_and_required(facility):
    """The behaviour the deactivation hint describes (rule E5)."""
    from core.forms.events import DynamicEventDataForm

    doc_type, source, target = _conditioned_contact_type(facility)
    assert DynamicEventDataForm({"dauer": "5", target.slug: ""}, document_type=doc_type, facility=facility).is_valid()

    source.is_active = False
    source.save(update_fields=["is_active"])
    form = DynamicEventDataForm({target.slug: ""}, document_type=doc_type, facility=facility)
    assert form.conditions_payload() is None
    assert not form.is_valid()
    assert target.slug in form.errors


def test_deactivation_names_the_effect_only_for_a_condition_source(client, admin_user, facility):
    _doc_type, source, target = _conditioned_contact_type(facility)
    unused = FieldTemplate.objects.create(facility=facility, name="Unbenutzt")
    client.force_login(admin_user)

    def page(template):
        return client.get(reverse("core:config_fieldtemplate_toggle", args=[template.pk])).content.decode()

    source_page = page(source)
    assert SOURCE_HINT in source_page
    assert "werden sie immer angezeigt und sind, wenn sie Pflichtfelder sind, immer auszufüllen" in source_page
    assert SOURCE_HINT not in page(target)
    assert SOURCE_HINT not in page(unused)


def test_deactivation_hint_ignores_conditions_of_another_facility(client, admin_user, facility, second_facility):
    """Only the facility's own conditions decide; slugs repeat across facilities."""
    _conditioned_contact_type(second_facility)
    own = FieldTemplate.objects.create(facility=facility, name="Dauer", field_type="number")
    client.force_login(admin_user)
    body = client.get(reverse("core:config_fieldtemplate_toggle", args=[own.pk])).content.decode()
    assert SOURCE_HINT not in body
