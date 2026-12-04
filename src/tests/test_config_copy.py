from types import SimpleNamespace

import pytest
from django.urls import reverse

from core.models import AuditLog, DocumentType, DocumentTypeField, FieldTemplate, QuickTemplate
from core.packages.loader import load_package
from core.packages.schema import parse_package

pytestmark = pytest.mark.django_db


@pytest.fixture
def source(facility):
    raw = {
        "schema_version": 2,
        "field_templates": [
            {"slug": "dauer", "name": "Dauer", "field_type": "number", "report_key": "dauer_minuten"},
            {"slug": "aufwand", "name": "Aufwand", "field_type": "number"},
        ],
        "document_types": [
            {
                "slug": "beratung",
                "name": "Beratung",
                "report_key": "contact",
                "tally_enabled": True,
                "retention_days": 90,
                "default_billable": True,
                "groups": [{"slug": "stamm", "name": "Stamm", "sort_order": 1}],
                "field_refs": [
                    {"template_slug": "dauer", "sort_order": 2},
                    {"template_slug": "aufwand", "group_slug": "stamm", "sort_order": 0},
                ],
                "conditions": [{"target": "aufwand", "depends_on": "dauer", "operator": "greater_than", "value": 15}],
            },
        ],
        "quick_templates": [{"document_type": "beratung", "name": "Standard", "prefilled_data": {"dauer": 30}}],
    }
    load_package(facility, parse_package(raw), apply_retention=True)
    return DocumentType.objects.for_facility(facility).get(slug="beratung")


def test_copy_preserves_type_policy_and_can_omit_every_child(source, admin_user):
    from core.services.packages.copy import copy_document_type

    request = SimpleNamespace(user=admin_user, current_facility=source.facility, META={})
    copied = copy_document_type(
        request,
        source,
        include_fields=False,
        include_conditions=False,
    )
    assert copied.name == "Beratung (Kopie)"
    assert not copied.is_active
    assert copied.default_billable and copied.tally_enabled
    assert copied.report_key == source.report_key and copied.retention_days == 90
    assert not copied.fields.exists()
    assert not copied.quick_templates.exists()
    assert AuditLog.objects.filter(action=AuditLog.Action.CONFIG_CREATE, target_id=copied.pk).count() == 1


def test_copy_retargets_fields_conditions_and_quick_templates(source, admin_user):
    from core.services.packages.copy import copy_document_type

    request = SimpleNamespace(user=admin_user, current_facility=source.facility, META={})
    copied = copy_document_type(request, source, clone_fields=True, include_quick_templates=True)
    duration = copied.fields.get(field_template__report_key="dauer_minuten")
    assert duration.field_template.slug != "dauer"
    quick = QuickTemplate.objects.get(document_type=copied)
    assert quick.prefilled_data == {duration.field_template.slug: 30}
    target = copied.fields.get(field_group__slug="stamm")
    assert target.conditions.get().depends_on_field_id == duration.pk
    assert duration.document_type_id == copied.pk
    assert source.quick_templates.get().prefilled_data == {"dauer": 30}
    second = copy_document_type(request, source)
    assert second.name == "Beratung (Kopie 2)"
    assert set(second.fields.values_list("field_template__slug", flat=True)) == {"dauer", "aufwand"}


def test_copy_keeps_block_order_and_isolates_cloned_options(source, admin_user):
    from core.services.config.block_order import iter_blocks_in_order
    from core.services.packages.copy import copy_document_type

    selection = FieldTemplate.objects.create(
        facility=source.facility,
        name="Auswahl",
        field_type=FieldTemplate.FieldType.SELECT,
        options_json=[{"slug": "a", "label": "Original"}],
    )
    DocumentTypeField.objects.create(
        document_type=source, field_template=selection, field_group=source.field_groups.get(), sort_order=1
    )
    request = SimpleNamespace(user=admin_user, current_facility=source.facility, META={})
    copied = copy_document_type(request, source, name="Title", clone_fields=True)
    assert copied.slug == "title-2"

    def block_positions(kind):
        return [
            ("group", block["group"].sort_order, [field.sort_order for field in block["fields"]])
            if block["kind"] == "group"
            else ("field", block["field"].sort_order)
            for block in iter_blocks_in_order(kind)
        ]

    assert block_positions(copied) == block_positions(source) == [("group", 1, [0, 1]), ("field", 2)]
    cloned_selection = copied.fields.get(field_template__field_type=FieldTemplate.FieldType.SELECT).field_template
    assert cloned_selection.pk != selection.pk
    cloned_selection.options_json = [{"slug": "a", "label": "Kopie"}]
    cloned_selection.save(update_fields=["options_json"])
    selection.refresh_from_db()
    assert selection.options_json[0]["label"] == "Original"


def test_copy_rolls_back_type_fields_and_presets_if_audit_fails(source, admin_user, monkeypatch):
    from core.services.packages import copy

    request = SimpleNamespace(user=admin_user, current_facility=source.facility, META={})
    models = (DocumentType, FieldTemplate, QuickTemplate)
    counts = [model.objects.for_facility(source.facility).count() for model in models]

    def fail_audit(*args, **kwargs):
        assert [model.objects.for_facility(source.facility).count() for model in models] == [
            counts[0] + 1,
            counts[1] + 2,
            counts[2] + 1,
        ]
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(copy, "log_audit_event", fail_audit)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        copy.copy_document_type(request, source, clone_fields=True, include_quick_templates=True)

    assert [model.objects.for_facility(source.facility).count() for model in models] == counts


def test_copy_form_rejects_conditions_without_fields(client, admin_user, source):
    client.force_login(admin_user)
    response = client.post(
        reverse("core:config_doctype_copy", args=[source.pk]), {"name": "Neue Vorlage", "include_conditions": "on"}
    )
    assert response.status_code == 200
    assert response.context["form"].errors
    assert response.context["back_link"] == {
        "url": reverse("core:config_doctype_detail", args=[source.pk]),
        "label": source.name,
    }
    assert not DocumentType.objects.for_facility(source.facility).filter(name="Neue Vorlage").exists()
