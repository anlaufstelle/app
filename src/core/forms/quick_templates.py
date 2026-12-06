"""Typed configuration forms for reusable values."""

from typing import cast

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from core.forms.dynamic import build_dynamic_form_field
from core.forms.mixins import TailwindFormMixin
from core.models import DocumentType, FieldTemplate, QuickTemplate
from core.modules import DOCUMENT_TYPE_MODULES, facility_features
from core.services.dashboard.quick_templates import (
    CORE_VALUES_KEY,
    filter_template_data,
    template_core_fields,
    template_dynamic_fields,
)
from core.services.events.fields import _serialize_json_value


class QuickTemplateTypeChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.get_entity_type_display()} · {obj.name}"


class QuickTemplateTypeForm(TailwindFormMixin, forms.Form):
    document_type = QuickTemplateTypeChoiceField(queryset=DocumentType.objects.none(), label=_("Dokumentationstyp"))

    def __init__(self, *args, facility, active_only=True, **kwargs):
        super().__init__(*args, **kwargs)
        types = DocumentType.objects.for_facility(facility).order_by("entity_type", "name", "pk")
        if active_only:
            # A new choice offers no type of a switched-off module (Refs #2789).
            features = facility_features(facility)
            disabled = [kind for kind, module in DOCUMENT_TYPE_MODULES.items() if module not in features]
            types = types.filter(is_active=True).exclude(entity_type__in=disabled)
        cast(forms.ModelChoiceField, self.fields["document_type"]).queryset = types


class QuickTemplateForm(TailwindFormMixin, forms.ModelForm):
    class Meta:
        model = QuickTemplate
        fields = ("name", "sort_order", "is_active")

    def __init__(self, *args, document_type=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.document_type = document_type or self.instance.document_type
        document_type = self.document_type
        safe_initial = filter_template_data(document_type, self.instance.prefilled_data)
        self.stale_prefill = safe_initial != self.instance.prefilled_data
        self.prefill_fields = []
        for name, field in template_core_fields(document_type).items():
            key = f"core-{name}"
            self.fields[key] = field
            self.initial[key] = safe_initial.get(CORE_VALUES_KEY, {}).get(name)
            self.prefill_fields.append(self[key])

        for template in template_dynamic_fields(document_type):
            key = f"value-{template.slug}"
            field = build_dynamic_form_field(template, safe_initial, apply_defaults=False)
            if template.field_type == FieldTemplate.FieldType.BOOLEAN:
                value = safe_initial.get(template.slug)
                field = forms.TypedChoiceField(
                    label=field.label,
                    help_text=field.help_text,
                    choices=(("", _("— Ohne Vorbelegung —")), ("true", _("Ja")), ("false", _("Nein"))),
                    coerce=lambda choice: choice == "true",
                    empty_value=None,
                    initial=str(value).lower() if value is not None else "",
                )
            field.required = False
            self.fields[key] = field
            self.prefill_fields.append(self[key])

        self.apply_tailwind_classes()

    def clean_name(self):
        name = self.cleaned_data["name"]
        # Packages identify quick templates by type and name, so a duplicate blocks export and import.
        duplicates = QuickTemplate.objects.for_facility(self.instance.facility_id).filter(
            document_type=self.document_type, name=name
        )
        if duplicates.exclude(pk=self.instance.pk).exists():
            raise ValidationError(
                _("Eine Schnellvorlage mit diesem Namen existiert für diesen Dokumentationstyp bereits.")
            )
        return name

    def clean(self):
        values = super().clean()
        if any(key.startswith(("value-", "core-")) and key not in self.fields for key in self.data):
            raise ValidationError(_("Eine vorbelegte Angabe ist für diesen Dokumentationstyp nicht verfügbar."))
        return values

    def prefilled_data(self):
        dynamic = {}
        core = {}
        for key, value in self.cleaned_data.items():
            if value in (None, "", []):
                continue
            prefix, _separator, field = key.partition("-")
            if prefix == "value":
                dynamic[field] = _serialize_json_value(value)
            elif prefix == "core":
                core[field] = _serialize_json_value(value)
        if core:
            dynamic[CORE_VALUES_KEY] = core
        if dynamic != filter_template_data(self.document_type, dynamic):
            raise ValidationError(_("Eine vorbelegte Angabe ist für diesen Dokumentationstyp nicht verfügbar."))
        return dynamic
