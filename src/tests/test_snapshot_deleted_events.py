"""Monthly statistics keep counting events that a retention run deleted (Refs #2425).

The monthly aggregate is the anonymous remainder of the deleted events. A
deletion run must never lower an existing aggregate because events were
deleted — neither across several runs in the same month nor for events the
run deletes while their month is still running.
"""

from datetime import datetime, time, timedelta

import pytest
from django.core.management import CommandError, call_command
from django.db import transaction
from django.utils import timezone

from core.models import Event, Settings, StatisticsSnapshot
from tests._reporting_helpers import build_external_report_from_statistics


def _past_month_noon():
    """Noon on the 10th of a month that lies at least one full month back."""
    day = (timezone.localdate().replace(day=1) - timedelta(days=40)).replace(day=10)
    return timezone.make_aware(datetime.combine(day, time(12, 0)))


def _event(facility, doc_type, user, occurred_at, client=None):
    return Event.objects.create(
        facility=facility,
        client=client,
        document_type=doc_type,
        occurred_at=occurred_at,
        data_json={},
        is_anonymous=client is None,
        created_by=user,
    )


def _delete_and_carry(facility, event):
    """Mark ``event`` deleted and carry it, in one transaction like a retention run."""
    from core.services.dashboard import carry_deleted_event

    with transaction.atomic():
        Event.objects.filter(pk=event.pk).update(is_deleted=True)
        carry_deleted_event(facility, event)


@pytest.mark.django_db
class TestRetentionRunsKeepMonthlyCounts:
    def test_second_run_in_same_month_keeps_events_of_first_run(
        self, facility, staff_user, client_identified, doc_type_contact
    ):
        occurred_at = _past_month_noon()
        for _ in range(2):
            _event(facility, doc_type_contact, staff_user, occurred_at)
            _event(facility, doc_type_contact, staff_user, occurred_at, client=client_identified)
        settings_obj = Settings.objects.create(
            facility=facility,
            retention_anonymous_days=1,
            retention_identified_days=3650,
            retention_qualified_days=3650,
        )

        call_command("enforce_retention")
        snapshot = StatisticsSnapshot.objects.get(facility=facility, year=occurred_at.year, month=occurred_at.month)
        assert snapshot.data["total_contacts"] == 4
        assert Event.objects.filter(facility=facility, is_deleted=True).count() == 2

        settings_obj.retention_identified_days = 1
        settings_obj.save()
        call_command("enforce_retention")

        snapshot.refresh_from_db()
        assert Event.objects.filter(facility=facility, is_deleted=False).count() == 0
        assert snapshot.data["total_contacts"] == 4
        assert snapshot.data["by_contact_stage"]["anonym"] == 2
        assert snapshot.data["by_contact_stage"]["identifiziert"] == 2

    def test_events_deleted_while_month_runs_count_in_month_end_snapshot(
        self, facility, staff_user, client_identified, doc_type_contact, monkeypatch
    ):
        from core.services.dashboard import create_or_update_snapshot

        occurred_at = _past_month_noon()
        _event(facility, doc_type_contact, staff_user, occurred_at)
        _event(facility, doc_type_contact, staff_user, occurred_at, client=client_identified)
        Settings.objects.create(
            facility=facility,
            retention_anonymous_days=1,
            retention_identified_days=3650,
            retention_qualified_days=3650,
        )
        # The snapshot service sees the events' month as the running month,
        # as with a short deadline that deletes events before the month ends.
        running_day = timezone.localdate(occurred_at) + timedelta(days=5)
        monkeypatch.setattr("core.services.dashboard.snapshot.timezone.localdate", lambda *args: running_day)

        call_command("enforce_retention")
        monkeypatch.undo()
        assert Event.objects.filter(facility=facility, is_deleted=True).count() == 1

        # Month-end snapshot run, after the month has ended.
        create_or_update_snapshot(facility, occurred_at.year, occurred_at.month)

        snapshot = StatisticsSnapshot.objects.get(facility=facility, year=occurred_at.year, month=occurred_at.month)
        assert snapshot.data["total_contacts"] == 2
        assert snapshot.data["by_contact_stage"]["anonym"] == 1
        assert snapshot.data["by_contact_stage"]["identifiziert"] == 1

    def test_sample_report_payload_keeps_deleted_events(self, facility, staff_user, doc_type_contact):
        occurred_at = _past_month_noon()
        for _ in range(3):
            _event(facility, doc_type_contact, staff_user, occurred_at)
        settings_obj = Settings.objects.create(
            facility=facility,
            retention_anonymous_days=3650,
            retention_identified_days=3650,
            retention_qualified_days=3650,
        )
        call_command("create_statistics_snapshots", year=occurred_at.year, month=occurred_at.month)
        snapshot = StatisticsSnapshot.objects.get(facility=facility, year=occurred_at.year, month=occurred_at.month)
        before = snapshot.backend_data["sample-report-1"]["total"]
        assert before == 3

        settings_obj.retention_anonymous_days = 1
        settings_obj.save()
        call_command("enforce_retention")
        call_command("create_statistics_snapshots", year=occurred_at.year, month=occurred_at.month)

        snapshot.refresh_from_db()
        assert snapshot.backend_data["sample-report-1"]["total"] == before
        assert snapshot.data["total_contacts"] == 3


@pytest.mark.django_db
class TestRunningMonthRow:
    def test_deletion_in_running_month_writes_its_row(self, facility, staff_user, doc_type_contact):
        event = _event(facility, doc_type_contact, staff_user, timezone.now())
        today = timezone.localdate()

        _delete_and_carry(facility, event)

        snapshot = StatisticsSnapshot.objects.get(facility=facility, year=today.year, month=today.month)
        assert snapshot.data["total_contacts"] == 1
        assert snapshot.backend_data["_deleted"]["_statistics"]["total_contacts"] == 1

    def test_lead_card_names_latest_completed_month(self, facility, lead_user):
        from core.services.dashboard import lead_dashboard_context

        today = timezone.localdate()
        completed = StatisticsSnapshot.objects.create(facility=facility, year=2024, month=6, data={})
        StatisticsSnapshot.objects.create(facility=facility, year=today.year, month=today.month, data={})

        assert lead_dashboard_context(lead_user, facility)["last_snapshot"] == completed


@pytest.mark.django_db
class TestCarryDeletedEvent:
    def test_events_of_one_month_add_up(self, facility, staff_user, doc_type_contact):
        occurred_at = _past_month_noon()
        events = [_event(facility, doc_type_contact, staff_user, occurred_at + timedelta(hours=h)) for h in range(3)]

        for event in events:
            _delete_and_carry(facility, event)

        snapshot = StatisticsSnapshot.objects.get(facility=facility)
        assert snapshot.data["total_contacts"] == 3
        assert snapshot.backend_data["_deleted"]["_statistics"]["total_contacts"] == 3

    def test_existing_row_keeps_its_counts_and_extends_the_carry(self, facility, staff_user, doc_type_contact):
        from core.services.dashboard import create_or_update_snapshot

        occurred_at = _past_month_noon()
        first = _event(facility, doc_type_contact, staff_user, occurred_at)
        _event(facility, doc_type_contact, staff_user, occurred_at)
        create_or_update_snapshot(facility, occurred_at.year, occurred_at.month)

        _delete_and_carry(facility, first)

        snapshot = StatisticsSnapshot.objects.get(facility=facility)
        assert snapshot.data["total_contacts"] == 2
        assert snapshot.backend_data["sample-report-1"]["total"] == 2
        assert snapshot.backend_data["_deleted"]["_statistics"]["total_contacts"] == 1
        assert snapshot.backend_data["_deleted"]["sample-report-1"]["total"] == 1

    def test_later_runs_add_to_carry_and_keep_persons_a_lower_bound(
        self, facility, staff_user, client_identified, doc_type_contact
    ):
        occurred_at = _past_month_noon()
        first = _event(facility, doc_type_contact, staff_user, occurred_at, client=client_identified)
        second = _event(facility, doc_type_contact, staff_user, occurred_at, client=client_identified)
        for event in (first, second):
            _delete_and_carry(facility, event)

        data = StatisticsSnapshot.objects.get(facility=facility).data
        assert data["total_contacts"] == 2
        assert data["by_contact_stage"] == {"anonym": 0, "identifiziert": 2, "qualifiziert": 0}
        # One person behind both events: never summed to 2.
        assert data["persons_by_contact_stage"]["identifiziert"] == 1
        assert [(row["count"], row["persons"]) for row in data["by_age_cluster"]] == [(2, 1)]

    def test_failing_backend_rolls_back_and_keeps_earlier_carry(
        self, facility, staff_user, doc_type_contact, monkeypatch
    ):
        from core.reporting.backends.sample_report_1 import SampleReport1Backend
        from core.services.dashboard.snapshot import SnapshotCarryError

        occurred_at = _past_month_noon()
        first = _event(facility, doc_type_contact, staff_user, occurred_at)
        second = _event(facility, doc_type_contact, staff_user, occurred_at)
        _delete_and_carry(facility, first)

        live_summary = SampleReport1Backend.summarize_events

        def broken_for_deleted(self, events):
            # The live payload (``build_dataset``) keeps working.
            if events.filter(is_deleted=True).exists():
                raise RuntimeError("boom")
            return live_summary(self, events)

        monkeypatch.setattr(SampleReport1Backend, "summarize_events", broken_for_deleted)
        with pytest.raises(SnapshotCarryError):
            _delete_and_carry(facility, second)

        backend_data = StatisticsSnapshot.objects.get(facility=facility).backend_data
        assert "_errors" not in backend_data
        assert backend_data["_deleted"]["sample-report-1"]["total"] == 1
        assert backend_data["_deleted"]["_statistics"]["total_contacts"] == 1
        assert Event.objects.get(pk=second.pk).is_deleted is False

    def test_backend_without_summary_hook_fails_the_carry(self, facility, staff_user, doc_type_contact, monkeypatch):
        from core.reporting.backends.sample_report_1 import SampleReport1Backend
        from core.reporting.base import DatasetBackend
        from core.services.dashboard.snapshot import SnapshotCarryError

        occurred_at = _past_month_noon()
        first = _event(facility, doc_type_contact, staff_user, occurred_at)
        second = _event(facility, doc_type_contact, staff_user, occurred_at)
        _delete_and_carry(facility, first)

        live_summary = SampleReport1Backend.summarize_events

        def no_summary_for_deleted(self, events):
            if events.filter(is_deleted=True).exists():
                return DatasetBackend.summarize_events(self, events)
            return live_summary(self, events)

        monkeypatch.setattr(SampleReport1Backend, "summarize_events", no_summary_for_deleted)
        with pytest.raises(SnapshotCarryError):
            _delete_and_carry(facility, second)

        backend_data = StatisticsSnapshot.objects.get(facility=facility).backend_data
        assert backend_data["_deleted"]["sample-report-1"]["total"] == 1
        assert Event.objects.get(pk=second.pk).is_deleted is False

    def test_every_snapshot_backend_can_summarize_deleted_events(self):
        from core.reporting.base import DatasetBackend
        from core.reporting.registry import get_backends
        from core.services.dashboard.snapshot import _SUMMARY_MERGERS

        snapshot_backends = [backend for backend in get_backends() if backend.snapshot_enabled]
        assert snapshot_backends
        for backend in snapshot_backends:
            assert type(backend).summarize_events is not DatasetBackend.summarize_events, backend.slug
            assert backend.slug in _SUMMARY_MERGERS, backend.slug


@pytest.mark.django_db
class TestRetentionCommandCarry:
    def _setup(self, facility, staff_user, doc_type_contact):
        occurred_at = _past_month_noon()
        _event(facility, doc_type_contact, staff_user, occurred_at)
        Settings.objects.create(
            facility=facility,
            retention_anonymous_days=1,
            retention_identified_days=3650,
            retention_qualified_days=3650,
        )
        return occurred_at

    def test_event_left_live_by_the_run_is_not_carried(self, facility, staff_user, doc_type_contact, monkeypatch):
        self._setup(facility, staff_user, doc_type_contact)
        monkeypatch.setattr(
            "core.management.commands.enforce_retention.process_facility_retention",
            lambda *args, **kwargs: {"count": 0},
        )

        call_command("enforce_retention")

        assert not StatisticsSnapshot.objects.filter(facility=facility).exists()

    def test_dry_run_writes_no_snapshot(self, facility, staff_user, doc_type_contact):
        self._setup(facility, staff_user, doc_type_contact)

        call_command("enforce_retention", "--dry-run")

        assert not StatisticsSnapshot.objects.filter(facility=facility).exists()
        assert Event.objects.filter(facility=facility, is_deleted=False).count() == 1


@pytest.mark.django_db
class TestHistoricalSnapshotRefresh:
    def test_default_run_recomputes_late_and_changed_old_events(
        self,
        facility,
        staff_user,
        doc_type_contact,
        settings_obj,
    ):
        from core.services.dashboard import create_or_update_snapshot

        occurred_at = _past_month_noon() - timedelta(days=32)
        first = _event(facility, doc_type_contact, staff_user, occurred_at)
        create_or_update_snapshot(facility, occurred_at.year, occurred_at.month)
        _event(facility, doc_type_contact, staff_user, occurred_at)
        call_command("create_statistics_snapshots")
        row = StatisticsSnapshot.objects.get(facility=facility, year=occurred_at.year, month=occurred_at.month)
        assert row.data["total_contacts"] == 2
        assert row.backend_data["sample-report-1"]["total"] == 2
        first.is_deleted = True
        first.save(update_fields=["is_deleted"])
        call_command("create_statistics_snapshots")
        row.refresh_from_db()
        assert row.data["total_contacts"] == 1

    def test_carry_and_late_live_event_are_counted_once_with_safe_person_bounds(
        self,
        facility,
        staff_user,
        client_identified,
        doc_type_contact,
        settings_obj,
    ):
        from core.services.dashboard import create_or_update_snapshot

        occurred_at = _past_month_noon()
        first = _event(facility, doc_type_contact, staff_user, occurred_at, client_identified)
        create_or_update_snapshot(facility, occurred_at.year, occurred_at.month)
        _delete_and_carry(facility, first)
        second = _event(facility, doc_type_contact, staff_user, occurred_at, client_identified)
        _delete_and_carry(facility, second)
        row = StatisticsSnapshot.objects.get(facility=facility, year=occurred_at.year, month=occurred_at.month)
        assert row.data["total_contacts"] == 2
        assert row.backend_data["sample-report-1"]["total"] == 2
        live_events = [_event(facility, doc_type_contact, staff_user, occurred_at, client_identified) for _ in range(4)]
        for _ in range(2):
            call_command("create_statistics_snapshots")
            row.refresh_from_db()
            assert row.data["total_contacts"] == 6
            assert row.backend_data["sample-report-1"]["total"] == 6
            assert row.data["by_contact_stage"]["identifiziert"] == 6
            assert row.data["by_document_type"][0]["count"] == 6
            assert row.data["persons_by_contact_stage"]["identifiziert"] == 1
            assert row.data["by_age_cluster"][0]["persons"] == 1
            published = build_external_report_from_statistics(facility, row.data)
            assert "by_contact_stage" not in published
            assert "by_age_cluster" not in published
        for event in live_events:
            _delete_and_carry(facility, event)
        row.refresh_from_db()
        assert row.data["total_contacts"] == 6

    def test_backfill_includes_carry_only_and_snapshot_only_months(
        self,
        facility,
        staff_user,
        doc_type_contact,
        settings_obj,
    ):
        from io import StringIO

        occurred_at = _past_month_noon()
        event = _event(facility, doc_type_contact, staff_user, occurred_at)
        _delete_and_carry(facility, event)
        earlier = occurred_at - timedelta(days=40)
        StatisticsSnapshot.objects.create(facility=facility, year=earlier.year, month=earlier.month, data={})
        output = StringIO()
        call_command("create_statistics_snapshots", backfill=True, stdout=output)
        assert f"Snapshot: {facility.name} {occurred_at.year}/{occurred_at.month:02d}" in output.getvalue()
        assert f"Snapshot: {facility.name} {earlier.year}/{earlier.month:02d}" in output.getvalue()
        assert (
            StatisticsSnapshot.objects.get(facility=facility, year=occurred_at.year, month=occurred_at.month).data[
                "total_contacts"
            ]
            == 1
        )

    def test_timestamp_only_changes_when_published_values_change(
        self,
        facility,
        staff_user,
        doc_type_contact,
    ):
        from core.services.dashboard import create_or_update_snapshot

        occurred_at = _past_month_noon()
        first = _event(facility, doc_type_contact, staff_user, occurred_at)
        counted_live = _event(facility, doc_type_contact, staff_user, occurred_at)
        create_or_update_snapshot(facility, occurred_at.year, occurred_at.month)
        _delete_and_carry(facility, first)
        row = StatisticsSnapshot.objects.get(facility=facility)
        original = row.updated_at
        create_or_update_snapshot(facility, occurred_at.year, occurred_at.month)
        row.refresh_from_db()
        assert row.updated_at == original
        _delete_and_carry(facility, counted_live)
        row.refresh_from_db()
        assert row.updated_at == original
        second = _event(facility, doc_type_contact, staff_user, occurred_at)
        _delete_and_carry(facility, second)
        row.refresh_from_db()
        assert row.data["total_contacts"] == 3
        assert row.updated_at > original

    def test_failed_recomputation_rolls_back_retention_deletion_and_history(
        self,
        facility,
        staff_user,
        doc_type_contact,
        monkeypatch,
    ):
        from core.models import EventHistory
        from core.services.dashboard import create_or_update_snapshot

        occurred_at = _past_month_noon()
        _event(facility, doc_type_contact, staff_user, occurred_at)
        create_or_update_snapshot(facility, occurred_at.year, occurred_at.month)
        _event(facility, doc_type_contact, staff_user, occurred_at)
        Settings.objects.create(
            facility=facility,
            retention_anonymous_days=1,
            retention_identified_days=3650,
            retention_qualified_days=3650,
        )
        row = StatisticsSnapshot.objects.get(facility=facility)
        before_data, before_backends, before_date = row.data, row.backend_data, row.updated_at

        def fail_recomputation(*args, **kwargs):
            raise RuntimeError("statistics recomputation unavailable")

        monkeypatch.setattr("core.services.dashboard.snapshot.get_statistics", fail_recomputation)
        # Refs #2583: the rolled-back deletion counts as a technical failure of the run.
        with pytest.raises(CommandError, match=r"2 event\(s\) kept"):
            call_command("enforce_retention")

        assert Event.objects.filter(facility=facility, is_deleted=True).count() == 0
        assert EventHistory.objects.filter(event__facility=facility, action=EventHistory.Action.DELETE).count() == 0
        row.refresh_from_db()
        assert row.data == before_data
        assert row.backend_data == before_backends
        assert row.updated_at == before_date


@pytest.mark.django_db
def test_rebuilt_snapshot_keeps_historical_type_after_name_reuse(facility, staff_user, doc_type_contact):
    from core.models import DocumentType
    from core.services.dashboard import create_or_update_snapshot

    occurred = timezone.now() - timedelta(days=40)
    original_name = doc_type_contact.name
    for _ in range(2):
        _delete_and_carry(facility, _event(facility, doc_type_contact, staff_user, occurred))
    doc_type_contact.name = "Beratung"
    doc_type_contact.save(update_fields=["name"])
    replacement = DocumentType.objects.create(facility=facility, name=original_name)
    _event(facility, replacement, staff_user, occurred)
    month = timezone.localtime(occurred)

    create_or_update_snapshot(facility, month.year, month.month)

    snapshot = StatisticsSnapshot.objects.get(facility=facility, year=month.year, month=month.month)
    assert {row["document_type_id"]: (row["name"], row["count"]) for row in snapshot.data["by_document_type"]} == {
        str(doc_type_contact.pk): ("Beratung", 2),
        str(replacement.pk): (original_name, 1),
    }


@pytest.mark.django_db
def test_retention_recomputes_month_once_for_multiple_events(facility, staff_user, doc_type_contact, monkeypatch):
    from unittest.mock import Mock

    from core.retention.enforcement import _soft_delete_events
    from core.services.dashboard import snapshot

    first = _past_month_noon()
    for offset in (0, 1, 2):
        _event(facility, doc_type_contact, staff_user, first + timedelta(days=offset))
    recompute = Mock(wraps=snapshot._recompute_locked_row)
    monkeypatch.setattr(snapshot, "_recompute_locked_row", recompute)

    events = Event.objects.filter(facility=facility, is_deleted=False)
    count, _ = _soft_delete_events(events, facility, "anonymous", 1)

    assert count == 3
    recompute.assert_called_once()
    row = StatisticsSnapshot.objects.get(facility=facility, year=first.year, month=first.month)
    assert row.data["total_contacts"] == 3
    assert row.backend_data["sample-report-1"]["total"] == 3
    assert _soft_delete_events(events, facility, "anonymous", 1) == (0, [])
    recompute.assert_called_once()


@pytest.mark.django_db
def test_rebuild_does_not_assign_idless_carry_to_a_reused_type_name(facility, staff_user, doc_type_contact):
    occurred = _past_month_noon()
    _delete_and_carry(facility, _event(facility, doc_type_contact, staff_user, occurred))
    snapshot = StatisticsSnapshot.objects.get(facility=facility)
    old_counts = snapshot.backend_data["_deleted"]["_statistics"]["by_document_type"]
    old_counts[0].pop("document_type_id")
    snapshot.save(update_fields=["backend_data"])

    original_name = doc_type_contact.name
    doc_type_contact.name = "Umbenannter Typ"
    doc_type_contact.save(update_fields=["name"])
    from core.models import DocumentType

    replacement = DocumentType.objects.create(facility=facility, name=original_name)
    _delete_and_carry(facility, _event(facility, replacement, staff_user, occurred))

    snapshot.refresh_from_db()
    assert {row["document_type_id"]: row["count"] for row in snapshot.data["by_document_type"]} == {
        "": 1,
        str(replacement.pk): 1,
    }
