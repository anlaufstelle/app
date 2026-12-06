from datetime import time
from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from core.models import DocumentType, Facility, FieldGroup, QuickTemplate, TimeFilter
from core.packages.loader import load_package
from core.packages.schema import parse_package
from core.packages.yaml_io import safe_load_unique

pytestmark = pytest.mark.django_db


def test_configuration_export_round_trip_preserves_billable_and_preset(facility):
    from core.services.packages.export import export_package, package_to_yaml

    other = Facility.objects.create(organization=facility.organization, name="Ziel")
    raw = {
        "schema_version": 2,
        "field_templates": [
            {
                "slug": "zeit",
                "name": "Minuten",
                "field_type": "number",
                "min_value": 1,
                "max_value": 220,
                "stopwatch_enabled": True,
                "is_required": True,
                "is_filterable": True,
                "show_in_read_views": False,
                "show_as_badge": True,
                "help_text": "Tatsächliche Gesprächsdauer",
                "default_value": "15",
                "report_key": "dauer_minuten",
            },
            {
                "slug": "entscheidung",
                "name": "Auswahl",
                "field_type": "select",
                "is_active": False,
                "options": [
                    {"slug": "on", "label": "on", "is_active": True},
                    {"slug": "no", "label": "no", "is_active": False},
                ],
            },
            {"slug": "thema", "name": "Thema", "field_type": "text", "is_searchable": True},
            {"slug": "intern", "name": "Intern", "field_type": "text", "is_encrypted": True, "sensitivity": "high"},
        ],
        "document_types": [
            {
                "slug": "kontakt",
                "name": "Gespräch",
                "default_billable": True,
                "description": "Planung",
                "entity_type": "event",
                "system_type": "crisis",
                "report_key": "contact",
                "color": "blue",
                "icon": "heart",
                "is_active": False,
                "tally_enabled": True,
                "retention_days": 180,
                "sort_order": 3,
                "groups": [
                    {
                        "slug": "detail",
                        "name": "Details",
                        "sort_order": 2,
                        "is_collapsible": True,
                        "start_collapsed": True,
                    }
                ],
                "field_refs": [
                    {"template_slug": "zeit", "sort_order": 1},
                    {"template_slug": "entscheidung", "group_slug": "detail", "sort_order": 3},
                ],
                "conditions": [
                    {
                        "target": "entscheidung",
                        "depends_on": "zeit",
                        "operator": "greater_than",
                        "value": 10,
                        "group_index": 1,
                    }
                ],
            },
            {
                "slug": "ausschluss",
                "name": "Ausschluss",
                "system_type": "ban",
                "sensitivity": "elevated",
                "min_contact_stage": "qualified",
            },
        ],
        "time_filters": [
            {"label": "Nacht", "start_time": "22:00", "end_time": "08:00", "is_active": False, "sort_order": 8}
        ],
        "quick_templates": [
            {
                "document_type": "kontakt",
                "name": "Muster",
                "prefilled_data": {"zeit": 30},
                "is_active": False,
                "sort_order": 3,
            }
        ],
    }
    load_package(facility, parse_package(raw), apply_retention=True)
    exported = export_package(facility)
    yaml_text = package_to_yaml(exported)
    assert 'start_time: "22:00"' in yaml_text and 'end_time: "08:00"' in yaml_text
    assert "default_billable: true" in yaml_text
    raw_export = safe_load_unique(yaml_text)
    for section, key in (
        ("field_templates", "slug"),
        ("document_types", "slug"),
        ("time_filters", "label"),
        ("quick_templates", "name"),
    ):
        exported_by_key = {item[key]: item for item in raw_export[section]}
        for expected in raw[section]:
            actual = exported_by_key[expected[key]]
            assert {field: actual[field] for field in expected} == expected
    package = parse_package(raw_export)
    load_package(other, package, apply_retention=True)
    second = export_package(other)
    for snapshot in (exported, second):
        snapshot["package"].pop("exported_at")
    assert exported == second
    report = load_package(facility, package, apply_retention=True)
    assert all(not section.created and not section.updated for _, section in report.sections())


def test_unchanged_configuration_exports_identical_yaml_except_timestamp(facility, doc_type_contact):
    from core.services.packages.export import export_package, package_to_yaml

    first, second = export_package(facility), export_package(facility)
    for snapshot in (first, second):
        snapshot["package"].pop("exported_at")
    assert package_to_yaml(first).encode("utf-8") == package_to_yaml(second).encode("utf-8")


def test_export_preview_normalizes_duplicate_block_positions_without_writing(facility):
    from core.services.packages.export import PackageExportWarning, export_package

    kind = DocumentType.objects.create(facility=facility, slug="probe", name="Probe")
    FieldGroup.objects.create(document_type=kind, slug="a", name="Gruppe A", sort_order=1)
    FieldGroup.objects.create(document_type=kind, slug="b", name="Gruppe B", sort_order=1)
    with pytest.warns(PackageExportWarning):
        raw = export_package(facility)
    assert [group["sort_order"] for group in raw["document_types"][0]["groups"]] == [0, 1]
    assert list(kind.field_groups.order_by("slug").values_list("sort_order", flat=True)) == [1, 1]
    parse_package(raw)


def test_cli_selects_only_requested_types_and_requires_rls_bypass(facility, monkeypatch):
    from core.management.commands import export_package

    first = DocumentType.objects.create(facility=facility, slug="eins", name="Erster")
    DocumentType.objects.create(facility=facility, slug="zwei", name="Zweiter")
    QuickTemplate.objects.create(facility=facility, document_type=first, name="Immer")
    TimeFilter.objects.create(facility=facility, label="Morgen", start_time=time(8), end_time=time(10))

    with monkeypatch.context() as blocked:
        blocked.setattr(export_package, "_has_rls_bypass_context", lambda: False)
        with pytest.raises(CommandError):
            call_command("export_package", facility=str(facility.pk))
    output = StringIO()
    call_command("export_package", facility=facility.name, document_type=["eins"], stdout=output)
    raw = safe_load_unique(output.getvalue())
    assert [kind["slug"] for kind in raw["document_types"]] == ["eins"]
    assert len(raw["quick_templates"]) == 1


def test_all_model_fields_have_an_export_representation_or_an_exclusion():
    from core.models import DocumentTypeField, FieldCondition, FieldTemplate
    from core.services.packages.export import EXPORT_FIELDS

    exported_as_references_or_formatted = {
        FieldTemplate: {"options_json"},
        DocumentTypeField: {"field_template", "field_group"},
        FieldCondition: {"target_field", "depends_on_field"},
        QuickTemplate: {"document_type", "prefilled_data"},
        TimeFilter: {"start_time", "end_time"},
    }
    excluded = {
        # Identity and facility are set by the importer.
        DocumentType: {"id", "facility"},
        FieldTemplate: {"id", "facility"},
        # The surrounding type contains these rows.
        DocumentTypeField: {"id", "document_type"},
        FieldGroup: {"id", "document_type"},
        FieldCondition: {"id"},
        # Users and creation timestamps belong to the source instance.
        QuickTemplate: {"id", "facility", "created_by", "created_at"},
        TimeFilter: {"id", "facility"},
    }
    for model, exported in EXPORT_FIELDS.items():
        concrete = {field.name for field in model._meta.concrete_fields}
        covered = set(exported) | exported_as_references_or_formatted.get(model, set()) | excluded[model]
        assert concrete == covered, f"{model.__name__}: {sorted(concrete ^ covered)}"


def test_export_omits_knowledge_core_templates_so_target_can_add_article_types(facility, doc_type_contact):
    from core.services.knowledge_schema import FIELD_TYPES, ensure_knowledge_schema, knowledge_types
    from core.services.packages.export import export_package, package_to_yaml

    ensure_knowledge_schema(facility)
    exported = safe_load_unique(package_to_yaml(export_package(facility)))
    assert not FIELD_TYPES.keys() & {template["slug"] for template in exported["field_templates"]}

    other = Facility.objects.create(organization=facility.organization, name="Ziel")
    load_package(other, parse_package(exported), on_existing="update")
    article_type = ensure_knowledge_schema(other)
    assert knowledge_types(other).get() == article_type
    assert set(article_type.fields.values_list("field_template__slug", flat=True)) == set(FIELD_TYPES)


def test_export_form_does_not_offer_knowledge_core_templates(facility, doc_type_contact):
    from core.forms.packages import PackageExportForm
    from core.services.knowledge_schema import FIELD_TYPES, ensure_knowledge_schema

    ensure_knowledge_schema(facility)
    offered = {slug for slug, _label in PackageExportForm(facility=facility).fields["field_templates"].choices}
    assert offered
    assert not offered & FIELD_TYPES.keys()


def test_loader_rejects_new_template_with_knowledge_core_slug(facility):
    from core.packages.loader import PackageLoadError
    from core.services.knowledge_schema import KNOWLEDGE_TITLE

    package = parse_package(
        {
            "schema_version": 2,
            "field_templates": [
                {"slug": KNOWLEDGE_TITLE, "name": "Artikeltitel", "field_type": "text"},
                {"slug": "thema", "name": "Thema", "field_type": "text"},
            ],
        }
    )
    with pytest.raises(PackageLoadError) as error:
        load_package(facility, package)
    assert [identifier for identifier, _message in error.value.report.errors] == [KNOWLEDGE_TITLE]
    assert not facility.field_templates.exists()


@pytest.mark.parametrize("mode", ["update", "keep"])
def test_loader_rejects_package_changes_to_existing_knowledge_core_templates(facility, mode):
    from core.models import FieldTemplate
    from core.packages.loader import PackageLoadError
    from core.services.knowledge_schema import KNOWLEDGE_CATEGORY, ensure_knowledge_schema

    ensure_knowledge_schema(facility)
    category = FieldTemplate.objects.for_facility(facility).get(slug=KNOWLEDGE_CATEGORY)
    before = (category.name, category.help_text, category.options_json)
    options = [{**option, "is_active": option.get("is_active", True)} for option in category.options_json]
    package = parse_package(
        {
            "schema_version": 2,
            "field_templates": [
                {
                    "slug": KNOWLEDGE_CATEGORY,
                    "name": "Kategorie A",
                    "field_type": "select",
                    "help_text": "Aus einer anderen Einrichtung",
                    "options": [*options, {"slug": "zusatz", "label": "Zusatz"}],
                    # Protected core values stay as they are, so only the name, help and options differ.
                    **{
                        key: getattr(category, key)
                        for key in ("is_required", "is_searchable", "is_filterable", "show_in_read_views")
                    },
                }
            ],
        }
    )
    with pytest.raises(PackageLoadError) as error:
        load_package(facility, package, on_existing=mode)
    assert [identifier for identifier, _message in error.value.report.errors] == [KNOWLEDGE_CATEGORY]
    category.refresh_from_db()
    assert (category.name, category.help_text, category.options_json) == before


def test_loose_template_with_knowledge_core_slug_only_round_trips_in_a_local_backup(facility, doc_type_contact):
    from core.models import DocumentTypeField, FieldTemplate
    from core.packages.schema import PackageValidationError
    from core.services.knowledge_schema import KNOWLEDGE_TITLE
    from core.services.packages.export import export_package, package_to_yaml
    from core.services.packages.import_preview import current_backup

    loose = FieldTemplate.objects.create(facility=facility, slug=KNOWLEDGE_TITLE, name="Titel", field_type="text")
    DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=loose, sort_order=5)
    with pytest.raises(PackageValidationError, match=KNOWLEDGE_TITLE):
        export_package(facility, document_types=[doc_type_contact.slug])
    with pytest.raises(PackageValidationError, match=KNOWLEDGE_TITLE):
        export_package(facility)

    exported = safe_load_unique(package_to_yaml(current_backup(facility)))
    assert KNOWLEDGE_TITLE in {template["slug"] for template in exported["field_templates"]}

    report = load_package(facility, parse_package(exported), on_existing="update")
    assert not report.errors
    assert KNOWLEDGE_TITLE in report.field_templates.unchanged
