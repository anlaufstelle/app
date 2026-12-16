"""Pins for link and unparsable values in the rectification request form.

Source: surviving variants of the release-0.99.12 checkpoint in
``core.forms.rectification`` (Refs #3100).
"""

import pytest
from django.utils import translation

from core.models import FieldTemplate
from core.models.rectification import RectificationRequest
from tests.test_rectification_form_values import _form

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("_encryption_key")]

UNPARSABLE = (
    "Dieser Wert passt nicht zum Feld. Datum als JJJJ-MM-TT, Uhrzeit als HH:MM, "
    "eine Ganzzahl und Ja/Nein als true oder false eingeben."
)


def test_valid_link_value_is_accepted_unchanged(facility, client_identified, staff_user):
    """x_RectificationRequestForm__coerce_dynamic_value__mutmut_20."""
    form = _form(facility, client_identified, staff_user, FieldTemplate.FieldType.LINK, " https://example.org/info ")

    assert form.is_valid(), dict(form.errors)
    assert form.cleaned_data["new_value"] == "https://example.org/info"


def test_unsafe_link_value_is_a_field_error(facility, client_identified, staff_user):
    form = _form(facility, client_identified, staff_user, FieldTemplate.FieldType.LINK, "javascript:alert(1)")

    assert not form.is_valid()
    assert list(form.errors) == ["new_value"]
    assert not RectificationRequest.objects.exists()


def test_unparsable_value_reports_the_readable_message(facility, client_identified, staff_user):
    """x_RectificationRequestForm__coerce_dynamic_value__mutmut_27, x_RectificationRequestForm_clean__mutmut_23."""
    with translation.override("de"):
        form = _form(facility, client_identified, staff_user, FieldTemplate.FieldType.NUMBER, "46,5")

        assert not form.is_valid()
        assert form.errors["new_value"] == [UNPARSABLE]
