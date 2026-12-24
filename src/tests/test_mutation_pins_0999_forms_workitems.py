"""Pin facility context in dynamic file detail forms.

Source: mutation delta of the release-0.99.9 checkpoint, 1 mutant (Refs #3100).
Groups: facility-bound dynamic upload validation (1).
"""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils.datastructures import MultiValueDict

from core.forms.workitems import WorkItemForm
from core.models import DocumentType, DocumentTypeField, FieldTemplate

pytestmark = pytest.mark.django_db


def test_dynamic_upload_uses_the_form_facility(facility, staff_user):
    """Dynamic file details inherit facility context and accept an allowed file.

    xǁWorkItemFormǁ__init____mutmut_11.
    """
    doc = DocumentType.objects.create(facility=facility, name="File details", entity_type="workitem")
    field = FieldTemplate.objects.create(facility=facility, name="Evidence", field_type=FieldTemplate.FieldType.FILE)
    DocumentTypeField.objects.create(document_type=doc, field_template=field)
    form = WorkItemForm(data={"document_type": str(doc.pk)}, facility=facility, user=staff_user)
    upload = SimpleUploadedFile("evidence.pdf", b"%PDF-1.4\n", content_type="application/pdf")
    form.data_form.files = MultiValueDict({field.slug: [upload]})

    assert form.data_form.is_valid(), form.data_form.errors
    assert form.data_form.cleaned_data[field.slug] == [upload]
    assert form.data_form.facility == facility
