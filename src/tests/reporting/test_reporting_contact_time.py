import csv
import io
import uuid
from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import Case, Client, DocumentType, DocumentTypeField, Event, FieldTemplate, OutcomeGoal
from core.reporting import registry
from core.reporting.backends import contact_time
from core.reporting.export import export_dataset
from core.reporting.field_values import DURATION_REPORT_KEY
from tests.reporting.test_reporting_pdf import pdf_text  # noqa: F401

pytestmark = pytest.mark.django_db

BY_TYPE = "Zeit nach Kontaktart"
BY_LINK = "Zeit nach Fallbezug"
NO_CASE = "Ohne Fall"
CASE_WITHOUT_GOAL = "Mit Fall, ohne Wirkungsziel"
OPEN_GOAL = "An offenem Wirkungsziel"
ACHIEVED_GOAL = "An erreichtem Wirkungsziel"


def _type(facility, name, *, encrypted=False, active=True):
    kind = DocumentType.objects.create(facility=facility, name=name, is_active=active)
    duration = FieldTemplate.objects.create(
        facility=facility,
        name=f"Dauer {name}",
        field_type="number",
        report_key=DURATION_REPORT_KEY,
        is_encrypted=encrypted,
    )
    DocumentTypeField.objects.create(document_type=kind, field_template=duration)
    return kind, duration


def _person_case(facility):
    """A case of its own person, so that person counts equal event counts."""
    person = Client.objects.create(
        facility=facility, contact_stage=Client.ContactStage.IDENTIFIED, pseudonym=f"P-{uuid.uuid4().hex[:8]}"
    )
    return Case.objects.create(facility=facility, client=person, title="Fall")


def _contact(kind, field, minutes, *, case=None, billable=False, goal=None, link=None, occurred_at=None):
    """A contact; ``link`` gives it a new person with a case and, for "open"/"achieved", a goal."""
    if link is not None:
        case = _person_case(kind.facility)
        if link in {"open", "achieved"}:
            goal = OutcomeGoal.objects.create(
                case=case,
                title="Ziel",
                is_achieved=link == "achieved",
                achieved_at=timezone.localdate() if link == "achieved" else None,
            )
    case = goal.case if goal is not None else case
    return Event.objects.create(
        facility=kind.facility,
        document_type=kind,
        occurred_at=occurred_at or timezone.now(),
        case=case,
        client=case.client if case else None,
        goal=goal,
        data_json={field.slug: minutes} if minutes is not None else {},
        is_billable=billable,
    )


def _goals(case):
    open_goal = OutcomeGoal.objects.create(case=case, title="Wohnung")
    achieved = OutcomeGoal.objects.create(case=case, title="Arbeit", is_achieved=True, achieved_at=timezone.localdate())
    return open_goal, achieved


def _link_rows(result):
    return {row["document_type"]: row for row in result.records if row["table"] == BY_LINK}


def _prepared(facility, date_range):
    backend = registry.get_backend("contact-time")
    return backend.prepare_export(facility, backend.build_dataset(facility, *date_range))


def test_time_report_counts_duration_and_subsets(case_open, settings_obj, date_range):
    facility = case_open.facility
    settings_obj.k_anonymity_threshold = 1
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    kind, duration = _type(facility, "Termin", encrypted=True)
    encrypted = _contact(kind, duration, 20, case=case_open, billable=True)
    assert encrypted.data_json[duration.slug] != 20
    _contact(kind, duration, 10)
    _contact(kind, duration, None, case=case_open)
    second, second_duration = _type(facility, "Vorgespräch")
    _contact(second, second_duration, 5, billable=True)
    inactive, inactive_duration = _type(facility, "Alt", active=False)
    _contact(inactive, inactive_duration, 500)

    backend = registry.get_backend("contact-time")
    raw = backend.build_dataset(facility, *date_range)
    assert raw.completeness[0].count == 1
    result = backend.prepare_export(facility, raw)
    # The second breakdown (#2806) follows the first one under a table column.
    assert result.records == [
        {
            "table": BY_TYPE,
            "document_type": "Termin",
            "events": 3,
            "minutes": 30,
            "billable_minutes": 20,
            "case_minutes": 20,
        },
        {
            "table": BY_TYPE,
            "document_type": "Vorgespräch",
            "events": 1,
            "minutes": 5,
            "billable_minutes": 5,
            "case_minutes": 0,
        },
        {
            "table": BY_TYPE,
            "document_type": "Gesamt",
            "events": 4,
            "minutes": 35,
            "billable_minutes": 25,
            "case_minutes": 20,
        },
        {
            "table": BY_LINK,
            "document_type": NO_CASE,
            "events": 2,
            "minutes": 15,
            "billable_minutes": 5,
            "case_minutes": 0,
        },
        {
            "table": BY_LINK,
            "document_type": CASE_WITHOUT_GOAL,
            "events": 2,
            "minutes": 20,
            "billable_minutes": 20,
            "case_minutes": 20,
        },
    ]
    assert result.completeness[0].count is None


def test_time_report_hides_small_contributor_and_intersection_cells(case_open, settings_obj, date_range):
    facility = case_open.facility
    settings_obj.k_anonymity_threshold = 5
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    kind, duration = _type(facility, "Termin")
    for _ in range(5):
        _contact(kind, duration, 10, billable=True)
        _contact(kind, duration, 5, link="case")
    _contact(kind, duration, 70, link="case", billable=True)
    second, second_duration = _type(facility, "Vorgespräch")
    for value in [15, None, None, None, None]:
        _contact(second, second_duration, value)

    backend = registry.get_backend("contact-time")
    result = backend.prepare_export(facility, backend.build_dataset(facility, *date_range))
    rows = {record["document_type"]: record for record in result.records if record["table"] == BY_TYPE}
    assert rows["Termin"] == {
        "table": BY_TYPE,
        "document_type": "Termin",
        "events": 11,
        "minutes": 145,
        "billable_minutes": None,
        "case_minutes": None,
    }
    assert rows["Vorgespräch"]["minutes"] is None
    assert rows["Gesamt"]["minutes"] is None
    assert rows["Gesamt"]["billable_minutes"] is None
    assert rows["Gesamt"]["case_minutes"] is None


def test_time_report_hides_minutes_when_the_count_guard_suppresses_a_row(
    facility, settings_obj, date_range, monkeypatch
):
    settings_obj.k_anonymity_threshold = 2
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    kind, duration = _type(facility, "Termin")
    for _ in range(2):
        _contact(kind, duration, 20, billable=True)

    def suppress_count(view, threshold, breakdowns):
        assert threshold == 2
        assert breakdowns[0].count_key == "events"
        view["records"][0].update(events=None, suppressed=True)
        view["events_total"] = None

    monkeypatch.setattr(contact_time, "apply_residual_guard", suppress_count)
    backend = registry.get_backend("contact-time")
    result = backend.prepare_export(facility, backend.build_dataset(facility, *date_range))

    assert [row for row in result.records if row["table"] == BY_TYPE] == [
        {
            "table": BY_TYPE,
            "document_type": "Termin",
            "events": None,
            "minutes": None,
            "billable_minutes": None,
            "case_minutes": None,
        },
    ]
    for key in ("events_total", "minutes_total", "billable_minutes_total", "case_minutes_total"):
        assert result.summary[key] is None
    assert all(row["minutes"] is None for row in result.records if row["table"] == BY_LINK)


def test_time_report_module_relationship_and_formats(facility, settings_obj, date_range):
    kind, duration = _type(facility, "Termin")
    for _ in range(5):
        _contact(kind, duration, 10, billable=True)
    backend = registry.get_backend("contact-time")
    assert backend not in registry.get_available_backends(facility)
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    assert backend in registry.get_available_backends(facility)
    related = registry.related_report_slugs("contact-time")
    assert {"counseling-hours", "quantity-sum"} <= set(related)
    csv = export_dataset(backend, facility, *date_range, format="csv")
    assert b"Termin" in b"".join(csv.streaming_content)
    pdf = export_dataset(backend, facility, *date_range, format="pdf")
    assert pdf.content.startswith(b"%PDF-")


def test_time_by_case_link_splits_cases_by_goal_state(case_open, settings_obj, date_range):
    """Second breakdown of #2806: without case, case without goal, open goal, achieved goal."""
    facility = case_open.facility
    settings_obj.k_anonymity_threshold = 1
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    open_goal, achieved = _goals(case_open)
    kind, duration = _type(facility, "Termin")
    _contact(kind, duration, 10, billable=True)
    _contact(kind, duration, 20, case=case_open)
    _contact(kind, duration, 30, goal=open_goal, billable=True)
    _contact(kind, duration, None, goal=open_goal)
    _contact(kind, duration, 40, goal=achieved)
    second, second_duration = _type(facility, "Vorgespräch")
    _contact(second, second_duration, 5, goal=achieved, billable=True)

    result = _prepared(facility, date_range)

    assert [row["document_type"] for row in result.records if row["table"] == BY_LINK] == [
        NO_CASE,
        CASE_WITHOUT_GOAL,
        OPEN_GOAL,
        ACHIEVED_GOAL,
    ]
    rows = _link_rows(result)
    assert rows[NO_CASE] == {
        "table": BY_LINK,
        "document_type": NO_CASE,
        "events": 1,
        "minutes": 10,
        "billable_minutes": 10,
        "case_minutes": 0,
    }
    assert (rows[CASE_WITHOUT_GOAL]["events"], rows[CASE_WITHOUT_GOAL]["minutes"]) == (1, 20)
    assert rows[OPEN_GOAL] == {
        "table": BY_LINK,
        "document_type": OPEN_GOAL,
        "events": 2,
        "minutes": 30,
        "billable_minutes": 30,
        "case_minutes": 30,
    }
    assert rows[ACHIEVED_GOAL] == {
        "table": BY_LINK,
        "document_type": ACHIEVED_GOAL,
        "events": 2,
        "minutes": 45,
        "billable_minutes": 5,
        "case_minutes": 45,
    }
    total = next(row for row in result.records if row["document_type"] == "Gesamt")
    assert sum(row["minutes"] for row in rows.values()) == total["minutes"] == 105
    assert sum(row["events"] for row in rows.values()) == total["events"] == 6


def test_time_by_case_link_ignores_other_facilities_and_deleted_contacts(
    case_open, settings_obj, date_range, second_facility
):
    facility = case_open.facility
    settings_obj.k_anonymity_threshold = 1
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    open_goal, _achieved = _goals(case_open)
    kind, duration = _type(facility, "Termin")
    _contact(kind, duration, 30, goal=open_goal)
    deleted = _contact(kind, duration, 70, goal=open_goal)
    Event.objects.filter(pk=deleted.pk).update(is_deleted=True)
    foreign, foreign_duration = _type(second_facility, "Termin")
    _contact(foreign, foreign_duration, 90)

    rows = _link_rows(_prepared(facility, date_range))

    assert list(rows) == [OPEN_GOAL]
    assert (rows[OPEN_GOAL]["events"], rows[OPEN_GOAL]["minutes"]) == (1, 30)


def test_time_by_case_link_hides_small_counts_and_their_complement(case_open, settings_obj, date_range):
    """A small category hides its count; the shared margin then forces a second cell to fall."""
    facility = case_open.facility
    settings_obj.k_anonymity_threshold = 5
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    kind, duration = _type(facility, "Termin")
    for count, link in ((5, {}), (6, {"link": "case"}), (7, {"link": "open"}), (2, {"link": "achieved"})):
        for _ in range(count):
            _contact(kind, duration, 10, **link)

    result = _prepared(facility, date_range)
    rows = _link_rows(result)

    assert next(row for row in result.records if row["document_type"] == "Gesamt")["events"] == 20
    # 20 - 6 - 7 - 5 would pin the small cell, so the smallest visible category falls too.
    assert {name: row["events"] for name, row in rows.items()} == {
        NO_CASE: None,
        CASE_WITHOUT_GOAL: 6,
        OPEN_GOAL: 7,
        ACHIEVED_GOAL: None,
    }
    for row in rows.values():
        assert (row["minutes"], row["billable_minutes"], row["case_minutes"]) == (None, None, None)


def test_time_by_case_link_hides_all_minutes_when_one_category_falls(case_open, settings_obj, date_range):
    """Published total minutes minus the visible categories would reveal the hidden one."""
    facility = case_open.facility
    settings_obj.k_anonymity_threshold = 5
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    kind, duration = _type(facility, "Termin")
    for _ in range(5):
        _contact(kind, duration, 10)
        _contact(kind, duration, 20, link="open")
        _contact(kind, duration, 20, link="case")
        _contact(kind, duration, None, link="achieved")
    _contact(kind, duration, 30, link="achieved")

    result = _prepared(facility, date_range)
    rows = _link_rows(result)
    total = next(row for row in result.records if row["document_type"] == "Gesamt")

    assert total["minutes"] == 280
    assert [row["events"] for row in rows.values()] == [5, 5, 5, 6]
    assert all(row["minutes"] is None for row in rows.values())
    assert all(row["billable_minutes"] is None and row["case_minutes"] is None for row in rows.values())


def test_time_by_case_link_follows_hidden_case_minutes_of_the_first_breakdown(case_open, settings_obj, date_range):
    """Without case = total minus case minutes; hidden case minutes keep the link minutes hidden."""
    facility = case_open.facility
    settings_obj.k_anonymity_threshold = 5
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    kind, duration = _type(facility, "Termin")
    for _ in range(5):
        _contact(kind, duration, 10)
        _contact(kind, duration, 15, link="case")
    _contact(kind, duration, 70, link="case", billable=True)

    result = _prepared(facility, date_range)
    total = next(row for row in result.records if row["document_type"] == "Gesamt")
    rows = _link_rows(result)

    assert total["minutes"] == 195
    assert total["case_minutes"] is None
    assert [row["events"] for row in rows.values()] == [5, 6]
    assert all(row["minutes"] is None for row in rows.values())


def test_time_by_case_link_hides_billable_minutes_of_a_small_intersection(case_open, settings_obj, date_range):
    """Two billable contacts at an open goal hide the billable column of the whole breakdown."""
    facility = case_open.facility
    settings_obj.k_anonymity_threshold = 5
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    kind, duration = _type(facility, "Termin")
    for _ in range(5):
        _contact(kind, duration, 10, billable=True)
        _contact(kind, duration, 10)
        _contact(kind, duration, 20, link="case", billable=True)
        _contact(kind, duration, 20, link="case")
        _contact(kind, duration, 30, link="open")
    for _ in range(2):
        _contact(kind, duration, 30, link="open", billable=True)

    result = _prepared(facility, date_range)
    rows = _link_rows(result)
    total = next(row for row in result.records if row["document_type"] == "Gesamt")

    assert (total["minutes"], total["billable_minutes"], total["case_minutes"]) == (510, 210, 410)
    assert [row["minutes"] for row in rows.values()] == [100, 200, 210]
    assert [row["case_minutes"] for row in rows.values()] == [0, 200, 210]
    assert [row["billable_minutes"] for row in rows.values()] == [None, None, None]


def test_time_report_query_count_does_not_grow_with_case_links(
    case_open, settings_obj, date_range, django_assert_num_queries
):
    facility = case_open.facility
    open_goal, achieved = _goals(case_open)
    kind, duration = _type(facility, "Termin")
    _contact(kind, duration, 10)
    backend = registry.get_backend("contact-time")
    backend.build_dataset(facility, *date_range)  # warm caches outside the measurement
    with CaptureQueriesContext(connection) as baseline:
        backend.build_dataset(facility, *date_range)
    for goal in (open_goal, achieved, open_goal):
        _contact(kind, duration, 25, goal=goal)
    _contact(kind, duration, 25, case=case_open)

    with django_assert_num_queries(len(baseline.captured_queries)):
        backend.build_dataset(facility, *date_range)


def test_time_by_case_link_reaches_preview_csv_and_pdf_for_leads_only(
    client,
    case_open,
    lead_user,
    staff_user,
    settings_obj,
    date_range,
    pdf_text,  # noqa: F811
):
    facility = case_open.facility
    settings_obj.feature_time_budget = True
    settings_obj.k_anonymity_threshold = 1
    settings_obj.save(update_fields=["feature_time_budget", "k_anonymity_threshold"])
    open_goal, achieved = _goals(case_open)
    kind, duration = _type(facility, "Termin")
    _contact(kind, duration, 15)
    _contact(kind, duration, 25, goal=open_goal)
    _contact(kind, duration, 35, goal=achieved)
    date_from, date_to = date_range
    params = {"backend": "contact-time", "date_from": date_from, "date_to": date_to}

    client.force_login(staff_user)
    assert client.get(reverse("core:statistics_report_export"), {**params, "format": "csv"}).status_code == 403
    assert client.get(reverse("core:statistics_report_panel"), {**params, "period": "frei"}).status_code == 403

    client.force_login(lead_user)
    panel = client.get(reverse("core:statistics_report_panel"), {**params, "period": "frei"})
    assert panel.status_code == 200
    preview = panel.content.decode()
    assert BY_LINK in preview and ACHIEVED_GOAL in preview

    response = client.get(reverse("core:statistics_report_export"), {**params, "format": "csv"})
    lines = list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode("utf-8-sig"))))
    assert lines[1][:2] == ["Aufschlüsselung", "Kategorie"]
    assert [BY_LINK, OPEN_GOAL, "1", "25", "0", "25"] in lines
    assert [BY_LINK, ACHIEVED_GOAL, "1", "35", "0", "35"] in lines

    response = client.get(reverse("core:statistics_report_export"), {**params, "format": "pdf"})
    assert response.status_code == 200
    text = " ".join(pdf_text[-1].split())
    assert BY_LINK in text and f"{ACHIEVED_GOAL} 1 35 0 35" in text


def _published_rows(client, params):
    """All published cells of preview, CSV and PDF, keyed by output."""
    response = client.get(reverse("core:statistics_report_export"), {**params, "format": "csv"})
    lines = list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode("utf-8-sig"))))
    preview = client.get(reverse("core:statistics_report_panel"), {**params, "period": "frei"})
    return lines[2:], preview.content.decode()


def _attack_setup(case_open, settings_obj):
    facility = case_open.facility
    settings_obj.feature_time_budget = True
    settings_obj.k_anonymity_threshold = 5
    settings_obj.save(update_fields=["feature_time_budget", "k_anonymity_threshold"])
    kind, duration = _type(facility, "Termin")
    for _ in range(5):
        _contact(kind, duration, 10)
        _contact(kind, duration, 20, link="open")
    small, small_duration = _type(facility, "Klein")
    for _ in range(2):
        _contact(small, small_duration, 30)
    return facility


def test_small_type_hidden_in_the_first_breakdown_is_not_the_difference_of_the_second(
    client,
    case_open,
    lead_user,
    settings_obj,
    date_range,
    pdf_text,  # noqa: F811
):
    """Attack: 2 "Klein" events are hidden by type; the case-link table must not sum to the total."""
    facility = _attack_setup(case_open, settings_obj)
    result = _prepared(facility, date_range)
    by_type = {row["document_type"]: row for row in result.records if row["table"] == BY_TYPE}

    assert by_type["Klein"]["events"] is None and by_type["Klein"]["minutes"] is None
    assert "Gesamt" not in by_type
    # The general report withholds "Klein", so the second breakdown must not publish 12 events or 160 minutes.
    assert not _link_rows(result)
    assert any(issue.code == "case_links_suppressed" for issue in result.completeness)

    client.force_login(lead_user)
    date_from, date_to = date_range
    params = {"backend": "contact-time", "date_from": date_from, "date_to": date_to}
    rows, preview = _published_rows(client, params)
    assert not [row for row in rows if row[0] == BY_LINK]
    assert BY_LINK not in preview
    client.get(reverse("core:statistics_report_export"), {**params, "format": "pdf"})
    assert BY_LINK not in " ".join(pdf_text[-1].split())


def test_type_missing_from_the_shared_counts_withholds_the_second_breakdown(
    case_open, settings_obj, date_range, monkeypatch
):
    """A type the shared counts omit drops out of the first table; the second must not re-add it."""
    facility = case_open.facility
    settings_obj.k_anonymity_threshold = 5
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    kind, duration = _type(facility, "Termin")
    for _ in range(5):
        _contact(kind, duration, 10)
        _contact(kind, duration, 20, link="open")
    omitted, omitted_duration = _type(facility, "Weggelassen")
    for _ in range(6):
        _contact(omitted, omitted_duration, 30)
    monkeypatch.setattr(contact_time, "build_shared_document_type_counts", lambda *args: {"Termin": 10})

    result = _prepared(facility, date_range)

    assert [row["document_type"] for row in result.records] == ["Termin"]
    # Before the fix: "Ohne Fall" 11 + "An offenem Wirkungsziel" 5 = 16, minus Termin 10 = 6 omitted events.
    assert not _link_rows(result)


def test_hidden_case_link_cell_is_not_the_difference_of_the_published_total(
    client, case_open, lead_user, settings_obj, date_range
):
    """Reverse attack in the CSV: total events minus the visible case-link rows must not pin a hidden row."""
    facility = case_open.facility
    settings_obj.feature_time_budget = True
    settings_obj.k_anonymity_threshold = 5
    settings_obj.save(update_fields=["feature_time_budget", "k_anonymity_threshold"])
    kind, duration = _type(facility, "Termin")
    for count, link in ((5, {}), (6, {"link": "case"}), (7, {"link": "open"}), (2, {"link": "achieved"})):
        for _ in range(count):
            _contact(kind, duration, 10, **link)
    client.force_login(lead_user)
    date_from, date_to = date_range

    rows, _preview = _published_rows(client, {"backend": "contact-time", "date_from": date_from, "date_to": date_to})

    total = next(int(row[2]) for row in rows if row[1] == "Gesamt")
    links = [row for row in rows if row[0] == BY_LINK]
    hidden = [row for row in links if row[2] == ""]
    assert total == 20 and len(hidden) == 2
    assert total - sum(int(row[2]) for row in links if row[2]) == 7  # two hidden cells share 7, no unique split
    assert all(row[3] == "" for row in links)  # minutes all or nothing


def test_goal_state_is_taken_at_the_end_of_the_period(case_open, staff_user, settings_obj):
    """A goal counts as achieved only when it was achieved by the last day of the period (Refs #2806)."""
    facility = case_open.facility
    settings_obj.k_anonymity_threshold = 1
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    today = timezone.localdate()
    period = (today - timedelta(days=20), today - timedelta(days=5))
    occurred = timezone.now() - timedelta(days=10)
    kind, duration = _type(facility, "Termin")
    for minutes, is_achieved, achieved_at in (
        (11, True, period[1]),  # achieved on the last day: achieved
        (13, True, period[1] + timedelta(days=1)),  # achieved after the period: still open then
        (17, True, None),  # achieved without a date: not provably achieved, counted as open
        (19, False, None),
    ):
        goal = OutcomeGoal.objects.create(
            case=case_open, title="Ziel", is_achieved=is_achieved, achieved_at=achieved_at
        )
        _contact(kind, duration, minutes, goal=goal, occurred_at=occurred)

    rows = _link_rows(_prepared(facility, period))

    assert (rows[ACHIEVED_GOAL]["events"], rows[ACHIEVED_GOAL]["minutes"]) == (1, 11)
    assert (rows[OPEN_GOAL]["events"], rows[OPEN_GOAL]["minutes"]) == (3, 49)


def test_closed_period_stays_the_same_when_a_goal_is_achieved_later(staff_user, settings_obj, facility):
    """Two requests of a past period around an "achieved" click must not differ (difference over time)."""
    from core.services.case.goals import achieve_goal

    settings_obj.k_anonymity_threshold = 5
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    today = timezone.localdate()
    period = (today - timedelta(days=20), today - timedelta(days=5))
    occurred = timezone.now() - timedelta(days=10)
    kind, duration = _type(facility, "Termin")
    for _ in range(6):
        _contact(kind, duration, 15, occurred_at=occurred)
        _contact(kind, duration, 20, link="open", occurred_at=occurred)
        _contact(kind, duration, 30, link="achieved", occurred_at=occurred)
    clicked = OutcomeGoal.objects.create(case=_person_case(facility), title="Ziel C")
    _contact(kind, duration, 45, goal=clicked, occurred_at=occurred)

    before = _prepared(facility, period).records
    achieve_goal(clicked, staff_user)
    after = _prepared(facility, period).records

    clicked.refresh_from_db()
    assert clicked.is_achieved
    assert before == after


def test_undoing_an_achieved_goal_reopens_it_in_past_periods_too(case_open, staff_user, settings_obj):
    """Undoing clears the date, so the goal counts as open in every period; marking it again sets today."""
    from core.services.case.goals import achieve_goal, unachieve_goal

    facility = case_open.facility
    settings_obj.k_anonymity_threshold = 1
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    today = timezone.localdate()
    period = (today - timedelta(days=20), today - timedelta(days=5))
    kind, duration = _type(facility, "Termin")
    goal = OutcomeGoal.objects.create(
        case=case_open, title="Ziel", is_achieved=True, achieved_at=period[1] - timedelta(days=1)
    )
    _contact(kind, duration, 23, goal=goal, occurred_at=timezone.now() - timedelta(days=10))

    def goal_events():
        rows = _link_rows(_prepared(facility, period))
        return tuple(rows[label]["events"] if label in rows else 0 for label in (ACHIEVED_GOAL, OPEN_GOAL))

    assert goal_events() == (1, 0)
    unachieve_goal(goal, staff_user)
    assert goal_events() == (0, 1)
    achieve_goal(goal, staff_user)
    goal.refresh_from_db()
    assert goal.achieved_at == today
    assert goal_events() == (0, 1)


def test_single_person_at_an_achieved_goal_is_not_published_as_its_own_row(case_open, settings_obj, date_range):
    """K0-b: a category with fewer than k persons is hidden even with k contacts (Refs #2799)."""
    facility = case_open.facility
    settings_obj.k_anonymity_threshold = 5
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    _open_goal, achieved = _goals(case_open)
    kind, duration = _type(facility, "Termin")
    for minutes in (30, 45, 60, 20, 25):
        _contact(kind, duration, minutes, goal=achieved)
    for _ in range(10):
        _contact(kind, duration, 15)

    result = _prepared(facility, date_range)
    rows = _link_rows(result)
    total = next(row for row in result.records if row["document_type"] == "Gesamt")

    assert total["events"] == 15
    assert rows[ACHIEVED_GOAL]["events"] is None and rows[ACHIEVED_GOAL]["minutes"] is None
    # 15 - 10 would pin the person's 5 contacts, so the other category falls as well.
    assert rows[NO_CASE]["events"] is None


def test_anonymous_contacts_count_as_separate_people(facility, settings_obj, date_range):
    """Contacts without a person cannot single anyone out; each counts as one person."""
    settings_obj.k_anonymity_threshold = 5
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    kind, duration = _type(facility, "Termin")
    for _ in range(5):
        _contact(kind, duration, 10)

    rows = _link_rows(_prepared(facility, date_range))

    assert (rows[NO_CASE]["events"], rows[NO_CASE]["minutes"]) == (5, 50)


def test_first_breakdown_hides_the_case_subtotal_of_a_single_person(case_open, settings_obj, date_range):
    """In a facility with one case, "davon mit Fallbezug" would be one person's minutes."""
    facility = case_open.facility
    settings_obj.k_anonymity_threshold = 5
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    kind, duration = _type(facility, "Termin")
    for _ in range(6):
        _contact(kind, duration, 10)
    for _ in range(5):
        _contact(kind, duration, 20, case=case_open)

    result = _prepared(facility, date_range)
    termin = next(row for row in result.records if row["document_type"] == "Termin")

    assert (termin["events"], termin["minutes"]) == (11, 160)
    assert termin["case_minutes"] is None and termin["billable_minutes"] is None
    assert not _link_rows(result) or all(row["minutes"] is None for row in _link_rows(result).values())


def test_first_breakdown_and_total_hide_minutes_of_one_person(case_open, settings_obj, date_range):
    settings_obj.k_anonymity_threshold = 5
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    facility = case_open.facility
    kind, duration = _type(facility, "Termin")
    for _ in range(5):
        _contact(kind, duration, 20, case=case_open)
        _contact(kind, duration, None, link="case")

    result = _prepared(facility, date_range)
    by_type = {row["document_type"]: row for row in result.records if row["table"] != BY_LINK}
    for label in ("Termin", "Gesamt"):
        assert by_type[label]["events"] == 10
        assert all(by_type[label][key] is None for key in ("minutes", "billable_minutes", "case_minutes"))


def _one_person_carries_the_achieved_goal_minutes(case_open, settings_obj):
    """10 contacts by 6 persons at achieved goals, but only the 5 contacts of one person have a duration."""
    facility = case_open.facility
    settings_obj.feature_time_budget = True
    settings_obj.k_anonymity_threshold = 5
    settings_obj.save(update_fields=["feature_time_budget", "k_anonymity_threshold"])
    _open_goal, achieved = _goals(case_open)
    kind, duration = _type(facility, "Termin")
    for _ in range(5):
        _contact(kind, duration, 37, goal=achieved)
        _contact(kind, duration, None, link="achieved")
    for _ in range(10):
        _contact(kind, duration, 20)
        _contact(kind, duration, 20, link="case")
        _contact(kind, duration, 20, link="open")
    return facility


def test_case_link_minutes_of_fewer_than_k_people_with_duration_are_hidden(case_open, settings_obj, date_range):
    """K0-b: a category of 6 persons must not publish minutes that belong to one of them."""
    facility = _one_person_carries_the_achieved_goal_minutes(case_open, settings_obj)

    rows = _link_rows(_prepared(facility, date_range))

    assert rows[ACHIEVED_GOAL]["events"] == 10
    # 5 x 37 = 185 would be the documented time of a single person.
    assert rows[ACHIEVED_GOAL]["minutes"] is None
    assert rows[ACHIEVED_GOAL]["billable_minutes"] is None and rows[ACHIEVED_GOAL]["case_minutes"] is None


def test_hidden_case_link_minutes_are_not_the_difference_of_published_sums(
    client, case_open, lead_user, settings_obj, date_range
):
    """Attack in the CSV: total or case minutes minus the neighbouring rows must not pin the hidden minutes."""
    _one_person_carries_the_achieved_goal_minutes(case_open, settings_obj)
    client.force_login(lead_user)
    date_from, date_to = date_range

    rows, _preview = _published_rows(client, {"backend": "contact-time", "date_from": date_from, "date_to": date_to})

    total = next(row for row in rows if row[1] == "Gesamt")
    links = {row[1]: row for row in rows if row[0] == BY_LINK}
    hidden = {name for name, row in links.items() if row[3] == ""}
    # The first breakdown stays event based and keeps its sums, the attacker's two equations.
    assert (total[2], total[3], total[5]) == ("40", "785", "585")
    assert ACHIEVED_GOAL in hidden
    # Minutes total = all rows; case minutes total = all rows with a case. Each needs a second unknown.
    assert len(hidden) > 1
    assert len(hidden - {NO_CASE}) > 1


def test_case_link_minutes_of_k_people_with_duration_stay_published(case_open, settings_obj, date_range):
    """Exactly k persons with a duration, one of them with most of the minutes: the row stays as it is."""
    facility = case_open.facility
    settings_obj.k_anonymity_threshold = 5
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    _open_goal, achieved = _goals(case_open)
    kind, duration = _type(facility, "Termin")
    for _ in range(5):
        _contact(kind, duration, 37, goal=achieved)
        _contact(kind, duration, None, link="achieved")
    for _ in range(4):
        _contact(kind, duration, 30, link="achieved")
    for _ in range(10):
        _contact(kind, duration, 20)
        _contact(kind, duration, 20, link="case")
        _contact(kind, duration, 20, link="open")

    rows = _link_rows(_prepared(facility, date_range))

    assert rows[ACHIEVED_GOAL] == {
        "table": BY_LINK,
        "document_type": ACHIEVED_GOAL,
        "events": 14,
        "minutes": 305,
        "billable_minutes": 0,
        "case_minutes": 305,
    }
    assert [row["minutes"] for row in rows.values()] == [200, 200, 200, 305]
