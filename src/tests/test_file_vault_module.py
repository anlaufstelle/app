import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils.datastructures import MultiValueDict

from core.forms.config import FieldTemplateForm
from core.forms.dynamic import DynamicDataForm
from core.models import Attachment, DocumentTypeField, FieldTemplate
from core.services.attachments import stage_attachment_uploads
from core.services.client.export import export_client_data
from core.services.dashboard.layout import widget_catalogue

pytestmark = pytest.mark.django_db


@pytest.fixture
def file_template(facility, doc_type_contact):
    template = FieldTemplate.objects.create(facility=facility, name="Upload", field_type=FieldTemplate.FieldType.FILE)
    DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=template)
    return template


@pytest.fixture
def file_vault_disabled(settings_obj):
    type(settings_obj).objects.filter(pk=settings_obj.pk).update(feature_file_vault=False)
    settings_obj.refresh_from_db()
    return settings_obj


def test_attachment_address_and_navigation_are_hidden(
    client, lead_user, settings_obj, authz_attachment, authz_client_attachment, authz_case_attachment
):
    client.force_login(lead_user)
    overview = reverse("core:attachment_list")
    purge = reverse("core:attachment_delete", kwargs={"pk": authz_attachment.pk})
    downloads = [
        reverse(f"core:{name}", kwargs={"pk": attachment.owner.pk, "attachment_pk": attachment.pk})
        for name, attachment in (
            ("attachment_download", authz_attachment),
            ("client_attachment_download", authz_client_attachment),
            ("case_attachment_download", authz_case_attachment),
        )
    ]
    for url in [overview, purge, *downloads]:
        assert client.get(url).status_code == 200, url

    settings_obj.feature_file_vault = False
    settings_obj.save(update_fields=["feature_file_vault"])
    for url in [overview, purge, *downloads]:
        assert client.get(url).status_code == 404, url
    response = client.get(reverse("core:zeitstrom"))
    assert overview not in response.content.decode()

    owner = authz_client_attachment.owner
    export = export_client_data(owner, owner.facility, lead_user)
    assert export["attachments"][0]["filename"] == "authz.pdf"


def test_disabled_vault_skips_file_inputs_and_rejects_raw_uploads(
    file_vault_disabled, facility, doc_type_contact, staff_user, sample_event, file_template
):
    uploaded = SimpleUploadedFile("test.pdf", b"example")
    files = MultiValueDict({file_template.slug: [uploaded]})
    form = DynamicDataForm({}, files, facility=facility, document_type=doc_type_contact)
    assert file_template.slug not in form.fields
    assert not form.is_valid()
    assert form.non_field_errors()

    with pytest.raises(ValidationError):
        stage_attachment_uploads(sample_event, staff_user, files, {}, doc_type_contact)
    assert not Attachment.objects.for_facility(facility).exists()


def test_disabled_vault_removes_storage_widget_and_new_file_type(
    file_vault_disabled, lead_user, facility, file_template
):
    form = FieldTemplateForm(facility=facility)
    assert FieldTemplate.FieldType.FILE not in dict(form.fields["field_type"].choices)
    existing = FieldTemplateForm(facility=facility, instance=file_template)
    assert existing.fields["field_type"].disabled
    assert "storage" not in widget_catalogue(lead_user)


def test_hidden_event_file_survives_a_text_edit_and_becomes_downloadable_again(
    client, staff_user, settings_obj, sample_event, authz_attachment
):
    template = authz_attachment.field_template
    DocumentTypeField.objects.create(document_type=sample_event.document_type, field_template=template)
    marker = {"__files__": True, "entries": [{"id": str(authz_attachment.pk), "sort": 0}]}
    sample_event.data_json = {template.slug: marker}
    sample_event.save(update_fields=["data_json"])
    download = reverse("core:attachment_download", kwargs={"pk": sample_event.pk, "attachment_pk": authz_attachment.pk})
    detail = reverse("core:event_detail", kwargs={"pk": sample_event.pk})
    client.force_login(staff_user)

    settings_obj.feature_file_vault = False
    settings_obj.save(update_fields=["feature_file_vault"])
    assert client.get(download).status_code == 404
    content = client.get(detail).content.decode()
    assert "Datei (Modul ausgeschaltet)" in content
    assert download not in content
    response = client.post(
        reverse("core:event_update", kwargs={"pk": sample_event.pk}),
        {f"{template.slug}__remove": str(authz_attachment.entry_id), "expected_updated_at": sample_event.updated_at},
    )
    assert response.status_code == 302
    sample_event.refresh_from_db()
    authz_attachment.refresh_from_db()
    assert sample_event.data_json[template.slug] == marker
    assert authz_attachment.deleted_at is None

    rejected = client.post(
        reverse("core:event_update", kwargs={"pk": sample_event.pk}),
        {template.slug: SimpleUploadedFile("queued.pdf", b"example"), "expected_updated_at": sample_event.updated_at},
        headers={"Accept": "application/json", "X-Offline-Replay": "2"},
    )
    assert rejected.status_code == 422
    assert "X-Offline-Replay-Result" not in rejected
    sample_event.refresh_from_db()
    assert sample_event.data_json[template.slug] == marker

    settings_obj.feature_file_vault = True
    settings_obj.save(update_fields=["feature_file_vault"])
    assert client.get(download).status_code == 200
    assert download in client.get(detail).content.decode()
