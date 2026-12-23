"""Tests for handover summary service."""

from datetime import datetime, time, timedelta
from uuid import UUID

import pytest
from django.utils import timezone

from core.models import DocumentType, Event, TimeFilter, WorkItem
from core.services.case import build_handover_summary
from core.services.case.handover import _collect_stats


@pytest.fixture
def time_filter_frueh(facility):
    return TimeFilter.objects.create(
        facility=facility,
        label="Fruhdienst",
        start_time=time(0, 0),
        end_time=time(23, 59),
        sort_order=0,
    )


@pytest.fixture
def doc_type_ban(facility):
    return DocumentType.objects.create(
        facility=facility,
        name="Hausverbot",
        sensitivity=DocumentType.Sensitivity.ELEVATED,
        system_type="ban",
        min_contact_stage="identified",
        color="red",
    )


@pytest.mark.django_db
class TestBuildHandoverSummary:
    def test_stats_aggregation(self, facility, staff_user, client_identified, doc_type_contact, time_filter_frueh):
        """Events and workitems in range are counted."""
        today = timezone.localdate()
        now = timezone.make_aware(datetime.combine(today, time(12, 0)))
        Event.objects.create(
            facility=facility,
            client=client_identified,
            document_type=doc_type_contact,
            occurred_at=now,
            data_json={},
            created_by=staff_user,
        )
        Event.objects.create(
            facility=facility,
            client=client_identified,
            document_type=doc_type_contact,
            occurred_at=now + timedelta(minutes=30),
            data_json={},
            created_by=staff_user,
        )

        result = build_handover_summary(facility, today, time_filter_frueh, staff_user)
        assert result["stats"]["events_total"] == 2
        assert result["shift_label"] == "Fruhdienst"

    def test_events_by_type_breakdown(
        self, facility, staff_user, client_identified, doc_type_contact, time_filter_frueh
    ):
        """Events are grouped by document type."""
        today = timezone.localdate()
        now = timezone.make_aware(datetime.combine(today, time(12, 0)))
        doc_type_contact.color = "indigo"
        doc_type_contact.save()
        Event.objects.create(
            facility=facility,
            client=client_identified,
            document_type=doc_type_contact,
            occurred_at=now,
            data_json={},
            created_by=staff_user,
        )
        result = build_handover_summary(facility, today, time_filter_frueh, staff_user)
        by_type = result["stats"]["events_by_type"]
        assert len(by_type) == 1
        assert by_type[0]["document_type__name"] == "Kontakt"
        assert by_type[0]["count"] == 1

    def test_crisis_events_in_highlights(
        self, facility, staff_user, client_identified, doc_type_crisis, time_filter_frueh
    ):
        """Crisis events appear in highlights."""
        today = timezone.localdate()
        now = timezone.make_aware(datetime.combine(today, time(12, 0)))
        doc_type_crisis.system_type = "crisis"
        doc_type_crisis.save()
        Event.objects.create(
            facility=facility,
            client=client_identified,
            document_type=doc_type_crisis,
            occurred_at=now,
            data_json={},
            created_by=staff_user,
        )
        result = build_handover_summary(facility, today, time_filter_frueh, staff_user)
        crisis_highlights = [h for h in result["highlights"] if h["type"] == "crisis"]
        assert len(crisis_highlights) == 1

    def test_ban_events_in_highlights(self, facility, staff_user, client_identified, doc_type_ban, time_filter_frueh):
        """Ban events appear in highlights."""
        today = timezone.localdate()
        now = timezone.make_aware(datetime.combine(today, time(12, 0)))
        Event.objects.create(
            facility=facility,
            client=client_identified,
            document_type=doc_type_ban,
            occurred_at=now,
            data_json={},
            created_by=staff_user,
        )
        result = build_handover_summary(facility, today, time_filter_frueh, staff_user)
        ban_highlights = [h for h in result["highlights"] if h["type"] == "ban"]
        assert len(ban_highlights) == 1

    @pytest.mark.usefixtures("midday_clock")
    def test_urgent_tasks_in_highlights(self, facility, staff_user, client_identified, time_filter_frueh):
        """Urgent/important workitems created today appear in highlights."""
        today = timezone.localdate()
        # WorkItem.created_at is auto_now_add, so it is the pinned midday and lies inside the shift
        WorkItem.objects.create(
            facility=facility,
            client=client_identified,
            created_by=staff_user,
            item_type="task",
            status="open",
            priority="urgent",
            title="Dringend",
        )
        result = build_handover_summary(facility, today, time_filter_frueh, staff_user)
        task_highlights = [h for h in result["highlights"] if h["type"] == "task"]
        assert len(task_highlights) == 1

    def test_time_range_scoping(self, facility, staff_user, client_identified, doc_type_contact):
        """Events outside the time range are not counted."""
        today = timezone.localdate()
        # Narrow time filter: 09:00 - 11:00
        narrow_filter = TimeFilter.objects.create(
            facility=facility,
            label="Vormittag",
            start_time=time(9, 0),
            end_time=time(11, 0),
            sort_order=1,
        )
        in_range = timezone.make_aware(timezone.datetime(today.year, today.month, today.day, 10, 0))
        out_of_range = timezone.make_aware(timezone.datetime(today.year, today.month, today.day, 20, 0))
        # In range (10:00)
        Event.objects.create(
            facility=facility,
            client=client_identified,
            document_type=doc_type_contact,
            occurred_at=in_range,
            data_json={},
            created_by=staff_user,
        )
        # Out of range (20:00)
        Event.objects.create(
            facility=facility,
            client=client_identified,
            document_type=doc_type_contact,
            occurred_at=out_of_range,
            data_json={},
            created_by=staff_user,
        )
        result = build_handover_summary(facility, today, narrow_filter, staff_user)
        assert result["stats"]["events_total"] == 1

    def test_empty_shift(self, facility, staff_user, time_filter_frueh):
        """No items -> all stats zero, empty highlights."""
        today = timezone.localdate()
        result = build_handover_summary(facility, today, time_filter_frueh, staff_user)
        assert result["stats"]["events_total"] == 0
        assert result["highlights"] == []

    def test_no_general_open_tasks_list(self, facility, staff_user, client_identified, time_filter_frueh):
        """Refs #1139: Die Übergabe liefert keine allgemeine Aufgabenliste mehr.

        Offene Aufgaben gehören in die Aufgaben-Fokusbox (#1128) bzw. die
        Aufgabenübersicht. Übergaberelevante Aufgaben tauchen ausschließlich
        schichtbezogen in ``highlights`` auf.
        """
        WorkItem.objects.create(
            facility=facility,
            client=client_identified,
            created_by=staff_user,
            item_type="task",
            status="open",
            priority="normal",
            title="Allgemeine offene Aufgabe",
        )
        result = build_handover_summary(facility, timezone.localdate(), time_filter_frueh, staff_user)
        assert "open_tasks" not in result

    def test_full_day_without_filter(self, facility, staff_user, client_identified, doc_type_contact):
        """Without time_filter, summarizes the full day."""
        today = timezone.localdate()
        now = timezone.make_aware(datetime.combine(today, time(12, 0)))
        Event.objects.create(
            facility=facility,
            client=client_identified,
            document_type=doc_type_contact,
            occurred_at=now,
            data_json={},
            created_by=staff_user,
        )
        result = build_handover_summary(facility, today, None, staff_user)
        assert result["shift_label"] == "Ganzer Tag"
        assert result["shift_range"] == "00:00 – 23:59"
        assert result["stats"]["events_total"] == 1


@pytest.mark.django_db
class TestEventsByTypeOrder:
    """Types that are equally frequent keep one order; the rows stay grouped by name and color (Refs #3368)."""

    TIME_RANGE = tuple(timezone.make_aware(datetime(2026, 3, 10, hour)) for hour in (8, 20))

    def _rows(self, facility, events):
        for facility_, user, document_type, count in events:
            Event.objects.bulk_create(
                Event(
                    facility=facility_,
                    document_type=document_type,
                    occurred_at=self.TIME_RANGE[0] + timedelta(hours=1),
                    is_anonymous=True,
                    created_by=user,
                )
                for _ in range(count)
            )
        stats = _collect_stats(facility, Event.objects.all(), self.TIME_RANGE)
        return [tuple(row.values()) for row in stats["events_by_type"]]

    def test_equal_counts_follow_the_name(self, facility, staff_user):
        names = ["Kilo", "Alfa", "India", "Echo", "Golf", "Bravo", "Hotel", "Delta"]
        # The colors run against the names, so an order by color shows as well.
        types = [
            DocumentType.objects.create(facility=facility, name=name, color=f"{90 - ord(name[0])}") for name in names
        ]
        rows = self._rows(facility, [(facility, staff_user, kind, 3 if kind.name == "Hotel" else 2) for kind in types])
        assert [(name, count) for name, _color, count in rows] == [
            ("Hotel", 3),
            *((name, 2) for name in sorted(names) if name != "Hotel"),
        ]

    @pytest.mark.parametrize("colors", [("red", "blue"), ("blue", "red")])
    def test_types_of_one_name_follow_their_key(self, facility, other_facility, staff_user, colors):
        """The name is unique per facility only; the key decides, not the color."""
        low, high = (
            DocumentType.objects.create(pk=UUID(int=key), facility=owner, name="Kontakt", color=color)
            for key, owner, color in ((1, other_facility, colors[0]), (2, facility, colors[1]))
        )
        rows = self._rows(facility, [(facility, staff_user, high, 1), (other_facility, None, low, 1)])
        assert rows == [("Kontakt", colors[0], 1), ("Kontakt", colors[1], 1)]

    def test_sorting_by_key_splits_no_row(self, facility, other_facility, staff_user):
        same = [
            DocumentType.objects.create(facility=owner, name="Kontakt", color="red")
            for owner in (facility, other_facility)
        ]
        rows = self._rows(facility, [(facility, staff_user, same[0], 2), (other_facility, None, same[1], 1)])
        assert rows == [("Kontakt", "red", 3)]
