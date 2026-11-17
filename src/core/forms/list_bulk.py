"""Forms for the existing individual actions applied to a reviewed selection."""

from django import forms
from django.utils.translation import gettext_lazy as _

from core.forms.mixins import TailwindFormMixin
from core.models import User


class ListBulkActionForm(TailwindFormMixin, forms.Form):
    action = forms.ChoiceField(label=_("Sammelaktion"))

    def __init__(self, *args, actions, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["action"].choices = actions  # type: ignore[attr-defined]


class ListBulkConfirmForm(TailwindFormMixin, forms.Form):
    token = forms.CharField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label=_("Begründung"),
        required=False,
        max_length=4000,
        widget=forms.Textarea(attrs={"rows": 3, "class": "resize-none"}),
    )
    assignee = forms.ModelChoiceField(
        queryset=User.objects.none(),
        label=_("Fallverantwortliche Fachkraft"),
        required=False,
        empty_label=_("— Niemand —"),
    )

    def __init__(self, *args, facility, needs_reason=False, needs_assignee=False, **kwargs):
        super().__init__(*args, **kwargs)
        if needs_reason:
            self.fields["reason"].required = True
        else:
            del self.fields["reason"]
        if needs_assignee:
            self.fields["assignee"].queryset = User.objects.filter(  # type: ignore[attr-defined]
                facility=facility,
                is_active=True,
                role__in=[User.Role.STAFF, User.Role.LEAD, User.Role.FACILITY_ADMIN],
            )
        else:
            del self.fields["assignee"]
