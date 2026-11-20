"""Build the article form from the protected standard field templates."""

from django import forms
from django.core.validators import MaxLengthValidator

from core.forms.dynamic import build_dynamic_form_field
from core.services.knowledge_schema import (
    KNOWLEDGE_BODY,
    KNOWLEDGE_CATEGORY,
    KNOWLEDGE_TITLE,
    knowledge_category_label,
    knowledge_field_templates,
)


class KnowledgeArticleForm(forms.Form):
    revision = forms.UUIDField(widget=forms.HiddenInput, required=False)

    def __init__(self, data=None, *, facility, revision=None):
        super().__init__(data)
        initial_values = revision.data_json if revision else {}
        if revision:
            self.initial["revision"] = revision.pk
        for template in knowledge_field_templates(facility):
            field = build_dynamic_form_field(template, initial_values, apply_defaults=revision is None)
            if template.slug == KNOWLEDGE_TITLE:
                field.validators.append(MaxLengthValidator(200))
                field.widget.attrs["maxlength"] = 200
            elif template.slug == KNOWLEDGE_BODY:
                field.strip = False
                field.validators.append(MaxLengthValidator(100_000))
                field.widget.attrs.update({"maxlength": 100_000, "rows": 14})
            elif template.slug == KNOWLEDGE_CATEGORY:
                field.choices = [(key, knowledge_category_label(key, label)) for key, label in field.choices]
            self.fields[template.slug] = field

    def clean(self):
        values = super().clean()
        if values is not None and KNOWLEDGE_BODY in values and not values[KNOWLEDGE_BODY].strip():
            self.add_error(KNOWLEDGE_BODY, self.fields[KNOWLEDGE_BODY].error_messages["required"])
        return values

    @property
    def values(self):
        return {key: self.cleaned_data[key] for key in self.fields if key != "revision"}
