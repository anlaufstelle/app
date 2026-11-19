"""Small, server-rendered forms for personal filters."""

from django import forms
from django.utils.translation import gettext_lazy as _

from core.forms.mixins import TailwindFormMixin


class SavedListFilterForm(TailwindFormMixin, forms.Form):
    name = forms.CharField(label=_("Name"), max_length=120)
    revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1, required=False)
