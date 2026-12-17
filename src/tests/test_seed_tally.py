"""Tally (Strichliste) events in the bulk seed.

The seeded tally events must look exactly like the ones created through the
tally form: ``created_via=tally``, anonymous, no person, only on types that
``evaluate_tally_eligibility`` accepts, with ``data_json`` like the tally form
(NUMBER mode: every required number field; DIRECT mode: empty).
"""

import random
from datetime import UTC, date, datetime, time, timedelta
from io import StringIO
from unittest import mock
from urllib.parse import parse_qsl

import pytest
from django.core.management import call_command
from django.utils import timezone

from core.models import (
    Activity,
    Client,
    DocumentType,
    DocumentTypeField,
    Event,
    Facility,
    FieldTemplate,
    TimeFilter,
    User,
)
from core.seed.flush import flush_seed_data
from core.seed.scale import SCALE_CONFIG

pytest.importorskip("magic", reason="The seed command needs libmagic for its file uploads.")

from core.seed.activities import seed_activities  # noqa: E402
from core.seed.events import seed_events_bulk  # noqa: E402
from core.seed.tally import TODAY_SHARE, _past_moment, _time_in_shift, seed_tally_events  # noqa: E402
from core.services.events import build_tally_summary  # noqa: E402
from core.services.events.feed import get_time_range  # noqa: E402
from core.services.events.list_filters import (  # noqa: E402
    event_list_queryset,
    resolve_event_list_filters,
)
from core.services.events.tally import (  # noqa: E402
    TallyLiveContext,
    TallyMode,
    current_tally_context,
    evaluate_tally_eligibility,
)
from core.services.zeitstrom_filters import resolve_zeitstrom_state  # noqa: E402
from core.services.zeitstrom_kpis import build_zeitstrom_kpis  # noqa: E402

TALLY = Event.CreatedVia.TALLY


def _in_any_window(event, windows):
    moment = timezone.localtime(event.occurred_at)
    return any(window.covers_time(moment) for window in windows)


#: The medium seed runs one minute before the early shift starts (08:00 local, winter time), the
#: checks one minute after: the live window of the seed is not the live window of the checks.
SEED_NOW = datetime(2026, 11, 13, 6, 59, 30, tzinfo=UTC)
CHECK_NOW = SEED_NOW + timedelta(minutes=1)


def _clock(moment):
    return mock.patch("django.utils.timezone.now", return_value=moment)


@pytest.fixture(scope="class")
def _medium_seed(django_db_setup, django_db_blocker):
    """Seed medium at ``SEED_NOW``; yields the command output."""
    with django_db_blocker.unblock():
        call_command("flush", interactive=False, verbosity=0)
        out = StringIO()
        with _clock(SEED_NOW):
            call_command("seed", scale="medium", stdout=out)
        yield out.getvalue()
        call_command("flush", interactive=False, verbosity=0)


@pytest.mark.django_db
class TestMediumSeedTallyEvents:
    @pytest.fixture(autouse=True)
    def _check_clock(self):
        with _clock(CHECK_NOW):
            yield

    def test_output_names_standard_and_tally_events_separately(self, _medium_seed):
        volume = SCALE_CONFIG["medium"]["events_per_facility"]
        tally = Event.objects.filter(facility__name="Hauptstelle", created_via=TALLY).count()
        assert f"{volume} Events + {tally} Strichliste für Hauptstelle erstellt." in _medium_seed

    def test_every_facility_has_tally_events_in_addition_to_the_standard_volume(self, _medium_seed):
        facilities = list(Facility.objects.all())
        assert len(facilities) == SCALE_CONFIG["medium"]["facilities"]
        for facility in facilities:
            tally = Event.objects.filter(facility=facility, created_via=TALLY).count()
            standard = Event.objects.filter(facility=facility, created_via=Event.CreatedVia.STANDARD).count()
            assert tally > 0, facility.name
            assert standard == SCALE_CONFIG["medium"]["events_per_facility"], facility.name

    def test_tally_events_look_like_form_created_ones(self, _medium_seed):
        events = Event.objects.filter(created_via=TALLY)
        assert events.exists()
        assert not events.filter(is_anonymous=False).exists()
        assert not events.filter(client__isnull=False).exists()
        assert not events.filter(is_deleted=True).exists()

    def test_only_eligible_types_get_tally_events_and_each_eligible_type_gets_some(self, _medium_seed):
        seen_ineligible = 0
        for facility in Facility.objects.all():
            for doc_type in DocumentType.objects.filter(facility=facility, entity_type=DocumentType.EntityType.EVENT):
                eligibility = evaluate_tally_eligibility(doc_type)
                count = Event.objects.filter(document_type=doc_type, created_via=TALLY).count()
                if eligibility.eligible:
                    assert count > 0, (facility.name, doc_type.slug)
                else:
                    seen_ineligible += 1
                    assert count == 0, (facility.name, doc_type.slug, eligibility.reasons)
        assert seen_ineligible > 0, "counter-check would be vacuous without an ineligible type"

    def test_data_json_matches_the_tally_form_contract(self, _medium_seed):
        modes_seen = set()
        for event in Event.objects.filter(created_via=TALLY).select_related("document_type"):
            eligibility = evaluate_tally_eligibility(event.document_type)
            modes_seen.add(eligibility.mode)
            if eligibility.mode is TallyMode.DIRECT:
                assert event.data_json == {}
                continue
            required = {a.field_template.slug: a.field_template for a in eligibility.required_fields}
            assert set(event.data_json) == set(required)
            for slug, template in required.items():
                value = event.data_json[slug]
                assert isinstance(value, int) and not isinstance(value, bool)
                if template.min_value is not None:
                    assert value >= template.min_value
                if template.max_value is not None:
                    assert value <= template.max_value
        assert modes_seen == {TallyMode.DIRECT, TallyMode.NUMBER}

    def test_events_are_spread_over_the_period_and_present_on_the_seed_day(self, _medium_seed):
        today = timezone.localdate(SEED_NOW)
        for facility in Facility.objects.all():
            days = {
                timezone.localdate(moment)
                for moment in Event.objects.filter(facility=facility, created_via=TALLY).values_list(
                    "occurred_at", flat=True
                )
            }
            live_start = current_tally_context(facility, now=timezone.localtime(SEED_NOW)).window_start
            assert Event.objects.filter(
                facility=facility, created_via=TALLY, occurred_at__gte=live_start, occurred_at__lte=SEED_NOW
            ).exists(), facility.name
            assert min(days) < today - timedelta(days=90), facility.name
            assert len(days) > 10, facility.name
            assert max(days) <= today

    def test_zeitstrom_kpi_and_only_tally_filter_show_the_seeded_events(self, _medium_seed):
        seed_local = timezone.localtime(SEED_NOW)
        for facility in Facility.objects.all():
            viewer = User.objects.filter(facility=facility, role=User.Role.FACILITY_ADMIN).first()
            assert viewer is not None, facility.name
            state = resolve_zeitstrom_state({}, facility, today=seed_local.date(), now=seed_local)
            summary = build_tally_summary(facility, viewer, context=state.live_context)
            kpis = build_zeitstrom_kpis(facility, viewer, state, tally_summary=summary, today=seed_local.date())
            assert kpis["tally_total"] and kpis["tally_total"] > 0, facility.name
            params = dict(parse_qsl(kpis["tally_params"]))
            assert params["created_via"] == "tally"
            filters = resolve_event_list_filters(params, facility, viewer, today=seed_local.date())
            assert event_list_queryset(facility, viewer, filters).count() > 0, facility.name

    def test_kpi_of_a_past_seed_day(self, _medium_seed):
        facility = Facility.objects.get(name="Hauptstelle")
        viewer = User.objects.filter(facility=facility, role=User.Role.FACILITY_ADMIN).first()
        moment = (
            Event.objects.filter(facility=facility, created_via=TALLY, occurred_at__lt=SEED_NOW - timedelta(days=5))
            .order_by("-occurred_at")
            .values_list("occurred_at", flat=True)
            .first()
        )
        assert moment is not None
        day = timezone.localdate(moment)
        start, end = get_time_range(day, None)
        context = TallyLiveContext(None, day, start, end)
        summary = build_tally_summary(facility, viewer, context=context)
        assert summary["tally_total"] > 0


def _build_tally_setup(facility, staff_user):
    """A facility with tally-eligible and -ineligible event types and one shift."""
    time_filter = TimeFilter.objects.create(
        facility=facility, label="Window", start_time=time(10, 0), end_time=time(12, 0)
    )

    def number_field(name, **extra):
        return FieldTemplate.objects.create(
            facility=facility, name=name, field_type=FieldTemplate.FieldType.NUMBER, is_required=True, **extra
        )

    def attach(doc_type, *templates):
        for order, template in enumerate(templates):
            DocumentTypeField.objects.create(document_type=doc_type, field_template=template, sort_order=order)

    with_default = DocumentType.objects.create(facility=facility, name="Counted", tally_enabled=True)
    attach(
        with_default,
        number_field("Issued", default_value="4", min_value=1, max_value=9),
        number_field("Returned", min_value=0, max_value=5),
    )
    direct = DocumentType.objects.create(facility=facility, name="Direct", tally_enabled=True)
    not_opted_in = DocumentType.objects.create(facility=facility, name="Not opted in", tally_enabled=False)
    needs_person = DocumentType.objects.create(
        facility=facility, name="Needs person", tally_enabled=True, min_contact_stage="qualified"
    )
    text_required = DocumentType.objects.create(facility=facility, name="Text required", tally_enabled=True)
    attach(
        text_required,
        FieldTemplate.objects.create(
            facility=facility, name="Remark", field_type=FieldTemplate.FieldType.TEXT, is_required=True
        ),
    )
    clients = [Client.objects.create(facility=facility, pseudonym=f"P-{i}", created_by=staff_user) for i in range(3)]
    return {
        "facility": facility,
        "users": [staff_user],
        "clients": clients,
        "time_filter": time_filter,
        "with_default": with_default,
        "direct": direct,
        "ineligible": [not_opted_in, needs_person, text_required],
    }


@pytest.fixture
def tally_setup(facility, staff_user):
    return _build_tally_setup(facility, staff_user)


CFG = {"events_per_facility": 60, "zeitraum_days": 120, "tally_ratio": 0.5}


def _run(setup, cfg=None, now=None):
    return seed_events_bulk(setup["facility"], setup["users"], setup["clients"], cfg or CFG, now=now or timezone.now())


@pytest.mark.django_db
class TestSeedEventsBulkTally:
    @pytest.fixture(autouse=True)
    def _fixed_random_seed(self):
        import random

        random.seed(1234)

    def test_a_ban_type_gets_no_tally_event(self, tally_setup):
        ban = DocumentType.objects.create(
            facility=tally_setup["facility"],
            name="Ban in tally seed",
            tally_enabled=True,
            system_type=DocumentType.SystemType.BAN,
            min_contact_stage="identified",
        )

        _run(tally_setup)

        assert not Event.objects.filter(document_type=ban, created_via=TALLY).exists()
        assert not Event.objects.filter(document_type=ban, client__isnull=True).exists()

    def test_ratio_is_additional_and_only_eligible_types_are_used(self, tally_setup):
        created = _run(tally_setup)
        facility = tally_setup["facility"]
        tally = Event.objects.filter(facility=facility, created_via=TALLY)
        standard = Event.objects.filter(facility=facility, created_via=Event.CreatedVia.STANDARD)
        assert standard.count() == CFG["events_per_facility"]
        assert tally.count() == 30
        assert created == 90
        assert set(tally.values_list("document_type_id", flat=True)) == {
            tally_setup["with_default"].pk,
            tally_setup["direct"].pk,
        }
        assert not tally.filter(is_anonymous=False).exists()
        assert not tally.filter(client__isnull=False).exists()

    def test_missing_ratio_key_creates_no_tally_events(self, tally_setup):
        _run(tally_setup, {"events_per_facility": 60, "zeitraum_days": 120})
        assert not Event.objects.filter(created_via=TALLY).exists()

    def test_number_values_use_the_default_and_deviate_within_the_bounds(self, tally_setup):
        _run(tally_setup)
        values = list(
            Event.objects.filter(created_via=TALLY, document_type=tally_setup["with_default"]).values_list(
                "data_json", flat=True
            )
        )
        assert values
        issued = [data["issued"] for data in values]
        returned = [data["returned"] for data in values]
        assert 4 in issued, "the configured default is used"
        assert len(set(issued)) > 1, "values deviate from the default"
        assert all(1 <= value <= 9 for value in issued)
        assert all(0 <= value <= 5 for value in returned)
        assert len(set(returned)) > 1
        direct = Event.objects.filter(created_via=TALLY, document_type=tally_setup["direct"])
        assert direct.exists()
        assert all(data == {} for data in direct.values_list("data_json", flat=True))

    def test_times_cluster_in_the_active_shift_windows(self, tally_setup):
        now = timezone.now()
        _run(tally_setup, now=now)
        windows = [tally_setup["time_filter"]]
        # The events of the seed day follow the running window (or the day so far), not the shift.
        older = [
            e
            for e in Event.objects.filter(created_via=TALLY)
            if timezone.localdate(e.occurred_at) != timezone.localdate(now)
        ]
        assert len(older) >= 20
        inside = sum(_in_any_window(event, windows) for event in older)
        assert inside / len(older) >= 0.65

    def test_events_exist_on_the_seed_day_inside_the_running_window(self, tally_setup):
        now = timezone.now()
        _run(tally_setup, now=now)
        facility = tally_setup["facility"]
        today = timezone.localdate(now)
        todays = [e for e in Event.objects.filter(created_via=TALLY) if timezone.localdate(e.occurred_at) == today]
        assert todays
        assert all(e.occurred_at <= now for e in todays)
        context = current_tally_context(facility, now=timezone.localtime(now))
        viewer = User.objects.filter(facility=facility).first()
        summary = build_tally_summary(facility, viewer, context=context)
        assert summary["tally_total"] > 0

    def test_same_random_seed_gives_the_same_tally_events(self, tally_setup):
        import random

        now = timezone.now()
        facility = tally_setup["facility"]

        def snapshot():
            return sorted(
                (e.document_type.slug, e.occurred_at, str(sorted(e.data_json.items())))
                for e in Event.objects.filter(facility=facility, created_via=TALLY).select_related("document_type")
            )

        random.seed(7)
        _run(tally_setup, now=now)
        first = snapshot()
        Event.objects.filter(facility=facility).delete()
        random.seed(7)
        _run(tally_setup, now=now)
        assert snapshot() == first

    def test_standard_events_and_random_stream_are_unchanged_by_the_ratio(self, tally_setup):
        import random

        now = timezone.now()
        facility = tally_setup["facility"]

        def standard_events():
            return sorted(
                (e.document_type.slug, e.occurred_at, str(sorted(e.data_json.items())))
                for e in Event.objects.filter(facility=facility, created_via=Event.CreatedVia.STANDARD).select_related(
                    "document_type"
                )
            )

        random.seed(11)
        _run(tally_setup, {**CFG, "tally_ratio": 0}, now=now)
        without = standard_events()
        stream_without = random.random()
        Event.objects.filter(facility=facility).delete()
        random.seed(11)
        _run(tally_setup, now=now)
        assert standard_events() == without
        assert random.random() == stream_without

    def test_rerun_adds_nothing_and_flush_removes_the_tally_events(self, tally_setup):
        _run(tally_setup)
        before = Event.objects.count()
        assert _run(tally_setup) == 0
        assert Event.objects.count() == before
        assert Event.objects.filter(created_via=TALLY).exists()
        flush_seed_data()
        assert not Event.objects.filter(created_via=TALLY).exists()
        assert Event.objects.count() == 0

    def test_no_eligible_type_means_no_tally_events(self, tally_setup):
        for doc_type in (tally_setup["with_default"], tally_setup["direct"]):
            doc_type.tally_enabled = False
            doc_type.save()
        _run(tally_setup)
        assert not Event.objects.filter(created_via=TALLY).exists()
        assert Event.objects.exists()


@pytest.mark.django_db
def test_downstream_seed_steps_are_unchanged_by_the_tally_ratio(organization):
    """Amounts and random-dependent results of the steps after the events do not depend on the ratio.

    Two facilities are seeded in a row (events, then activities), once without and once with tally
    events. The second facility draws from the stream the first one leaves behind, so any extra draw
    in the first facility shows up in the second one and in the final stream position.
    """
    now = timezone.now()

    def run(ratio, label):
        random.seed(99)
        result = []
        for index in range(2):
            facility = Facility.objects.create(organization=organization, name=f"{label} {index}")
            user = User.objects.create_user(username=f"{label}{index}", role=User.Role.STAFF, facility=facility)
            setup = _build_tally_setup(facility, user)
            cfg = {**CFG, "tally_ratio": ratio}
            with _clock(now):
                seed_events_bulk(facility, setup["users"], setup["clients"], cfg, now=now)
                created = seed_activities(facility, setup["users"], cfg)
            standard = Event.objects.filter(facility=facility, created_via=Event.CreatedVia.STANDARD)
            result.append(
                (
                    created,
                    Activity.objects.filter(facility=facility).count(),
                    sorted(
                        (e.document_type.slug, e.occurred_at, str(sorted(e.data_json.items())))
                        for e in standard.select_related("document_type")
                    ),
                    sorted(Activity.objects.filter(facility=facility).values_list("occurred_at", flat=True)),
                )
            )
        return result, random.random()

    without, stream_without = run(0, "plain")
    with_tally, stream_with = run(0.5, "tally")
    assert with_tally == without
    assert stream_with == stream_without
    assert not Activity.objects.filter(
        target_id__in=Event.objects.filter(created_via=TALLY).values_list("pk", flat=True)
    ).exists()


@pytest.mark.parametrize(
    ("start", "end", "last"),
    [(time(8), time(16), time(15, 59)), (time(16), time(22), time(21, 59)), (time(22), time(8), time(7, 59))],
    ids=["morning", "late", "night"],
)
@pytest.mark.parametrize("edge", ["first", "last"])
def test_time_in_shift_stops_before_the_end_minute(start, end, last, edge):
    shift = TimeFilter(start_time=start, end_time=end)
    pick = min if edge == "first" else max
    with mock.patch("core.seed.tally.random.randint", side_effect=pick):
        moment = _time_in_shift(date(2026, 6, 22), [shift])
    assert timezone.localtime(moment).time() == (start if edge == "first" else last)


@pytest.mark.parametrize(
    ("start", "end", "first", "last"),
    [
        (time(9, 0, 10), time(9, 2), time(9, 1), time(9, 1)),
        (time(23, 59, 30), time(0, 0, 30), time(0), time(0)),
        (time(9, 0, 50), time(9, 0, 10), time(9, 1), time(9)),
    ],
    ids=["seconds", "seconds-midnight", "seconds-whole-day"],
)
@pytest.mark.parametrize("edge", ["first", "last"])
def test_time_in_shift_draws_whole_minutes_inside_a_window_with_seconds(start, end, first, last, edge):
    shift = TimeFilter(start_time=start, end_time=end)
    pick = min if edge == "first" else max
    with mock.patch("core.seed.tally.random.randint", side_effect=pick):
        moment = timezone.localtime(_time_in_shift(date(2026, 6, 22), [shift]))
    assert moment.time() == (first if edge == "first" else last)
    assert shift.covers_time(moment)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("start", "end"),
    [(time(9), time(9)), (time(9, 0, 10), time(9, 0, 50)), (time(9, 0, 10), time(9, 1)), (time(23, 59, 30), time(0))],
    ids=["equal", "seconds", "seconds-to-next-minute", "seconds-to-midnight"],
)
@pytest.mark.parametrize("with_regular_shift", [False, True], ids=["only-empty", "empty-and-regular"])
def test_empty_shift_interval_is_not_used_for_past_events(tally_setup, with_regular_shift, start, end):
    """Older rows can hold windows without a whole minute inside; such a window contains no moment to draw."""
    facility = tally_setup["facility"]
    TimeFilter.objects.filter(facility=facility).update(start_time=start, end_time=end)
    regular = None
    if with_regular_shift:
        regular = TimeFilter.objects.create(facility=facility, label="Regular", start_time=time(10), end_time=time(12))
    now = datetime(2026, 6, 22, 12, tzinfo=UTC)

    random.seed(1234)
    with _clock(now), mock.patch("core.seed.tally.SHIFT_WINDOW_SHARE", 1.0):
        _run(tally_setup, now=now)

    events = list(Event.objects.filter(facility=facility, created_via=TALLY))
    assert len(events) == round(CFG["events_per_facility"] * CFG["tally_ratio"])
    past = [e for e in events if timezone.localtime(e.occurred_at).date() < timezone.localtime(now).date()]
    assert past
    if regular is not None:
        assert all(regular.covers_time(timezone.localtime(e.occurred_at)) for e in past)


AUTUMN_CHANGE_DAY = date(2026, 10, 25)
SPRING_CHANGE_DAY = date(2026, 3, 29)


def _stored_past_moments(setup, day):
    """Choose the last eligible shift and read the past events back in UTC."""
    now = datetime.combine(day + timedelta(days=1), time(10), UTC)
    random.seed(1234)
    with (
        _clock(now),
        mock.patch("core.seed.tally.SHIFT_WINDOW_SHARE", 1.0),
        mock.patch("core.seed.tally.random.choice", side_effect=lambda options: options[-1]),
        mock.patch("core.seed.events.weighted_days_ago", return_value=1),
        mock.patch("core.seed.events.random_time_of_day", return_value=(18, 34)),
    ):
        count = seed_tally_events(setup["facility"], setup["users"], CFG, now=now)
    stored = Event.objects.filter(facility=setup["facility"], created_via=TALLY)
    past = [event.occurred_at for event in stored if timezone.localtime(event.occurred_at).date() == day]
    assert len(past) == count - round(count * TODAY_SHARE) > 0
    return past


@pytest.mark.django_db
@pytest.mark.parametrize("second", [0, 10])
def test_past_tally_after_autumn_night_shift_starts_at_second_occurrence(tally_setup, second):
    facility = tally_setup["facility"]
    boundary = time(2, 45, second)
    TimeFilter.objects.filter(facility=facility).update(start_time=time(20), end_time=boundary, sort_order=1)
    morning = TimeFilter.objects.create(
        facility=facility, label="Morning", start_time=boundary, end_time=time(9), sort_order=2
    )
    start, end = get_time_range(AUTUMN_CHANGE_DAY, morning)
    assert start.astimezone(UTC) == datetime(2026, 10, 25, 1, 45, second, tzinfo=UTC)
    assert end.astimezone(UTC) == datetime(2026, 10, 25, 8, tzinfo=UTC)

    with mock.patch("core.seed.tally.random.randint", side_effect=min):
        past = _stored_past_moments(tally_setup, AUTUMN_CHANGE_DAY)
    assert set(past) == {datetime(2026, 10, 25, 1, 46 if second else 45, tzinfo=UTC)}


def _all_moments(day, windows):
    """Walk every random index of the last eligible window in draw order."""
    with (
        mock.patch("core.seed.tally.random.choice", side_effect=lambda options: options[-1]),
        mock.patch("core.seed.tally.random.randint", return_value=0) as draw,
    ):
        if _time_in_shift(day, windows) is None:
            draw.assert_not_called()
            return []
        low, high = draw.call_args.args
        assert low == 0
        draw.side_effect = range(high + 1)
        return [_time_in_shift(day, windows).astimezone(UTC) for _ in range(high + 1)]


def _minutes(start, count):
    return [start + timedelta(minutes=offset) for offset in range(count)]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("day", "start", "end", "utc_start", "utc_end", "first", "count"),
    [
        (SPRING_CHANGE_DAY, time(1, 59, 30), time(3), time(0, 59, 30), time(1), None, 0),
        (SPRING_CHANGE_DAY, time(1, 30), time(3, 30), time(0, 30), time(1, 30), time(0, 30), 60),
        (AUTUMN_CHANGE_DAY, time(2, 15, 10), time(2, 15, 50), time(0, 15, 10), time(1, 15, 50), time(0, 16), 60),
        (date(2026, 6, 22), time(9, 0, 10), time(9, 0, 50), time(7, 0, 10), time(7, 0, 50), None, 0),
    ],
)
def test_past_tally_draws_real_minutes_or_uses_opening_hours(
    tally_setup, day, start, end, utc_start, utc_end, first, count
):
    window = tally_setup["time_filter"]
    window.start_time, window.end_time = start, end
    window.save()
    lower, upper = (bound.astimezone(UTC) for bound in get_time_range(day, window))
    assert lower == datetime.combine(day, utc_start, UTC)
    assert upper == datetime.combine(day, utc_end, UTC)
    candidates = _all_moments(day, [window])
    past = _stored_past_moments(tally_setup, day)
    if first is None:
        assert upper - lower < timedelta(minutes=1)
        assert not candidates
        assert {timezone.localtime(moment).time() for moment in past} == {time(18, 34)}
    else:
        assert candidates == _minutes(datetime.combine(day, first, UTC), count)
        assert lower <= candidates[0] <= candidates[-1] < upper
        assert set(past) <= set(candidates)


@pytest.mark.django_db
def test_autumn_change_day_draws_inside_a_shift_in_the_repeated_hour(tally_setup):
    facility = tally_setup["facility"]
    first = tally_setup["time_filter"]
    first.start_time, first.end_time, first.sort_order = time(1), time(2, 15), 1
    first.save()
    second = TimeFilter.objects.create(
        facility=facility, label="Second", start_time=time(2, 15), end_time=time(2, 45), sort_order=2
    )
    start, end = get_time_range(AUTUMN_CHANGE_DAY, second)
    assert start.astimezone(UTC) == datetime(2026, 10, 25, 1, 15, tzinfo=UTC)
    assert end.astimezone(UTC) == datetime(2026, 10, 25, 1, 45, tzinfo=UTC)
    assert _all_moments(AUTUMN_CHANGE_DAY, [first]) == _minutes(datetime(2026, 10, 24, 23, tzinfo=UTC), 135)
    candidates = _all_moments(AUTUMN_CHANGE_DAY, [first, second])
    assert candidates == _minutes(start.astimezone(UTC), 30)
    assert set(_stored_past_moments(tally_setup, AUTUMN_CHANGE_DAY)) <= set(candidates)


@pytest.mark.django_db
def test_spring_change_day_draws_only_from_windows_that_hold_time_that_day(tally_setup):
    day_shift = tally_setup["time_filter"]
    day_shift.sort_order = 1
    day_shift.save()
    skipped = TimeFilter.objects.create(
        facility=tally_setup["facility"], label="Bridge", start_time=time(2, 45), end_time=time(3, 15), sort_order=2
    )
    start, end = get_time_range(SPRING_CHANGE_DAY, skipped)
    assert start.astimezone(UTC) == datetime(2026, 3, 29, 1, 45, tzinfo=UTC)
    assert end.astimezone(UTC) == datetime(2026, 3, 29, 1, 15, tzinfo=UTC)
    assert not _all_moments(SPRING_CHANGE_DAY, [skipped])
    lower, upper = get_time_range(SPRING_CHANGE_DAY, day_shift)
    assert all(lower <= moment < upper for moment in _stored_past_moments(tally_setup, SPRING_CHANGE_DAY))


@pytest.mark.parametrize("second", [0, 10])
def test_autumn_night_shift_includes_both_hours_until_the_shared_boundary(second):
    night = TimeFilter(pk=1, start_time=time(20), end_time=time(2, 45, second))
    morning = TimeFilter(pk=2, start_time=night.end_time, end_time=time(9))
    evening = _minutes(datetime(2026, 10, 25, 19, tzinfo=UTC), 240)
    early = _minutes(datetime(2026, 10, 24, 22, tzinfo=UTC), 226 if second else 225)
    assert _all_moments(AUTUMN_CHANGE_DAY, [morning, night]) == evening + early
    first = datetime(2026, 10, 25, 1, 46 if second else 45, tzinfo=UTC)
    assert _all_moments(AUTUMN_CHANGE_DAY, [night, morning]) == _minutes(first, 374 if second else 375)


@pytest.mark.parametrize("day", [date(2026, 6, 22), date(2026, 12, 1)])
def test_regular_days_preserve_the_seeded_draw_order(day):
    windows = [
        TimeFilter(start_time=time(9, 0, 10), end_time=time(17, 0, 10)),
        TimeFilter(start_time=time(20), end_time=time(2, 45, 10)),
    ]
    random.seed(1234)
    expected = [
        "12:00",
        "14:44",
        "15:33",
        "09:16",
        "08:50",
        "21:16",
        "16:13",
        "22:07",
        "20:35",
        "13:24",
        "00:44",
        "00:06",
    ]
    assert [_past_moment(day, windows) for _ in expected] == [
        timezone.make_aware(datetime.combine(day, time.fromisoformat(value))) for value in expected
    ]
