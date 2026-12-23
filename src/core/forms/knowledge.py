"""Forms for knowledge articles and their statistics."""

from datetime import date
from typing import cast

from django import forms
from django.core.validators import MaxLengthValidator
from django.db.models import Q
from django.urls import reverse_lazy
from django.utils.translation import gettext_lazy as _

from core.forms.dynamic import DynamicDataForm, build_dynamic_form_field, document_type_label
from core.forms.mixins import TailwindFormMixin
from core.models import DocumentType, FieldTemplate
from core.services.dashboard.statistics import (
    STATISTICS_MAX_CUSTOM_RANGE_DAYS,
    InvalidStatisticsPeriodError,
    validate_statistics_range,
)
from core.services.dynamic_data import decrypt_dynamic_text_data
from core.services.knowledge_schema import (
    ARTICLE_FORM_FIELDS,
    FIELD_TYPES,
    KNOWLEDGE_BODY,
    KNOWLEDGE_CATEGORY,
    KNOWLEDGE_TITLE,
    knowledge_category_label,
    knowledge_field_templates,
    knowledge_types,
)
from core.utils.date_input import AppDateInput


class KnowledgeStatisticForm(TailwindFormMixin, forms.Form):
    period = forms.ChoiceField(
        label=_("Zeitraum"),
        help_text=_("Datumsfelder gelten für die Auswahl „Eigener Zeitraum“."),
        choices=(
            ("year", _("Dieses Jahr")),
            ("month", _("Dieser Monat")),
            ("last_12_months", _("Letzte 12 Monate")),
            ("all", _("Gesamter Zeitraum")),
            ("custom", _("Eigener Zeitraum")),
        ),
        required=False,
    )
    date_from = forms.DateField(label=_("Von"), widget=AppDateInput, required=False)
    date_to = forms.DateField(label=_("Bis"), widget=AppDateInput, required=False)
    category = forms.ChoiceField(label=_("Kategorie"), required=False)
    document_type = forms.ChoiceField(label=_("Dokumentationstyp"), required=False)
    measure = forms.ChoiceField(label=_("Kennzahl"), required=False)

    def __init__(self, data, *, categories, document_types, measures=None):
        super().__init__(data)
        cast(forms.ChoiceField, self.fields["measure"]).choices = [
            ("", _("Anzahl Artikel")),
            *(measures or {}).items(),
        ]
        cast(forms.ChoiceField, self.fields["category"]).choices = [("", _("Alle Kategorien")), *categories.items()]
        cast(forms.ChoiceField, self.fields["document_type"]).choices = [
            ("", _("Alle Dokumentationstypen")),
            *document_types.items(),
        ]

    def clean(self):
        values = super().clean()
        if values is not None and values.get("period") == "custom":
            for field in ("date_from", "date_to"):
                if field in values and values[field] is None:
                    self.add_error(field, _("Geben Sie ein Datum ein."))

            date_from, date_to = values.get("date_from"), values.get("date_to")
            if date_from and date_to:
                try:
                    validate_statistics_range(date_from, date_to)
                except InvalidStatisticsPeriodError:
                    message = (
                        _("Das Enddatum muss am oder nach dem Startdatum liegen.")
                        if date_from > date_to
                        else _("Wählen Sie einen Zeitraum von höchstens %(days)s Tagen.")
                        % {"days": STATISTICS_MAX_CUSTOM_RANGE_DAYS}
                    )
                    self.add_error("date_to", message)
        return values

    def dates(self, today: date) -> tuple[date | None, date]:
        period = self.cleaned_data["period"]
        if period == "custom":
            return self.cleaned_data["date_from"], self.cleaned_data["date_to"]
        if period == "all":
            return None, today
        if period == "month":
            return today.replace(day=1), today
        if period == "last_12_months":
            year, month = divmod(today.year * 12 + today.month - 12, 12)
            return date(year, month + 1, 1), today
        return date(today.year, 1, 1), today


class KnowledgeTypeForm(TailwindFormMixin, forms.Form):
    document_type = forms.ModelChoiceField(
        queryset=DocumentType.objects.none(),
        label=_("Dokumentationstyp"),
        empty_label=_("— Bitte auswählen —"),
        widget=forms.Select(
            attrs={
                "hx-get": reverse_lazy("core:knowledge_create"),
                "hx-trigger": "change",
                "hx-target": "#knowledge-fields",
                "hx-disabled-elt": "#knowledge-fields",
            }
        ),
    )

    def __init__(self, *args, facility, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["document_type"]
        field.queryset = knowledge_types(facility)  # type: ignore[attr-defined]
        field.label_from_instance = document_type_label  # type: ignore[attr-defined]


class KnowledgeArticleForm(DynamicDataForm):
    revision = forms.UUIDField(widget=forms.HiddenInput, required=False)

    def __init__(self, data=None, *, facility, revision=None, document_type=None, initial=None, apply_defaults=True):
        if revision and document_type is None:
            document_type = revision.article.document_type
        initial_values = decrypt_dynamic_text_data(revision.data_json) if revision else {}
        field_values = {**initial_values, **(initial or {})}
        use_defaults = apply_defaults and revision is None
        super().__init__(
            data,
            facility=facility,
            document_type=document_type,
            initial=initial,
            initial_data=field_values,
            apply_defaults=use_defaults,
        )
        if revision:
            self.initial["revision"] = revision.pk

        templates = {template.slug: template for template in knowledge_field_templates(facility, document_type)}
        for slug in FIELD_TYPES:
            template = templates.get(slug)
            if template is None or not template.is_active:
                continue
            field = build_dynamic_form_field(template, field_values, apply_defaults=use_defaults)
            if template.slug == KNOWLEDGE_TITLE:
                field.validators.append(MaxLengthValidator(200))
                field.widget.attrs["maxlength"] = 200
            elif template.slug == KNOWLEDGE_BODY:
                field.strip = False
                field.validators.append(MaxLengthValidator(100_000))
                field.widget.attrs.update({"maxlength": 100_000, "rows": 14})
            elif template.slug == KNOWLEDGE_CATEGORY:
                field.choices = [(key, knowledge_category_label(key, label)) for key, label in field.choices]
            self.fields[slug] = field
            self._field_templates[slug] = template
        # A legacy rule targeting a core field must not hide or relax it.
        self._field_conditions = [
            rule for rule in self._field_conditions if rule.target_field.field_template.slug in self._block_position
        ]
        self._condition_target_slugs.intersection_update(self._block_position)

    def _field_assignments(self, document_type):
        return (
            super()
            ._field_assignments(document_type)
            .exclude(
                Q(field_template__field_type=FieldTemplate.FieldType.FILE)
                | Q(field_template__slug__in=set(FIELD_TYPES) | ARTICLE_FORM_FIELDS)
            )
        )

    @property
    def core_fields(self):
        return [self[slug] for slug in FIELD_TYPES if slug in self.fields]

    @property
    def additional_fields(self):
        return [self[slug] for slug in self._block_position if slug in self.fields]

    def grouped_fields(self):
        blocks = [
            (group, [field for field in fields if field.name in self._block_position])
            for group, fields in super().grouped_fields()
        ]
        return [block for block in blocks if block[1]]

    def clean(self):
        values = super().clean()
        if values is not None and KNOWLEDGE_BODY in values and not values[KNOWLEDGE_BODY].strip():
            self.add_error(KNOWLEDGE_BODY, self.fields[KNOWLEDGE_BODY].error_messages["required"])
        return values

    @property
    def values(self):
        return {key: self.cleaned_data[key] for key in self.fields if key != "revision" and key in self.cleaned_data}
