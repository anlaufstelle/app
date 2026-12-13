"""Legal hold status on everything a page shows (Refs #3169).

The person record marks each held contact, case and task row; the start page
widgets, the timeline feed and focus box and the search mark held records with
the shared compact status, following the single-record rule of each type, with
a fixed number of queries per page.
"""

from datetime import timedelta

import pytest
from django.urls import reverse, reverse_lazy
from django.utils import timezone

from core.models import Activity, Case, Client, DocumentType, Event, LegalHold, PersonalDashboardLayout, WorkItem
from core.services.dashboard import log_activity
from tests.test_legal_hold_list_marking import EXPECTED, get, hold, markers

pytestmark = pytest.mark.django_db


def compact(content):
    """Compact status entries only; the detail form has no inline text."""
    return [text for text in markers(content) if text == EXPECTED]


def _person(facility, user, pseudonym):
    return Client.objects.create(
        facility=facility, contact_stage=Client.ContactStage.IDENTIFIED, pseudonym=pseudonym, created_by=user
    )


# --- Personenakte -------------------------------------------------------------


@pytest.fixture
def record_rows(facility, staff_user, client_identified, case_event, doc_type_contact, sample_workitem):
    loose = Event.objects.create(
        facility=facility,
        client=client_identified,
        document_type=doc_type_contact,
        occurred_at=timezone.now() - timedelta(hours=1),
        created_by=staff_user,
    )
    other_case = Case.objects.create(
        facility=facility, client=client_identified, title="Zweiter", created_by=staff_user
    )
    return {"loose": loose, "other_case": other_case}


@pytest.mark.parametrize(
    ("role", "kind", "expected"),
    [
        # Event hold: the contact and its case; tasks follow the person hold only.
        ("staff_user", "Event", 2),
        ("staff_user", "Case", 2),
        # Person hold: both contacts, both cases and the task.
        ("staff_user", "Client", 5),
        # The assistant role sees no cases on the record.
        ("assistant_user", "Client", 3),
        ("assistant_user", "Event", 1),
    ],
)
def test_person_record_marks_each_held_row(
    client, request, facility, admin_user, client_identified, case_event, record_rows, role, kind, expected
):
    user = request.getfixturevalue(role)
    url = reverse("core:client_detail", kwargs={"pk": client_identified.pk})
    assert compact(get(client, user, url)) == []

    target = {"Event": case_event, "Case": case_event.case, "Client": client_identified}[kind]
    held = hold(facility, admin_user, target)
    assert compact(get(client, user, url)) == [EXPECTED] * expected

    LegalHold.objects.filter(pk=held.pk).update(dismissed_at=timezone.now())
    assert compact(get(client, user, url)) == []


# --- Startseite -----------------------------------------------------------------


def _held_and_free(facility, staff_user, client_identified, widget):
    free = _person(facility, staff_user, "Frei-3169")
    today = timezone.localdate()
    if widget in ("my_tasks", "my_reminders", "tasks"):
        for person in (client_identified, free):
            WorkItem.objects.create(
                facility=facility,
                client=person,
                created_by=staff_user,
                assigned_to=staff_user,
                title=f"Aufgabe {person.pseudonym}",
                priority=WorkItem.Priority.URGENT,
                due_date=today,
                remind_at=today,
            )
    elif widget == "critical_events":
        crisis = DocumentType.objects.create(
            facility=facility, name="Krise", system_type=DocumentType.SystemType.CRISIS
        )
        for person in (client_identified, free):
            Event.objects.create(
                facility=facility,
                client=person,
                document_type=crisis,
                occurred_at=timezone.now(),
                created_by=staff_user,
            )
    else:
        for person in (client_identified, free):
            log_activity(
                facility=facility,
                actor=staff_user,
                verb=Activity.Verb.UPDATED,
                target=person,
                action=Activity.Action.CLIENT_UPDATED,
            )
    return free


@pytest.mark.parametrize(
    ("role", "widget"),
    [
        ("staff_user", "my_tasks"),
        ("staff_user", "my_reminders"),
        ("staff_user", "tasks"),
        ("staff_user", "critical_events"),
        ("staff_user", "recently_edited"),
        ("lead_user", "my_reminders"),
        ("lead_user", "critical_events"),
        ("lead_user", "recently_edited"),
    ],
)
def test_start_page_widgets_mark_held_records(
    client, request, facility, admin_user, staff_user, lead_user, client_identified, role, widget
):
    user = request.getfixturevalue(role)
    if role == "lead_user" or widget == "recently_edited":
        staff_user = user
    free = _held_and_free(facility, staff_user, client_identified, widget)
    PersonalDashboardLayout.objects.create(owner=user, facility=facility, widgets=[widget])
    url = reverse("core:dashboard")
    before = get(client, user, url)
    assert compact(before) == []
    assert free.pseudonym in before or "Aufgabe Frei-3169" in before

    hold(facility, admin_user, client_identified)
    assert compact(get(client, user, url)) == [EXPECTED]


def test_start_page_widgets_follow_the_task_rule(
    client, facility, admin_user, staff_user, client_identified, case_event
):
    _held_and_free(facility, staff_user, client_identified, "my_tasks")
    PersonalDashboardLayout.objects.create(owner=staff_user, facility=facility, widgets=["my_tasks"])
    hold(facility, admin_user, case_event)
    assert compact(get(client, staff_user, reverse("core:dashboard"))) == []


# --- Zeitstrom ------------------------------------------------------------------


def test_timeline_marks_held_feed_rows_and_focus_tasks(
    client, facility, admin_user, staff_user, client_identified, doc_type_contact
):
    free = _person(facility, staff_user, "Frei-3169")
    for person in (client_identified, free):
        Event.objects.create(
            facility=facility,
            client=person,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            created_by=staff_user,
        )
        WorkItem.objects.create(
            facility=facility,
            client=person,
            created_by=staff_user,
            title=f"Aufgabe {person.pseudonym}",
            priority=WorkItem.Priority.URGENT,
        )
    url = reverse("core:zeitstrom")
    before = get(client, staff_user, url)
    assert compact(before) == []
    assert "Aufgabe Frei-3169" in before

    hold(facility, admin_user, client_identified)
    content = get(client, staff_user, url)
    # The held contact in the feed, the held task in the feed and in the focus box.
    assert compact(content) == [EXPECTED] * 3
    focus = get(client, staff_user, reverse("core:zeitstrom_focus_box_partial"), HTTP_HX_REQUEST="true")
    assert compact(focus) == [EXPECTED]


# --- Suche ------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["Client", "Case", "Event"])
@pytest.mark.parametrize("route", ["search", "global_search"])
def test_search_marks_held_people_and_contacts(
    client, facility, admin_user, staff_user, client_identified, case_event, kind, route
):
    free = _person(facility, staff_user, "Test-ID-02")
    url = reverse(f"core:{route}") + "?q=Test-ID"
    before = get(client, staff_user, url)
    assert compact(before) == []
    assert free.pseudonym in before

    hold(facility, admin_user, {"Client": client_identified, "Case": case_event.case, "Event": case_event}[kind])
    content = get(client, staff_user, url)
    # The person (inherited from any branch) and its contact in the case.
    assert compact(content) == [EXPECTED] * 2


# --- Hausverbote im Zeitstrom ---------------------------------------------------

BAN_SURFACES = {
    # The mixed timeline, its house ban filter and the start page feed list house
    # bans as their own card kind.
    "mixed": (reverse_lazy("core:zeitstrom"), None),
    "bans": (reverse_lazy("core:zeitstrom"), "?type=bans"),
    "home": (reverse_lazy("core:dashboard"), None),
}


@pytest.mark.parametrize("hold_on", ["Event", "Client", "Case", None])
@pytest.mark.parametrize("surface", sorted(BAN_SURFACES))
def test_timeline_marks_held_house_bans(
    client, facility, admin_user, staff_user, client_identified, case_open, surface, hold_on
):
    ban_type = DocumentType.objects.create(
        facility=facility,
        name="Hausverbot",
        system_type=DocumentType.SystemType.BAN,
        min_contact_stage=Client.ContactStage.IDENTIFIED,
    )
    free = _person(facility, staff_user, "Frei-3169")
    held_ban, _free_ban = (
        Event.objects.create(
            facility=facility,
            client=person,
            case=case,
            document_type=ban_type,
            occurred_at=timezone.now(),
            created_by=staff_user,
        )
        for person, case in ((client_identified, case_open), (free, None))
    )
    PersonalDashboardLayout.objects.create(owner=staff_user, facility=facility, widgets=["feed"])
    path, query = BAN_SURFACES[surface]
    url = f"{path}{query or ''}"
    before = get(client, staff_user, url)
    assert compact(before) == []
    assert before.count('data-testid="feed-kind-badge"') == 2
    assert free.pseudonym in before

    if hold_on is not None:
        # Direct on the ban, inherited from its person or its case.
        hold(facility, admin_user, {"Event": held_ban, "Client": client_identified, "Case": case_open}[hold_on])
    content = get(client, staff_user, url)
    assert compact(content) == ([EXPECTED] if hold_on else [])
