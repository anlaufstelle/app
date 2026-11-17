"""Server-validated column drafts; the catalogue defines all accepted keys."""

from typing import cast

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from core.forms.mixins import TailwindFormMixin


class ListColumnsForm(TailwindFormMixin, forms.Form):
    columns = forms.MultipleChoiceField(required=False, widget=forms.MultipleHiddenInput)
    preference_id = forms.UUIDField(required=False, widget=forms.HiddenInput)
    revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    new_column = forms.ChoiceField(label=_("Angabe hinzufügen"), required=False)

    def __init__(self, *args, catalogue, stored_columns, **kwargs):
        super().__init__(*args, **kwargs)
        choices = [(key, item["label"]) for key, item in catalogue.items()]
        cast(forms.ChoiceField, self.fields["new_column"]).choices = [("", _("Angabe wählen"))] + choices
        cast(forms.MultipleChoiceField, self.fields["columns"]).choices = choices + [
            (key, _("Nicht verfügbar")) for key in stored_columns if key not in catalogue
        ]

    def clean_columns(self):
        values = self.cleaned_data["columns"]
        if len(values) != len(set(values)):
            raise ValidationError(_("Eine Angabe kann nur einmal gewählt werden."))
        return values
