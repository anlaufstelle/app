"""Configuration form rules for dependently available document-type settings."""

import json

import pytest
from django.urls import reverse

from core.forms.config import DocumentTypeForm
from core.models import DocumentTypeField, FieldTemplate, QuickTemplate, Settings, User
from core.services.events.context import resolve_default_document_type
from tests._factories import make_document_type

pytestmark = pytest.mark.django_db


def type_data(**overrides):
    return {"name": "Konfiguration", "sensitivity": "normal", "is_active": "on"} | overrides


@pytest.mark.parametrize("entity_type", ["client", "case", "episode", "workitem"])
def test_new_non_event_type_discards_inapplicable_values(facility, entity_type):
    form = DocumentTypeForm(
        type_data(
            entity_type=entity_type,
            report_key="crisis",
            min_contact_stage="identified",
            retention_days=4,
            tally_enabled="on",
        ),
        facility=facility,
    )
    assert form.is_valid(), form.errors
    saved = form.save()
    assert (
        saved.entity_type,
        saved.report_key,
        saved.min_contact_stage,
        saved.retention_days,
        saved.tally_enabled,
    ) == (entity_type, None, None, None, False)


def test_edit_preserves_inapplicable_legacy_values(client, admin_user, facility):
    original = make_document_type(
        facility=facility,
        name="Alter Typ",
        entity_type="client",
        system_type="crisis",
        report_key="historic-key",
        min_contact_stage="identified",
        retention_days=42,
        tally_enabled=True,
    )
    client.force_login(admin_user)
    response = client.post(
        reverse("core:config_doctype_update", args=[original.pk]),
        type_data(
            entity_type="event",
            system_type="ban",
            report_key="crisis",
            min_contact_stage="bogus",
            retention_days="-3",
            tally_enabled="false",
            slug="forged",
        ),
    )
    assert response.status_code == 302
    original.refresh_from_db()
    assert original.name == "Konfiguration"
    assert (
        original.entity_type,
        original.system_type,
        original.slug,
        original.report_key,
        original.min_contact_stage,
        original.retention_days,
        original.tally_enabled,
    ) == ("client", "crisis", "alter-typ", "historic-key", "identified", 42, True)


@pytest.mark.parametrize("system_type", ["", "crisis", "ban"])
@pytest.mark.parametrize("minimum_stage", ["", "identified"])
def test_event_tally_opt_in_with_person_requirement(facility, system_type, minimum_stage):
    form = DocumentTypeForm(
        type_data(system_type=system_type, min_contact_stage=minimum_stage, tally_enabled="on"), facility=facility
    )
    if system_type == "ban" and not minimum_stage:
        assert not form.is_valid()
        assert "min_contact_stage" in form.errors
        return
    assert form.is_valid(), form.errors
    assert form.save().tally_enabled is (system_type != "ban")


def test_existing_ban_tally_is_locked_and_preserved(facility):
    original = make_document_type(facility=facility, name="Hausverbot", system_type="ban", tally_enabled=True)
    form = DocumentTypeForm(
        type_data(system_type="", min_contact_stage="qualified"), instance=original, facility=facility
    )
    assert form.fields["tally_enabled"].disabled
    assert form.is_valid(), form.errors
    saved = form.save()
    assert saved.system_type == "ban"
    assert saved.min_contact_stage == "qualified"
    assert saved.tally_enabled


def test_knowledge_types_allow_high_sensitivity_and_remain_active(facility):
    form = DocumentTypeForm(type_data(entity_type="knowledge", sensitivity="high"), facility=facility)
    assert form.is_valid(), form.errors

    protected = DocumentTypeForm(
        type_data(entity_type="knowledge", sensitivity="high", is_active=""), facility=facility
    )
    assert not protected.is_valid()
    assert "is_active" in protected.errors
    assert "sensitivity" not in protected.errors


def test_inheriting_field_names_and_tally_role_preview(facility):
    doc_type = make_document_type(
        facility=facility, name="Kurzformular", is_active=False, min_contact_stage="identified"
    )
    required = FieldTemplate.objects.create(
        facility=facility, name="Wert", field_type="number", sensitivity="elevated", is_required=True
    )
    inactive = FieldTemplate.objects.create(facility=facility, name="Alte Vorlage", is_active=False)
    for template in (required, inactive):
        DocumentTypeField.objects.create(document_type=doc_type, field_template=template)
    form = DocumentTypeForm(instance=doc_type, facility=facility)
    assert form.high_inheriting_templates == ["Alte Vorlage"]
    feedback = json.loads(form.tally_feedback_json)
    assert feedback["reasons"] == []
    assert feedback["roles"]["normal"] == [
        str(role.label) for role in (User.Role.FACILITY_ADMIN, User.Role.LEAD, User.Role.STAFF)
    ]
    assert str(User.Role.STAFF.label) not in feedback["roles"]["high"]


def test_report_preview_uses_fields_already_assigned_to_the_type(facility):
    doc_type = make_document_type(facility=facility, name="Materialausgabe")
    for key in ("ausgabe_stueck", "rueckgabe_stueck"):
        template = FieldTemplate.objects.create(facility=facility, name=key, field_type="number", report_key=key)
        DocumentTypeField.objects.create(document_type=doc_type, field_template=template)
    form = DocumentTypeForm(type_data(report_key="needle_exchange"), instance=doc_type, facility=facility)
    assert any("Spritzentausch-Bilanz" in name for name in form.report_key_candidate_names)
    assert not any("rueckgabe_stueck" in warning for warning in form.report_key_candidate_warnings)
    assert doc_type.report_key is None


def test_disabling_type_retains_default_and_template_references(client, admin_user, facility):
    doc_type = make_document_type(facility=facility, name="Standardtermin")
    settings = Settings.objects.create(facility=facility, default_document_type=doc_type)
    template = QuickTemplate.objects.create(facility=facility, document_type=doc_type, name="Schnell")
    client.force_login(admin_user)
    url = reverse("core:config_doctype_update", args=[doc_type.pk])
    form = client.get(url).context["form"]
    assert form.used_as_default
    assert form.active_quick_template_count == 1

    data = type_data(name=doc_type.name)
    del data["is_active"]
    assert client.post(url, data).status_code == 302
    settings.refresh_from_db()
    template.refresh_from_db()
    assert settings.default_document_type_id == template.document_type_id == doc_type.pk
    assert resolve_default_document_type(facility) == (None, {})
