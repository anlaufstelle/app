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
