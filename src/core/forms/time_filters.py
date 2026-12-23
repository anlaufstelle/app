"""Time windows scoped to the current facility."""

from django import forms
from django.utils.translation import gettext_lazy as _

from core.forms.mixins import TailwindFormMixin
from core.models import TimeFilter


class TimeFilterForm(TailwindFormMixin, forms.ModelForm):
    class Meta:
        model = TimeFilter
        fields = ("label", "start_time", "end_time", "is_active", "sort_order")
        widgets = {
            "start_time": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
            "end_time": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Admin and restored exports can store seconds; show them, so that saving
        # an unchanged time keeps its value (Refs #3353).
        for name in ("start_time", "end_time"):
            stored = getattr(self.instance, name)
            if stored is not None and stored.second:
                widget = self.fields[name].widget
                widget.format = "%H:%M:%S"
                widget.attrs["step"] = "1"

    def clean_label(self):
        label = self.cleaned_data["label"]
        existing = TimeFilter.objects.for_facility(self.instance.facility_id).filter(label=label)
        if existing.exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(_("Diese Bezeichnung wird in Ihrer Einrichtung bereits verwendet."))
        return label

    def clean(self):
        super().clean()
        cleaned = self.cleaned_data
        start = cleaned.get("start_time")
        if start is not None and start == cleaned.get("end_time"):
            self.add_error("end_time", _("Die Endzeit muss sich von der Startzeit unterscheiden."))
        return cleaned
