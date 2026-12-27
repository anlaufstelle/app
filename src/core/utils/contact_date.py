"""The calendar range of a contact date (Refs #3463).

The database keeps a date at the edge of the calendar, such as the placeholder
01.01.0001, but the application cannot read it back: person page, subject
access and retention run fail. The contact form and the import share this range.
"""

from datetime import date, datetime

from django.utils import timezone
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

FIRST_CONTACT_DATE = date(1900, 1, 1)
LAST_CONTACT_DATE = date(2199, 12, 31)

#: Error code of the form field and of the import report.
CONTACT_DATE_OUT_OF_RANGE = "date_out_of_range"

CONTACT_DATE_OUT_OF_RANGE_MESSAGE = format_lazy(
    _("Das Datum muss zwischen dem {first} und dem {last} liegen. Bitte das Jahr prüfen."),
    first=f"{FIRST_CONTACT_DATE:%d.%m.%Y}",
    last=f"{LAST_CONTACT_DATE:%d.%m.%Y}",
)


def is_supported_contact_date(moment: datetime) -> bool:
    """Whether the local day of *moment* lies within the range, both ends included."""
    try:
        day = moment.date() if timezone.is_naive(moment) else timezone.localdate(moment)
    except (OverflowError, ValueError):
        # The local time leaves the years 1 to 9999.
        return False
    return FIRST_CONTACT_DATE <= day <= LAST_CONTACT_DATE
