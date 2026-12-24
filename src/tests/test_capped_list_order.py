"""Shortened lists cut entries of one instant by a fixed order (Refs #3368).

Entries can share every timestamp, for example after an import. Without a last, unique sort
field the database decides anew on each request which of them fall under the limit.
"""

from datetime import datetime, time, timedelta
from uuid import uuid4

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import Activity, Case, Client, Event, OfflineClientRevocation, RecentClientVisit, WorkItem
from core.services.case.handover import build_handover_summary
from core.services.client import track_client_visit
from core.services.dashboard.statistics import get_statistics
from core.services.events import build_feed_items
from core.services.events.crud import create_event, soft_delete_event
from core.services.system import build_client_offline_bundle
from core.services.system.offline_revocation import list_offline_client_revocations
from core.services.zeitstrom_filters import ZeitstromState
from core.services.zeitstrom_watch import _feed_projection
from core.views.mixins import PaginatedListMixin
from tests._factories import make_document_type

pytestmark = pytest.mark.django_db

DAY = timezone.localdate()
INSTANT = timezone.make_aware(datetime.combine(DAY, time(12, 3)))
ENTRIES = 14


@pytest.fixture
def tied(facility, staff_user, client_identified, doc_type_contact):
    """Primary keys of ``ENTRIES`` entries per kind that share every timestamp."""

    def events(document_type):
        return [
            create_event(facility, staff_user, document_type, INSTANT, {}, client=client_identified)
            for _ in range(ENTRIES)
        ]

    keys = {
        "events": [event.pk for event in events(doc_type_contact)],
        "bans": [event.pk for event in events(make_document_type(facility=facility, name="Ban", system_type="ban"))],
        "crisis": [
            event.pk for event in events(make_document_type(facility=facility, name="Crisis", system_type="crisis"))
        ],
        "workitems": [
            WorkItem.objects.create(facility=facility, title=f"Task {n}", priority="urgent", created_by=staff_user).pk
            for n in range(ENTRIES)
        ],
    }
    for event in events(doc_type_contact):
        soft_delete_event(event, staff_user)
    Event.objects.update(created_at=INSTANT)
    WorkItem.objects.update(created_at=INSTANT)
    Activity.objects.exclude(verb=Activity.Verb.DELETED).update(occurred_at=INSTANT - timedelta(hours=1))
    deleted = Activity.objects.filter(verb=Activity.Verb.DELETED)
    deleted.update(occurred_at=INSTANT)
    keys["activities"] = list(deleted.values_list("pk", flat=True))
    return {kind: sorted(pks, reverse=True) for kind, pks in keys.items()}


@pytest.fixture
def limit(monkeypatch):
    monkeypatch.setattr("core.services.events.feed.FEED_MAX_PER_TYPE", 5)
    monkeypatch.setattr("core.services.zeitstrom_watch.FEED_MAX_PER_TYPE", 5)
    return 5


def watched(facility, user, kind, document_type_id=""):
    """Primary keys the change check of the feed compares, in its order."""
    state = ZeitstromState(
        target_date=DAY,
        time_filter=None,
        time_filters=(),
        live_context=None,
        feed_type=kind,
        doc_type_id=str(document_type_id),
        view="",
        local_date=DAY,
    )
    return [str(value[0]) for _, value in _feed_projection(facility, user, state)]


@pytest.mark.parametrize("kind", ["bans", "workitems", "activities"])
def test_feed_and_its_watch_cut_ties_by_primary_key(facility, staff_user, tied, limit, kind):
    expected = tied[kind][:limit]
    items = build_feed_items(facility, DAY, kind, user=staff_user)
    assert [item["object"].pk for item in items] == expected
    assert watched(facility, staff_user, kind) == [str(pk) for pk in expected]


def test_contacts_in_the_feed_and_its_watch_cut_ties_by_primary_key(
    facility, staff_user, doc_type_contact, tied, limit
):
    expected = tied["events"][:limit]
    items = build_feed_items(facility, DAY, "events", user=staff_user, document_type_id=doc_type_contact.pk)
    assert [item["object"].pk for item in items] == expected
    assert watched(facility, staff_user, "events", doc_type_contact.pk) == [str(pk) for pk in expected]


def test_handover_highlights_cut_ties_by_primary_key(facility, staff_user, tied):
    highlights = build_handover_summary(facility, DAY, None, staff_user)["highlights"]
    shown = {
        kind: [entry["object"].pk for entry in highlights if entry["type"] == kind]
        for kind in ("crisis", "ban", "task")
    }
    assert shown == {"crisis": tied["crisis"][:10], "ban": tied["bans"][:10], "task": tied["workitems"][:10]}


def test_every_limited_query_ends_with_the_primary_key(facility, staff_user, tied, limit):
    """The feed without a type filter reads every kind; none may leave ties to the database."""
    with CaptureQueriesContext(connection) as queries:
        build_feed_items(facility, DAY, "", user=staff_user)
        build_handover_summary(facility, DAY, None, staff_user)
    limited = [q["sql"] for q in queries if " ORDER BY " in q["sql"] and f" LIMIT {limit}" in q["sql"]]
    limited += [q["sql"] for q in queries if " ORDER BY " in q["sql"] and " LIMIT 10" in q["sql"]]
    assert len(limited) == 7, limited
    for sql in limited:
        assert sql.rsplit(" ORDER BY ", 1)[1].split(" LIMIT ")[0].endswith('."id" DESC'), sql


@pytest.fixture
def tied_clients(facility, staff_user):
    """Twelve people, last seen by the same person at the same moment."""
    people = [
        Client.objects.create(facility=facility, pseudonym=f"Tied-{n:02}", contact_stage="identified")
        for n in range(12)
    ]
    # The names must not follow the order of the rows, or a missing sort field stays unseen.
    RecentClientVisit.objects.bulk_create(
        [RecentClientVisit(user=staff_user, client=person, facility=facility) for person in reversed(people)]
    )
    RecentClientVisit.objects.update(visited_at=INSTANT)
    return people


def test_offline_bundle_cuts_ties_by_primary_key(facility, staff_user, client_identified, tied, monkeypatch):
    monkeypatch.setattr("core.services.system.offline.MAX_EVENTS_PER_BUNDLE", 5)
    for n in range(ENTRIES):
        Case.objects.create(facility=facility, client=client_identified, title=f"Case {n}")
    Case.objects.update(created_at=INSTANT)
    WorkItem.objects.update(client=client_identified)

    bundle = build_client_offline_bundle(staff_user, facility, client_identified)

    everything = Event.objects.filter(client=client_identified, is_deleted=False)
    expected = {
        "events": sorted(everything.values_list("pk", flat=True), reverse=True)[:5],
        "cases": sorted(Case.objects.values_list("pk", flat=True), reverse=True),
        "workitems": tied["workitems"],
    }
    assert {kind: [row["pk"] for row in bundle[kind]] for kind in expected} == {
        kind: [str(pk) for pk in pks] for kind, pks in expected.items()
    }


def test_offline_bundle_keeps_its_version_for_unchanged_data(client, facility, staff_user, client_identified, tied):
    """A rewritten row moves inside the table; that alone must not send the bundle again."""
    client.force_login(staff_user)
    url = reverse("core:offline_bundle", args=[client_identified.pk])
    first = client.get(url)
    assert first.status_code == 200
    for pk in tied["events"][::3]:
        Event.objects.filter(pk=pk).update(created_at=INSTANT)

    assert client.get(url, HTTP_IF_NONE_MATCH=first["ETag"]).status_code == 304


def test_profile_cuts_ties_by_primary_key(client, facility, staff_user, tied, tied_clients):
    done = [
        WorkItem.objects.create(
            facility=facility, title=f"Done {n}", status="done", created_by=staff_user, assigned_to=staff_user
        )
        for n in range(ENTRIES)
    ]
    WorkItem.objects.update(assigned_to=staff_user, created_at=INSTANT)
    WorkItem.objects.filter(status="done").update(completed_at=INSTANT)
    client.force_login(staff_user)

    context = client.get(reverse("core:account_profile")).context

    lists = ("recent_clients", "recent_events", "open_workitems", "done_workitems")
    own_events = Event.objects.filter(is_deleted=False).values_list("pk", flat=True)
    assert {name: [entry.pk for entry in context[name]] for name in lists} == {
        "recent_clients": sorted(RecentClientVisit.objects.values_list("pk", flat=True), reverse=True)[:8],
        "recent_events": sorted(own_events, reverse=True)[:10],
        "open_workitems": tied["workitems"][:10],
        "done_workitems": sorted((item.pk for item in done), reverse=True)[:5],
    }


def test_most_frequent_people_with_equal_counts_are_cut_by_name(
    facility, staff_user, doc_type_contact, client_identified, tied_clients
):
    for person in reversed(tied_clients):
        create_event(facility, staff_user, doc_type_contact, INSTANT, {}, client=person)
    for _ in range(2):
        create_event(facility, staff_user, doc_type_contact, INSTANT, {}, client=client_identified)

    rows = get_statistics(facility, DAY, DAY)["top_clients"]

    assert rows == [
        {"pseudonym": client_identified.pseudonym, "count": 2},
        *({"pseudonym": f"Tied-{n:02}", "count": 1} for n in range(4)),
    ]


def test_visits_beyond_the_limit_are_removed_by_primary_key(facility, staff_user, tied_clients, monkeypatch):
    monkeypatch.setattr("core.services.client.main.RECENT_VISIT_MAX_PER_USER", 5)
    RecentClientVisit.objects.update(visited_at=timezone.now() - timedelta(hours=1))
    tied = sorted(RecentClientVisit.objects.values_list("pk", flat=True), reverse=True)
    newest = Client.objects.create(facility=facility, pseudonym="Newest", contact_stage="identified")

    track_client_visit(staff_user, newest, facility)

    kept = RecentClientVisit.objects.exclude(client=newest).order_by("-pk")
    assert list(kept.values_list("pk", flat=True)) == tied[:4]


def test_revocations_beyond_the_limit_are_cut_by_primary_key(facility, monkeypatch):
    monkeypatch.setattr("core.services.system.offline_revocation.OFFLINE_REVOCATION_MAX_ENTRIES", 5)
    now = timezone.now()
    rows = OfflineClientRevocation.objects.bulk_create(
        [OfflineClientRevocation(facility=facility, client_pk=uuid4(), revoked_at=now) for _ in range(ENTRIES)]
    )
    expected = [str(row.client_pk) for row in sorted(rows, key=lambda row: row.pk, reverse=True)]

    assert list_offline_client_revocations(facility) == expected[:5]


@pytest.mark.parametrize(
    ("role", "url_name"),
    [
        ("lead_user", "case_list"),
        ("lead_user", "client_list"),
        ("lead_user", "event_list"),
        ("lead_user", "activity_list"),
        ("lead_user", "attachment_list"),
        ("lead_user", "deletion_request_list"),
        ("lead_user", "statistics_report_releases"),
        ("admin_user", "case_trash"),
        ("admin_user", "client_trash"),
        ("admin_user", "import_list"),
        ("admin_user", "audit_log"),
        ("admin_user", "facility_legal_hold_list"),
        ("admin_user", "config_quick_template_list"),
        ("super_admin_user", "system_audit_list"),
        ("super_admin_user", "system_legal_hold_list"),
    ],
)
def test_pages_of_a_list_end_with_the_primary_key(client, request, monkeypatch, role, url_name):
    """Otherwise an entry can appear on two pages and another one on none."""
    paged = []
    paginate = PaginatedListMixin.paginate

    def record(self, queryset, request):
        paged.append(str(queryset.query))
        return paginate(self, queryset, request)

    monkeypatch.setattr(PaginatedListMixin, "paginate", record)
    client.force_login(request.getfixturevalue(role))

    assert client.get(reverse(f"core:{url_name}")).status_code == 200

    [sql] = paged
    assert sql.rsplit(" ORDER BY ", 1)[1].split(", ")[-1].endswith(('."id" DESC', '."id" ASC'))


def test_statistics_order_types_with_equal_counts_by_name(facility, staff_user, doc_type_contact):
    names = [f"Type {n:02}" for n in range(12)]
    for name in reversed(names):
        create_event(facility, staff_user, make_document_type(facility=facility, name=name), INSTANT, {})
    for _ in range(2):
        create_event(facility, staff_user, doc_type_contact, INSTANT, {})

    rows = get_statistics(facility, DAY, DAY)["by_document_type"]

    assert [(row["name"], row["count"]) for row in rows] == [(doc_type_contact.name, 2), *((name, 1) for name in names)]


def test_statistics_order_age_groups_with_equal_counts_by_group(facility, staff_user, doc_type_contact):
    for cluster, contacts in [("unknown", 1), ("u18", 1), ("27_plus", 3), ("18_26", 1)]:
        person = Client.objects.create(
            facility=facility, pseudonym=f"Age-{cluster}", contact_stage="identified", age_cluster=cluster
        )
        for _ in range(contacts):
            create_event(facility, staff_user, doc_type_contact, INSTANT, {}, client=person)

    rows = get_statistics(facility, DAY, DAY)["by_age_cluster"]

    assert [(row["cluster"], row["count"], row["persons"]) for row in rows] == [
        ("27_plus", 3, 1),
        ("18_26", 1, 1),
        ("u18", 1, 1),
        ("unknown", 1, 1),
    ]


def test_statistics_groups_are_sorted_by_what_they_are_grouped_by(facility, staff_user, tied):
    """The last sort field is unique per row and must not split a group."""
    with CaptureQueriesContext(connection) as queries:
        get_statistics(facility, DAY, DAY)

    grouped = [q["sql"] for q in queries if " GROUP BY " in q["sql"] and " ORDER BY " in q["sql"]]
    by_type, by_age, _people = (sql.split(" GROUP BY ")[1].split(" LIMIT ")[0] for sql in grouped)
    assert by_type == "1, 2 ORDER BY 3 DESC, 2 ASC, 1 ASC"
    assert by_age == "1 ORDER BY 2 DESC, 1 ASC"
