import pytest
import yaml
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from django.urls import reverse

from core.models import AuditLog, DocumentType, DocumentTypeField, FieldTemplate, QuickTemplate
from core.packages.loader import PackageLoadError, load_package
from core.packages.schema import parse_package
from core.services.packages.export import export_package

pytestmark = pytest.mark.django_db


def _preview(client, package):
    url = reverse("core:config_package_import")
    file = SimpleUploadedFile("copy.yaml", yaml.safe_dump(package).encode())
    upload = client.post(url, {"action": "upload", "file": file})
    return client.post(
        url,
        {
            "action": "preview",
            "draft": upload.context["draft_token"],
            "scope": "all",
            "on_existing": "copy",
            "include_quick_templates": "on",
            "include_prefilled": "on",
        },
    )


def _apply(client, preview):
    return client.post(
        reverse("core:config_package_import"), {"action": "confirm", "draft": preview.context["draft_token"]}
    )


def test_identical_package_reuses_type_and_changed_type_gets_new_suffix(admin_user, client):
    facility = admin_user.facility
    original = DocumentType.objects.create(facility=facility, slug="kontakt", name="Kontakt")
    unchanged = {"schema_version": 2, "document_types": [{"slug": "kontakt", "name": "Kontakt"}]}
    client.force_login(admin_user)
    preview = _preview(client, unchanged)
    assert preview.context["report"].document_types.unchanged == [original.slug]
    _apply(client, preview)
    assert facility.document_types.count() == 1

    package = {"schema_version": 2, "document_types": [{"slug": "kontakt", "name": "Ein Kontakt"}]}
    for suffix in (2, 3):
        preview = _preview(client, package)
        assert preview.context["report"].document_types.created == [f"kontakt-{suffix}"]
        assert "getrennt ausgewertet" in preview.content.decode()
        result = _apply(client, preview)
        copied = facility.document_types.get(slug=f"kontakt-{suffix}")
        assert not copied.is_active
        assert copied.name.startswith("Ein Kontakt (Kopie")
        assert all(not section.updated for _, section in result.context["report"].sections())
    original.refresh_from_db()
    assert original.name == "Kontakt"
    assert original.is_active
    assert AuditLog.objects.filter(action=AuditLog.Action.CONFIG_IMPORT, detail__on_existing="copy").count() == 3


def test_copying_a_field_remaps_unchanged_type_and_quick_template(admin_user, client):
    facility = admin_user.facility
    base = {
        "schema_version": 2,
        "field_templates": [
            {"slug": "thema", "name": "Thema", "field_type": "text"},
            {"slug": "ergaenzung", "name": "Ergänzung", "field_type": "text"},
        ],
        "document_types": [
            {
                "slug": "kontakt",
                "name": "Kontakt",
                "field_refs": [{"template_slug": "thema"}, {"template_slug": "ergaenzung", "sort_order": 1}],
                "conditions": [
                    {"target": "ergaenzung", "depends_on": "thema", "operator": "equals", "value": "Beratung"}
                ],
            },
        ],
        "quick_templates": [
            {"document_type": "kontakt", "name": "Beratung", "prefilled_data": {"thema": "Beratung"}},
        ],
    }
    load_package(facility, parse_package(base), created_by=admin_user)
    base["field_templates"][0]["name"] = "Gesprächsthema"
    client.force_login(admin_user)

    preview = _preview(client, base)
    assert preview.context["report"].field_templates.created == ["thema-2"]
    assert preview.context["report"].document_types.created == ["kontakt-2"]
    result = _apply(client, preview)
    assert not result.context["report"].errors
    original, copied = (facility.document_types.get(slug=slug) for slug in ("kontakt", "kontakt-2"))
    assert set(original.fields.values_list("field_template__slug", flat=True)) == {"thema", "ergaenzung"}
    assert set(copied.fields.values_list("field_template__slug", flat=True)) == {"thema-2", "ergaenzung"}
    original_condition = original.fields.get(field_template__slug="ergaenzung").conditions.get()
    copy_condition = copied.fields.get(field_template__slug="ergaenzung").conditions.get()
    assert original_condition.depends_on_field.field_template.slug == "thema"
    assert copy_condition.depends_on_field.field_template.slug == "thema-2"
    assert not FieldTemplate.objects.for_facility(facility).get(slug="thema-2").is_active
    assert QuickTemplate.objects.for_facility(facility).get(document_type=copied).prefilled_data == {
        "thema-2": "Beratung"
    }


def test_copy_reallocates_suffix_during_confirmation(admin_user, client):
    facility = admin_user.facility
    DocumentType.objects.create(facility=facility, slug="kontakt", name="Kontakt")
    client.force_login(admin_user)
    package = {"schema_version": 2, "document_types": [{"slug": "kontakt", "name": "Neuer Kontakt"}]}
    preview = _preview(client, package)
    assert preview.context["report"].document_types.created == ["kontakt-2"]

    concurrent = DocumentType.objects.create(facility=facility, slug="kontakt-2", name="Zwischenzeitlich angelegt")
    confirmed = _apply(client, preview)
    assert confirmed.context["report"].document_types.created == ["kontakt-3"]
    concurrent.refresh_from_db()
    assert concurrent.name == "Zwischenzeitlich angelegt"


def test_unexpected_update_rolls_back_copy_and_records_rejection(admin_user, monkeypatch):
    from core.services.packages import apply

    request = RequestFactory().post("/")
    request.user = admin_user
    request.current_facility = admin_user.facility
    package = parse_package({"schema_version": 2, "document_types": [{"slug": "kontakt", "name": "Kontakt"}]})

    def unexpected_update(*args, **kwargs):
        report = load_package(*args, **kwargs)
        report.document_types.updated.append("unexpected")
        return report

    monkeypatch.setattr(apply, "load_package", unexpected_update)
    with pytest.raises(PackageLoadError):
        apply.apply_package(
            request, package, dry_run=False, on_existing="copy", apply_retention=False, source_sha256="a" * 64
        )
    assert not admin_user.facility.document_types.exists()
    assert AuditLog.objects.get(action=AuditLog.Action.CONFIG_IMPORT).detail["operation"] == "rejected"


_FIXED = {"title": "Rückruf vereinbaren", "item_type": "task", "priority": "urgent"}


def _task_type_with_preset(facility):
    kind = DocumentType.objects.create(facility=facility, slug="rueckruf", name="Rückruf", entity_type="workitem")
    duration = FieldTemplate.objects.create(facility=facility, slug="dauer", name="Dauer", field_type="number")
    DocumentTypeField.objects.create(document_type=kind, field_template=duration)
    QuickTemplate.objects.create(
        facility=facility, document_type=kind, name="Rückruf", prefilled_data={"__form__": _FIXED, "dauer": 5}
    )
    return kind


@pytest.mark.parametrize(
    ("include_fields", "expected"),
    [(True, {"__form__": _FIXED, "dauer": 5}), (False, {"__form__": _FIXED})],
    ids=["with-fields", "without-fields"],
)
def test_document_type_copy_takes_the_fixed_form_prefills_along(admin_user, client, include_fields, expected):
    kind = _task_type_with_preset(admin_user.facility)
    client.force_login(admin_user)
    data = {"name": "Zweiter Rückruf", "include_quick_templates": "on"}
    if include_fields:
        data["include_fields"] = "on"

    response = client.post(reverse("core:config_doctype_copy", args=[kind.pk]), data)

    assert response.status_code == 302
    copied = admin_user.facility.document_types.get(name="Zweiter Rückruf")
    assert copied.quick_templates.get().prefilled_data == expected
    assert kind.quick_templates.get().prefilled_data == {"__form__": _FIXED, "dauer": 5}


def test_import_as_copy_takes_the_fixed_form_prefills_along(admin_user, client):
    facility = admin_user.facility
    kind = _task_type_with_preset(facility)
    package = export_package(facility)
    package["document_types"][0]["name"] = "Rückruf neu"
    client.force_login(admin_user)

    result = _apply(client, _preview(client, package))

    assert not result.context["report"].errors
    copied = facility.document_types.get(slug="rueckruf-2")
    assert copied.quick_templates.get().prefilled_data == {"__form__": _FIXED, "dauer": 5}
    assert kind.quick_templates.get().prefilled_data == {"__form__": _FIXED, "dauer": 5}


@pytest.mark.parametrize("include_fields", [True, False], ids=["with-fields", "without-fields"])
def test_document_type_copy_takes_the_contact_stage_along(admin_user, client, include_fields):
    facility = admin_user.facility
    kind = DocumentType.objects.create(facility=facility, slug="aufnahme", name="Aufnahme", entity_type="client")
    stored = {"__form__": {"contact_stage": "qualified"}}
    QuickTemplate.objects.create(facility=facility, document_type=kind, name="Erstaufnahme", prefilled_data=stored)
    client.force_login(admin_user)
    data = {"name": "Zweite Aufnahme", "include_quick_templates": "on"}
    if include_fields:
        data["include_fields"] = "on"

    response = client.post(reverse("core:config_doctype_copy", args=[kind.pk]), data)

    assert response.status_code == 302
    copied = facility.document_types.get(name="Zweite Aufnahme")
    assert copied.quick_templates.get().prefilled_data == stored
    assert kind.quick_templates.get().prefilled_data == stored
