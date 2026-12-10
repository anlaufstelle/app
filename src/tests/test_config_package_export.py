import hashlib

import pytest
from django.urls import reverse

from core.models import AuditLog, DocumentType, QuickTemplate
from core.packages.schema import KEY_MISSING, parse_package
from core.packages.yaml_io import safe_load_unique
from core.services.packages.export import export_package, package_to_yaml

pytestmark = pytest.mark.django_db


def test_export_download_pulls_type_fields_omits_prefills_and_audits_bytes(client, admin_user, doc_type_contact):
    facility = admin_user.facility
    doc_type_contact.is_active = False
    doc_type_contact.save(update_fields=["is_active"])
    QuickTemplate.objects.create(
        facility=facility, document_type=doc_type_contact, name="Kurzer Kontakt", prefilled_data={"dauer": 5}
    )
    client.force_login(admin_user)
    url = reverse("core:config_package_export")
    response = client.post(
        url,
        {
            "scope": "selected",
            "document_types": [doc_type_contact.slug],
            "include_quick_templates": "on",
        },
    )

    assert response.status_code == 200
    assert response["Content-Type"] == "application/x-yaml; charset=utf-8"
    assert "no-store" in response["Cache-Control"]
    assert response["Content-Disposition"].endswith('.yaml"')
    downloaded = safe_load_unique(response.content)
    expected = export_package(
        facility,
        document_types=[doc_type_contact.slug],
        field_templates=[],
        include_time_filters=False,
        include_quick_templates=True,
        include_prefilled=False,
    )
    expected["package"]["exported_at"] = downloaded["package"]["exported_at"]
    assert response.content == package_to_yaml(expected).encode("utf-8")
    package = parse_package(downloaded)
    assert [entry.slug for entry in package.document_types] == [doc_type_contact.slug]
    assert package.document_types[0].is_active is False
    assert "dauer" in {entry.slug for entry in package.field_templates}
    assert "prefilled_data" not in downloaded["quick_templates"][0]
    assert package.quick_templates[0].prefilled_data is KEY_MISSING
    audit = AuditLog.objects.for_facility(facility).get(action=AuditLog.Action.CONFIG_EXPORT)
    assert audit.detail["sha256"] == hashlib.sha256(response.content).hexdigest()


@pytest.mark.parametrize("include_prefilled", [True, False])
def test_export_download_carries_fixed_form_values_only_with_prefills(client, admin_user, include_prefilled):
    facility = admin_user.facility
    kind = DocumentType.objects.create(facility=facility, slug="rueckruf", name="Rückruf", entity_type="workitem")
    fixed = {"title": "Rückruf vereinbaren", "item_type": "task", "priority": "urgent"}
    QuickTemplate.objects.create(
        facility=facility, document_type=kind, name="Rückruf", prefilled_data={"__form__": fixed}
    )
    client.force_login(admin_user)
    data = {"scope": "selected", "document_types": [kind.slug], "include_quick_templates": "on"}
    if include_prefilled:
        data["include_prefilled"] = "on"

    response = client.post(reverse("core:config_package_export"), data)

    entry = safe_load_unique(response.content)["quick_templates"][0]
    assert entry.get("core_values") == (fixed if include_prefilled else None)


def test_export_form_prefills_a_type_and_requires_an_explicit_selection(client, admin_user, doc_type_contact):
    client.force_login(admin_user)
    url = reverse("core:config_package_export")
    response = client.get(url, {"document_type": doc_type_contact.slug})
    assert response.status_code == 200
    assert response.context["form"].initial["document_types"] == [doc_type_contact.slug]
    assert "subnav-verwaltung" in response.content.decode()

    response = client.post(url, {"scope": "selected"})
    assert response.status_code == 200
    assert response.context["form"].errors
    assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_EXPORT).exists()


def test_staff_cannot_download_package(client, staff_user):
    client.force_login(staff_user)
    assert client.post(reverse("core:config_package_export"), {"scope": "all"}).status_code == 403


def test_existing_duplicate_quick_template_names_are_reported_readably(client, admin_user, doc_type_contact):
    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.utils.translation import override

    facility = admin_user.facility
    # Rows may predate the uniqueness check at the model's write boundary.
    QuickTemplate.objects.bulk_create(
        [
            QuickTemplate(facility=facility, document_type=doc_type_contact, name="Kurzkontakt", is_active=active)
            for active in (True, False)
        ]
    )
    client.force_login(admin_user)
    expected = (
        f"Die Schnellvorlage „Kurzkontakt“ ist am Dokumentationstyp „{doc_type_contact.name}“ mehrfach vorhanden."
    )

    with override("de"):
        export = client.post(reverse("core:config_package_export"), {"scope": "all", "include_quick_templates": "on"})
        copy = client.post(
            reverse("core:config_doctype_copy", args=[doc_type_contact.pk]),
            {"name": "Kontakt neu", "include_fields": "on", "include_quick_templates": "on"},
        )
        url = reverse("core:config_package_import")
        package = b"schema_version: 2\ndocument_types:\n  - slug: neuanlage\n    name: Neues Formular\n"
        upload = client.post(url, {"action": "upload", "file": SimpleUploadedFile("config.yaml", package)})
        preview = client.post(
            url, {"action": "preview", "draft": upload.context["draft_token"], "scope": "all", "on_existing": "keep"}
        )

    for response in (export, copy, preview):
        content = response.content.decode()
        assert expected in content
        assert "Verwaltung → Schnellvorlagen" in content
        assert "quick_templates[" not in content
    assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_EXPORT).exists()
