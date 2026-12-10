from datetime import time

import pytest
from django.utils.translation import override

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


_FIXED = {"title": "Rückruf vereinbaren", "item_type": "task", "priority": "urgent"}


def _form_type(facility, slug, entity_type, **values):
    from core.models import DocumentType, DocumentTypeField, FieldTemplate

    kind = DocumentType.objects.create(
        facility=facility, slug=slug, name=slug.title(), entity_type=entity_type, **values
    )
    duration, _created = FieldTemplate.objects.get_or_create(
        facility=facility, slug="dauer", defaults={"name": "Dauer", "field_type": "number"}
    )
    DocumentTypeField.objects.create(document_type=kind, field_template=duration)
    return kind


def _preset(kind, name, prefilled_data):
    return QuickTemplate.objects.create(
        facility=kind.facility, document_type=kind, name=name, prefilled_data=prefilled_data
    )


def _exported(facility, **options):
    from core.packages.yaml_io import safe_load_unique
    from core.services.packages.export import export_package, package_to_yaml

    return safe_load_unique(package_to_yaml(export_package(facility, **options)))


def _stored(facility):
    return {preset.name: preset.prefilled_data for preset in QuickTemplate.objects.for_facility(facility)}


@pytest.mark.django_db
def test_package_without_core_values_keeps_stored_form_prefills(facility):
    kind = _form_type(facility, "rueckruf", "workitem")
    stored = {"__form__": _FIXED, "dauer": 5}
    preset = _preset(kind, "Rückruf", stored)
    legacy = _exported(facility)
    legacy["quick_templates"][0].pop("core_values", None)

    package = parse_package(legacy)
    assert package.quick_templates[0].core_values is KEY_MISSING
    report = load_package(facility, package, on_existing="update")
    assert report.quick_templates.unchanged == ["rueckruf/Rückruf"]
    assert not report.warnings
    preset.refresh_from_db()
    assert preset.prefilled_data == stored

    legacy["quick_templates"][0]["prefilled_data"] = {}
    load_package(facility, parse_package(legacy), on_existing="update")
    preset.refresh_from_db()
    assert preset.prefilled_data == {"__form__": _FIXED}


@pytest.mark.django_db
def test_fixed_form_prefills_travel_into_another_facility(facility, second_facility):
    task = _form_type(facility, "rueckruf", "workitem")
    person = _form_type(facility, "aufnahme", "client")
    _preset(task, "Rückruf", {"__form__": _FIXED, "dauer": 5})
    _preset(task, "Ohne feste Werte", {"dauer": 10})
    _preset(person, "Erstaufnahme", {"__form__": {"contact_stage": "qualified"}})

    report = load_package(second_facility, parse_package(_exported(facility)))

    assert not report.warnings
    assert _stored(second_facility) == {
        "Rückruf": {"__form__": _FIXED, "dauer": 5},
        "Ohne feste Werte": {"dauer": 10},
        "Erstaufnahme": {"__form__": {"contact_stage": "qualified"}},
    }
    again = load_package(second_facility, parse_package(_exported(facility)), on_existing="update")
    assert len(again.quick_templates.unchanged) == 3


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("entries", "expected"),
    [
        ({"core_values": {"title": "Neu"}}, {"__form__": {"title": "Neu"}, "dauer": 5}),
        ({"core_values": {}}, {"dauer": 5}),
        ({"core_values": {}, "prefilled_data": {"dauer": 7}}, {"dauer": 7}),
        ({"core_values": {"title": "Neu"}, "prefilled_data": {}}, {"__form__": {"title": "Neu"}}),
    ],
    ids=["replace-form-only", "clear-form-only", "clear-form-and-replace-fields", "replace-form-and-clear-fields"],
)
def test_form_and_field_prefills_are_applied_independently(facility, entries, expected):
    kind = _form_type(facility, "rueckruf", "workitem")
    preset = _preset(kind, "Rückruf", {"__form__": _FIXED, "dauer": 5})
    raw = _exported(facility, include_prefilled=False)
    raw["quick_templates"][0].update(entries)

    report = load_package(facility, parse_package(raw), on_existing="update")

    assert report.quick_templates.updated == ["rueckruf/Rückruf"]
    preset.refresh_from_db()
    assert preset.prefilled_data == expected


@pytest.mark.django_db
def test_form_prefills_the_target_type_does_not_offer_are_discarded_with_a_warning(facility, second_facility):
    task = _form_type(facility, "rueckruf", "workitem")
    _preset(task, "Rückruf", {"dauer": 5})
    raw = _exported(facility)
    raw["quick_templates"][0]["core_values"] = {
        "title": "Bleibt",
        "item_type": "task",
        "priority": "sofort",
        "contact_stage": "qualified",
    }

    report = load_package(second_facility, parse_package(raw))

    assert _stored(second_facility) == {"Rückruf": {"__form__": {"title": "Bleibt", "item_type": "task"}, "dauer": 5}}
    assert [where for where, _message in report.warnings] == [
        "rueckruf/Rückruf.core_values.priority",
        "rueckruf/Rückruf.core_values.contact_stage",
    ]


@pytest.mark.django_db
def test_export_writes_form_prefills_only_where_the_type_offers_fixed_fields(facility):
    _preset(_form_type(facility, "rueckruf", "workitem"), "Leer", {"dauer": 5})
    _preset(_form_type(facility, "kontakt", "event"), "Kontakt", {"dauer": 5})
    _preset(
        _form_type(facility, "intern", "workitem", sensitivity="elevated"),
        "Erhöht",
        {"__form__": {"title": "Bleibt intern"}},
    )

    entries = {entry["name"]: entry for entry in _exported(facility)["quick_templates"]}

    assert entries["Leer"]["core_values"] == {}
    assert "core_values" not in entries["Kontakt"]
    assert "core_values" not in entries["Erhöht"]


def test_every_fixed_form_field_has_a_place_in_the_package():
    from core.models import DocumentType
    from core.services.dashboard.quick_templates import template_core_fields

    names = {
        name
        for entity_type in DocumentType.EntityType
        for name in template_core_fields(DocumentType(entity_type=entity_type, sensitivity="normal"))
    }
    assert names == {"title", "item_type", "priority", "contact_stage"}
    raw = _package()
    raw["quick_templates"][0]["core_values"] = dict.fromkeys(names, "Wert")
    assert parse_package(raw).quick_templates[0].core_values == dict.fromkeys(names, "Wert")


@pytest.mark.parametrize(
    ("value", "path", "message"),
    [
        ({"client": "x"}, "quick_templates[0].core_values.client", "Unbekannter Schlüssel."),
        ({"title": 5}, "quick_templates[0].core_values.title", "Erwartet wird eine Zeichenkette."),
        (None, "quick_templates[0].core_values", "Erwartet wird ein Mapping."),
        (["title"], "quick_templates[0].core_values", "Erwartet wird ein Mapping."),
    ],
    ids=["unknown-field", "not-a-string", "null", "list"],
)
def test_form_prefills_are_parsed_strictly(value, path, message):
    raw = _package()
    raw["quick_templates"][0]["core_values"] = value
    with override("de"), pytest.raises(PackageValidationError) as caught:
        parse_package(raw)
    assert [(where, str(text)) for where, text in caught.value.errors] == [(path, message)]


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
    assert "core_values" not in raw["quick_templates"][0]
    report = load_package(facility, parse_package(raw), on_existing="update")
    assert report.quick_templates.unchanged == ["rueckruf/Rückruf"]
    preset.refresh_from_db()
    assert preset.prefilled_data == stored
