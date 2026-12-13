"""Legal hold boundaries for page sets and query counts (Refs #3169).

The page functions count only holds of the record's own facility, keep a
record protected until its last effective hold ends, and every page that marks
holds pays a fixed number of queries whatever the number of held rows.
"""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import (
    Activity,
    Case,
    Client,
    DeletionRequest,
    DocumentType,
    Event,
    LegalHold,
    PersonalDashboardLayout,
    WorkItem,
)
from core.retention.legal_holds import (
    active_hold_activity_ids,
    active_hold_attachment_ids,
    active_hold_case_ids,
    active_hold_workitem_ids,
)
from core.services.dashboard import log_activity
from core.services.list_bulk_actions import prepare_bulk_action
from tests.conftest import _make_attachment
from tests.test_legal_hold_list_marking import EXPECTED, get, markers

pytestmark = pytest.mark.django_db


def _hold(facility, user, target_type, target_id):
    return LegalHold.objects.create(facility=facility, target_type=target_type, target_id=target_id, created_by=user)


# --- Einrichtungsgrenze der Seitenfunktionen ----------------------------------


def test_task_page_set_counts_only_holds_of_its_facility(
    facility, second_facility, admin_user, sample_workitem, client_identified
):
    _hold(second_facility, admin_user, "Client", client_identified.pk)
    assert active_hold_workitem_ids(facility, [sample_workitem]) == set()
    _hold(facility, admin_user, "Client", client_identified.pk)
    assert active_hold_workitem_ids(facility, [sample_workitem]) == {sample_workitem.pk}


@pytest.mark.parametrize("target_type", ["Event", "Case"])
def test_attachment_page_set_counts_only_holds_of_its_facility(
    facility, second_facility, admin_user, staff_user, case_event, target_type
):
    attachment = _make_attachment(facility, case_event, staff_user)
    target_id = case_event.pk if target_type == "Event" else case_event.case_id
    _hold(second_facility, admin_user, target_type, target_id)
    assert active_hold_attachment_ids(facility, [attachment]) == set()
    _hold(facility, admin_user, target_type, target_id)
    assert active_hold_attachment_ids(facility, [attachment]) == {attachment.pk}


@pytest.mark.parametrize("target_type", ["Activity", "Event", "Client"])
def test_activity_page_set_counts_only_holds_of_its_facility(
    facility, second_facility, admin_user, staff_user, sample_event, target_type
):
    activity = log_activity(
        facility=facility,
        actor=staff_user,
        verb=Activity.Verb.CREATED,
        target=sample_event,
        action=Activity.Action.EVENT_CREATED,
    )
    target_id = {"Activity": activity.pk, "Event": sample_event.pk, "Client": sample_event.client_id}[target_type]
    _hold(second_facility, admin_user, target_type, target_id)
    assert active_hold_activity_ids(facility, [activity]) == set()
    _hold(facility, admin_user, target_type, target_id)
    assert active_hold_activity_ids(facility, [activity]) == {activity.pk}


# --- Mehrere Sperren -----------------------------------------------------------


def test_a_record_stays_protected_until_its_last_hold_ends(
    client, facility, admin_user, lead_user, client_identified, case_open
):
    person_hold = _hold(facility, admin_user, "Client", client_identified.pk)
    case_hold = _hold(facility, admin_user, "Case", case_open.pk)
    request = SimpleNamespace(user=lead_user, current_facility=facility)
    url = reverse("core:case_list")

    def state():
        rows = prepare_bulk_action(request, "cases", "close", [str(case_open.pk)])["rows"]
        return markers(get(client, lead_user, url)).count(EXPECTED) > 0, rows[0]["eligible"]

    assert state() == (True, False)
    LegalHold.objects.filter(pk=person_hold.pk).update(dismissed_at=timezone.now())
    assert active_hold_case_ids(facility, [case_open]) == {case_open.pk}
    assert state() == (True, False)
    LegalHold.objects.filter(pk=case_hold.pk).update(expires_at=timezone.localdate() - timedelta(days=1))
    assert active_hold_case_ids(facility, [case_open]) == set()
    assert state() == (False, True)


# --- Abfragezahl der weiteren Seiten ------------------------------------------


def _queries(client, url, *, holds_only=False):
    with CaptureQueriesContext(connection) as context:
        response = client.get(url)
    assert response.status_code == 200
    queries = context.captured_queries
    if holds_only:
        queries = [query for query in queries if '"core_legalhold"' in query["sql"]]
    return len(queries)


@pytest.mark.parametrize(
    ("route", "role", "query"),
    [
        ("privacy_clients", "lead_user", "?q=Seite"),
        ("deletion_request_list", "admin_user", ""),
        ("rectification_list", "lead_user", ""),
        ("search", "staff_user", "?q=Seite"),
        ("dashboard", "staff_user", ""),
        ("dashboard", "lead_user", ""),
        ("zeitstrom", "staff_user", ""),
    ],
)
def test_more_pages_need_no_query_per_held_row(
    client, request, facility, admin_user, staff_user, lead_user, doc_type_contact, route, role, query
):
    from core.services.client.rectification import request_rectification
    from tests._standard_text import text_path

    user = request.getfixturevalue(role)
    crisis = DocumentType.objects.create(facility=facility, name="Krise", system_type=DocumentType.SystemType.CRISIS)
    PersonalDashboardLayout.objects.create(
        owner=user,
        facility=facility,
        widgets=(
            ["critical_events", "my_reminders", "recently_edited"]
            if role == "lead_user"
            else ["feed", "my_tasks", "tasks", "critical_events", "my_reminders", "recently_edited"]
        ),
    )

    def add_row(index):
        person = Client.objects.create(
            facility=facility,
            contact_stage=Client.ContactStage.IDENTIFIED,
            pseudonym=f"Seite-{index}",
            created_by=staff_user,
        )
        case = Case.objects.create(facility=facility, client=person, title=f"Fall-{index}", created_by=staff_user)
        for document_type in (doc_type_contact, crisis):
            Event.objects.create(
                facility=facility,
                client=person,
                case=case,
                document_type=document_type,
                occurred_at=timezone.now(),
                created_by=staff_user,
            )
        WorkItem.objects.create(
            facility=facility,
            client=person,
            created_by=staff_user,
            assigned_to=user,
            title=f"Aufgabe-{index}",
            priority=WorkItem.Priority.URGENT,
            due_date=timezone.localdate(),
            remind_at=timezone.localdate(),
        )
        log_activity(
            facility=facility,
            actor=user,
            verb=Activity.Verb.UPDATED,
            target=person,
            action=Activity.Action.CLIENT_UPDATED,
        )
        DeletionRequest.objects.create(
            facility=facility, target_type="Client", target_id=person.pk, reason="Antrag", requested_by=staff_user
        )
        request_rectification(person, staff_user, text_path(person), f"Wert-{index}", "Begründung")
        _hold(facility, admin_user, "Client", person.pk)

    add_row(0)
    client.force_login(user)
    url = reverse(f"core:{route}") + query
    # The search already pays a read per contact row for other columns; there
    # only the hold reads are compared.
    holds_only = route == "search"
    client.get(url)  # warm caches (content types, settings)
    one = _queries(client, url, holds_only=holds_only)
    assert one > 0
    assert EXPECTED in markers(client.get(url).content.decode())
    for index in range(1, 4):
        add_row(index)
    assert _queries(client, url, holds_only=holds_only) == one


def test_person_record_needs_no_query_per_held_row(client, facility, admin_user, staff_user, doc_type_contact):
    person = Client.objects.create(
        facility=facility, contact_stage=Client.ContactStage.IDENTIFIED, pseudonym="Akte-01", created_by=staff_user
    )
    _hold(facility, admin_user, "Client", person.pk)

    def add_rows(index):
        case = Case.objects.create(facility=facility, client=person, title=f"Fall-{index}", created_by=staff_user)
        Event.objects.create(
            facility=facility,
            client=person,
            case=case,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            created_by=staff_user,
        )
        WorkItem.objects.create(facility=facility, client=person, created_by=staff_user, title=f"Aufgabe-{index}")

    add_rows(0)
    client.force_login(staff_user)
    url = reverse("core:client_detail", kwargs={"pk": person.pk})
    client.get(url)
    one = _queries(client, url)
    for index in range(1, 4):
        add_rows(index)
    assert _queries(client, url) == one


@pytest.mark.parametrize(
    ("route", "query"),
    [("zeitstrom", ""), ("zeitstrom", "?type=bans"), ("dashboard", "")],
)
def test_house_ban_cards_need_no_query_per_held_ban(client, facility, admin_user, staff_user, route, query):
    ban_type = DocumentType.objects.create(
        facility=facility,
        name="Hausverbot",
        system_type=DocumentType.SystemType.BAN,
        min_contact_stage=Client.ContactStage.IDENTIFIED,
    )
    PersonalDashboardLayout.objects.create(owner=staff_user, facility=facility, widgets=["feed"])

    def add_ban(index):
        person = Client.objects.create(
            facility=facility,
            contact_stage=Client.ContactStage.IDENTIFIED,
            pseudonym=f"Verbot-{index}",
            created_by=staff_user,
        )
        ban = Event.objects.create(
            facility=facility,
            client=person,
            document_type=ban_type,
            occurred_at=timezone.now(),
            created_by=staff_user,
        )
        _hold(facility, admin_user, "Event", ban.pk)

    add_ban(0)
    client.force_login(staff_user)
    url = reverse(f"core:{route}") + query
    client.get(url)  # warm caches (content types, settings)
    one = _queries(client, url)
    assert markers(client.get(url).content.decode()) == [EXPECTED]
    for index in range(1, 4):
        add_ban(index)
    assert _queries(client, url) == one
    assert markers(client.get(url).content.decode()) == [EXPECTED] * 4
