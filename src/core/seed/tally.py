"""Tally (Strichliste) events for the bulk seed.

The events look like the ones the tally form creates (``TallyIncrementView``):
``created_via=tally``, anonymous, no person, only on document types that
``evaluate_tally_eligibility`` accepts. ``data_json`` holds every required field.

They are written with one ``bulk_create`` like the other seed events, so the
side effects of ``create_event`` (EventHistory row, audit entry, Activity row)
do not exist for them either. Feed, list filter and KPI only read
``created_via``, ``is_anonymous``, ``occurred_at`` and the type. The later
seed steps that pick events (Activity sample, deletion requests, retention
proposals) skip them, so their amounts and random draws are the same with and
without tally events.
"""

import random
from datetime import UTC, datetime, time, timedelta

from django.utils import timezone

from core.models import DocumentType, Event, FieldTemplate, TimeFilter, User
from core.seed.constants import EVENT_TYPE_WEIGHTS
from core.services.events.feed import get_time_range
from core.services.events.tally import (
    TallyEligibility,
    current_tally_context,
    evaluate_tally_eligibility,
    tally_field_choices,
)

#: Share of the tally events that falls on the seed day (inside the running shift window).
TODAY_SHARE = 0.1
#: Share of the older tally events placed inside an active shift window; the rest follows the opening hours.
SHIFT_WINDOW_SHARE = 0.8
#: Share of the NUMBER-mode values that use the configured default instead of a deviating valid value.
DEFAULT_VALUE_SHARE = 0.6
#: Spread above the lower bound for fields without a maximum.
UNBOUNDED_SPREAD = 9


def _number_value(template: FieldTemplate) -> int:
    """A valid value for a required number field: the default for most, otherwise a deviation."""
    default = template.get_default_initial()
    default = default if isinstance(default, int) and not isinstance(default, bool) else None
    low = template.min_value if template.min_value is not None else 1
    if default is not None:
        low = min(low, default)
    if template.max_value is not None:
        high = template.max_value
    else:
        high = max(low, default if default is not None else low) + UNBOUNDED_SPREAD
    if default is not None and random.random() < DEFAULT_VALUE_SHARE:
        return default
    return random.randint(low, max(low, high))


def _data_json(eligibility: TallyEligibility) -> dict[str, int | bool | str]:
    data: dict[str, int | bool | str] = {}
    for assignment in eligibility.required_fields:
        field = assignment.field_template
        if field.field_type == FieldTemplate.FieldType.NUMBER:
            data[field.slug] = _number_value(field)
        elif field.field_type == FieldTemplate.FieldType.BOOLEAN:
            data[field.slug] = random.choice((True, False))
        else:
            data[field.slug] = random.choice(tally_field_choices(field))[0]
    return data


def _local_datetime(day, hour: int, minute: int) -> datetime:
    return timezone.make_aware(datetime.combine(day, time(hour, minute)))


def _ceil_minute(moment: datetime) -> datetime:
    whole = moment.replace(second=0, microsecond=0)
    return whole if whole == moment else whole + timedelta(minutes=1)


def _time_in_shift(day, time_filters: list[TimeFilter]) -> datetime | None:
    """Draw a shift, then a whole minute of that shift on the chosen local day.

    Use the same UTC spans for eligibility and sampling. A repeated hour can
    give a seconds-only window real minutes, and a spring gap can remove all
    of them. For overnight shifts draw the evening before the morning, as
    on a regular shift starting before midnight.
    """
    day_start, day_end = (
        timezone.make_aware(datetime.combine(value, time.min)).astimezone(UTC)
        for value in (day, day + timedelta(days=1))
    )
    choices = []
    for window in time_filters:
        dates = [day]
        if window.start_time > window.end_time:
            dates.append(day - timedelta(days=1))
        spans = []
        for shift_date in dates:
            start, end = (
                moment.astimezone(UTC) for moment in get_time_range(shift_date, window, time_filters=time_filters)
            )
            first = _ceil_minute(max(start, day_start))
            stop = _ceil_minute(min(end, day_end))
            if first < stop:
                spans.append((first, (stop - first) // timedelta(minutes=1)))
        if spans:
            choices.append(spans)
    if not choices:
        return None
    spans = random.choice(choices)
    index = random.randint(0, sum(count for _, count in spans) - 1)
    for first, count in spans:
        if index < count:
            return timezone.localtime(first + timedelta(minutes=index))
        index -= count
    raise AssertionError("Minute index outside the selected shift")


def _past_moment(day, time_filters: list[TimeFilter]) -> datetime:
    from core.seed.events import random_time_of_day

    if random.random() < SHIFT_WINDOW_SHARE and time_filters:
        moment = _time_in_shift(day, time_filters)
        if moment is not None:
            return moment
    hour, minute = random_time_of_day()
    return _local_datetime(day, hour, minute)


def _seed_day_moment(window_start: datetime, now: datetime) -> datetime:
    """A moment between the start of the running shift window (or day) and ``now``."""
    start = window_start.astimezone(UTC)
    minutes = int((now - start).total_seconds() // 60)
    return min(start + timedelta(minutes=random.randint(0, max(0, minutes))), now)


def seed_tally_events(
    facility,
    users: list[User],
    cfg: dict,
    *,
    package: str = "default",
    now: datetime | None = None,
) -> int:
    """Create the tally events of ``facility`` on top of its standard events.

    ``cfg["tally_ratio"]`` is the share of ``events_per_facility`` (profiles
    without the key create none). Returns the number of newly created events
    (0 when the facility already holds that many or has no eligible type).

    The draws come from the seed generator and are put back afterwards, so
    everything drawn before and after this step stays as it was.
    """
    from core.seed.events import weighted_days_ago

    ratio = cfg.get("tally_ratio") or 0
    if not ratio:
        return 0
    target = max(1, round(cfg["events_per_facility"] * ratio))
    to_create = target - Event.objects.filter(facility=facility, created_via=Event.CreatedVia.TALLY).count()
    if to_create <= 0:
        return 0

    doc_types = DocumentType.objects.filter(facility=facility, entity_type=DocumentType.EntityType.EVENT)
    eligibilities = [
        eligibility
        for eligibility in (evaluate_tally_eligibility(doc_type) for doc_type in doc_types)
        if eligibility.eligible
    ]
    eligibilities.sort(key=lambda eligibility: eligibility.document_type.slug)
    staff_users = [u for u in users if u.role in (User.Role.STAFF, User.Role.LEAD)] or users
    if not eligibilities or not staff_users:
        return 0

    now = now if now is not None else timezone.now()
    local_now = timezone.localtime(now)
    time_filters = list(TimeFilter.objects.for_facility(facility).filter(is_active=True).order_by("sort_order", "pk"))
    live_window_start = current_tally_context(facility, time_filters=time_filters, now=local_now).window_start
    weights_table = EVENT_TYPE_WEIGHTS.get(package, {})
    weights = [weights_table.get(e.document_type.slug, 5) for e in eligibilities]

    state = random.getstate()
    try:
        # Every eligible type once (sorted by slug), then weighted draws for the rest.
        chosen = eligibilities[:to_create]
        chosen += random.choices(eligibilities, weights=weights, k=to_create - len(chosen))
        random.shuffle(chosen)
        today_slots = set(random.sample(range(to_create), min(to_create, max(1, round(to_create * TODAY_SHARE)))))
        batch: list[Event] = []
        for idx, eligibility in enumerate(chosen):
            if idx in today_slots:
                occurred = _seed_day_moment(live_window_start, now)
            else:
                days_ago = max(1, weighted_days_ago(cfg["zeitraum_days"]))
                past_day = local_now.date() - timedelta(days=days_ago)
                occurred = min(_past_moment(past_day, time_filters), now)
            batch.append(
                Event(
                    facility=facility,
                    client=None,
                    document_type=eligibility.document_type,
                    occurred_at=occurred,
                    data_json=_data_json(eligibility),
                    search_text="",
                    is_anonymous=True,
                    created_by=staff_users[idx % len(staff_users)],
                    created_via=Event.CreatedVia.TALLY,
                )
            )
    finally:
        random.setstate(state)

    Event.objects.bulk_create(batch, batch_size=1000)
    return len(batch)
