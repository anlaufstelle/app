"""Stopwatch option on number field templates (Refs #2783)."""

from __future__ import annotations

import pytest
from django.core.exceptions import ValidationError
from django.template import Context, Template
from django.urls import reverse
from django.utils import translation

from core.forms.config import FieldTemplateForm
from core.forms.dynamic import DynamicDataForm
from core.forms.events import DynamicEventDataForm, stopwatch_attributes
from core.forms.tally import TallyDataForm
from core.models import DocumentType, DocumentTypeField, FieldTemplate
from core.packages.catalog import list_packages, parse_catalog_package
from core.packages.loader import PackageLoadError, load_package
from core.packages.schema import KEY_MISSING, PackageValidationError, parse_package
from core.services.events.tally import evaluate_tally_eligibility
from core.services.system.offline import _serialize_field_template


@pytest.mark.parametrize(
    ("language", "singular", "plural"),
    [
        ("de", "Stoppuhr gestoppt, 1 Minute eingetragen.", "Stoppuhr gestoppt, 3 Minuten eingetragen."),
        ("en", "Stopwatch stopped, 1 minute entered.", "Stopwatch stopped, 3 minutes entered."),
    ],
)
def test_translated_stopwatch_messages(language, singular, plural):
    with translation.override(language):
        attrs = stopwatch_attributes("dauer")

    assert attrs["data-stopwatch-msg-stopped-singular"].format(minutes=1) == singular
    assert attrs["data-stopwatch-msg-stopped"].format(minutes=3) == plural


@pytest.mark.parametrize(
    ("attribute", "german", "english"),
    [
        ("label", "Stoppuhr", "Stopwatch"),
        ("pause", "Pause", "Pause"),
        ("reset", "Zurücksetzen", "Reset"),
        ("running", "läuft seit {time}", "running since {time}"),
        ("paused", "pausiert", "paused"),
        ("msg-started", "Stoppuhr läuft.", "Stopwatch running."),
        ("msg-paused", "Stoppuhr pausiert.", "Stopwatch paused."),
        ("msg-reset", "Stoppuhr zurückgesetzt.", "Stopwatch reset."),
    ],
)
def test_translated_stopwatch_controls(attribute, german, english):
    for language, expected in (("de", german), ("en", english)):
        with translation.override(language):
            # The HTML parser normalizes attribute names before JavaScript reads them.
            attrs = {key.lower(): value for key, value in stopwatch_attributes().items()}

        assert attrs[f"data-stopwatch-{attribute}"] == expected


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
        assert attrs["data-stopwatch-slug"] == field_template.slug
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

    def test_offline_form_metadata_carries_the_option(self, facility):
        _document_type, with_option = _duration_type(facility, name="Mit Stoppuhr")
        _document_type, without_option = _duration_type(facility, stopwatch=False, name="Ohne Stoppuhr")

        assert _serialize_field_template(with_option)["stopwatch_enabled"] is True
        assert _serialize_field_template(without_option)["stopwatch_enabled"] is False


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


def _package(**template_overrides):
    template = {"slug": "dauer", "name": "Dauer", "field_type": "number", **template_overrides}
    return {"schema_version": 1, "field_templates": [template]}


class TestStopwatchInThePackageSchema:
    def test_missing_key_is_distinguishable_from_false(self):
        assert parse_package(_package()).field_templates[0].stopwatch_enabled is KEY_MISSING
        assert parse_package(_package(stopwatch_enabled=False)).field_templates[0].stopwatch_enabled is False

    def test_non_boolean_value_is_rejected_at_its_path(self):
        with pytest.raises(PackageValidationError) as excinfo:
            parse_package(_package(stopwatch_enabled="ja"))

        assert [path for path, _message in excinfo.value.errors] == ["field_templates[0].stopwatch_enabled"]


@pytest.mark.django_db
class TestStopwatchInThePackageLoader:
    def test_package_without_the_key_keeps_a_value_set_in_the_configuration(self, facility):
        load_package(facility, parse_package(_package(stopwatch_enabled=True)))
        FieldTemplate.objects.filter(facility=facility, slug="dauer").update(stopwatch_enabled=False)

        report = load_package(facility, parse_package(_package()))

        assert report.errors == []
        assert FieldTemplate.objects.get(facility=facility, slug="dauer").stopwatch_enabled is False

    def test_explicit_value_is_applied_again_on_every_run(self, facility):
        load_package(facility, parse_package(_package(stopwatch_enabled=True)))
        FieldTemplate.objects.filter(facility=facility, slug="dauer").update(stopwatch_enabled=False)

        load_package(facility, parse_package(_package(stopwatch_enabled=True)))

        assert FieldTemplate.objects.get(facility=facility, slug="dauer").stopwatch_enabled is True

    def test_package_cannot_enable_it_on_a_text_field(self, facility):
        with pytest.raises(PackageLoadError, match="stopwatch_enabled"):
            load_package(facility, parse_package(_package(field_type="text", stopwatch_enabled=True)))

        assert not FieldTemplate.objects.filter(facility=facility, slug="dauer").exists()

    @pytest.mark.parametrize("package_name", list_packages())
    def test_shipped_package_enables_it_for_the_duration_field_only(self, facility, package_name):
        report = load_package(facility, parse_catalog_package(package_name))

        assert report.errors == []
        enabled = FieldTemplate.objects.filter(facility=facility, stopwatch_enabled=True)
        assert list(enabled.values_list("slug", flat=True)) == ["dauer"]


class TestStopwatchInThePages:
    def test_template_tag_renders_marker_and_labels_but_no_slug(self):
        """The offline form binds the slug per field; the tag carries what is the same for all."""
        html = Template("{% load core_tags %}<input {% stopwatch_attrs %}>").render(Context())

        assert 'x-stopwatch=""' in html
        assert 'data-stopwatch-resume="Fortsetzen"' in html
        assert "data-stopwatch-slug" not in html

    @pytest.mark.django_db
    @pytest.mark.parametrize("url_name", ["core:offline_event_shell", "core:offline_client_shell"])
    def test_offline_form_offers_the_stopwatch_per_field(self, client, url_name):
        body = client.get(reverse(url_name)).content.decode()

        assert ':data-stopwatch-slug="field.stopwatch"' in body
        assert 'x-stopwatch=""' in body
        assert 'data-stopwatch-stop="Stopp"' in body

    @pytest.mark.django_db
    @pytest.mark.parametrize("url_name", ["core:event_create", "core:offline_event_shell"])
    def test_script_is_registered_before_alpine_starts_and_after_the_date_fields(self, client, staff_user, url_name):
        """Its submit listener must run after the one of the date fields, which may cancel the save."""
        client.force_login(staff_user)
        body = client.get(reverse(url_name)).content.decode()

        assert body.index("js/date-input-i18n") < body.index("js/stopwatch") < body.index("js/alpine-csp.min")
