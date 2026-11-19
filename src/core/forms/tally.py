"""Forms for tally events with required field values."""

from django import forms
from django.utils.translation import gettext_lazy as _

from core.forms.dynamic import build_dynamic_form_field
from core.forms.widgets import INPUT_CSS
from core.models import FieldTemplate
from core.services.events.tally import TALLY_FIELD_PREFIX, evaluate_tally_eligibility, tally_field_choices


class TallyDataForm(forms.Form):
    """Validate the required fields offered by the compact tally workflow."""

    def __init__(self, *args, eligibility=None, document_type=None, **kwargs):
        if eligibility is None:
            if document_type is None:
                raise TypeError("eligibility oder document_type ist erforderlich")
            eligibility = evaluate_tally_eligibility(document_type)
        document_type = eligibility.document_type
        kwargs.setdefault("auto_id", f"id_tally_{document_type.pk}_%s")
        kwargs.setdefault("prefix", eligibility.field_prefix)
        self.document_type = document_type
        self.eligibility = eligibility
        super().__init__(*args, **kwargs)

        for document_type_field in eligibility.required_fields:
            field_template = document_type_field.field_template
            is_number = field_template.field_type == FieldTemplate.FieldType.NUMBER
            field = build_dynamic_form_field(field_template, initial_data=None, apply_defaults=is_number)
            if field_template.field_type == FieldTemplate.FieldType.BOOLEAN:
                field = forms.TypedChoiceField(
                    choices=[("", _("— Bitte auswählen —")), *tally_field_choices(field_template)],
                    coerce=lambda value: value == "true",
                    widget=forms.Select(attrs={"class": INPUT_CSS}),
                    label=field.label,
                    help_text=field.help_text,
                )
            if is_number:
                # An invalid decimal must not become the step base on redisplay.
                field.widget.attrs["step"] = "any"
            # Touch target of at least 44 px on small screens (bottom sheet).
            field.widget.attrs["class"] = f"{field.widget.attrs.get('class', '')} min-h-[44px] md:min-h-0".strip()
            self.fields[field_template.slug] = field

        if self.fields:
            first_field = next(iter(self.fields.values()))
            first_field.widget.attrs.setdefault("autofocus", True)

    def clean(self):
        cleaned_data = super().clean()
        field_names = {self.add_prefix(name) for name in self.fields}
        if any(name.startswith(f"{TALLY_FIELD_PREFIX}-") and name not in field_names for name in self.data):
            raise forms.ValidationError(_("Die Pflichtfelder wurden geändert. Laden Sie die Strichliste neu."))
        if not self.eligibility.form_supported:
            raise forms.ValidationError(
                _("Die Pflichtfelder dieses Dokumentationstyps können hier nicht erfasst werden.")
            )
        return cleaned_data
