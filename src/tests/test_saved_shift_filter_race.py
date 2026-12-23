"""A shift changes on another connection while a saved list opens (Refs #3354).

The page checks the saved shift, queries the records and names the shift in its
filter chip and day control. A change committed in between must not widen the
result: either all of it follows one selection, or the page offers the review
of the saved filter.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import (
    Activity,
    AuditLog,
    DocumentTypeField,
    Event,
    FieldTemplate,
    PersonalListColumns,
    SavedListFilter,
    TimeFilter,
)
from core.services.audit import audit_event
from core.services.audit.chain import verify_chain
from core.services.saved_list_filters import make_definition, make_view_definition, mutate_saved_filter
from tests._lock_cycle_helpers import run_in_another_session
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

BERLIN = ZoneInfo("Europe/Berlin")
DAY = date(2026, 6, 22)
# route, context key of the rows, column of a saved view
LISTS = {
    "events": ("core:event_list", "events", "own:base:occurred_at"),
    "activities": ("core:activity_list", "page", "own:base:occurred_at"),
}
CHANGES = {
    "deleted": lambda windows: windows.delete()[0],
    "deactivated": lambda windows: windows.update(is_active=False),
    "shortened": lambda windows: windows.update(start_time=time(12)),
}


@pytest.fixture
def shift(facility):
    return TimeFilter.objects.create(facility=facility, label="Frühdienst", start_time=time(8), end_time=time(16))


@pytest.fixture
def records(facility, staff_user, client_identified, doc_type_contact):
    """Contacts and activities at 10, 14 and 18 o'clock, by list and hour."""
    result = {"events": {}, "activities": {}}
    for hour in (10, 14, 18):
        moment = datetime.combine(DAY, time(hour), BERLIN)
        event = Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=moment)
        activity = Activity.objects.create(
            facility=facility,
            actor=staff_user,
            verb=Activity.Verb.UPDATED,
            target_type=ContentType.objects.get_for_model(client_identified),
            target_id=client_identified.pk,
            occurred_at=moment,
        )
        result["events"][event.pk] = result["activities"][activity.pk] = hour
    return result


def _saved(facility, user, kind, params, *, view=False):
    definition = (
        make_view_definition(kind, params, facility, user, [LISTS[kind][2]], layout={})
        if view
        else make_definition(kind, params, facility, user)
    )
    return mutate_saved_filter(facility, user, kind, "create", name="Frühdienst", definition=definition)


def _params(shift, *, day_window):
    params = {"date_from": str(DAY), "date_to": str(DAY), "time_filter": str(shift.pk)}
    if day_window:
        return params | {"day_window": "1"}
    return params | {"date_to": str(DAY + timedelta(days=1))}


def _open_while_the_shift_changes(client, kind, params, saved, shift, change, *, after_read):
    """Commit *change* on another connection right after the page read the shifts for the *after_read*-th time."""
    reads, changed = [], []

    def observe(execute, sql, sql_params, many, context):
        result = execute(sql, sql_params, many, context)
        if f'FROM "{TimeFilter._meta.db_table}"' in sql:
            reads.append(sql)
            if len(reads) == after_read:
                windows = TimeFilter.objects.filter(pk=shift.pk)
                changed.append(run_in_another_session(lambda: CHANGES[change](windows)))
        return result

    with connection.execute_wrapper(observe):
        response = client.get(
            reverse(LISTS[kind][0]), {**params, "saved": str(saved.pk), "saved_revision": str(saved.revision)}
        )
    return response, changed


def _shown_hours(kind, response, records):
    return sorted(records[kind][row.pk] for row in response.context[LISTS[kind][1]])


def _assert_one_selection(kind, response, records, saved, shift, expected):
    """*expected* maps the hours of the rows to the times the day control may name for them."""
    if response.status_code == 302:
        assert response.url == reverse("core:saved_filter_detail", kwargs={"list_kind": kind, "pk": saved.pk})
        return
    assert response.status_code == 200
    hours = _shown_hours(kind, response, records)
    assert hours in [list(option) for option in expected]
    assert response.context["filters"].get("time_filter") == str(shift.pk)
    assert "Schicht: Frühdienst" in [chip["text"] for chip in response.context["active_filters"]]
    window = response.context["day_window"]
    if window["enabled"]:
        assert window["selected_label"] == f"Frühdienst · {expected[tuple(hours)]}"
    assert not response.context["saved_filter_ui"]["dirty"]


@pytest.mark.parametrize("day_window", [True, False], ids=["day", "period"])
@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("kind", LISTS)
def test_check_result_and_label_follow_one_selection(
    client, facility, staff_user, records, shift, kind, change, day_window
):
    params = _params(shift, day_window=day_window)
    saved = _saved(facility, staff_user, kind, params)
    client.force_login(staff_user)

    response, changed = _open_while_the_shift_changes(client, kind, params, saved, shift, change, after_read=1)

    assert changed == [1]
    expected = {(10, 14): "08:00–16:00"}
    if change == "shortened":
        expected[(14,)] = "12:00–16:00"
    _assert_one_selection(kind, response, records, saved, shift, expected)


@pytest.mark.parametrize("after_read", [2, 3])
@pytest.mark.parametrize("view", [False, True], ids=["filter", "view"])
@pytest.mark.parametrize("kind", LISTS)
def test_a_later_deletion_does_not_mark_the_saved_filter_as_changed(
    client, facility, staff_user, records, shift, kind, view, after_read
):
    """A page that reads the shifts more than once must not mix the readings."""
    params = _params(shift, day_window=True)
    saved = _saved(facility, staff_user, kind, params, view=view)
    client.force_login(staff_user)
    expected = {(10, 14): "08:00–16:00"}
    undisturbed = client.get(reverse(LISTS[kind][0]), {**params, "saved": str(saved.pk)})
    _assert_one_selection(kind, undisturbed, records, saved, shift, expected)

    response, _changed = _open_while_the_shift_changes(
        client, kind, params, saved, shift, "deleted", after_read=after_read
    )

    _assert_one_selection(kind, response, records, saved, shift, expected)


@pytest.mark.parametrize("kind", LISTS)
def test_the_next_opening_after_a_deletion_offers_the_review(client, facility, staff_user, records, shift, kind):
    params = _params(shift, day_window=True)
    saved = _saved(facility, staff_user, kind, params)
    client.force_login(staff_user)
    detail = reverse("core:saved_filter_detail", kwargs={"list_kind": kind, "pk": saved.pk})
    assert run_in_another_session(lambda: TimeFilter.objects.filter(pk=shift.pk).delete()[0]) == 1

    for url, query in (
        (reverse("core:saved_filter_load", kwargs={"list_kind": kind, "pk": saved.pk}), {}),
        (reverse(LISTS[kind][0]), {**params, "saved": str(saved.pk)}),
    ):
        response = client.get(url, query)
        assert (response.status_code, response.url) == (302, detail)
    review = client.get(detail)
    assert review.status_code == 200
    assert not review.context["valid"]


@pytest.mark.parametrize("kind", LISTS)
def test_the_snapshot_keeps_the_facility_boundary_of_the_application_role(
    client,
    facility,
    other_facility,
    staff_user,
    records,
    shift,
    kind,
    rls_test_role,  # noqa: F811
):
    """The restricted role reads one unchanged selection and still no row of another facility."""
    TimeFilter.objects.create(facility=other_facility, label="Fremd", start_time=time(8), end_time=time(16))
    params = _params(shift, day_window=True)
    saved = _saved(facility, staff_user, kind, params)
    client.force_login(staff_user)
    facts = []

    def look(execute, sql, sql_params, many, context):
        result = execute(sql, sql_params, many, context)
        if f'FROM "{TimeFilter._meta.db_table}"' in sql:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT current_user, row_security_active(%s), current_setting('transaction_isolation'),"
                    " array_agg(facility_id) FROM core_timefilter",
                    [TimeFilter._meta.db_table],
                )
                facts.append(cursor.fetchone())
        return result

    with as_rls_role(rls_test_role, facility_id=""), connection.execute_wrapper(look):
        response, changed = _open_while_the_shift_changes(client, kind, params, saved, shift, "deleted", after_read=1)

    assert changed == [1]
    assert response.status_code == 200
    _assert_one_selection(kind, response, records, saved, shift, {(10, 14): "08:00–16:00"})
    assert len(facts) > 1
    assert set(map(repr, facts)) == {repr((rls_test_role, True, "repeatable read", [facility.pk]))}


@pytest.mark.parametrize("loaded", [None, "saved", "adjust_saved"])
@pytest.mark.parametrize("kind", LISTS)
def test_only_a_loaded_saved_filter_is_read_from_a_snapshot(client, facility, staff_user, records, shift, kind, loaded):
    params = _params(shift, day_window=True)
    saved = _saved(facility, staff_user, kind, params)
    client.force_login(staff_user)
    if loaded:
        params[loaded] = str(saved.pk)

    with CaptureQueriesContext(connection) as queries:
        response = client.get(reverse(LISTS[kind][0]), params)

    assert _shown_hours(kind, response, records) == [10, 14]
    statements = [query["sql"] for query in queries]
    models = (SavedListFilter, TimeFilter, {"events": Event, "activities": Activity}[kind])
    reads = [
        [number for number, sql in enumerate(statements) if f'FROM "{model._meta.db_table}"' in sql] for model in models
    ]
    assert all(reads)
    first, last = min(map(min, reads)), max(map(max, reads))
    # The session is stored after the page; it is not part of the view.
    before = [sql for sql in statements[:first] if not sql.startswith("SELECT")]
    after = [sql for sql in statements[first:] if not sql.startswith("SELECT")]
    if loaded:
        assert before == ["BEGIN", "SET LOCAL TRANSACTION ISOLATION LEVEL REPEATABLE READ"]
        assert after[0] == "COMMIT"
        assert statements.index("COMMIT") > last
    else:
        assert before == []
        assert all(sql.startswith("SELECT") for sql in statements[first:last])
        assert not any("ISOLATION LEVEL" in sql for sql in statements)


@pytest.fixture
def person_field(facility, client_identified, doc_type_client_profile, records):
    """The column key of a person field; reading it in the contacts list is written to the audit log."""
    field = FieldTemplate.objects.create(facility=facility, name="Score", field_type="number")
    DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    client_identified.document_type = doc_type_client_profile
    client_identified.data_json = {field.slug: 5}
    client_identified.save()
    Event.objects.filter(pk__in=records["events"]).update(client=client_identified, is_anonymous=False)
    return f"client:field:{field.pk}"


@pytest.mark.parametrize("read_as", ["column", "ordering"])
def test_an_entry_of_another_session_does_not_fork_the_audit_chain(
    client, facility, staff_user, records, shift, person_field, read_as
):
    """The entry about a person field links to the newest entry, not to the newest one of the snapshot."""
    params = _params(shift, day_window=True)
    if read_as == "column":
        PersonalListColumns.objects.create(
            facility=facility, owner=staff_user, list_kind="events", columns=[person_field]
        )
    else:
        params["sort"] = person_field
    saved = _saved(facility, staff_user, "events", params)
    client.force_login(staff_user)
    others = []

    def write_meanwhile(execute, sql, sql_params, many, context):
        result = execute(sql, sql_params, many, context)
        if f'FROM "{TimeFilter._meta.db_table}"' in sql and not others:
            others.append(
                run_in_another_session(
                    lambda: audit_event(AuditLog.Action.EXPORT, user=staff_user, facility=facility).pk
                )
            )
        return result

    with connection.execute_wrapper(write_meanwhile):
        response = client.get(reverse("core:event_list"), {**params, "saved": str(saved.pk)})

    assert _shown_hours("events", response, records) == [10, 14]
    entry = AuditLog.objects.get(action=AuditLog.Action.LIST_COLUMN_READ)
    assert entry.detail["columns"] == [person_field]
    assert entry.prev_hash == AuditLog.objects.get(pk=others[0]).entry_hash
    assert verify_chain(facility).ok


def test_no_page_without_its_audit_entry(client, facility, staff_user, records, shift, person_field, monkeypatch):
    """The entry is written after the snapshot, but still before the page leaves the server."""
    PersonalListColumns.objects.create(facility=facility, owner=staff_user, list_kind="events", columns=[person_field])
    params = _params(shift, day_window=True)
    saved = _saved(facility, staff_user, "events", params)
    client.force_login(staff_user)

    def refuse(instance):
        raise RuntimeError("no audit entry")

    monkeypatch.setattr("core.services.audit.chain.assign_chain_fields", refuse)
    with pytest.raises(RuntimeError, match="no audit entry"):
        client.get(reverse("core:event_list"), {**params, "saved": str(saved.pk)})
