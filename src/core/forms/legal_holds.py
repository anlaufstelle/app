"""Record-level protection and downgrade request forms."""

from django import forms
from django.utils.translation import gettext_lazy as _

from core.forms.mixins import TailwindFormMixin
from core.utils.date_input import AppDateInput


class ProtectionReasonForm(TailwindFormMixin, forms.Form):
    reason = forms.CharField(
        label=_("Begründung"),
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=_("Bitte keine Klarnamen oder besonders schützenswerten Angaben eintragen."),
    )


class LegalHoldForm(ProtectionReasonForm):
    expires_at = forms.DateField(
        label=_("Ablaufdatum"),
        required=False,
        widget=AppDateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )


class HoldDismissalForm(ProtectionReasonForm):
    def clean_reason(self):
        reason = self.cleaned_data["reason"]
        if len(reason) > 4000:
            raise forms.ValidationError(_("Bitte eine Begründung mit höchstens 4000 Zeichen angeben."))
        return reason


class ArticleHoldForm(HoldDismissalForm):
    review_on = forms.DateField(
        label=_("Wiedervorlage"),
        widget=AppDateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
