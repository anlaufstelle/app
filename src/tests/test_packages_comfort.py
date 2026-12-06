from datetime import time

import pytest

from core.models import QuickTemplate, TimeFilter
from core.packages.loader import PackageLoadError, load_package
from core.packages.schema import KEY_MISSING, PackageValidationError, parse_package


def _package():
    return {
        "schema_version": 2,
        "field_templates": [
            {"slug": "dauer", "name": "Dauer", "field_type": "number"},
            {"slug": "notiz", "name": "Notiz", "field_type": "text", "is_encrypted": True},
        ],
        "document_types": [
            {
                "slug": "beratung",
                "name": "Beratung",
                "field_refs": [{"template_slug": "dauer"}, {"template_slug": "notiz", "sort_order": 1}],
            }
        ],
        "time_filters": [{"label": "Nacht", "start_time": "22:00", "end_time": "08:00", "is_active": False}],
        "quick_templates": [
            {"document_type": "beratung", "name": "Erstkontakt", "prefilled_data": {"dauer": 20, "notiz": "Muster"}}
        ],
    }


@pytest.mark.parametrize("value", [960, "25:00", "8:00", "08:00:00"])
def test_time_windows_require_quoted_hh_mm(value):
    raw = _package()
    raw["time_filters"][0]["start_time"] = value
    with pytest.raises(PackageValidationError) as caught:
        parse_package(raw)
    errors = dict(caught.value.errors)
    assert "HH:MM" in errors["time_filters[0].start_time"]
    if value == 960:
        assert "Anführungszeichen" in errors["time_filters[0].start_time"]


def test_comfort_objects_require_v2_and_preserve_omitted_activation():
    raw = _package()
    raw["schema_version"] = 1
    with pytest.raises(PackageValidationError) as caught:
        parse_package(raw)
    assert set(dict(caught.value.errors)) == {"time_filters", "quick_templates"}
    package = parse_package(_package())
    assert package.time_filters[0].start_time == time(22)
    assert package.time_filters[0].is_active is False
    assert package.quick_templates[0].is_active is KEY_MISSING


def test_quick_template_identity_and_prefilled_fields_are_checked():
    raw = _package()
    raw["time_filters"] *= 2
    raw["quick_templates"] *= 2
    raw["quick_templates"][0]["prefilled_data"]["fremd"] = 1
    raw["quick_templates"].append({"document_type": "unbekannt", "name": "Andere"})
    with pytest.raises(PackageValidationError) as caught:
        parse_package(raw)
    assert {
        "time_filters[1].label",
        "quick_templates[0].prefilled_data.fremd",
        "quick_templates[1].name",
        "quick_templates[2].document_type",
    } <= set(dict(caught.value.errors))


@pytest.mark.django_db
def test_comfort_objects_filter_defaults_and_reload_without_diffs(facility):
    package = parse_package(_package())
    first = load_package(facility, package)
    assert first.time_filters.created == ["Nacht"]
    assert first.quick_templates.created == ["beratung/Erstkontakt"]
    assert any(where == "beratung/Erstkontakt.notiz" for where, _ in first.warnings)
    assert QuickTemplate.objects.for_facility(facility).get().prefilled_data == {"dauer": 20}
    shift = TimeFilter.objects.for_facility(facility).get()
    assert shift.covers_time(time(0))
    assert not shift.is_active

    second = load_package(facility, package)
    assert second.time_filters.unchanged == ["Nacht"]
    assert second.quick_templates.unchanged == ["beratung/Erstkontakt"]


@pytest.mark.django_db
def test_ambiguous_shift_rolls_back_whole_package(facility):
    for _ in range(2):
        TimeFilter.objects.create(facility=facility, label="Nacht", start_time=time(22), end_time=time(8))
    with pytest.raises(PackageLoadError, match="mehrdeutig"):
        load_package(facility, parse_package(_package()))
    assert not facility.document_types.exists()
    assert not facility.quick_templates.exists()


@pytest.mark.django_db
def test_keep_and_dry_run_report_without_overwriting_comfort_objects(facility):
    raw = _package()
    package = parse_package(raw)
    preview = load_package(facility, package, dry_run=True)
    assert preview.time_filters.created == ["Nacht"]
    assert preview.quick_templates.created == ["beratung/Erstkontakt"]
    assert not facility.time_filters.exists()
    assert not facility.quick_templates.exists()
    load_package(facility, package)
    raw["quick_templates"][0]["prefilled_data"]["dauer"] = 40
    kept = load_package(facility, parse_package(raw), on_existing="keep")
    assert kept.quick_templates.changes["beratung/Erstkontakt"]["prefilled_data"] == ({"dauer": 20}, {"dauer": 40})
    assert QuickTemplate.objects.for_facility(facility).get().prefilled_data == {"dauer": 20}


def _without_prefilled_key(raw):
    raw["quick_templates"][0].pop("prefilled_data")
    raw["quick_templates"].append({"document_type": "beratung", "name": "Neu ohne Werte"})
    return raw


def test_quick_template_without_prefilled_key_parses_as_key_missing():
    package = parse_package(_without_prefilled_key(_package()))
    assert [definition.prefilled_data for definition in package.quick_templates] == [KEY_MISSING, KEY_MISSING]
    assert parse_package(_package()).quick_templates[0].prefilled_data == {"dauer": 20, "notiz": "Muster"}


@pytest.mark.django_db
def test_update_without_prefilled_key_keeps_stored_values_and_creates_empty(facility):
    load_package(facility, parse_package(_package()))
    existing = QuickTemplate.objects.for_facility(facility).get(name="Erstkontakt")
    assert existing.prefilled_data == {"dauer": 20}

    report = load_package(facility, parse_package(_without_prefilled_key(_package())), on_existing="update")
    assert report.quick_templates.unchanged == ["beratung/Erstkontakt"]
    assert report.quick_templates.created == ["beratung/Neu ohne Werte"]
    existing.refresh_from_db()
    assert existing.prefilled_data == {"dauer": 20}
    assert QuickTemplate.objects.for_facility(facility).get(name="Neu ohne Werte").prefilled_data == {}

    raw = _package()
    raw["quick_templates"][0]["prefilled_data"] = {}
    report = load_package(facility, parse_package(raw), on_existing="update")
    assert report.quick_templates.updated == ["beratung/Erstkontakt"]
    existing.refresh_from_db()
    assert existing.prefilled_data == {}


@pytest.mark.django_db
def test_update_keeps_fixed_form_prefills_the_package_cannot_carry(facility):
    from core.models import DocumentType, DocumentTypeField, FieldTemplate
    from core.packages.yaml_io import safe_load_unique
    from core.services.packages.export import export_package, package_to_yaml

    kind = DocumentType.objects.create(facility=facility, slug="rueckruf", name="Rückruf", entity_type="workitem")
    duration = FieldTemplate.objects.create(facility=facility, slug="dauer", name="Dauer", field_type="number")
    DocumentTypeField.objects.create(document_type=kind, field_template=duration)
    fixed = {"title": "Rückruf vereinbaren", "priority": "important"}
    preset = QuickTemplate.objects.create(
        facility=facility, document_type=kind, name="Rückruf", prefilled_data={"__form__": fixed, "dauer": 5}
    )

    exported = parse_package(safe_load_unique(package_to_yaml(export_package(facility))))
    report = load_package(facility, exported, on_existing="update")
    assert report.quick_templates.unchanged == ["rueckruf/Rückruf"]
    preset.refresh_from_db()
    assert preset.prefilled_data == {"__form__": fixed, "dauer": 5}

    cleared = safe_load_unique(package_to_yaml(export_package(facility)))
    cleared["quick_templates"][0]["prefilled_data"] = {}
    load_package(facility, parse_package(cleared), on_existing="update")
    preset.refresh_from_db()
    assert preset.prefilled_data == {"__form__": fixed}


@pytest.mark.django_db
def test_export_without_prefills_omits_the_key_and_keeps_values_when_applied_back(facility):
    from core.models import DocumentType, DocumentTypeField, FieldTemplate
    from core.packages.yaml_io import safe_load_unique
    from core.services.packages.export import export_package, package_to_yaml

    kind = DocumentType.objects.create(facility=facility, slug="rueckruf", name="Rückruf", entity_type="workitem")
    duration = FieldTemplate.objects.create(facility=facility, slug="dauer", name="Dauer", field_type="number")
    DocumentTypeField.objects.create(document_type=kind, field_template=duration)
    stored = {"__form__": {"title": "Rückruf vereinbaren"}, "dauer": 5}
    preset = QuickTemplate.objects.create(facility=facility, document_type=kind, name="Rückruf", prefilled_data=stored)

    raw = safe_load_unique(package_to_yaml(export_package(facility, include_prefilled=False)))
    assert "prefilled_data" not in raw["quick_templates"][0]
    report = load_package(facility, parse_package(raw), on_existing="update")
    assert report.quick_templates.unchanged == ["rueckruf/Rückruf"]
    preset.refresh_from_db()
    assert preset.prefilled_data == stored
