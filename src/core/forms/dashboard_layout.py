"""Validate the native form for ordered, visible dashboard widgets."""

from typing import cast

from django import forms
from django.utils.translation import gettext_lazy as _


class DashboardLayoutForm(forms.Form):
    order = forms.MultipleChoiceField()
    visible = forms.MultipleChoiceField(required=False)
    revision = forms.CharField(min_length=64, max_length=64)
    operation = forms.ChoiceField()

    def __init__(self, *args, catalogue, **kwargs):
        super().__init__(*args, **kwargs)
        order = cast(forms.MultipleChoiceField, self.fields["order"])
        visible = cast(forms.MultipleChoiceField, self.fields["visible"])
        order.choices = visible.choices = list(catalogue.items())
        operation = cast(forms.ChoiceField, self.fields["operation"])
        operation.choices = [
            ("save", ""),
            ("reset", ""),
            *((f"{direction}:{key}", "") for key in catalogue for direction in ("up", "down")),
        ]
        self.catalogue = catalogue

    def clean(self):
        cleaned = super().clean() or {}
        order = cleaned.get("order")
        visible = cleaned.get("visible")
        if (order is not None and (len(order) != len(self.catalogue) or set(order) != self.catalogue.keys())) or (
            visible is not None and len(visible) != len(set(visible))
        ):
            raise forms.ValidationError(_("Ungültige Auswahl für die Startseite."))
        return cleaned
