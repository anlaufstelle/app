"""Change forms that refuse to save over a change made since they were opened (Refs #3356, #3359)."""

from __future__ import annotations

from typing import Any

from django import forms
from django.core.exceptions import ValidationError

from core.services.form_state import FormStateConflictError, require_form_state, sign_form_state


class _FormStateField(forms.CharField):
    """The signed state the form was opened with; no input, so never a change of the record."""

    widget = forms.HiddenInput

    def has_changed(self, initial, data):
        return False


class FormStateForm(forms.ModelForm):
    """Refuse a form that was opened before another change of the record.

    The form sends every field along. Whether an old value in it is wanted
    cannot be told from the submission, so it is refused instead of taking the
    other change back. The view locks the record before the form reads it and
    renders ``basis_token``.
    """

    form_state_salt: str
    #: What the refused form says.
    form_state_conflict: Any
    #: Columns the form shows and does not write.
    form_state_display_only: frozenset[str] = frozenset()

    basis_token = _FormStateField(required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance._state.adding:
            # A new record has no earlier state.
            self.fields.pop("basis_token", None)
        else:
            self.initial["basis_token"] = sign_form_state(self.instance, **self._form_state())

    def _form_state(self) -> dict[str, Any]:
        # Every column the form writes. A relation is bound by its key, the
        # facility of the record on its own.
        columns = {field.attname for field in type(self.instance)._meta.concrete_fields if field.name in self.fields}
        return {
            "fields": columns - {"facility_id"} - self.form_state_display_only,
            "facility_id": self.instance.facility_id,
            "salt": self.form_state_salt,
        }

    def clean(self):
        cleaned_data = super().clean()
        if "basis_token" in self.fields:
            # The instance is the stored row until ``_post_clean`` puts the
            # submitted values on it.
            try:
                require_form_state(self.cleaned_data.get("basis_token"), self.instance, **self._form_state())
            except FormStateConflictError:
                raise ValidationError(self.form_state_errors()) from None
        return cleaned_data

    def form_state_errors(self) -> list[Any]:
        return [self.form_state_conflict]
