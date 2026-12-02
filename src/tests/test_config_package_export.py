import hashlib

import pytest
from django.urls import reverse

from core.models import AuditLog, QuickTemplate
from core.packages.schema import parse_package
from core.packages.yaml_io import safe_load_unique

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
    package = parse_package(safe_load_unique(response.content))
    assert [entry.slug for entry in package.document_types] == [doc_type_contact.slug]
    assert package.document_types[0].is_active is False
    assert "dauer" in {entry.slug for entry in package.field_templates}
    assert package.quick_templates[0].prefilled_data == {}
    audit = AuditLog.objects.for_facility(facility).get(action=AuditLog.Action.CONFIG_EXPORT)
    assert audit.detail["sha256"] == hashlib.sha256(response.content).hexdigest()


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
