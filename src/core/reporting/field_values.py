"""Read numbers from stored, optionally encrypted, documentation fields."""

import math
from fractions import Fraction

from core.services.file_vault import safe_decrypt

DURATION_REPORT_KEY = "dauer_minuten"


def as_number(raw: object) -> int | float | None:
    """Feldwert nach Zahl koerzieren — ``None`` heisst „kein verwertbarer Wert".

    Fail-safe statt fail-fast: ``data_json`` ist ein freies JSONB, in dem alles
    stehen kann (Alt-Formular, Offline-Bundle, geloeschte Feldvorlage). Ein
    ``ValueError`` an dieser Stelle wuerde den ganzen Bericht killen, obwohl ein
    einziges kaputtes Feld die Ursache ist — der Ausschuss wird stattdessen
    gezaehlt und gemeldet.

    ``bool`` wird ausdruecklich ausgeschlossen, obwohl es in Python ein ``int``
    ist: ein Ja/Nein-Feld, das versehentlich unter dem Zahl-Slug liegt, ergibt
    als Stueckzahl 1 bzw. 0 — eine still falsche Summe waere schlimmer als eine
    gemeldete Luecke.

    Strings kommen von verschluesselten Feldern (``safe_decrypt`` liefert immer
    ``str``) und aus Alt-Formularen. Nur ein sauber parsbarer Wert zaehlt;
    Tausenderpunkte, Dezimalkommas und Einheiten sind Ausschuss, weil jede
    Rate-Regel hier eine still falsche Zahl erzeugen koennte.
    """
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int | float):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        for cast in (int, float):
            try:
                return cast(text)
            except ValueError:
                continue
    return None


def read_number_field(werte: dict, slug: str | None) -> int | float | None:
    """Zahlwert unter ``slug`` — ``None``, wenn der Typ kein solches Feld traegt.

    ``slug is None`` heisst: dieser Dokumentationstyp hat fuer die Bindung keine
    (eindeutige) Feldvorlage. Der Fall ist nach E3 regulaer — ein Typ kann
    ``needle_exchange`` tragen und trotzdem nur eines der beiden Zahlenfelder
    fuehren, und bei einer Doppelbindung zaehlt bewusst keines (E-J).
    """
    if not slug:
        return None
    return as_number(safe_decrypt(werte.get(slug), default=None))


def json_number(value: Fraction) -> int | float | None:
    """Keep integral sums as integers, including totals beyond float range."""
    if value.denominator == 1:
        return value.numerator
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None
