"""Perf-Tests fuer den Zeitstrom-Feed (Refs #740, Refs #713).

Verifiziert, dass die Feed-Funktionen ``build_feed_items`` und
``enrich_events_with_preview`` eine **konstante** Anzahl von Queries
ausfuehren — unabhaengig von der Anzahl der Events / WorkItems / etc.
Ohne ``select_related``/``prefetch_related`` wachsen die Queries
linear mit N (N+1-Klassiker).
"""

from datetime import timedelta

import pytest
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import DocumentType, Event, WorkItem
from core.modules import facility_features
from core.services.events import build_feed_items


def _create_events(facility, doc_type, user, count, when):
    """Bulk-create N events mit identischen Eckdaten — fuer Query-Count-Tests."""
    events = []
    for i in range(count):
        events.append(
            Event.objects.create(
                facility=facility,
                document_type=doc_type,
                occurred_at=when,
                data_json={"note": f"event-{i}"},
                created_by=user,
            )
        )
    return events


@pytest.fixture
def normal_doc_type(facility):
    return DocumentType.objects.create(
        facility=facility,
        name="Kontakt",
        sensitivity=DocumentType.Sensitivity.NORMAL,
    )


@pytest.mark.django_db
class TestFeedQueryCount:
    """Anzahl Queries unabhaengig von N — bestaetigt Prefetch-Strategie."""

    def test_build_feed_items_query_count_constant(self, facility, normal_doc_type, admin_user):
        from django.db import connection

        # ``timezone.localtime()`` statt ``.now()``: ``build_feed_items``
        # konvertiert ``target_date`` in ``settings.TIME_ZONE`` (Berlin),
        # ``when.date()`` muss daher auch Berlin-Date sein — sonst fallen
        # die um 23-24 UTC erzeugten Events aus dem Range (#939).
        when = timezone.localtime()
        # Baseline: 5 Events
        _create_events(facility, normal_doc_type, admin_user, 5, when)
        with CaptureQueriesContext(connection) as ctx_small:
            feed_small = build_feed_items(facility, when.date(), "events", user=admin_user)
        assert len(feed_small) == 5
        small_queries = len(ctx_small.captured_queries)

        # 50 Events
        _create_events(facility, normal_doc_type, admin_user, 45, when)
        with CaptureQueriesContext(connection) as ctx_large:
            feed_large = build_feed_items(facility, when.date(), "events", user=admin_user)
        assert len(feed_large) == 50
        large_queries = len(ctx_large.captured_queries)

        # Erlaubte Drift: kleine Anzahl konstanter Zusatz-Queries (z.B.
        # Sensitivity-Lookups), aber NICHT linear in N.
        assert large_queries <= small_queries + 5, (
            f"build_feed_items skaliert nicht-konstant: "
            f"5 Events => {small_queries} Queries, 50 Events => {large_queries}. "
            f"Differenz {large_queries - small_queries} > 5 deutet auf N+1 hin."
        )


@pytest.mark.django_db
class TestZeitstromViewQueryCount:
    """Volle Zeitstrom-View (inkl. Sidebar-WorkItems) — Sidebar war
    pre-Refs #740 ohne select_related, ist jetzt mit drin."""

    def test_zeitstrom_index_query_count_constant(
        self, client, facility, normal_doc_type, admin_user, client_identified
    ):
        from django.db import connection

        client.force_login(admin_user)
        # Baseline: 1 WorkItem im Sidebar
        WorkItem.objects.create(
            facility=facility,
            created_by=admin_user,
            client=client_identified,
            title="Sidebar-Aufgabe 1",
            status=WorkItem.Status.OPEN,
        )
        with CaptureQueriesContext(connection) as ctx_small:
            response = client.get(reverse("core:zeitstrom"))
        assert response.status_code == 200
        small_queries = len(ctx_small.captured_queries)

        # 5 WorkItems (Sidebar zeigt max 5)
        for i in range(4):
            WorkItem.objects.create(
                facility=facility,
                created_by=admin_user,
                client=client_identified,
                title=f"Sidebar-Aufgabe {i + 2}",
                status=WorkItem.Status.OPEN,
                created_at=timezone.now() - timedelta(minutes=i),
            )
        with CaptureQueriesContext(connection) as ctx_large:
            response = client.get(reverse("core:zeitstrom"))
        assert response.status_code == 200
        large_queries = len(ctx_large.captured_queries)

        assert large_queries <= small_queries + 3, (
            f"Zeitstrom-View Sidebar skaliert nicht-konstant: "
            f"1 WorkItem => {small_queries} Queries, 5 WorkItems => {large_queries}. "
            f"Differenz {large_queries - small_queries} > 3 deutet auf N+1 hin "
            f"(Sidebar muss select_related('client', 'assigned_to') haben)."
        )

    def test_staff_cockpit_query_count_constant(self, client, facility, normal_doc_type, staff_user, client_identified):
        from django.db import connection

        client.force_login(staff_user)
        WorkItem.objects.create(
            facility=facility,
            created_by=staff_user,
            client=client_identified,
            title="A1",
            status=WorkItem.Status.OPEN,
            assigned_to=staff_user,
        )
        with CaptureQueriesContext(connection) as ctx_small:
            assert client.get(reverse("core:zeitstrom")).status_code == 200
        small = len(ctx_small.captured_queries)

        for i in range(8):
            WorkItem.objects.create(
                facility=facility,
                created_by=staff_user,
                client=client_identified,
                title=f"A{i + 2}",
                status=WorkItem.Status.OPEN,
                assigned_to=staff_user,
            )
        with CaptureQueriesContext(connection) as ctx_large:
            assert client.get(reverse("core:zeitstrom")).status_code == 200
        large = len(ctx_large.captured_queries)

        assert large <= small + 3, f"staff-Cockpit skaliert nicht-konstant: {small} -> {large} Queries."


@pytest.mark.django_db
@pytest.mark.parametrize("hours,type_count,per_type", [(1, 1, 250), (6, 1, 40), (6, 3, 20)])
def test_hourly_tallies_add_only_one_feed_query(facility, normal_doc_type, staff_user, hours, type_count, per_type):
    from django.db import connection

    when = timezone.now().replace(hour=8, minute=0, second=0, microsecond=0)
    types = [normal_doc_type] + [
        DocumentType.objects.create(facility=facility, name=f"Scale type {index}") for index in range(type_count - 1)
    ]
    Event.objects.bulk_create(
        [
            Event(
                facility=facility,
                document_type=doc_type,
                created_by=staff_user,
                occurred_at=when + timedelta(hours=hour),
                is_anonymous=True,
                created_via=Event.CreatedVia.TALLY,
            )
            for hour in range(hours)
            for doc_type in types
            for _ in range(per_type)
        ]
    )
    # Refs #2789: a request reads the module switches once (cached on its facility) before any service.
    facility_features(facility)
    with CaptureQueriesContext(connection) as captured:
        items = build_feed_items(facility, timezone.localdate(when), "events", user=staff_user)
    assert len(captured) <= 2  # One standard-event read plus one grouped read.
    groups = [i["object"] for i in items if i["type"] == "tally_group"]
    assert [group["total"] for group in groups] == [type_count * per_type] * hours
    assert all(len(group["types"]) == type_count for group in groups)


@pytest.mark.django_db
def test_tally_watch_queries_stay_constant_across_hours_and_types(client, facility, staff_user):
    from django.db import connection

    from core.services.zeitstrom_watch import build_zeitstrom_page_scope
    from tests.test_zeitstrom_watch import _watch

    when = timezone.now().replace(hour=8, minute=0, second=0, microsecond=0)
    types = [DocumentType.objects.create(facility=facility, name=f"Watch scale {index}") for index in range(3)]
    Event.objects.create(
        facility=facility,
        document_type=types[0],
        created_by=staff_user,
        occurred_at=when,
        is_anonymous=True,
        created_via=Event.CreatedVia.TALLY,
    )
    client.force_login(staff_user)
    params = {"date": timezone.localdate(when).isoformat(), "time_filter": "all", "type": "events"}
    scope = build_zeitstrom_page_scope(staff_user, facility)
    # Warm request-level caches before comparing the two data sizes.
    assert _watch(client, params=params, scope=scope).status_code == 200
    with CaptureQueriesContext(connection) as one:
        before = _watch(client, params=params, scope=scope)
    assert before.status_code == 200
    Event.objects.bulk_create(
        [
            Event(
                facility=facility,
                document_type=doc_type,
                created_by=staff_user,
                occurred_at=when + timedelta(hours=hour),
                is_anonymous=True,
                created_via=Event.CreatedVia.TALLY,
            )
            for hour in range(6)
            for doc_type in types
            for _ in range(20)
        ]
    )
    with CaptureQueriesContext(connection) as many:
        after = _watch(client, params=params, scope=scope)
    assert after.status_code == 200
    assert before.json()["validators"]["feed"] != after.json()["validators"]["feed"]
    assert len(many) == len(one), f"Watch queries grew across tally hours/types: {len(one)} -> {len(many)}"
    assert len(many) <= 21
