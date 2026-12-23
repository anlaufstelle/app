"""Shared formatting and parsing helpers."""

from __future__ import annotations

import unicodedata
from datetime import date, time
from typing import Any


def same_email_address(entered: str, stored: str) -> bool:
    """Compare an entered with a stored e-mail address like Django's password reset.

    The account lookup (``email__iexact``) compares with ``UPPER()``, whose
    Unicode mapping depends on the database locale and may fold look-alike
    characters such as the dotless i onto ASCII. NFKC plus ``casefold`` follows
    Unicode TR 36 like ``PasswordResetForm`` (CVE-2019-19844), so a look-alike
    address matches no foreign account.
    """
    return unicodedata.normalize("NFKC", entered).casefold() == unicodedata.normalize("NFKC", stored).casefold()


def isoformat_or_none(value: Any) -> str | None:
    """ISO-8601 eines optionalen Datums-/Zeitstempels — ``None`` bleibt ``None``.

    Refs #1827: ``value.isoformat() if value else None`` stand als benannte
    Funktion zweimal (``services/system/facility_export.py``,
    ``services/client/export.py``) und inline an acht weiteren Stellen
    (JSON-Serialisierung von Offline-Bundles/Kontexten).
    """
    return value.isoformat() if value else None


def minute_time_or_none(value: Any) -> str | None:
    """``HH:MM`` of an optional time of day — ``None`` stays ``None``.

    Refs #3179: the due time of a task has minute resolution; exports, the
    offline bundle and conflict answers carry it in this form.
    """
    return value.strftime("%H:%M") if value is not None else None


def exact_times(values: Any) -> Any:
    """All times with their seconds if one of them has any, else the values as they are (Refs #3353)."""
    times = [value for value in values if isinstance(value, time)]
    if any(value.microsecond for value in times):
        timespec = "microseconds"
    elif any(value.second for value in times):
        timespec = "seconds"
    else:
        return values
    return tuple(value.isoformat(timespec) if isinstance(value, time) else value for value in values)


def exact_time_pair(start: time, end: time) -> tuple[str, str]:
    """Start and end of a time window as text, with their seconds if one of them has any (Refs #3353)."""
    shown_start, shown_end = (
        value.isoformat("minutes") if isinstance(value, time) else value for value in exact_times((start, end))
    )
    return shown_start, shown_end


def exact_time_range(start: time, end: time) -> str:
    """Start and end of a time window, with their seconds if one of them has any (Refs #3353)."""
    return "–".join(exact_time_pair(start, end))


def format_file_size(size_bytes: int) -> str:
    """Format file size for display (B / KB / MB)."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def parse_date(raw: str | None, default: date | None = None) -> date | None:
    """Parse an ISO-8601 date string, returning *default* on failure."""
    if not raw:
        return default
    try:
        return date.fromisoformat(raw)
    except (ValueError, TypeError):
        return default
