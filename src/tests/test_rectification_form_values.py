"""Rectification form: unparsable input for a typed field is an error, not a removal (Refs #3029)."""

import datetime

import pytest

from core.constants import DATA_JSON_PREFIX
from core.forms.rectification import RectificationRequestForm
from core.models import DocumentType, DocumentTypeField, FieldTemplate

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("_encryption_key")]


def _form(facility, client, user, field_type, new_value):
    doc_type = DocumentType.objects.create(
        facility=facility, entity_type=DocumentType.EntityType.CLIENT, name=f"Berichtigung-{field_type}"
    )
    field_template = FieldTemplate.objects.create(facility=facility, name=f"Feld-{field_type}", field_type=field_type)
    DocumentTypeField.objects.create(document_type=doc_type, field_template=field_template, sort_order=0)
    client.document_type = doc_type
    client.save(update_fields=["document_type", "data_json"])
    return RectificationRequestForm(
        data={"field_path": f"{DATA_JSON_PREFIX}{field_template.slug}", "new_value": new_value, "reason": "Grund"},
        client=client,
        user=user,
    )


@pytest.mark.parametrize(
    ("field_type", "new_value"),
    [
        (FieldTemplate.FieldType.DATE, "15.01.2026"),
        (FieldTemplate.FieldType.NUMBER, "46,5"),
        (FieldTemplate.FieldType.TIME, "9:30"),
        (FieldTemplate.FieldType.BOOLEAN, "Ja"),
    ],
)
def test_unparsable_value_is_a_form_error(facility, client_identified, staff_user, field_type, new_value):
    form = _form(facility, client_identified, staff_user, field_type, new_value)

    assert not form.is_valid()
    assert list(form.errors) == ["new_value"]


def test_iso_date_is_valid(facility, client_identified, staff_user):
    form = _form(facility, client_identified, staff_user, FieldTemplate.FieldType.DATE, "2026-01-15")

    assert form.is_valid(), dict(form.errors)
    assert form.cleaned_data["new_value"] == datetime.date(2026, 1, 15)


def test_empty_value_still_means_remove_the_entry(facility, client_identified, staff_user):
    form = _form(facility, client_identified, staff_user, FieldTemplate.FieldType.DATE, "")

    assert form.is_valid(), dict(form.errors)
    assert form.cleaned_data["new_value"] is None


def test_select_text_is_left_to_the_write_path(facility, client_identified, staff_user):
    form = _form(facility, client_identified, staff_user, FieldTemplate.FieldType.SELECT, "Wohnung")

    assert form.is_valid(), dict(form.errors)
