"""Forms for the existing individual actions applied to a reviewed selection."""

from django import forms
from django.utils.translation import gettext_lazy as _

from core.forms.mixins import TailwindFormMixin
from core.models import User
from core.services.case.cases import assignable_case_leads
from core.services.list_bulk_actions import ASSIGN_NOBODY


class ListBulkActionForm(TailwindFormMixin, forms.Form):
    action = forms.ChoiceField(label=_("Sammelaktion"))

    def __init__(self, *args, actions, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["action"].choices = actions  # type: ignore[attr-defined]


class _CaseLeadOptions(forms.models.ModelChoiceIterator):
    """Offer "nobody" as its own option next to the empty one that stands for no decision."""

    def __iter__(self):
        yield ("", self.field.empty_label)
        yield (ASSIGN_NOBODY, _("— Niemand —"))
        yield from (self.choice(account) for account in self.queryset)


class CaseLeadDecisionField(forms.ModelChoiceField):
    """A person or :data:`ASSIGN_NOBODY`; without a decision the field is invalid (Refs #3356)."""

    iterator = _CaseLeadOptions

    def to_python(self, value):
        return ASSIGN_NOBODY if value == ASSIGN_NOBODY else super().to_python(value)


class ListBulkConfirmForm(TailwindFormMixin, forms.Form):
    token = forms.CharField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label=_("Begründung"),
        required=False,
        max_length=4000,
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    assignee = CaseLeadDecisionField(
        queryset=User.objects.none(),
        label=_("Fallverantwortliche Fachkraft"),
        empty_label=_("— Bitte auswählen —"),
        error_messages={"required": _("Bitte eine Fachkraft oder „Niemand“ auswählen.")},
    )

    def __init__(self, *args, facility, needs_reason=False, needs_assignee=False, **kwargs):
        super().__init__(*args, **kwargs)
        if needs_reason:
            self.fields["reason"].required = True
        else:
            del self.fields["reason"]
        if needs_assignee:
            self.fields["assignee"].queryset = assignable_case_leads(facility)  # type: ignore[attr-defined]
        else:
            del self.fields["assignee"]
