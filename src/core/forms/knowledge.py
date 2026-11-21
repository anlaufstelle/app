"""Build the article form from the protected standard field templates."""

from django import forms
from django.core.validators import MaxLengthValidator
from django.urls import reverse_lazy
from django.utils.translation import gettext_lazy as _

from core.forms.dynamic import build_dynamic_form_field, document_type_label
from core.forms.mixins import TailwindFormMixin
from core.models import DocumentType
from core.services.knowledge_schema import (
    KNOWLEDGE_BODY,
    KNOWLEDGE_CATEGORY,
    KNOWLEDGE_TITLE,
    article_field_supported,
    knowledge_category_label,
    knowledge_field_templates,
    knowledge_types,
)


class KnowledgeTypeForm(TailwindFormMixin, forms.Form):
    document_type = forms.ModelChoiceField(
        queryset=DocumentType.objects.none(),
        label=_("Dokumentationstyp"),
        empty_label=_("— Bitte auswählen —"),
        widget=forms.Select(
            attrs={
                "hx-post": reverse_lazy("core:knowledge_create"),
                "hx-trigger": "change",
                "hx-target": "#knowledge-editor",
                "hx-include": "#knowledge-editor",
                "hx-swap": "outerHTML",
                "hx-vals": '{"action":"load_fields"}',
                "hx-sync": "#knowledge-editor:replace",
                "hx-disabled-elt": "#knowledge-fields",
                "hx-indicator": "#knowledge-type-spinner",
            }
        ),
    )

    def __init__(self, *args, facility, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["document_type"]
        field.queryset = knowledge_types(facility)  # type: ignore[attr-defined]
        field.label_from_instance = document_type_label  # type: ignore[attr-defined]


class KnowledgeArticleForm(forms.Form):
    revision = forms.UUIDField(widget=forms.HiddenInput, required=False)

    def __init__(self, data=None, *, facility, revision=None, document_type=None, initial=None):
        super().__init__(data, initial=initial)
        initial_values = revision.data_json if revision else {}
        if revision:
            self.initial["revision"] = revision.pk
        if revision and document_type is None:
            document_type = revision.article.document_type
        for template in knowledge_field_templates(facility, document_type):
            if not template.is_active or not article_field_supported(template):
                continue
            field = build_dynamic_form_field(
                template, {**initial_values, **(initial or {})}, apply_defaults=revision is None
            )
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
