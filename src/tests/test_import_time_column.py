"""The import takes the time of day from a column of its own (#3353).

The own event list (CSV) writes date and time into two columns. The target
"Uhrzeit" joins them again, the own headers are preselected, and the dry run
says so when every row would end up at midnight.
"""

import csv
import io
import re
from datetime import UTC, date, datetime, timedelta

import pytest
from django.conf import settings as django_settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone, translation

from core.models import Event, ImportJob
from core.services import import_engine
from core.services.system import export_events_csv

pytestmark = pytest.mark.django_db

WINTER_DAY = datetime(2026, 12, 1, 13, 30, tzinfo=UTC)  # 14:30
FIRST = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # 02:30 summer time
SECOND = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)  # 02:30 winter time
MIDNIGHT = datetime(2026, 11, 30, 23, 0, tzinfo=UTC)  # 1 December, 00:00

MAPPING = {"Tag": "occurred_at", "Zeit": "occurred_time", "Wer": "client_pseudonym"}


@pytest.fixture
def make_job(facility, admin_user, doc_type_contact, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)

    def _make(content, target_type=ImportJob.TargetType.EVENT):
        return import_engine.store_import_upload(
            facility,
            admin_user,
            SimpleUploadedFile("contacts.csv", content.encode()),
            target_type=target_type,
            document_type=doc_type_contact if target_type == ImportJob.TargetType.EVENT else None,
        )

    return _make


@pytest.fixture
def event_file(client_identified):
    """A file with one line per (date, time) pair."""

    def _content(*pairs, header=("Tag", "Zeit", "Wer")):
        output = io.StringIO()
        writer = csv.writer(output, delimiter=";")
        writer.writerow(header)
        writer.writerows([*pair, client_identified.pseudonym] for pair in pairs)
        return output.getvalue()

    return _content


@pytest.fixture
def run(make_job, event_file, admin_user):
    """Import the pairs and return the result with the stored instants."""

    def _run(*pairs):
        job = make_job(event_file(*pairs))
        import_engine.apply_mapping(job, MAPPING)
        result = import_engine.run_import(job, admin_user, commit=True)
        stored = Event.objects.order_by("occurred_at").values_list("occurred_at", flat=True)
        return result, [moment.astimezone(UTC) for moment in stored]

    return _run


def _errors(result):
    return [(error["row"], error["column"], error["code"]) for error in result["errors"]]


# The two columns become one instant.


@pytest.mark.parametrize("day", ["01.12.2026", "2026-12-01"])
@pytest.mark.parametrize(
    ("clock", "expected"),
    [
        ("14:30", WINTER_DAY),
        ("14:30:15", WINTER_DAY + timedelta(seconds=15)),
        ("00:00", MIDNIGHT),
        ("23:59", datetime(2026, 12, 1, 22, 59, tzinfo=UTC)),
        # An empty cell means midnight, as a date alone does.
        ("", MIDNIGHT),
        ("  ", MIDNIGHT),
    ],
)
def test_time_joins_the_date(run, day, clock, expected):
    result, stored = run((day, clock))

    assert result["errors"] == []
    assert stored == [expected]


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize(
    ("clock", "expected"),
    [
        ("02:30 Sommerzeit", FIRST),
        ("02:30 Winterzeit", SECOND),
        ("02:30 daylight-saving time", FIRST),
        ("02:30 (standard time)", SECOND),
        ("02:30:15 Winterzeit", SECOND + timedelta(seconds=15)),
        ("01:59", datetime(2026, 10, 24, 23, 59, tzinfo=UTC)),
        ("03:00", datetime(2026, 10, 25, 2, 0, tzinfo=UTC)),
    ],
)
def test_repeated_hour_is_read_with_its_marker(run, language, clock, expected):
    with translation.override(language):
        result, stored = run(("25.10.2026", clock))

    assert result["errors"] == []
    assert stored == [expected]


@pytest.mark.parametrize(
    ("day", "clock", "code"),
    [
        ("25.10.2026", "02:30", "dst_ambiguous"),
        ("25.10.2026", "03:00 Winterzeit", "invalid_time"),
        ("25.10.2026", "02:30 Sommer", "dst_ambiguous"),
        ("25.10.2026", "02:30 [Winterzeit]", "dst_ambiguous"),
        ("25.10.2026", "02:30Winter", "dst_ambiguous"),
        ("25.10.2026", "03:00 Winter", "invalid_time"),
        ("29.03.2026", "02:30", "dst_nonexistent"),
        ("29.03.2026", "02:30 Sommerzeit", "dst_nonexistent"),
        ("01.12.2026", "14:30 Winterzeit", "invalid_time"),
        ("01.12.2026", "Winterzeit", "invalid_time"),
        ("01.12.2026", "24:00", "invalid_time"),
        ("01.12.2026", "14:60", "invalid_time"),
        ("01.12.2026", "14", "invalid_time"),
        ("01.12.2026", "1430", "invalid_time"),
        ("01.12.2026", "14.30", "invalid_time"),
        ("01.12.2026", "14:30 Uhr", "invalid_time"),
        ("01.12.2026", "T14:30", "invalid_time"),
        ("01.12.2026", "14:30+01:00", "invalid_time"),
        ("01.12.2026", "14:30:15.5", "invalid_time"),
        ("01.12.2026", "02.12.2026 14:30", "invalid_time"),
        ("01.12.2026", "synthetic-4711", "invalid_time"),
    ],
)
def test_other_times_are_row_errors_without_the_value(run, day, clock, code):
    result, stored = run(("01.12.2026", "09:00"), (day, clock))

    assert _errors(result) == [(3, "Zeit", code)]
    assert clock not in result["errors"][0]["message"]
    assert stored == []


def test_times_next_to_the_skipped_hour_stay_valid(run):
    result, stored = run(("29.03.2026", "01:59"), ("29.03.2026", "03:00"))

    assert result["errors"] == []
    assert stored == [datetime(2026, 3, 29, 0, 59, tzinfo=UTC), datetime(2026, 3, 29, 1, 0, tzinfo=UTC)]


def test_error_in_the_date_names_the_date_column(run):
    result, _stored = run(("31.02.2026", "14:30"), ("", "14:30"))

    assert _errors(result) == [(2, "Tag", "invalid_datetime"), (3, "Tag", "required_missing")]


# The date column already holds a time.


@pytest.mark.parametrize(
    ("moment", "clock", "expected"),
    [
        ("01.12.2026 14:30", "14:30", WINTER_DAY),
        ("01.12.2026 14:30", "14:30:00", WINTER_DAY),
        ("01.12.2026 14:30", "", WINTER_DAY),
        ("2026-12-01T13:30Z", "14:30", WINTER_DAY),
        # The local day counts, not the one written with the offset.
        ("2026-11-30T23:30Z", "00:30", datetime(2026, 11, 30, 23, 30, tzinfo=UTC)),
        ("25.10.2026 02:30 Winterzeit", "02:30 Winterzeit", SECOND),
        ("2026-10-25T02:30+02:00", "02:30 Sommerzeit", FIRST),
    ],
)
def test_same_time_in_both_columns_is_accepted(run, moment, clock, expected):
    result, stored = run((moment, clock))

    assert result["errors"] == []
    assert stored == [expected]


@pytest.mark.parametrize(
    ("moment", "clock"),
    [
        ("01.12.2026 14:30", "15:30"),
        ("01.12.2026 14:30:15", "14:30"),
        ("01.12.2026 00:00", "14:30"),
        ("2026-12-01T14:30Z", "14:30"),
        ("25.10.2026 02:30 Sommerzeit", "02:30 Winterzeit"),
        ("2026-10-25T02:30+01:00", "02:30 Sommerzeit"),
    ],
)
def test_two_different_times_are_a_row_error(run, moment, clock):
    result, stored = run((moment, clock))

    assert _errors(result) == [(2, "Zeit", "time_conflict")]
    assert moment not in result["errors"][0]["message"]
    assert clock not in result["errors"][0]["message"]
    assert stored == []


# The mapping.


def test_time_is_an_optional_target_of_events_only(make_job):
    events = {target.key: target for target in import_engine.available_targets(make_job("a;b\n1;2\n"))}
    people = import_engine.available_targets(make_job("a;b\n1;2\n", target_type=ImportJob.TargetType.CLIENT))

    assert list(events)[:3] == ["occurred_at", "occurred_time", "client_pseudonym"]
    assert (events["occurred_time"].label, events["occurred_time"].required) == ("Uhrzeit", False)
    assert "occurred_time" not in [target.key for target in people]


def test_time_without_a_date_column_is_refused(make_job, event_file):
    job = make_job(event_file(("01.12.2026", "14:30")))

    with pytest.raises(ValidationError, match="Diese Pflichtfelder brauchen eine Spalte: Zeitpunkt"):
        import_engine.apply_mapping(job, {"Zeit": "occurred_time", "Wer": "client_pseudonym"})

    job.refresh_from_db()
    assert job.status == ImportJob.Status.UPLOADED


def _preselected(client, job):
    """Column name -> selected target, as the mapping page shows it."""
    html = client.get(reverse("core:import_mapping", kwargs={"pk": job.pk})).content.decode()
    chosen = {}
    for index, select in re.findall(r'<select name="column-(\d+)".*?>(.*?)</select>', html, re.DOTALL):
        selected = re.search(r'<option value="([^"]+)" selected>', select)
        chosen[int(index)] = selected[1] if selected else ""
    header = import_engine.parse_preview(job)["columns"]
    assert len(chosen) == len(header)
    return {header[index]: target for index, target in chosen.items()}


@pytest.mark.parametrize("language", [code for code, _name in django_settings.LANGUAGES])
@pytest.mark.parametrize(
    ("day", "moments"),
    [
        pytest.param(date(2026, 12, 1), [MIDNIGHT, WINTER_DAY], id="usual-day"),
        pytest.param(
            date(2026, 10, 25), [FIRST - timedelta(hours=1), FIRST, SECOND, SECOND + timedelta(hours=1)], id="autumn"
        ),
        pytest.param(
            date(2026, 3, 29),
            [datetime(2026, 3, 29, 0, 59, tzinfo=UTC), datetime(2026, 3, 29, 1, 0, tzinfo=UTC)],
            id="spring",
        ),
    ],
)
def test_own_event_list_returns_to_the_same_instants(
    client, facility, admin_user, doc_type_contact, client_identified, make_job, language, day, moments
):
    """Export, upload, take the page as it opens, import."""
    for moment in moments:
        Event.objects.create(
            facility=facility, document_type=doc_type_contact, client=client_identified, occurred_at=moment
        )
    known = set(Event.objects.values_list("pk", flat=True))
    with translation.override(language):
        content = "".join(export_events_csv(facility, day, day, user=admin_user))
    job = make_job(content)
    client.force_login(admin_user)

    chosen = _preselected(client, job)
    header = list(chosen)
    assert [chosen[column] for column in header[:4]] == ["occurred_at", "occurred_time", "", "client_pseudonym"]
    assert not any(chosen[column] for column in header[4:])
    response = client.post(
        reverse("core:import_mapping", kwargs={"pk": job.pk}),
        {f"column-{index}": chosen[column] for index, column in enumerate(header)},
    )
    assert response.status_code == 302
    job.refresh_from_db()
    assert job.result_json == {
        "summary": {"rows": len(moments), "created": len(moments), "errors": 0, "committed": False},
        "errors": [],
    }
    import_engine.commit_import(job, admin_user)

    created = Event.objects.exclude(pk__in=known).order_by("occurred_at")
    assert [event.occurred_at.astimezone(UTC) for event in created] == moments


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        # Reordered by a spreadsheet, without the information line.
        ("Person;Uhrzeit;Datum", ["client_pseudonym", "occurred_time", "occurred_at"]),
        ("Date;Time;Person", ["occurred_at", "occurred_time", "client_pseudonym"]),
        # Field templates may bear the names of the other language.
        ("Date;Time;Person;Datum;Uhrzeit", ["occurred_at", "occurred_time", "client_pseudonym", "", ""]),
        ("Datum;Uhrzeit;Person;Date;Time", ["occurred_at", "occurred_time", "client_pseudonym", "", ""]),
        # Not the headers of the own list.
        ("Datum;Person", ["", ""]),
        ("Datum;Time;Person", ["", "", ""]),
        ("datum;uhrzeit;person", ["", "", ""]),
        ("Zeitpunkt;Pseudonym", ["", ""]),
    ],
)
def test_only_the_own_headers_are_preselected(client, admin_user, make_job, header, expected):
    client.force_login(admin_user)
    job = make_job(f"{header}\n{';'.join('x' for _column in expected)}\n")

    assert list(_preselected(client, job).values()) == expected


def test_people_import_preselects_nothing(client, admin_user, make_job):
    client.force_login(admin_user)
    job = make_job("Datum;Uhrzeit;Person\na;b;c\n", target_type=ImportJob.TargetType.CLIENT)

    assert set(_preselected(client, job).values()) == {""}


def test_own_choice_replaces_the_preselection(client, admin_user, make_job, event_file):
    """A saved or refused choice is shown as it was made."""
    client.force_login(admin_user)
    job = make_job(event_file(("01.12.2026", "14:30"), header=("Datum", "Uhrzeit", "Person")))
    url = reverse("core:import_mapping", kwargs={"pk": job.pk})

    refused = client.post(url, {"column-1": "occurred_time"})
    assert refused.status_code == 400
    assert re.findall(r'<option value="([^"]+)" selected>', refused.content.decode()) == ["occurred_time"]

    client.post(url, {"column-0": "occurred_at", "column-2": "client_pseudonym"})
    assert _preselected(client, job) == {"Datum": "occurred_at", "Uhrzeit": "", "Person": "client_pseudonym"}


# The hint of the dry run.


@pytest.mark.parametrize(
    ("pairs", "midnight_rows"),
    [
        pytest.param([("01.12.2026", ""), ("02.12.2026", "")], 2, id="empty-cells"),
        pytest.param([("01.12.2026", "00:00"), ("02.12.2026 00:00", ""), ("2026-12-02T23:00Z", "")], 3, id="spelled"),
        pytest.param([("01.12.2026", "")], None, id="single-row"),
        pytest.param([("01.12.2026", ""), ("02.12.2026", "00:01")], None, id="one-later"),
        pytest.param([("01.12.2026", ""), ("02.12.2026", "00:00:01")], None, id="one-second-later"),
        pytest.param([("01.12.2026", ""), ("02.12.2026", "x")], None, id="one-unreadable"),
    ],
)
def test_dry_run_counts_rows_only_if_all_are_at_midnight(make_job, event_file, admin_user, pairs, midnight_rows):
    job = make_job(event_file(*pairs))

    result = import_engine.probe_import(job, admin_user, MAPPING)

    assert result.get("midnight_rows") == midnight_rows
    job.refresh_from_db()
    assert job.result_json == result


def test_rows_with_another_error_still_count(make_job, admin_user):
    job = make_job("Tag;Zeit;Wer\n01.12.2026;;Unknown-1\n02.12.2026;;Unknown-2\n")

    result = import_engine.probe_import(job, admin_user, MAPPING)

    assert result["midnight_rows"] == 2
    assert [code for _row, _column, code in _errors(result)] == ["unknown_client", "unknown_client"]


def test_people_import_has_no_hint(make_job, admin_user):
    job = make_job("Wer\nP-1\nP-2\n", target_type=ImportJob.TargetType.CLIENT)

    result = import_engine.probe_import(job, admin_user, {"Wer": "pseudonym"})

    assert result["summary"]["created"] == 2
    assert "midnight_rows" not in result


@pytest.mark.parametrize(
    ("language", "text"),
    [
        ("de", "Alle 2 Datenzeilen liegen auf 00:00 Uhr."),
        ("en", "All 2 data rows are at 00:00."),
    ],
)
def test_preview_shows_the_hint_and_still_offers_the_import(
    client, admin_user, make_job, event_file, client_identified, language, text
):
    admin_user.preferred_language = language
    admin_user.save()
    client.force_login(admin_user)
    job = make_job(event_file(("01.12.2026", ""), ("02.12.2026", ""), header=("Datum", "Uhrzeit", "Person")))
    mapping = {"column-0": "occurred_at", "column-2": "client_pseudonym"}

    url = reverse("core:import_mapping", kwargs={"pk": job.pk})
    page = client.post(url, mapping, follow=True).content.decode()

    assert 'data-testid="import-midnight-hint"' in page
    assert text in page
    assert ("„Uhrzeit“" if language == "de" else "“Time”") in page
    assert 'data-testid="import-commit-submit"' in page
    assert client_identified.pseudonym not in page
    import_engine.commit_import(ImportJob.objects.get(pk=job.pk), admin_user)
    assert Event.objects.count() == 2


def test_preview_without_the_case_shows_no_hint(client, admin_user, make_job, event_file):
    client.force_login(admin_user)
    job = make_job(event_file(("01.12.2026", "14:30"), ("02.12.2026", "")))
    import_engine.probe_import(job, admin_user, MAPPING)

    page = client.get(reverse("core:import_preview", kwargs={"pk": job.pk})).content.decode()

    assert "import-midnight-hint" not in page


def test_midnight_is_the_one_of_the_active_zone(make_job, event_file, admin_user):
    pairs = [("2026-12-01T00:00+09:00", ""), ("2026-12-02T00:00+09:00", "")]
    with timezone.override("Asia/Tokyo"):
        there = import_engine.probe_import(make_job(event_file(*pairs)), admin_user, MAPPING)
    here = import_engine.probe_import(make_job(event_file(*pairs)), admin_user, MAPPING)

    assert there["midnight_rows"] == 2
    assert "midnight_rows" not in here


# Dates outside 1900 to 2199, such as the placeholder 01.01.0001 or the typing error 0202 (Refs #3463).


@pytest.mark.parametrize("clock", ["", "00:00"])
@pytest.mark.parametrize(
    "moment", ["01.01.0001", "0001-01-01T00:00+14:00", "01.05.0202", "9999-12-31T23:59-12:00", "31.12.1899"]
)
def test_date_outside_the_calendar_range_is_a_row_error(run, moment, clock):
    result, stored = run((moment, clock), (moment, clock))

    assert _errors(result) == [(2, "Tag", "date_out_of_range"), (3, "Tag", "date_out_of_range")]
    assert "midnight_rows" not in result
    assert moment not in str(result)
    assert stored == []


def test_dry_run_names_the_row_and_the_accepted_range(make_job, event_file, admin_user):
    job = make_job(event_file(("01.12.2026", "14:30"), ("01.01.0001", ""), ("01.05.1990", "")))

    result = import_engine.probe_import(job, admin_user, MAPPING)

    assert result["errors"] == [
        {
            "row": 3,
            "column": "Tag",
            "code": "date_out_of_range",
            "message": "Das Datum muss zwischen dem 01.01.1900 und dem 31.12.2199 liegen. Bitte das Jahr prüfen.",
        }
    ]


def test_range_is_checked_in_local_time_with_and_without_a_time_column(run):
    result, stored = run(("2199-12-31", "23:59"), ("1899-12-31T23:30+00:00", ""), ("2199-12-31T23:30+00:00", ""))

    assert _errors(result) == [(4, "Tag", "date_out_of_range")]
    assert stored == []


@pytest.mark.parametrize("moment", ["01.01.1900", "01.05.1990", "31.12.2199 23:59"])
def test_the_outermost_accepted_dates_can_be_shown(client, admin_user, client_identified, run, moment):
    result, stored = run((moment, ""))

    assert result["errors"] == []
    assert len(stored) == 1
    client.force_login(admin_user)
    for url in (reverse("core:event_list"), reverse("core:client_detail", kwargs={"pk": client_identified.pk})):
        assert client.get(url).status_code == 200
