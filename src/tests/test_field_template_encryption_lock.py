"""An encrypted field template cannot lose its encryption through a package or the admin."""

import pytest
from django.test import RequestFactory
from django.urls import reverse

from core.admin.documents import FieldTemplateAdmin
from core.admin_site import anlaufstelle_admin_site
from core.models import FieldTemplate
from core.packages.loader import PackageLoadError
from tests.test_admin_config_audit import _request
from tests.test_high_sensitivity_model_admin import admin_payload
from tests.test_packages_loader import _counts, _load, _raw

pytestmark = pytest.mark.django_db

IMMUTABLE_ENCRYPTION = "Verschlüsselung ist nach dem Anlegen unveränderlich (Bestand: True, Paket: False)."


@pytest.mark.parametrize("dry_run", [False, True], ids=["apply", "dry-run"])
def test_package_without_encryption_is_rejected_for_an_encrypted_template(facility, dry_run):
    seeded = _raw()
    seeded["field_templates"][1]["is_encrypted"] = True
    _load(facility, seeded)
    assert FieldTemplate.objects.get(facility=facility, slug="notiz").is_encrypted is True
    before = _counts()

    with pytest.raises(PackageLoadError) as excinfo:
        _load(facility, _raw(), dry_run=dry_run)

    # The package report names the immutable field, not a later model error.
    assert ("notiz", IMMUTABLE_ENCRYPTION) in excinfo.value.report.errors
    assert _counts() == before
    assert FieldTemplate.objects.get(facility=facility, slug="notiz").is_encrypted is True


def _admin_and_request(facility, super_admin_user):
    request = _request(RequestFactory(), super_admin_user, method="get")
    request.current_facility = facility
    return FieldTemplateAdmin(FieldTemplate, anlaufstelle_admin_site), request


def test_admin_locks_encryption_only_on_an_encrypted_template(facility, super_admin_user):
    admin, request = _admin_and_request(facility, super_admin_user)
    encrypted = FieldTemplate.objects.create(facility=facility, name="Encrypted", is_encrypted=True)
    plain = FieldTemplate.objects.create(facility=facility, name="Plain")

    assert "is_encrypted" in admin.get_readonly_fields(request, encrypted)
    assert "is_encrypted" not in admin.get_form(request, encrypted).base_fields
    assert "is_encrypted" not in admin.get_readonly_fields(request, plain)
    assert "is_encrypted" in admin.get_form(request, plain).base_fields
    assert "is_encrypted" not in admin.get_readonly_fields(request, None)


def test_admin_change_of_an_encrypted_template_keeps_the_encryption(client, admin_user, facility):
    template = FieldTemplate.objects.create(facility=facility, name="Encrypted note", is_encrypted=True)
    client.force_login(admin_user)
    url = reverse("admin:core_fieldtemplate_change", args=[template.pk])
    data = admin_payload(client.get(url))
    data["name"] = "Encrypted note renamed"
    data.pop("is_encrypted", None)

    response = client.post(url, data)

    assert response.status_code == 302
    template.refresh_from_db()
    assert template.name == "Encrypted note renamed"
    assert template.is_encrypted is True
