import pytest
from django.urls import reverse

from core.models import AuditLog, DocumentType, FieldTemplate
from core.packages.catalog import parse_catalog_package
from core.packages.loader import load_package

pytestmark = pytest.mark.django_db


def _choose(client, package):
    selected = client.post(reverse("core:config_package_catalog_select", args=[package]))
    assert selected.status_code == 302
    return client.get(selected["Location"])


def test_adopt_selected_type_reuses_fields_without_changing_existing_objects(admin_user, client, settings):
    settings.AUDIT_DETAIL_STRICT = True
    facility = admin_user.facility
    load_package(facility, parse_catalog_package("default"))
    kinds_before = list(facility.document_types.order_by("pk").values())
    fields_before = list(FieldTemplate.objects.for_facility(facility).order_by("pk").values())
    field = FieldTemplate.objects.for_facility(facility).get(slug="thema")
    client.force_login(admin_user)
    page = client.get(reverse("core:config_package_catalog"))
    assert "mobile und offene Jugendarbeit" in page.content.decode()

    selected = _choose(client, "jugendarbeit")
    assert "bereits vorhanden" in selected.content.decode()
    assert "Standardtyp" in selected.content.decode()
    url = reverse("core:config_package_import")
    preview = client.post(
        url,
        {
            "action": "preview",
            "draft": selected.context["draft_token"],
            "scope": "selected",
            "document_types": ["beratung-jugend"],
            "on_existing": "keep",
        },
    )
    report = preview.context["report"]
    assert report is not None, preview.context["preview_error"]
    assert report.document_types.created == ["beratung-jugend"]
    assert not report.errors
    assert not facility.document_types.filter(slug="beratung-jugend").exists()

    result = client.post(url, {"action": "confirm", "draft": preview.context["draft_token"]})
    assert result.context["report"].document_types.created == report.document_types.created
    kind = DocumentType.objects.for_facility(facility).get(slug="beratung-jugend")
    assert kind.fields.filter(field_template=field).exists()
    assert list(facility.document_types.filter(pk__in=[row["id"] for row in kinds_before]).order_by("pk").values()) == (
        kinds_before
    )
    assert (
        list(FieldTemplate.objects.filter(pk__in=[row["id"] for row in fields_before]).order_by("pk").values())
        == fields_before
    )
    audit = AuditLog.objects.get(action=AuditLog.Action.CONFIG_IMPORT)
    assert audit.detail["source"] == "catalog"
    assert audit.detail["package_name"] == "jugendarbeit"


def test_full_catalog_preview_lists_every_existing_type(admin_user, client):
    facility = admin_user.facility
    default = parse_catalog_package("default")
    youth = parse_catalog_package("jugendarbeit")
    load_package(facility, default)
    existing = {entry.slug for entry in default.document_types} & {entry.slug for entry in youth.document_types}
    client.force_login(admin_user)
    selected = _choose(client, "jugendarbeit")
    response = client.post(
        reverse("core:config_package_import"),
        {"action": "preview", "draft": selected.context["draft_token"], "scope": "all", "on_existing": "keep"},
    )
    report = response.context["report"].document_types
    assert set(report.kept + report.unchanged) == existing
    assert all(slug in response.content.decode() for slug in existing)


@pytest.mark.parametrize("method", ["get", "post"])
def test_unknown_package_returns_404(admin_user, client, method):
    client.force_login(admin_user)
    response = getattr(client, method)(reverse("core:config_package_catalog_select", args=["does-not-exist"]))
    assert response.status_code == 404
