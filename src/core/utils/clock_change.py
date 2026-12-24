"""Clock times in CSV files on the days the clocks change (Refs #3353).

In autumn one stretch of clock time runs twice: 02:00-02:59 in Germany, half an
hour on Lord Howe Island. The export names the pass behind such a time and
leaves every other time alone; the import needs that word to tell both apart.
In spring the clock skips the same stretch, so the import refuses it.
"""

from __future__ import annotations

from datetime import datetime

from django.utils import timezone
from django.utils.translation import gettext_lazy as _

#: Written by the export in the current language; the position is the ``fold``.
_PASS_NAMES = (_("Sommerzeit"), _("Winterzeit"))

#: Read by the import whatever the language of the account. Files outlive a
#: changed translation: add words here, never remove one.
_FOLD_BY_NAME = {
    "sommerzeit": 0,
    "winterzeit": 1,
    "daylight-saving time": 0,
    "standard time": 1,
}


def _both_readings(moment: datetime) -> tuple[float, float]:
    """The instants of this clock time in the active zone for ``fold`` 0 and 1.

    They differ only next to a change: ascending for a time that runs twice,
    descending for a skipped one.
    """
    zone = timezone.get_current_timezone()
    return moment.replace(tzinfo=zone, fold=0).timestamp(), moment.replace(tzinfo=zone, fold=1).timestamp()


def runs_twice(moment: datetime) -> bool:
    """Whether the active zone shows this clock time twice."""
    first, second = _both_readings(moment)
    return first < second


def is_skipped(moment: datetime) -> bool:
    """Whether the active zone never shows this clock time."""
    first, second = _both_readings(moment)
    return first > second


def format_clock_time(local: datetime) -> str:
    """``HH:MM`` of a local time, followed by the name of the pass if it runs twice."""
    clock = local.strftime("%H:%M")
    return f"{clock} {_PASS_NAMES[local.fold]}" if runs_twice(local) else clock


def split_pass_name(raw: str) -> tuple[str, int | None]:
    """Split a trailing pass name off a time and return its ``fold``, else ``None``.

    The name may stand in one pair of parentheses.
    """
    for name, fold in _FOLD_BY_NAME.items():
        for marker in (name, f"({name})"):
            if raw[-len(marker) :].casefold() == marker:
                return raw[: -len(marker)].rstrip(), fold
    return raw, None


def clock_before_trailing_words(raw: str) -> str | None:
    """The value up to its last digit if text without digits follows, else ``None``.

    Refs #3353: such text after a time is an attempt at a pass name that
    :func:`split_pass_name` did not read, such as "Sommer" or "[Winterzeit]".
    """
    last_digit = max((index for index, char in enumerate(raw) if char.isdigit()), default=None)
    if last_digit is None or not raw[last_digit + 1 :].strip():
        return None
    return raw[: last_digit + 1]
