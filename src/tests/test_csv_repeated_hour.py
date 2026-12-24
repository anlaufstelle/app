"""CSV times inside the repeated autumn hour keep their meaning (#3353).

On 25 October 2026 the clock in Berlin runs through 02:00-02:59 twice. The
export names summer or winter time for that hour only, and the import refuses
such a time without the marker instead of silently picking the first pass.
"""

import csv
import io
from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone as django_timezone
from django.utils import translation

from core.models import Event, ImportJob
from core.services import import_engine
from core.services.system import export_events_csv
from core.utils.clock_change import format_clock_time, split_pass_name

pytestmark = pytest.mark.django_db

AUTUMN = date(2026, 10, 25)
BEFORE = datetime(2026, 10, 24, 23, 59, tzinfo=UTC)  # 01:59
FIRST = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # 02:30 summer time
SECOND = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)  # 02:30 winter time
AFTER = datetime(2026, 10, 25, 2, 0, tzinfo=UTC)  # 03:00

MAPPING = {"Zeitpunkt": "occurred_at", "Person": "client_pseudonym"}


@pytest.fixture
def run(facility, admin_user, doc_type_contact, client_identified, settings, tmp_path):
    """Import one contact per given moment and return the result with the stored instants."""
    settings.MEDIA_ROOT = str(tmp_path)

    def _run(*moments):
        known = set(Event.objects.values_list("pk", flat=True))
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["Zeitpunkt", "Person"])
        writer.writerows([moment, client_identified.pseudonym] for moment in moments)
        job = import_engine.store_import_upload(
            facility,
            admin_user,
            SimpleUploadedFile("contacts.csv", output.getvalue().encode()),
            target_type=ImportJob.TargetType.EVENT,
            document_type=doc_type_contact,
        )
        import_engine.apply_mapping(job, {"Zeitpunkt": "occurred_at", "Person": "client_pseudonym"})
        result = import_engine.run_import(job, admin_user, commit=True)
        created = Event.objects.exclude(pk__in=known).order_by("occurred_at")
        return result, [moment.astimezone(UTC) for moment in created.values_list("occurred_at", flat=True)]

    return _run


def _export_rows(facility, user, first=AUTUMN, last=AUTUMN):
    content = "".join(export_events_csv(facility, first, last, user=user))
    return sorted(list(csv.reader(io.StringIO(content)))[2:])


def _contacts(facility, document_type, client, *moments):
    for moment in moments:
        Event.objects.create(facility=facility, document_type=document_type, client=client, occurred_at=moment)


def test_export_marks_only_the_repeated_hour(facility, admin_user, doc_type_contact, client_identified):
    edges = [datetime(2026, 10, 25, 0, 0, tzinfo=UTC), datetime(2026, 10, 25, 1, 59, tzinfo=UTC)]
    _contacts(facility, doc_type_contact, client_identified, BEFORE, FIRST, SECOND, AFTER, *edges)

    rows = _export_rows(facility, admin_user)

    assert [row[:2] for row in rows] == [
        ["25.10.2026", "01:59"],
        ["25.10.2026", "02:00 Sommerzeit"],
        ["25.10.2026", "02:30 Sommerzeit"],
        ["25.10.2026", "02:30 Winterzeit"],
        ["25.10.2026", "02:59 Winterzeit"],
        ["25.10.2026", "03:00"],
    ]


@pytest.mark.parametrize("import_language", ["de", "en"])
@pytest.mark.parametrize("export_language", ["de", "en"])
def test_exported_times_return_to_the_same_instants(
    facility, admin_user, doc_type_contact, client_identified, run, export_language, import_language
):
    moments = [BEFORE, FIRST, SECOND, AFTER]
    _contacts(facility, doc_type_contact, client_identified, *moments)
    with translation.override(export_language):
        rows = _export_rows(facility, admin_user)

    with translation.override(import_language):
        result, stored = run(*(f"{row[0]} {row[1]}" for row in rows))

    assert result["errors"] == []
    assert stored == moments


@pytest.mark.parametrize(
    "value", ["25.10.2026 02:00", "25.10.2026 02:30", "25.10.2026 02:59:59", "2026-10-25 02:30", "2026-10-25T02:30"]
)
def test_import_refuses_a_repeated_time_without_a_marker(run, value):
    result, stored = run("25.10.2026 01:59", value)

    assert [(error["row"], error["column"]) for error in result["errors"]] == [(3, "Zeitpunkt")]
    message = result["errors"][0]["message"]
    assert "Sommerzeit" in message and "Winterzeit" in message
    assert value not in message
    assert stored == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [("25.10.2026 02:30 Sommerzeit", FIRST), ("25.10.2026 02:30 Winterzeit", SECOND)],
    ids=["summer", "winter"],
)
def test_import_reads_the_marker(run, value, expected):
    result, stored = run(value)

    assert result["errors"] == []
    assert stored == [expected]


# Controls that already hold and must keep holding.


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("25.10.2026", datetime(2026, 10, 24, 22, 0, tzinfo=UTC)),
        ("25.10.2026 01:59", BEFORE),
        ("25.10.2026 03:00", AFTER),
        ("2026-10-25T02:30+02:00", FIRST),
        ("2026-10-25T02:30+01:00", SECOND),
        ("2026-10-25T01:30Z", SECOND),
    ],
)
def test_import_keeps_accepting_unambiguous_times(run, value, expected):
    result, stored = run(value)

    assert result["errors"] == []
    assert stored == [expected]


def test_import_refuses_a_marker_on_an_unambiguous_time(run):
    result, stored = run("25.10.2026 03:00 Winterzeit", "24.10.2026 02:30 Sommerzeit")

    assert [(error["row"], error["code"]) for error in result["errors"]] == [
        (2, "invalid_datetime"),
        (3, "invalid_datetime"),
    ]
    assert stored == []


def test_export_leaves_other_days_unchanged(facility, admin_user, doc_type_contact, client_identified):
    berlin_summer, berlin_winter = timezone(timedelta(hours=2)), timezone(timedelta(hours=1))
    _contacts(
        facility,
        doc_type_contact,
        client_identified,
        datetime(2026, 10, 24, 2, 30, tzinfo=berlin_summer),
        datetime(2026, 10, 26, 2, 30, tzinfo=berlin_winter),
    )

    rows = _export_rows(facility, admin_user, date(2026, 10, 24), date(2026, 10, 26))

    assert [row[:2] for row in rows] == [["24.10.2026", "02:30"], ["26.10.2026", "02:30"]]


# The marker and its spelling.


@pytest.mark.parametrize("language", [code for code, _name in settings.LANGUAGES])
def test_import_reads_every_name_the_export_can_write(language):
    first, second = (django_timezone.localtime(moment) for moment in (FIRST, SECOND))

    with translation.override(language):
        written = [format_clock_time(first), format_clock_time(second)]

    assert [split_pass_name(value) for value in written] == [("02:30", 0), ("02:30", 1)]


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("25.10.2026 2:30  winterzeit", SECOND),
        ("25.10.2026 02:30 SOMMERZEIT", FIRST),
        ("25.10.2026 02:30:15 Standard time", SECOND + timedelta(seconds=15)),
        ("2026-10-25 02:30 Daylight-saving time", FIRST),
        ("2026-10-25T02:30 Winterzeit", SECOND),
    ],
)
def test_import_reads_both_languages_whatever_the_account_uses(run, language, value, expected):
    with translation.override(language):
        result, stored = run(value)

    assert result["errors"] == []
    assert stored == [expected]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("25.10.2026 02:30 (Sommerzeit)", FIRST),
        ("25.10.2026 02:30 (Winterzeit)", SECOND),
        ("2026-10-25T02:30 (WINTERZEIT)", SECOND),
        ("25.10.2026 02:30 (daylight-saving time)", FIRST),
        ("25.10.2026 02:30 (Standard time)", SECOND),
    ],
)
def test_import_reads_a_marker_in_one_pair_of_parentheses(run, value, expected):
    result, stored = run(value)

    assert result["errors"] == []
    assert stored == [expected]


@pytest.mark.parametrize(
    "value",
    [
        "25.10.2026 01:59 Sommerzeit",
        "25.10.2026 Sommerzeit",
        "2026-10-25 Winterzeit",
        "2026-10-25T02:30+01:00 Winterzeit",
        "Winterzeit",
        "25.10.2026 (02:30 Sommerzeit)",
        "25.10.2026 03:00 Winter",
        "2026-10-25T02:30+01:00 Winter",
        "25.10.2026 03:00 (Winterzeit)",
        "(Winterzeit)",
    ],
)
def test_import_refuses_a_marker_that_decides_nothing(run, value):
    result, stored = run(value)

    assert [(error["row"], error["code"]) for error in result["errors"]] == [(2, "invalid_datetime")]
    assert stored == []


@pytest.mark.parametrize(
    "value",
    [
        "25.10.2026 02:30 Winter",
        "25.10.2026 02:30 Sommerzeit Winterzeit",
        "25.10.2026 02:30 (Sommerzeit",
        "25.10.2026 02:30 Sommerzeit)",
        "25.10.2026 02:30 ((Sommerzeit))",
        "25.10.2026 02:30 )Sommerzeit(",
        "25.10.2026 02:30 [Sommerzeit]",
        "25.10.2026 02:30 ()",
        "25.10.2026 02:30 (Winter)",
        "25.10.2026 02:30 (Sommerzeit) (Winterzeit)",
        "25.10.2026 02:30 (Sommerzeit) Winterzeit",
        "2026-10-25T02:30 Sommer",
        "25.10.2026 02:30Sommer",
    ],
)
def test_import_names_the_expected_marker_when_it_is_misspelt(run, value):
    """A repeated time with an unreadable marker says how the marker is written."""
    result, stored = run(value)

    assert [(error["row"], error["code"]) for error in result["errors"]] == [(2, "dst_ambiguous")]
    message = result["errors"][0]["message"]
    assert "„Sommerzeit“" in message and "„Winterzeit“" in message
    assert stored == []


def test_import_still_reads_a_marker_without_a_space(run):
    result, stored = run("25.10.2026 02:30Sommerzeit", "25.10.2026 02:30Winterzeit")

    assert result["errors"] == []
    assert stored == [FIRST, SECOND]


def test_formula_protection_stays_on_marked_rows(facility, admin_user, doc_type_contact, client_identified):
    doc_type_contact.name = "=1+1"
    doc_type_contact.save()
    client_identified.pseudonym = "@SUM(A1)"
    client_identified.save()
    _contacts(facility, doc_type_contact, client_identified, FIRST)

    rows = _export_rows(facility, admin_user)

    assert [row[:4] for row in rows] == [["25.10.2026", "02:30 Sommerzeit", "'=1+1", "'@SUM(A1)"]]


# Other time zones.


def test_half_hour_change_round_trips_in_lord_howe(facility, admin_user, doc_type_contact, client_identified, run):
    # On 5 April 2026 the clock goes back from 02:00 to 01:30.
    day = [datetime(2026, 4, 4, 14, 29, tzinfo=UTC) + timedelta(minutes=minutes) for minutes in (0, 1, 30, 31, 60, 61)]
    _contacts(facility, doc_type_contact, client_identified, *day)

    with django_timezone.override("Australia/Lord_Howe"):
        rows = _export_rows(facility, admin_user, date(2026, 4, 5), date(2026, 4, 5))
        result, stored = run(*(f"{row[0]} {row[1]}" for row in rows))
        refused, _stored = run("05.04.2026 01:30", "05.04.2026 01:59", "05.04.2026 01:29", "05.04.2026 02:00")

    assert [row[1] for row in rows] == [
        "01:29",
        "01:30 Sommerzeit",
        "01:30 Winterzeit",
        "01:59 Sommerzeit",
        "01:59 Winterzeit",
        "02:00",
    ]
    assert result["errors"] == []
    assert stored == day
    assert [error["row"] for error in refused["errors"]] == [2, 3]


def test_zone_without_a_change_needs_no_marker(facility, admin_user, doc_type_contact, client_identified, run):
    moment = datetime(2026, 10, 24, 17, 30, tzinfo=UTC)
    _contacts(facility, doc_type_contact, client_identified, moment)

    with django_timezone.override("Asia/Tokyo"):
        rows = _export_rows(facility, admin_user)
        result, stored = run("25.10.2026 02:30")
        refused, _stored = run("25.10.2026 02:30 Sommerzeit")

    assert [row[:2] for row in rows] == [["25.10.2026", "02:30"]]
    assert result["errors"] == []
    assert stored == [moment]
    assert [error["code"] for error in refused["errors"]] == ["invalid_datetime"]


@pytest.mark.parametrize("value", ["02.11.2025", "2025-11-02"])
def test_date_without_a_time_stays_valid_when_midnight_runs_twice(run, value):
    # In Havana the clock went back from 01:00 to 00:00 on 2 November 2025. The date is in the past on purpose:
    # tzdata 2026f withdrew the change planned for 1 November 2026.
    with django_timezone.override("America/Havana"):
        result, stored = run(value)
        refused, _stored = run(f"{value} 00:00")

    assert result["errors"] == []
    assert stored == [datetime(2025, 11, 2, 4, 0, tzinfo=UTC)]
    assert [error["code"] for error in refused["errors"]] == ["dst_ambiguous"]


# Every way into the row check: dry run, repeated dry run, draft from before.


def _mapped_job(facility, user, document_type, client, *moments):
    lines = ["Zeitpunkt;Person", *(f"{moment};{client.pseudonym}" for moment in moments)]
    job = import_engine.store_import_upload(
        facility,
        user,
        SimpleUploadedFile("contacts.csv", "\n".join(lines).encode()),
        target_type=ImportJob.TargetType.EVENT,
        document_type=document_type,
    )
    return import_engine.apply_mapping(job, MAPPING)


def test_repeated_dry_run_reports_the_same_row_and_counts_the_others(
    facility, admin_user, doc_type_contact, client_identified, settings, tmp_path
):
    settings.MEDIA_ROOT = str(tmp_path)
    job = _mapped_job(
        facility,
        admin_user,
        doc_type_contact,
        client_identified,
        "25.10.2026 01:59",
        "25.10.2026 02:30",
        "25.10.2026 02:30 Winterzeit",
    )

    results = [import_engine.probe_import(job, admin_user, MAPPING) for _attempt in range(2)]

    for result in results:
        assert result["summary"] == {"rows": 3, "created": 2, "errors": 1, "committed": False}
        assert [(error["row"], error["code"]) for error in result["errors"]] == [(3, "dst_ambiguous")]
    with pytest.raises(ValidationError):
        import_engine.commit_import(job, admin_user)
    assert not Event.objects.exists()


def test_draft_checked_before_the_rule_is_refused_on_commit(
    facility, admin_user, doc_type_contact, client_identified, settings, tmp_path
):
    settings.MEDIA_ROOT = str(tmp_path)
    job = _mapped_job(facility, admin_user, doc_type_contact, client_identified, "25.10.2026 01:59", "25.10.2026 02:30")
    job.status = ImportJob.Status.VALIDATED
    job.result_json = {"summary": {"rows": 2, "created": 2, "errors": 0, "committed": False}, "errors": []}
    job.save()

    with pytest.raises(ValidationError, match="es wurde nichts gespeichert"):
        import_engine.commit_import(job, admin_user)

    job.refresh_from_db()
    assert job.status == ImportJob.Status.VALIDATED
    assert [(error["row"], error["code"]) for error in job.result_json["errors"]] == [(3, "dst_ambiguous")]
    assert not Event.objects.exists()
    assert import_engine.import_file_path(job).exists()


@pytest.mark.parametrize(
    ("language", "names"),
    [("de", ("Sommerzeit", "Winterzeit")), ("en", ("daylight-saving time", "standard time"))],
)
def test_pages_follow_the_language_of_the_account(
    client, facility, admin_user, doc_type_contact, client_identified, settings, tmp_path, language, names
):
    settings.MEDIA_ROOT = str(tmp_path)
    admin_user.preferred_language = language
    admin_user.save()
    client.force_login(admin_user)
    _contacts(facility, doc_type_contact, client_identified, FIRST, SECOND)

    export = client.get(reverse("core:statistics_csv_export"), {"date_from": AUTUMN, "date_to": AUTUMN})
    content = b"".join(export.streaming_content).decode()
    job = _mapped_job(facility, admin_user, doc_type_contact, client_identified, "25.10.2026 02:30")
    preview = client.post(
        reverse("core:import_mapping", kwargs={"pk": job.pk}),
        {"column-0": "occurred_at", "column-1": "client_pseudonym"},
        follow=True,
    ).content.decode()

    for name in names:
        assert f"25.10.2026,02:30 {name}," in content
        assert name in preview


# In spring the clock skips the same hour: such a time names no moment at all.


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize(
    "value",
    [
        "29.03.2026 02:00",
        "29.03.2026 02:30",
        "29.03.2026 02:59:59",
        "2026-03-29T02:30",
        "29.03.2026 02:30 Sommerzeit",
    ],
)
def test_import_refuses_a_skipped_time(run, language, value):
    with translation.override(language):
        result, stored = run("29.03.2026 01:59", value)

    assert result["summary"]["created"] == 1
    assert [(error["row"], error["column"], error["code"]) for error in result["errors"]] == [
        (3, "Zeitpunkt", "dst_nonexistent")
    ]
    expected = {"de": "Diese Uhrzeit gibt es nicht", "en": "This time does not exist"}[language]
    assert result["errors"][0]["message"].startswith(expected)
    assert value not in result["errors"][0]["message"]
    assert stored == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("29.03.2026", datetime(2026, 3, 28, 23, 0, tzinfo=UTC)),
        ("29.03.2026 01:59", datetime(2026, 3, 29, 0, 59, tzinfo=UTC)),
        ("29.03.2026 03:00", datetime(2026, 3, 29, 1, 0, tzinfo=UTC)),
        ("2026-03-29T02:30+01:00", datetime(2026, 3, 29, 1, 30, tzinfo=UTC)),
    ],
)
def test_import_keeps_the_times_around_the_skipped_hour(run, value, expected):
    result, stored = run(value)

    assert result["errors"] == []
    assert stored == [expected]


def test_half_hour_gap_in_lord_howe(run):
    # On 4 October 2026 the clock goes forward from 02:00 to 02:30.
    with django_timezone.override("Australia/Lord_Howe"):
        refused, _stored = run("04.10.2026 01:59", "04.10.2026 02:00", "04.10.2026 02:29", "04.10.2026 02:30")
        result, stored = run("04.10.2026 01:59", "04.10.2026 02:30")

    assert [(error["row"], error["code"]) for error in refused["errors"]] == [
        (3, "dst_nonexistent"),
        (4, "dst_nonexistent"),
    ]
    assert result["errors"] == []
    assert stored == [datetime(2026, 10, 3, 15, 29, tzinfo=UTC), datetime(2026, 10, 3, 15, 30, tzinfo=UTC)]


def test_zone_without_a_change_skips_nothing(run):
    with django_timezone.override("Asia/Tokyo"):
        result, stored = run("29.03.2026 02:30")

    assert result["errors"] == []
    assert stored == [datetime(2026, 3, 28, 17, 30, tzinfo=UTC)]


def test_date_without_a_time_stays_valid_when_midnight_is_skipped(run):
    # In Havana the clock goes forward from 00:00 to 01:00 on 8 March 2026.
    with django_timezone.override("America/Havana"):
        result, stored = run("08.03.2026")
        refused, _stored = run("08.03.2026 00:00")

    assert result["errors"] == []
    assert stored == [datetime(2026, 3, 8, 5, 0, tzinfo=UTC)]
    assert [error["code"] for error in refused["errors"]] == ["dst_nonexistent"]
