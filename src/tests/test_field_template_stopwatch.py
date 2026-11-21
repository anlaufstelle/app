"""Stopwatch option on number field templates (Refs #2783)."""

from __future__ import annotations

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.forms.config import FieldTemplateForm
from core.forms.dynamic import DynamicDataForm
from core.forms.events import DynamicEventDataForm
from core.forms.tally import TallyDataForm
from core.models import DocumentType, DocumentTypeField, FieldTemplate
from core.services.events.tally import evaluate_tally_eligibility


def _duration_type(facility, *, stopwatch=True, name="Beratung", **template_kwargs):
    document_type = DocumentType.objects.create(facility=facility, name=name, tally_enabled=True)
    field_template = FieldTemplate.objects.create(
        facility=facility,
        name=f"Dauer {name}",
        field_type=FieldTemplate.FieldType.NUMBER,
        is_required=True,
        stopwatch_enabled=stopwatch,
        **template_kwargs,
    )
    DocumentTypeField.objects.create(document_type=document_type, field_template=field_template)
    return document_type, field_template


@pytest.mark.django_db
class TestStopwatchOptionOnTheModel:
    def test_is_off_unless_configured(self, facility):
        field_template = FieldTemplate.objects.create(
            facility=facility, name="Dauer", field_type=FieldTemplate.FieldType.NUMBER
        )

        assert field_template.stopwatch_enabled is False

    def test_validation_rejects_it_on_a_non_number_field(self, facility):
        field_template = FieldTemplate(
            facility=facility, name="Notiz", field_type=FieldTemplate.FieldType.TEXT, stopwatch_enabled=True
        )

        with pytest.raises(ValidationError) as excinfo:
            field_template.full_clean()

        assert "stopwatch_enabled" in excinfo.value.error_dict

    def test_direct_save_cannot_persist_it_on_a_non_number_field(self, facility):
        with pytest.raises(ValidationError):
            FieldTemplate.objects.create(
                facility=facility, name="Notiz", field_type=FieldTemplate.FieldType.TEXT, stopwatch_enabled=True
            )


@pytest.mark.django_db
class TestStopwatchInForms:
    def test_new_contact_form_marks_the_number_field_and_carries_translated_labels(self, facility):
        document_type, field_template = _duration_type(facility)

        attrs = (
            DynamicEventDataForm(document_type=document_type, facility=facility)
            .fields[field_template.slug]
            .widget.attrs
        )

        assert attrs["x-stopwatch"] == ""
        assert attrs["data-stopwatch-start"] == "Start"
        assert attrs["data-stopwatch-resume"] == "Fortsetzen"

    def test_new_contact_form_keeps_the_configured_default(self, facility):
        document_type, field_template = _duration_type(facility, default_value="15")

        form = DynamicEventDataForm(document_type=document_type, facility=facility)

        assert form.fields[field_template.slug].initial == 15

    def test_number_field_without_the_option_has_no_stopwatch(self, facility):
        document_type, field_template = _duration_type(facility, stopwatch=False)

        form = DynamicEventDataForm(document_type=document_type, facility=facility)

        assert "x-stopwatch" not in form.fields[field_template.slug].widget.attrs

    def test_editing_a_contact_offers_no_stopwatch(self, facility):
        """A running measurement must never overwrite the stored duration of an older contact."""
        document_type, field_template = _duration_type(facility)

        form = DynamicEventDataForm(
            document_type=document_type, facility=facility, initial_data={field_template.slug: 40}, apply_defaults=False
        )

        assert "x-stopwatch" not in form.fields[field_template.slug].widget.attrs

    def test_person_and_case_forms_offer_no_stopwatch(self, facility):
        document_type, field_template = _duration_type(facility)

        form = DynamicDataForm(document_type=document_type, facility=facility)

        assert "x-stopwatch" not in form.fields[field_template.slug].widget.attrs

    def test_tally_form_offers_no_stopwatch_and_eligibility_ignores_the_option(self, facility, staff_user):
        with_option, field_template = _duration_type(facility, name="Mit Stoppuhr")
        without_option, _ = _duration_type(facility, stopwatch=False, name="Ohne Stoppuhr")

        tally_form = TallyDataForm(document_type=with_option)
        measured = evaluate_tally_eligibility(with_option, staff_user)
        plain = evaluate_tally_eligibility(without_option, staff_user)

        assert "x-stopwatch" not in tally_form.fields[field_template.slug].widget.attrs
        assert (measured.eligible, measured.mode, measured.reasons) == (plain.eligible, plain.mode, plain.reasons)
        assert measured.eligible is True


@pytest.mark.django_db
class TestStopwatchInTheConfiguration:
    def test_configuration_page_saves_the_option_for_a_number_field(self, client, admin_user, facility):
        client.force_login(admin_user)

        response = client.post(
            reverse("core:config_fieldtemplate_create"),
            {
                "name": "Dauer",
                "field_type": FieldTemplate.FieldType.NUMBER,
                "stopwatch_enabled": "on",
                "options_json": "[]",
                "is_active": "on",
            },
        )

        assert response.status_code == 302
        assert FieldTemplate.objects.get(facility=facility, name="Dauer").stopwatch_enabled is True

    def test_form_rejects_the_option_for_a_text_field(self, facility):
        form = FieldTemplateForm(
            {
                "name": "Notiz",
                "field_type": FieldTemplate.FieldType.TEXT,
                "stopwatch_enabled": "on",
                "options_json": "[]",
                "is_active": "on",
            },
            facility=facility,
        )

        assert not form.is_valid()
        assert "stopwatch_enabled" in form.errors

    def test_copying_a_field_template_carries_the_option(self, client, admin_user, facility):
        _document_type, original = _duration_type(facility)
        client.force_login(admin_user)

        response = client.get(reverse("core:config_fieldtemplate_create"), {"from": original.pk})

        assert response.context["form"]["stopwatch_enabled"].value() is True
