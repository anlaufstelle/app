from types import SimpleNamespace

import pytest
from django.urls import reverse

from core.models import AuditLog, DocumentType, QuickTemplate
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
