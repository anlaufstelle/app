"""Kanonischer Zeitstrom-Zustand für Vollansicht, Partials und Watcher."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, timedelta
from uuid import UUID

from django.utils import timezone

from core.models import TimeFilter
from core.modules import module_enabled
from core.services.events.feed import get_time_range
from core.services.events.tally import TallyLiveContext, current_tally_context
from core.services.list_periods import period_date

ZEITSTROM_FILTER_KEYS = ("date", "time_filter", "type", "doc_type", "view")
ZEITSTROM_FEED_TYPES = frozenset({"", "events", "activities", "workitems", "bans"})


def is_retired_home_query(params: Mapping[str, str]) -> bool:
    """``/`` with any timeline filter key is a retired link form and answers 404."""
    return any(key in params for key in ZEITSTROM_FILTER_KEYS)


def is_retired_timeline_query(params: Mapping[str, str]) -> bool:
    """The handover has its own page, so ``/timeline/?view=uebergabe`` answers 404."""
    return params.get("view") == "uebergabe"


@dataclass(frozen=True)
class ZeitstromState:
    """Vollständig aufgelöster, kanonischer Request-Zustand."""

    target_date: date
    time_filter: TimeFilter | None
    time_filters: tuple[TimeFilter, ...]
    live_context: TallyLiveContext
    feed_type: str
    doc_type_id: str
    view: str
    local_date: date

    @property
    def time_filter_id(self) -> str:
        return str(self.time_filter.pk) if self.time_filter is not None else "all"

    @property
    def params(self) -> dict[str, str]:
        return {
            "date": self.target_date.isoformat(),
            "time_filter": self.time_filter_id,
            "type": self.feed_type,
            "doc_type": self.doc_type_id,
            "view": self.view,
        }

    @property
    def shift_choices(self) -> tuple[tuple, ...]:
        """What the header offers: identity, label and times of every active shift, in order."""
        return tuple((str(item.pk), item.label, item.start_time, item.end_time) for item in self.time_filters)

    @property
    def is_handover(self) -> bool:
        return self.view == "uebergabe"

    @property
    def is_live_tally_context(self) -> bool:
        if self.is_handover:
            return False
        live_filter = self.live_context.time_filter
        if self.time_filter is not None:
            return (
                live_filter is not None
                and self.time_filter.pk == live_filter.pk
                and self.target_date == self.live_context.shift_date
            )
        return self.target_date == self.local_date


def _canonical_uuid(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(UUID(value))
    except (TypeError, ValueError, AttributeError):
        return ""


def _target_date(params: Mapping[str, str], today: date) -> date:
    return period_date(params.get("date")) or today


def _handover_filter(
    params: Mapping[str, str],
    time_filters: tuple[TimeFilter, ...],
    target_date: date,
    today: date,
    now,
) -> tuple[TimeFilter | None, date]:
    raw = params.get("time_filter")
    if raw and raw != "all":
        canonical = _canonical_uuid(raw)
        selected = next((item for item in time_filters if str(item.pk) == canonical), None)
        return selected, target_date
    if raw == "all" or target_date != today:
        return None, target_date

    # Die automatische Übergabe zeigt das zuletzt abgeschlossene reale
    # Schichtfenster. Das funktioniert auch in Dienstplan-Lücken und hängt
    # nicht davon ab, ob der separat aufgelöste Live-Filter noch aktiv ist.
    # Refs #2057: Der Vergleich laeuft ueber UTC. Tragen zwei aware Datetimes
    # dasselbe ``tzinfo``-Objekt — und das tun ``window_end`` und ``now`` hier
    # beide (``ZoneInfo("Europe/Berlin")``) — vergleicht Python ihre
    # Wanduhrfelder und ignoriert die UTC-Offsets. Am Rueckfalltag galt eine
    # noch laufende Nachtschicht dadurch um 02:50 der ersten Okkurrenz bereits
    # als abgeschlossen (02:45 < 02:50 auf der Wanduhr, aber 01:45Z > 00:50Z).
    now_utc = now.astimezone(UTC)
    latest_completed = None
    # A window without a duration must not displace a real shift. If no active
    # window has one, keep the empty windows: without them the page would show
    # the whole day and hide the note stored for the last window (#3261).
    candidates = [item for item in time_filters if item.start_time != item.end_time] or time_filters
    for shift_date in (today - timedelta(days=2), today - timedelta(days=1), today):
        for item in candidates:
            window_start, window_end = get_time_range(shift_date, item, time_filters=time_filters)
            window_end_utc = window_end.astimezone(UTC)
            if window_end_utc > now_utc:
                continue
            # A clock change can leave a shift without any time on this day (#3339).
            if item.start_time != item.end_time and window_end_utc <= window_start.astimezone(UTC):
                continue
            if latest_completed is None or window_end_utc > latest_completed[0]:
                latest_completed = (window_end_utc, item, shift_date)

    if latest_completed is None:
        return None, target_date
    _, selected, shift_date = latest_completed
    return selected, shift_date


def resolve_zeitstrom_state(
    params: Mapping[str, str],
    facility,
    *,
    today: date | None = None,
    now=None,
    live_context: TallyLiveContext | None = None,
    time_filters: tuple[TimeFilter, ...] | None = None,
) -> ZeitstromState:
    """Parse and normalize the five Zeitstrom fields once.

    The returned object is the shared contract for the full page, every
    follow-up partial, and the JSON watcher. Invalid or cross-facility shift
    identifiers never reach a model filter; they fall back to the existing
    live-selection semantics.

    The shifts are read once, and ``ZeitstromState.time_filters`` goes on to every
    later step of an answer, so that no change can come in between (Refs #3351).
    Pass the loaded *time_filters* to resolve a second state for the same answer.
    """

    today = today or timezone.localdate()
    now = now or timezone.localtime()
    filters = (
        time_filters
        if time_filters is not None
        else tuple(TimeFilter.objects.for_facility(facility).filter(is_active=True).order_by("sort_order", "pk"))
    )
    live_context = live_context or current_tally_context(facility, time_filters=filters, now=now)
    target_date = _target_date(params, today)
    raw_view = params.get("view", "")
    view = raw_view if raw_view in {"feed", "uebergabe"} else ""

    if view == "uebergabe":
        selected_filter, target_date = _handover_filter(params, filters, target_date, today, now)
    else:
        raw_filter = params.get("time_filter")
        canonical_filter = _canonical_uuid(raw_filter) if raw_filter and raw_filter != "all" else ""
        selected_filter = next((item for item in filters if str(item.pk) == canonical_filter), None)
        if selected_filter is None and raw_filter != "all" and target_date == today:
            selected_filter = live_context.time_filter
            if selected_filter is not None:
                target_date = live_context.shift_date

    feed_type = params.get("type", "")
    if feed_type == "all":
        feed_type = ""
    if feed_type not in ZEITSTROM_FEED_TYPES or (
        feed_type == "workitems" and not module_enabled(facility, "workitems")
    ):
        feed_type = ""

    return ZeitstromState(
        target_date=target_date,
        time_filter=selected_filter,
        time_filters=filters,
        live_context=live_context,
        feed_type=feed_type,
        doc_type_id=_canonical_uuid(params.get("doc_type")),
        view=view,
        local_date=today,
    )


def zeitstrom_filter_state(
    params: Mapping[str, str],
    *,
    target_date: date,
    time_filter_id: str = "all",
) -> dict[str, str]:
    """Return the single server-rendered contract for all feed filters."""
    return {
        "date": target_date.isoformat(),
        "time_filter": time_filter_id,
        "type": params.get("type", ""),
        "doc_type": params.get("doc_type", ""),
        "view": params.get("view", ""),
    }
