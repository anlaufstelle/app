"""Shortened lists cut entries of one instant by a fixed order (Refs #3368).

Entries can share every timestamp, for example after an import. Without a last, unique sort
field the database decides anew on each request which of them fall under the limit.
"""

from datetime import datetime, time, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from core.models import Activity, Event, WorkItem
from core.services.case.handover import build_handover_summary
from core.services.events import build_feed_items
from core.services.events.crud import create_event, soft_delete_event
from core.services.zeitstrom_filters import ZeitstromState
from core.services.zeitstrom_watch import _feed_projection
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
