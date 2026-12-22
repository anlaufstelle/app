"""Visibility and filter contracts for the contacts list."""

from datetime import UTC, date, datetime, time, timedelta
from uuid import uuid4

import pytest
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Case, DocumentType, Event, TimeFilter, User
from core.services.dashboard.search import event_search_queryset
from core.services.events.feed import build_feed_items
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = pytest.mark.django_db


def list_response(client, user, params=None, **headers):
    if client.session.get("_auth_user_id") != str(user.pk):
        client.force_login(user)
    return client.get(reverse("core:event_list"), params or {}, **headers)


def event_ids(response):
    assert response.status_code == 200
    return {event.pk for event in response.context["events"]}


@pytest.mark.parametrize("role", ["assistant_user", "staff_user", "lead_user", "admin_user"])
def test_visibility_matches_event_feed(client, request, role, facility, staff_user, doc_type_contact, foreign_event):
    user = request.getfixturevalue(role)
    events = []
    for sensitivity in DocumentType.Sensitivity.values:
        doc_type = DocumentType.objects.create(facility=facility, name=sensitivity, sensitivity=sensitivity)
        events.append(
            Event.objects.create(
                facility=facility, document_type=doc_type, occurred_at=timezone.now(), created_by=staff_user
            )
        )
    Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=timezone.now(), is_deleted=True)
    response = list_response(client, user)
    feed = build_feed_items(facility, timezone.localdate(), "events", user=user)
    expected = {item["object"].pk for item in feed if item["type"] == "event"}
    assert event_ids(response) == expected
    assert foreign_event.pk not in event_ids(response)
    from core.services.events.list_filters import event_list_queryset

    assert all("data_json" in event.get_deferred_fields() for event in event_list_queryset(facility, user, {}))
    assert all("data_json" not in event.get_deferred_fields() for event in response.context["events"])


def test_combined_filters_and_no_audit(client, staff_user, sample_event):
    event = sample_event
    params = {
        "date_from": timezone.localdate(event.occurred_at).isoformat(),
        "date_to": timezone.localdate(event.occurred_at).isoformat(),
        "doc_type": str(event.document_type_id),
        "client": str(event.client_id),
        "created_by": str(staff_user.pk),
        "mine": "1",
        "anonymous": "no",
        "q": "Test-ID",
    }
    client.force_login(staff_user)
    before = AuditLog.objects.count()
    response = list_response(client, staff_user, params, HTTP_HX_REQUEST="true")
    assert event_ids(response) == {event.pk}
    assert AuditLog.objects.count() == before
    assert "q=Test-ID" in response.context["pagination_params"]
    assert response.templates[0].name == "core/events/partials/table.html"
    assert event_ids(list_response(client, staff_user, {**params, "anonymous": "yes"})) == set()


@pytest.mark.parametrize("key", ["client", "case", "doc_type", "created_by", "time_filter"])
def test_invalid_and_foreign_identifiers_are_indistinguishable(
    client,
    staff_user,
    sample_event,
    foreign_client,
    foreign_case,
    foreign_doc_type,
    foreign_staff,
    second_facility,
    key,
):
    foreign_shift = TimeFilter.objects.create(
        facility=second_facility, label="Foreign", start_time=time(8), end_time=time(16)
    )
    foreign = {
        "client": foreign_client,
        "case": foreign_case,
        "doc_type": foreign_doc_type,
        "created_by": foreign_staff,
        "time_filter": foreign_shift,
    }[key]
    responses = [list_response(client, staff_user, {key: value}) for value in ["broken", str(uuid4()), str(foreign.pk)]]
    assert all(event_ids(response) == {sample_event.pk} for response in responses)
    assert all(not response.context["filters"].get(key) for response in responses)


def test_hidden_type_is_ignored_and_not_offered(client, assistant_user, sample_event, doc_type_crisis):
    response = list_response(client, assistant_user, {"doc_type": str(doc_type_crisis.pk)})
    assert event_ids(response) == {sample_event.pk}
    assert doc_type_crisis.pk not in {item.pk for item in response.context["document_types"]}
    assert not response.context["filters"].get("doc_type")


def test_case_metadata_and_filter_require_staff(client, assistant_user, staff_user, sample_event, facility):
    case = Case.objects.create(
        facility=facility, client=sample_event.client, title="Private case", created_by=staff_user
    )
    sample_event.case = case
    sample_event.save(update_fields=["case"])
    response = list_response(client, assistant_user, {"case": str(uuid4())})
    assert event_ids(response) == {sample_event.pk}
    assert not response.context["show_cases"]
    assert not response.context["cases"]
    assert b"Private case" not in response.content
    assert "case" not in response.context["filters"]
    response = list_response(client, staff_user, {"case": str(case.pk)})
    assert event_ids(response) == {sample_event.pk}
    assert b"Private case" in response.content
    case.is_deleted = True
    case.save(update_fields=["is_deleted"])
    assert b"Private case" not in list_response(client, staff_user).content


def test_free_text_uses_global_search_and_excludes_trashed_person(client, staff_user, sample_event, facility):
    Event.objects.filter(pk=sample_event.pk).update(search_text="needle")
    response = list_response(client, staff_user, {"q": "needle"})
    assert event_ids(response) == set(
        event_search_queryset(facility, staff_user, "needle").values_list("pk", flat=True)
    )
    assert event_ids(response) == {sample_event.pk}
    sample_event.client.is_deleted = True
    sample_event.client.save(update_fields=["is_deleted"])
    assert not event_ids(list_response(client, staff_user, {"q": "needle"}))
    assert not event_ids(list_response(client, staff_user))
    assert not event_ids(list_response(client, staff_user, {"q": "n"}))


@pytest.mark.parametrize("day", [date(2026, 3, 28), date(2026, 10, 24)])
def test_shift_range_reuses_feed_dst_window(client, staff_user, facility, doc_type_contact, day):
    from core.services.events.feed import get_time_range

    shift = TimeFilter.objects.create(facility=facility, label="Night", start_time=time(20), end_time=time(2, 45))
    start, end = get_time_range(day, shift)
    expected = set()
    last = end.astimezone(UTC) - timedelta(microseconds=1)
    for moment in [start, last, end, timezone.make_aware(datetime.combine(day, time(12)))]:
        event = Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=moment)
        if moment in [start, last]:
            expected.add(event.pk)
    assert (
        event_ids(
            list_response(
                client,
                staff_user,
                {"date_from": day.isoformat(), "date_to": day.isoformat(), "time_filter": str(shift.pk)},
            )
        )
        == expected
    )


def test_shift_filter_statements_carry_plain_range_bounds(client, staff_user, facility, doc_type_contact):
    """A btree index cannot serve the multirange operator; plain bounds keep the scan on the index.

    Deliberately a query-shape guard, not a runtime benchmark: it pins the SQL form that
    made the 50k-contact EXPLAIN use the index. Runtime itself is not asserted here.
    """
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    shift = TimeFilter.objects.create(facility=facility, label="Day", start_time=time(8), end_time=time(16))
    day = date(2026, 6, 10)
    morning = timezone.make_aware(datetime.combine(day, time(9)))
    Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=morning)
    params = {"date_from": day.isoformat(), "date_to": day.isoformat(), "time_filter": str(shift.pk)}
    client.force_login(staff_user)
    with CaptureQueriesContext(connection) as captured:
        assert len(event_ids(list_response(client, staff_user, params))) == 1
    statements = [
        query["sql"]
        for query in captured.captured_queries
        if 'FROM "core_event"' in query["sql"] and ("MIN(" in query["sql"] or "tstzmultirange" in query["sql"])
    ]
    assert len(statements) == 4  # bounds aggregate, count, page, day counts (#2659)
    assert sum("GROUP BY" in sql for sql in statements) == 1
    for sql in statements:
        assert '"core_event"."occurred_at" >=' in sql
        upper = "<" if "tstzmultirange" in sql else "<="
        assert f'"core_event"."occurred_at" {upper} ' in sql


def _plan_nodes(node, in_init_plan=False):
    """Yield ``(node, in_init_plan)`` for an EXPLAIN JSON plan tree."""
    in_init_plan = in_init_plan or node.get("Parent Relationship") == "InitPlan"
    yield node, in_init_plan
    for child in node.get("Plans", []):
        yield from _plan_nodes(child, in_init_plan)


def _rows_read(node):
    """Rows a scan node read: returned plus dropped by its filter or recheck, over all loops.

    EXPLAIN reports these counts as averages per loop.
    """
    per_loop = sum(
        node.get(key, 0) for key in ("Actual Rows", "Rows Removed by Filter", "Rows Removed by Index Recheck")
    )
    return per_loop * node["Actual Loops"]


def _page_query_plan(request, role, visible_count, rls_role=None, check_page=True):
    """Render the first contacts page for ``role`` and EXPLAIN ANALYZE its page query.

    2,000 contacts: every tenth of a high type, three in ten of an elevated type,
    the rest normal. The expected page follows from the role rule. The plan runs
    as the connecting owner or, with ``rls_role``, under that NOSUPERUSER role
    subject to RLS. The page query also runs for real under the same role and must
    return the expected page. ``check_page=False`` leaves out all checks of the
    response and the returned page, for a caller that is expected to fail on the
    plan only. Returns the plan nodes as from :func:`_plan_nodes`.
    """
    import json

    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from core.services.compliance import user_can_see_document_type

    client, facility = request.getfixturevalue("client"), request.getfixturevalue("facility")
    shown, user = request.getfixturevalue("doc_type_contact"), request.getfixturevalue(role)
    high = DocumentType.objects.create(facility=facility, name="High", sensitivity=DocumentType.Sensitivity.HIGH)
    elevated = DocumentType.objects.create(
        facility=facility, name="Elevated", sensitivity=DocumentType.Sensitivity.ELEVATED
    )
    types = [high, *[elevated] * 3, *[shown] * 6]
    start = timezone.now() - timedelta(days=400)
    events = Event.objects.bulk_create(
        Event(
            facility=facility,
            document_type=types[index % 10],
            occurred_at=start + timedelta(hours=4 * index),
            created_by=request.getfixturevalue("staff_user"),
        )
        for index in range(2000)
    )
    with connection.cursor() as cursor:
        cursor.execute("ANALYZE core_event, core_documenttype, core_client")
    with CaptureQueriesContext(connection) as captured:
        response = list_response(client, user)
    visible = [event.pk for event in reversed(events) if user_can_see_document_type(user, event.document_type)]
    if check_page:
        assert len(visible) == visible_count
        assert response.context["events"].paginator.count == visible_count
        assert event_ids(response) == set(visible[:25])
    page_sql = next(
        query["sql"]
        for query in captured.captured_queries
        if query["sql"].startswith('SELECT "core_event"."id" FROM "core_event"') and " LIMIT " in query["sql"]
    )
    if rls_role:
        plan_cursor = as_rls_role(rls_role, facility_id=facility.pk)
    else:
        plan_cursor = connection.cursor()
    with plan_cursor as cursor:
        if check_page:
            cursor.execute(page_sql)
            assert [row[0] for row in cursor.fetchall()] == visible[:25]
        cursor.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + page_sql)
        raw = cursor.fetchone()[0]
    return list(_plan_nodes((json.loads(raw) if isinstance(raw, str) else raw)[0]["Plan"]))


def _assert_one_type_scan(nodes):
    """The visible types are scanned once per statement, in an uncorrelated InitPlan (#2825)."""
    type_scans = [
        (node, in_init_plan) for node, in_init_plan in nodes if node.get("Relation Name") == "core_documenttype"
    ]
    assert len(type_scans) == 1
    type_scan, in_init_plan = type_scans[0]
    assert in_init_plan
    assert type_scan["Actual Loops"] == 1


def _event_rows_read(nodes):
    return sum(_rows_read(node) for node, _ in nodes if node.get("Relation Name") == "core_event")


class PageReadLimitExceeded(AssertionError):
    """The page query read more contacts than cutting one page on the index needs."""


def _assert_reads_about_one_page(nodes):
    rows = _event_rows_read(nodes)
    if not rows < 200:
        raise PageReadLimitExceeded(f"the page query read {rows:g} contacts, the limit is below 200")


def test_page_read_limit_counts_dropped_rows_over_all_loops():
    """Returned rows alone, one loop alone or either kind of dropped row left out stay below the limit."""
    plan = {
        "Node Type": "Nested Loop",
        "Actual Rows": 500,
        "Actual Loops": 1,
        "Plans": [
            {"Relation Name": "core_client", "Actual Rows": 500, "Actual Loops": 1},
            {
                "Relation Name": "core_event",
                "Actual Rows": 30,
                "Rows Removed by Filter": 25,
                "Rows Removed by Index Recheck": 15,
                "Actual Loops": 3,
            },
        ],
    }
    nodes = list(_plan_nodes(plan))
    assert _event_rows_read(nodes) == (30 + 25 + 15) * 3
    with pytest.raises(PageReadLimitExceeded):
        _assert_reads_about_one_page(nodes)


# Staff see normal and elevated contacts, the assistant sees normal contacts only.
_VISIBLE_CONTACTS = pytest.mark.parametrize(
    ("role", "visible_count"), [("staff_user", 1800), ("assistant_user", 1200)], ids=["staff_user", "assistant_user"]
)


@_VISIBLE_CONTACTS
def test_page_query_stops_after_the_visible_page(request, role, visible_count):
    """The sensitivity gate must not hide the facility/date index from the page query (#3151).

    The planner estimated the array containment of the visible types at a fixed
    0.5 percent of the rows, read every contact of the facility and only then cut
    the page. The page query reads about one page of contacts instead, for staff
    and for the assistant, who does not see the elevated contacts either.
    """
    nodes = _page_query_plan(request, role, visible_count)
    _assert_reads_about_one_page(nodes)
    _assert_one_type_scan(nodes)


@_VISIBLE_CONTACTS
def test_page_query_scans_the_visible_types_once_under_rls(request, role, visible_count, rls_test_role):  # noqa: F811
    _assert_one_type_scan(_page_query_plan(request, role, visible_count, rls_test_role))


@pytest.mark.xfail(
    strict=True,
    raises=PageReadLimitExceeded,
    reason=(
        "Open limit of #3151: the facility_isolation policy compares facility_id::text with a setting, "
        "the planner estimates it at about 1 percent and reads every contact of the facility before the page cut"
    ),
)
@_VISIBLE_CONTACTS
def test_page_query_stops_after_the_visible_page_under_rls(request, role, visible_count, rls_test_role):  # noqa: F811
    # Page contents are checked by the tests above; only the read limit may fail here.
    _assert_reads_about_one_page(_page_query_plan(request, role, visible_count, rls_test_role, check_page=False))


@pytest.mark.parametrize("preset", ["this_week", "last_month"])
def test_quick_ranges(client, staff_user, facility, doc_type_contact, preset):
    from core.services.events.list_filters import resolve_event_list_filters

    state = resolve_event_list_filters({"range": preset}, facility, staff_user, today=date(2026, 10, 9))
    expected = ("2026-10-05", "2026-10-11") if preset == "this_week" else ("2026-09-01", "2026-09-30")
    assert (state["date_from"], state["date_to"]) == expected


@pytest.mark.parametrize(
    "params", [{"date_from": "bad"}, {"date_to": "9999-12-31"}, {"date_from": "2026-10-10", "date_to": "2026-10-01"}]
)
def test_invalid_dates_do_not_crash(client, staff_user, sample_event, params):
    assert event_ids(list_response(client, staff_user, params)) == {sample_event.pk}


def test_query_count_is_constant_for_page_size(staff_user, sample_event, django_assert_num_queries):
    from core.views.event_list import EventListView

    for _ in range(24):
        Event.objects.create(
            facility=sample_event.facility,
            document_type=sample_event.document_type,
            client=sample_event.client,
            created_by=staff_user,
            occurred_at=timezone.now(),
        )
    # Like FacilityScopeMiddleware, every request gets a fresh user whose facility is the current
    # facility. The module switches of the column set and the filter options then share one settings
    # read; reusing one user across requests would serve it from the related-object cache (#3141).
    for page_size in [5, 25]:
        request = RequestFactory().get("/events/", HTTP_HX_REQUEST="true")
        request.user = User.objects.get(pk=staff_user.pk)
        request.current_facility = request.user.facility
        # Page contents/metadata and day counts preserve the default output (#2605/#2659).
        # Ban eligibility, column preference and saved choices add one fixed read each (#2824/#2904/#2911).
        # Preview fields of all types on the page load in one query instead of a group and a field
        # query per type (#3136). The effective legal holds of the page take one read (#3169).
        # Person and case choices are searched on demand, not loaded as option lists (#3343).
        with django_assert_num_queries(13) as captured:
            response = EventListView.as_view(page_size=page_size)(request)
            assert response.status_code == 200
        assert sum('FROM "core_savedlistfilter"' in query["sql"] for query in captured) == 1
        assert sum('FROM "core_settings"' in query["sql"] for query in captured) == 1


def test_creator_filter_accepts_user_primary_key(client, staff_user, admin_user, sample_event):
    other = Event.objects.create(
        facility=sample_event.facility,
        document_type=sample_event.document_type,
        occurred_at=sample_event.occurred_at,
        created_by=admin_user,
    )
    response = list_response(client, staff_user, {"created_by": str(admin_user.pk)})
    assert event_ids(response) == {other.pk}
    assert response.context["filters"]["created_by"] == str(admin_user.pk)
