"""Tests for retention proposals, legal holds, dashboard views, and enforce_retention --propose."""

from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from io import StringIO
from unittest import mock

import pytest
from django.contrib import messages
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError
from django.urls import reverse
from django.utils import timezone

from core.constants import RETENTION_URGENCY_RED_DAYS
from core.models import AuditLog, Event, LegalHold, RetentionProposal, Settings
from core.models.settings import (
    DEFAULT_RETENTION_ANONYMOUS_DAYS,
    DEFAULT_RETENTION_IDENTIFIED_DAYS,
    DEFAULT_RETENTION_QUALIFIED_DAYS,
)
from core.retention.legal_holds import (
    create_legal_hold,
    dismiss_legal_hold,
    get_active_hold_target_ids,
    has_active_hold,
)

# Private dashboard-context helpers (#1161): imported directly from the
# implementation module — the service facade only re-exports public symbols.
from core.retention.proposals import (
    DASHBOARD_CATEGORY_LABELS,
    _category_cards,
    _retention_settings_for,
    _status_counts,
    annotate_urgency,
    approve_proposal,
    build_retention_dashboard_context,
    cleanup_stale_proposals,
    create_proposal,
)
from tests._retention_approval_helpers import prime_first_approval

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def settings_obj(facility):
    return Settings.objects.create(
        facility=facility,
        retention_anonymous_days=DEFAULT_RETENTION_ANONYMOUS_DAYS,
        retention_identified_days=DEFAULT_RETENTION_IDENTIFIED_DAYS,
        retention_qualified_days=DEFAULT_RETENTION_QUALIFIED_DAYS,
    )


@pytest.fixture
def old_anonymous_event(facility, doc_type_contact, staff_user):
    """Anonymous event older than 90 days."""
    return Event.objects.create(
        facility=facility,
        document_type=doc_type_contact,
        occurred_at=timezone.now() - timedelta(days=100),
        data_json={"dauer": 5},
        is_anonymous=True,
        created_by=staff_user,
    )


@pytest.fixture
def proposal(facility, old_anonymous_event):
    return RetentionProposal.objects.create(
        facility=facility,
        target_type=RetentionProposal.TargetType.EVENT,
        target_id=old_anonymous_event.pk,
        deletion_due_at=date.today() + timedelta(days=10),
        status=RetentionProposal.Status.PENDING,
        details={"pseudonym": None, "document_type": "Kontakt"},
        retention_category="anonymous",
    )


# ---------------------------------------------------------------------------
# Model Tests
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestRetentionProposalModel:
    def test_unique_active_proposal(self, facility, old_anonymous_event):
        """Cannot create two active proposals for the same target."""
        RetentionProposal.objects.create(
            facility=facility,
            target_type=RetentionProposal.TargetType.EVENT,
            target_id=old_anonymous_event.pk,
            deletion_due_at=date.today(),
            status=RetentionProposal.Status.PENDING,
            retention_category="anonymous",
        )
        with pytest.raises(IntegrityError):
            RetentionProposal.objects.create(
                facility=facility,
                target_type=RetentionProposal.TargetType.EVENT,
                target_id=old_anonymous_event.pk,
                deletion_due_at=date.today(),
                status=RetentionProposal.Status.HELD,
                retention_category="anonymous",
            )

    def test_approved_allows_new_pending(self, facility, old_anonymous_event):
        """An approved proposal does not block a new pending one."""
        RetentionProposal.objects.create(
            facility=facility,
            target_type=RetentionProposal.TargetType.EVENT,
            target_id=old_anonymous_event.pk,
            deletion_due_at=date.today(),
            status=RetentionProposal.Status.APPROVED,
            retention_category="anonymous",
        )
        p2 = RetentionProposal.objects.create(
            facility=facility,
            target_type=RetentionProposal.TargetType.EVENT,
            target_id=old_anonymous_event.pk,
            deletion_due_at=date.today(),
            status=RetentionProposal.Status.PENDING,
            retention_category="anonymous",
        )
        assert p2.pk is not None


@pytest.mark.django_db
class TestLegalHoldModel:
    def test_is_active_true(self, facility, lead_user, old_anonymous_event):
        hold = LegalHold.objects.create(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            reason="Test",
            created_by=lead_user,
        )
        assert hold.is_active is True

    def test_is_active_dismissed(self, facility, lead_user, old_anonymous_event):
        hold = LegalHold.objects.create(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            reason="Test",
            created_by=lead_user,
            dismissed_at=timezone.now(),
            dismissed_by=lead_user,
        )
        assert hold.is_active is False

    def test_is_active_expired(self, facility, lead_user, old_anonymous_event):
        hold = LegalHold.objects.create(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            reason="Test",
            expires_at=date.today() - timedelta(days=1),
            created_by=lead_user,
        )
        assert hold.is_active is False

    def test_is_active_future_expiry(self, facility, lead_user, old_anonymous_event):
        hold = LegalHold.objects.create(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            reason="Test",
            expires_at=date.today() + timedelta(days=30),
            created_by=lead_user,
        )
        assert hold.is_active is True


# ---------------------------------------------------------------------------
# Service Tests
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestCreateProposal:
    def test_creates_new_proposal(self, facility, old_anonymous_event):
        p, created = create_proposal(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            deletion_due_at=date.today(),
            details={"test": True},
            category="anonymous",
        )
        assert created is True
        assert p.status == RetentionProposal.Status.PENDING

    def test_idempotent(self, facility, old_anonymous_event):
        p1, c1 = create_proposal(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            deletion_due_at=date.today(),
            details={},
            category="anonymous",
        )
        p2, c2 = create_proposal(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            deletion_due_at=date.today(),
            details={},
            category="anonymous",
        )
        assert c1 is True
        assert c2 is False
        assert p1.pk == p2.pk

    def test_idempotent_with_deferred_proposal(self, facility, old_anonymous_event):
        """DEFERRED ist laut Model-Constraint aktiv. create_proposal muss den
        bestehenden DEFERRED-Proposal erkennen, nicht in IntegrityError laufen
        oder einen zweiten anlegen (Refs #585)."""
        p1, _ = create_proposal(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            deletion_due_at=date.today(),
            details={},
            category="anonymous",
        )
        p1.status = RetentionProposal.Status.DEFERRED
        p1.save(update_fields=["status"])

        p2, created = create_proposal(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            deletion_due_at=date.today(),
            details={},
            category="anonymous",
        )
        assert created is False
        assert p2.pk == p1.pk
        assert p2.status == RetentionProposal.Status.DEFERRED


@pytest.mark.django_db
class TestApproveProposal:
    def test_sets_status_approved(self, proposal, lead_user):
        prime_first_approval(proposal)
        approve_proposal(proposal, lead_user)
        proposal.refresh_from_db()
        assert proposal.status == RetentionProposal.Status.APPROVED

    def test_creates_audit_log(self, proposal, lead_user):
        prime_first_approval(proposal)
        approve_proposal(proposal, lead_user)
        log = AuditLog.objects.filter(
            action=AuditLog.Action.DELETE,
            target_id=str(proposal.target_id),
        ).first()
        assert log is not None
        assert log.detail["category"] == "retention_proposal_approved"
        assert log.user == lead_user


@pytest.mark.django_db
class TestCreateLegalHold:
    def test_creates_hold_and_sets_proposal_held(self, proposal, lead_user):
        hold = create_legal_hold(proposal, lead_user, "Gerichtsverfahren")
        assert hold.pk is not None
        assert hold.reason == "Gerichtsverfahren"
        assert hold.is_active is True
        proposal.refresh_from_db()
        assert proposal.status == RetentionProposal.Status.HELD

    def test_creates_audit_log(self, proposal, lead_user):
        create_legal_hold(proposal, lead_user, "Test")
        log = AuditLog.objects.filter(
            action=AuditLog.Action.LEGAL_HOLD,
            target_id=str(proposal.target_id),
        ).first()
        assert log is not None
        assert log.detail["category"] == "legal_hold_created"

    def test_with_expires_at(self, proposal, lead_user):
        expires = date.today() + timedelta(days=90)
        hold = create_legal_hold(proposal, lead_user, "Test", expires_at=expires)
        assert hold.expires_at == expires


@pytest.mark.django_db
class TestDismissLegalHold:
    def test_dismisses_hold(self, proposal, lead_user):
        hold = create_legal_hold(proposal, lead_user, "Grund")
        dismiss_legal_hold(hold, lead_user)
        hold.refresh_from_db()
        assert hold.dismissed_at is not None
        assert hold.dismissed_by == lead_user
        assert hold.is_active is False

    def test_reverts_proposal_to_pending(self, proposal, lead_user):
        hold = create_legal_hold(proposal, lead_user, "Grund")
        dismiss_legal_hold(hold, lead_user)
        proposal.refresh_from_db()
        assert proposal.status == RetentionProposal.Status.PENDING

    def test_creates_audit_log(self, proposal, lead_user):
        hold = create_legal_hold(proposal, lead_user, "Grund")
        dismiss_legal_hold(hold, lead_user)
        logs = AuditLog.objects.filter(
            action=AuditLog.Action.LEGAL_HOLD,
            detail__category="legal_hold_dismissed",
        )
        assert logs.count() == 1


@pytest.mark.django_db
class TestHasActiveHold:
    def test_no_hold(self, facility, old_anonymous_event):
        assert has_active_hold(facility, "Event", old_anonymous_event.pk) is False

    def test_active_hold(self, facility, lead_user, old_anonymous_event):
        LegalHold.objects.create(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            reason="Test",
            created_by=lead_user,
        )
        assert has_active_hold(facility, "Event", old_anonymous_event.pk) is True

    def test_dismissed_hold(self, facility, lead_user, old_anonymous_event):
        LegalHold.objects.create(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            reason="Test",
            created_by=lead_user,
            dismissed_at=timezone.now(),
        )
        assert has_active_hold(facility, "Event", old_anonymous_event.pk) is False


@pytest.mark.django_db
class TestGetActiveHoldTargetIds:
    def test_returns_held_ids(self, facility, lead_user, old_anonymous_event):
        LegalHold.objects.create(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            reason="Test",
            created_by=lead_user,
        )
        ids = get_active_hold_target_ids(facility, "Event")
        assert old_anonymous_event.pk in ids

    def test_excludes_expired(self, facility, lead_user, old_anonymous_event):
        LegalHold.objects.create(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            reason="Test",
            expires_at=date.today() - timedelta(days=1),
            created_by=lead_user,
        )
        ids = get_active_hold_target_ids(facility, "Event")
        assert old_anonymous_event.pk not in ids


# ---------------------------------------------------------------------------
# Near-midnight TZ boundary for the *enforcement* path (#1192)
#
# #1191 moved LegalHold.is_active + the dashboard-SQL filter from naive
# date.today() to timezone.localdate() (Europe/Berlin), but the enforcement
# helpers in core.retention.legal_holds (has_active_hold /
# get_active_hold_target_ids, used by enforce_retention) still compared against
# date.today(). Near midnight the UTC date and the Berlin local date diverge, so
# the two sides could classify the active/expired boundary one day apart. These
# tests pin an instant where UTC date != Berlin date and assert the Berlin local
# date (timezone.localdate()) now decides — i.e. that date.today() is no longer
# authoritative. freezegun is not in this venv, so _frozen_boundary_clocks()
# freezes BOTH clocks: timezone.now() (which localdate() derives from) AND the
# module-level ``date`` in core.retention.legal_holds, pinned so a regressed
# naive date.today() returns _UTC_DATE deterministically. Pinning the naive
# clock too is what makes the regression caught on every calendar day — not only
# when the real wall-clock happens to sit on _UTC_DATE (the date-dependent gap
# fixed in #1225). With the buggy UTC date the boundary hold stays ACTIVE,
# whereas the Berlin local date classifies it EXPIRED. Mirrors
# TestGetActiveHoldTargetIds and TestEnforceRetentionLegalHoldFilter.
# Refs #1191, #1223, #1225.
# ---------------------------------------------------------------------------

# 2026-06-21 22:30 UTC == 2026-06-22 00:30 Europe/Berlin (CEST, +02:00):
#   UTC date    = 2026-06-21  (the naive date.today() value the bug used)
#   Berlin date = 2026-06-22  (what timezone.localdate() must return)
_BOUNDARY_INSTANT = datetime(2026, 6, 21, 22, 30, tzinfo=UTC)
_UTC_DATE = date(2026, 6, 21)
_BERLIN_DATE = date(2026, 6, 22)
# A hold expiring on the UTC date sits exactly between the two candidate "today"
# values, so the verdict flips with the chosen date:
#   naive/UTC today=2026-06-21 -> expires_at < today is False -> ACTIVE  (bug)
#   Berlin    today=2026-06-22 -> expires_at < today is True  -> EXPIRED (fix)
_EXPIRES_ON_UTC_DATE = _UTC_DATE


def _assert_boundary_really_diverges():
    """Pin the chosen instant: UTC date and Berlin local date truly differ."""
    assert _BOUNDARY_INSTANT.date() == _UTC_DATE
    assert timezone.localtime(_BOUNDARY_INSTANT).date() == _BERLIN_DATE
    assert _UTC_DATE != _BERLIN_DATE


@contextmanager
def _frozen_boundary_clocks():
    """Freeze BOTH the aware and the naive clock at the UTC↔Berlin boundary.

    ``timezone.now()`` → ``_BOUNDARY_INSTANT`` drives ``timezone.localdate()`` ==
    ``_BERLIN_DATE`` (the fixed verdict the assertions expect). Additionally pin
    ``core.retention.legal_holds.date`` (``create=True`` — the fixed code imports
    no ``date``) so that *if* the helpers regress to the pre-#1192 naive
    ``date.today()`` it returns ``_UTC_DATE`` → the buggy UTC verdict that flips
    every assertion. Without this second lever ``date.today()`` would read the
    real wall-clock and the regression would pass undetected on any day after
    ``_UTC_DATE`` — the date-dependent detection gap from #1225 (Refs #1223, #1191).
    """
    with (
        mock.patch("django.utils.timezone.now", return_value=_BOUNDARY_INSTANT),
        mock.patch("core.retention.legal_holds.date", create=True) as mock_date,
    ):
        mock_date.today.return_value = _UTC_DATE
        yield


@pytest.mark.django_db
class TestEnforcementLocaldateBoundary:
    def test_get_active_hold_target_ids_uses_berlin_local_date(self, facility, lead_user, old_anonymous_event):
        """A hold expiring on the UTC date is EXPIRED by the Berlin date, so it
        must not appear in the active-target set — only true if the helper uses
        timezone.localdate() rather than naive date.today()."""
        _assert_boundary_really_diverges()
        LegalHold.objects.create(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            reason="Boundary hold",
            expires_at=_EXPIRES_ON_UTC_DATE,
            created_by=lead_user,
        )

        with _frozen_boundary_clocks():
            assert timezone.localdate() == _BERLIN_DATE  # guard: lever is wired
            # No date.today() in the assertions: _frozen_boundary_clocks() pins
            # both clocks deterministically (#1225), so the Berlin↔UTC verdict no
            # longer depends on the real wall-clock (#1223).
            ids = get_active_hold_target_ids(facility, "Event")

        assert old_anonymous_event.pk not in ids

    def test_has_active_hold_uses_berlin_local_date(self, facility, lead_user, old_anonymous_event):
        """has_active_hold must agree: the boundary hold is expired by the
        Berlin date, so the target has no active hold."""
        _assert_boundary_really_diverges()
        LegalHold.objects.create(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            reason="Boundary hold",
            expires_at=_EXPIRES_ON_UTC_DATE,
            created_by=lead_user,
        )

        with _frozen_boundary_clocks():
            assert timezone.localdate() == _BERLIN_DATE  # guard: lever is wired
            assert has_active_hold(facility, "Event", old_anonymous_event.pk) is False

    def test_enforce_retention_deletes_when_hold_expired_by_berlin_date(
        self, facility, settings_obj, old_anonymous_event, lead_user
    ):
        """End-to-end: enforce_retention deletes the due event because its hold
        is expired by the Berlin local date. With the old naive date.today()
        (UTC) the hold would still count as active and block deletion."""
        _assert_boundary_really_diverges()
        # occurred_at an die frozen Clock pinnen: die Fixture rechnet mit der
        # echten Uhr, die Fälligkeit unten mit _BOUNDARY_INSTANT — ab
        # real_now-100d > _BOUNDARY_INSTANT-90d wäre das Event sonst nicht mehr
        # fällig und der Test kippt kalenderabhängig (Refs #1379).
        old_anonymous_event.occurred_at = _BOUNDARY_INSTANT - timedelta(days=100)
        old_anonymous_event.save(update_fields=["occurred_at"])
        LegalHold.objects.create(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            reason="Boundary hold",
            expires_at=_EXPIRES_ON_UTC_DATE,
            created_by=lead_user,
        )

        with _frozen_boundary_clocks():
            call_command("enforce_retention", stdout=StringIO())

        old_anonymous_event.refresh_from_db()
        assert old_anonymous_event.is_deleted is True


@pytest.mark.django_db
class TestRetentionProposalLocaldateBoundary:
    @pytest.mark.parametrize(("days_left", "color"), [(3, "red"), (4, "yellow"), (8, "yellow"), (9, "gray")])
    def test_urgency_uses_facility_thresholds(self, proposal, settings_obj, days_left, color):
        settings_obj.retention_urgency_red_days = 3
        settings_obj.retention_urgency_yellow_days = 8
        settings_obj.save(update_fields=["retention_urgency_red_days", "retention_urgency_yellow_days"])
        proposal.deletion_due_at = _BERLIN_DATE + timedelta(days=days_left)

        assert annotate_urgency(proposal, today=_BERLIN_DATE).urgency == color

    def test_dashboard_and_hold_partial_match_facility_threshold(self, client, lead_user, proposal, settings_obj):
        settings_obj.retention_urgency_red_days = 3
        settings_obj.retention_urgency_yellow_days = 8
        settings_obj.save(update_fields=["retention_urgency_red_days", "retention_urgency_yellow_days"])
        due_at = timezone.localdate() + timedelta(days=4)
        proposal.deletion_due_at = due_at
        proposal.save(update_fields=["deletion_due_at"])
        client.force_login(lead_user)

        dashboard = client.get(reverse("core:retention_dashboard"))
        assert b"border-yellow-400" in dashboard.content
        partial = client.post(reverse("core:retention_hold", args=[proposal.pk]), {"reason": "Noch benötigt"})
        assert partial.status_code == 200
        assert b"border-yellow-400" in partial.content
        proposal.refresh_from_db()
        assert proposal.deletion_due_at == due_at

    def test_urgency_uses_berlin_local_date(self, proposal):
        proposal.deletion_due_at = _BERLIN_DATE + timedelta(days=RETENTION_URGENCY_RED_DAYS)

        with mock.patch("core.retention.proposals.timezone", create=True) as mock_timezone:
            mock_timezone.localdate.return_value = _BERLIN_DATE
            annotate_urgency(proposal)

        assert proposal.urgency == "red"

    def test_dashboard_context_uses_berlin_local_date(self, facility):
        with (
            mock.patch("core.retention.proposals.timezone", create=True) as mock_timezone,
            mock.patch("core.retention.proposals.get_dashboard_proposals", return_value={}),
        ):
            mock_timezone.localdate.return_value = _BERLIN_DATE
            mock_timezone.now.return_value = _BOUNDARY_INSTANT
            context = build_retention_dashboard_context(facility)

        assert context["today"] == _BERLIN_DATE
        assert context["soon_threshold"] == _BERLIN_DATE + timedelta(days=7)


@pytest.mark.django_db
class TestCleanupStaleProposals:
    def test_removes_proposals_for_deleted_events(self, facility, proposal, old_anonymous_event):
        old_anonymous_event.is_deleted = True
        old_anonymous_event.save()
        removed = cleanup_stale_proposals(facility)
        assert removed == 1
        assert not RetentionProposal.objects.filter(pk=proposal.pk).exists()

    def test_keeps_active_proposals(self, facility, proposal):
        removed = cleanup_stale_proposals(facility)
        assert removed == 0
        assert RetentionProposal.objects.filter(pk=proposal.pk).exists()


# ---------------------------------------------------------------------------
# Command Tests (--propose + LegalHold filter)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestEnforceRetentionPropose:
    def test_propose_creates_proposals(self, facility, settings_obj, old_anonymous_event):
        out = StringIO()
        call_command("enforce_retention", "--propose", stdout=out)
        assert RetentionProposal.objects.filter(facility=facility).count() >= 1
        p = RetentionProposal.objects.get(target_id=old_anonymous_event.pk)
        assert p.retention_category == "anonymous"
        assert p.status == RetentionProposal.Status.PENDING

    def test_propose_does_not_delete_events(self, facility, settings_obj, old_anonymous_event):
        call_command("enforce_retention", "--propose", stdout=StringIO())
        old_anonymous_event.refresh_from_db()
        assert old_anonymous_event.is_deleted is False

    def test_propose_idempotent(self, facility, settings_obj, old_anonymous_event):
        call_command("enforce_retention", "--propose", stdout=StringIO())
        call_command("enforce_retention", "--propose", stdout=StringIO())
        assert (
            RetentionProposal.objects.filter(
                facility=facility,
                target_id=old_anonymous_event.pk,
            ).count()
            == 1
        )

    def test_dry_run_and_propose_exclusive(self, facility, settings_obj):
        err = StringIO()
        call_command("enforce_retention", "--dry-run", "--propose", stderr=err)
        assert "mutually exclusive" in err.getvalue()


@pytest.mark.django_db
class TestEnforceRetentionLegalHoldFilter:
    def test_hold_prevents_deletion(self, facility, settings_obj, old_anonymous_event, lead_user):
        LegalHold.objects.create(
            facility=facility,
            target_type="Event",
            target_id=old_anonymous_event.pk,
            reason="Court order",
            created_by=lead_user,
        )
        call_command("enforce_retention", stdout=StringIO())
        old_anonymous_event.refresh_from_db()
        assert old_anonymous_event.is_deleted is False

    def test_no_hold_allows_deletion(self, facility, settings_obj, old_anonymous_event):
        call_command("enforce_retention", stdout=StringIO())
        old_anonymous_event.refresh_from_db()
        assert old_anonymous_event.is_deleted is True


# ---------------------------------------------------------------------------
# View Tests
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestRetentionDashboardView:
    def test_lead_can_access(self, client, lead_user, facility, proposal):
        client.force_login(lead_user)
        resp = client.get(reverse("core:retention_dashboard"))
        assert resp.status_code == 200

    def test_staff_cannot_access(self, client, staff_user, facility, proposal):
        client.force_login(staff_user)
        resp = client.get(reverse("core:retention_dashboard"))
        assert resp.status_code == 403

    def test_assistant_cannot_access(self, client, assistant_user, facility, proposal):
        client.force_login(assistant_user)
        resp = client.get(reverse("core:retention_dashboard"))
        assert resp.status_code == 403

    def test_admin_can_access(self, client, admin_user, facility, proposal):
        client.force_login(admin_user)
        resp = client.get(reverse("core:retention_dashboard"))
        assert resp.status_code == 200

    def test_summary_cards_are_anchor_links(self, client, lead_user, facility, proposal):
        """Issue #516: summary cards must be clickable anchor links pointing
        to the proposals section."""
        client.force_login(lead_user)
        resp = client.get(reverse("core:retention_dashboard"))
        content = resp.content.decode()
        # The proposals container has the anchor target id
        assert 'id="retention-proposals"' in content
        # All three summary cards link to it
        assert 'href="#retention-proposals"' in content
        assert 'id="summary-pending"' in content
        assert 'id="summary-held"' in content
        assert 'id="summary-approved"' in content

    def test_help_text_explains_qualified_approval(self, client, lead_user, facility, proposal):
        """Refs #2524: qualified events need approval; shorter stages stay automatic."""
        client.force_login(lead_user)
        content = " ".join(client.get(reverse("core:retention_dashboard")).content.decode().split())
        assert "für abgelaufene Ereignisse „Mit Zusatzangaben“ Löschvorschläge" in content
        assert "Die manuelle Löschfreigabe braucht zwei verschiedene aktive Personen" in content
        assert "Die erste Freigabe hält den Vorschlag ausstehend (1 von 2 Freigaben)" in content
        assert "der eigenen Einrichtung mit Rolle Leitung oder Anwendungsbetreuung" in content
        assert "zählt weiterhin aktive Löschantragsberechtigte unabhängig von ihrer Rolle" in content
        assert "„Genehmiger für den Aufbewahrungslauf“ prüft Rolle und Anzahl" in content
        assert "Löschbestätigung" in content
        assert "nach Erreichen der maximalen Zurückstellungszahl und Ablauf der Wiedervorlage" in content
        assert "nach Überschreiten der maximalen Zurückstellungszahl" not in content
        assert "Zurückstellen schützt bis zur Wiedervorlage" in content
        assert "Anonyme Ereignisse und „Nur Pseudonym“ werden automatisch gelöscht" in content
        assert "Aufbewahrungssperren (Legal Holds) verhindern die Löschung" in content

    def test_category_sections_have_ids(self, client, lead_user, facility, proposal):
        """Each category section gets an id so it can be linked to from elsewhere."""
        client.force_login(lead_user)
        resp = client.get(reverse("core:retention_dashboard"))
        content = resp.content.decode()
        # The proposal fixture lives under one of the stage-based categories
        assert "retention-category-" in content


@pytest.mark.django_db
class TestRetentionApproveView:
    def test_conflict_message_is_escaped_before_htmx_swap(self, client, lead_user, proposal):
        client.force_login(lead_user)
        with mock.patch("core.views.retention.approve_proposal", side_effect=ValidationError("Wert <Grenze>")):
            response = client.post(reverse("core:retention_approve", args=[proposal.pk]), HTTP_HX_REQUEST="true")

        assert response.status_code == 409
        assert response.content.decode() == "Wert &lt;Grenze&gt;"

    def test_approve_changes_status(self, client, lead_user, proposal):
        client.force_login(lead_user)
        prime_first_approval(proposal)
        resp = client.post(reverse("core:retention_approve", kwargs={"pk": proposal.pk}))
        assert resp.status_code == 200
        proposal.refresh_from_db()
        assert proposal.status == RetentionProposal.Status.APPROVED

    def test_staff_cannot_approve(self, client, staff_user, proposal):
        client.force_login(staff_user)
        resp = client.post(reverse("core:retention_approve", kwargs={"pk": proposal.pk}))
        assert resp.status_code == 403

    def test_creates_audit_log(self, client, lead_user, proposal):
        client.force_login(lead_user)
        prime_first_approval(proposal)
        client.post(reverse("core:retention_approve", kwargs={"pk": proposal.pk}))
        log = AuditLog.objects.filter(
            action=AuditLog.Action.DELETE,
            detail__category="retention_proposal_approved",
        ).first()
        assert log is not None


@pytest.mark.django_db
class TestRetentionHoldView:
    def test_creates_hold(self, client, lead_user, proposal):
        client.force_login(lead_user)
        resp = client.post(
            reverse("core:retention_hold", kwargs={"pk": proposal.pk}),
            {"reason": "Gerichtsverfahren"},
        )
        assert resp.status_code == 200
        proposal.refresh_from_db()
        assert proposal.status == RetentionProposal.Status.HELD
        assert LegalHold.objects.filter(target_id=proposal.target_id).count() == 1

    def test_requires_reason(self, client, lead_user, proposal):
        client.force_login(lead_user)
        resp = client.post(
            reverse("core:retention_hold", kwargs={"pk": proposal.pk}),
            {"reason": ""},
        )
        assert resp.status_code == 400

    def test_with_expires_at(self, client, lead_user, proposal):
        client.force_login(lead_user)
        expires = (date.today() + timedelta(days=90)).isoformat()
        resp = client.post(
            reverse("core:retention_hold", kwargs={"pk": proposal.pk}),
            {"reason": "Test", "expires_at": expires},
        )
        assert resp.status_code == 200
        hold = LegalHold.objects.filter(target_id=proposal.target_id).first()
        assert hold.expires_at == date.today() + timedelta(days=90)

    def test_double_submit_does_not_500(self, client, lead_user, proposal):
        """Refs #1347: zwei (Doppel-Klick-)Hold-Anfragen auf dieselbe
        Proposal duerfen nicht mit einem ungefangenen IntegrityError an
        ``unique_active_legal_hold`` abbrechen — der zweite Versuch soll
        gracefully abgewiesen werden, nicht mit 500.
        """
        client.force_login(lead_user)
        url = reverse("core:retention_hold", kwargs={"pk": proposal.pk})

        resp1 = client.post(url, {"reason": "Erster Hold"})
        assert resp1.status_code == 200

        resp2 = client.post(url, {"reason": "Doppel-Klick"})
        assert resp2.status_code == 409

        assert LegalHold.objects.filter(target_id=proposal.target_id, dismissed_at__isnull=True).count() == 1


@pytest.mark.django_db
class TestRetentionDismissHoldView:
    def test_dismisses_hold(self, client, lead_user, proposal):
        hold = create_legal_hold(proposal, lead_user, "Grund")
        client.force_login(lead_user)
        resp = client.post(reverse("core:retention_dismiss_hold", kwargs={"pk": hold.pk}))
        assert resp.status_code == 200
        hold.refresh_from_db()
        assert hold.dismissed_at is not None
        proposal.refresh_from_db()
        assert proposal.status == RetentionProposal.Status.PENDING


@pytest.fixture
def two_pending_proposals(facility, doc_type_contact, staff_user):
    events = []
    proposals = []
    for i in range(2):
        ev = Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=timezone.now() - timedelta(days=200 + i),
            data_json={"dauer": 5},
            is_anonymous=True,
            created_by=staff_user,
        )
        events.append(ev)
        proposals.append(
            RetentionProposal.objects.create(
                facility=facility,
                target_type=RetentionProposal.TargetType.EVENT,
                target_id=ev.pk,
                deletion_due_at=date.today() + timedelta(days=5 + i),
                status=RetentionProposal.Status.PENDING,
                details={"pseudonym": None, "document_type": "Kontakt"},
                retention_category="anonymous",
            )
        )
    return proposals


@pytest.mark.django_db
class TestRetentionBulkViews:
    @pytest.mark.parametrize(
        "url_name",
        [
            "core:retention_bulk_approve",
            "core:retention_bulk_defer",
            "core:retention_bulk_reject",
        ],
    )
    def test_bulk_action_reports_processed_count(self, client, lead_user, two_pending_proposals, url_name):
        client.force_login(lead_user)
        response = client.post(
            reverse(url_name),
            {"proposal_ids": [str(p.pk) for p in two_pending_proposals]},
            headers={"HX-Request": "true"},
        )

        stored_messages = list(get_messages(response.wsgi_request))
        expected = (
            "2 erste Freigaben erteilt (1 von 2 Freigaben)."
            if url_name == "core:retention_bulk_approve"
            else "2 Löschvorschläge aktualisiert."
        )
        assert [(message.level, str(message)) for message in stored_messages] == [(messages.SUCCESS, expected)]

    def test_bulk_action_uses_singular_message(self, client, lead_user, two_pending_proposals):
        client.force_login(lead_user)
        response = client.post(
            reverse("core:retention_bulk_approve"),
            {"proposal_ids": [str(two_pending_proposals[0].pk)]},
            headers={"HX-Request": "true"},
        )

        stored_messages = list(get_messages(response.wsgi_request))
        assert [(message.level, str(message)) for message in stored_messages] == [
            (messages.SUCCESS, "1 erste Freigabe erteilt (1 von 2 Freigaben).")
        ]

    def test_bulk_approve_sets_all_selected_to_approved(self, client, lead_user, two_pending_proposals):
        client.force_login(lead_user)
        for candidate in two_pending_proposals:
            prime_first_approval(candidate)
        resp = client.post(
            reverse("core:retention_bulk_approve"),
            {"proposal_ids": [str(p.pk) for p in two_pending_proposals]},
            headers={"HX-Request": "true"},
        )
        # HTMX path: 200 + HX-Redirect (a 302 is followed by the XHR and the header is lost)
        assert resp.status_code == 200
        assert "HX-Redirect" in resp.headers
        for p in two_pending_proposals:
            p.refresh_from_db()
            assert p.status == RetentionProposal.Status.APPROVED

    def test_bulk_defer_respects_days_param(self, client, lead_user, two_pending_proposals):
        client.force_login(lead_user)
        resp = client.post(
            reverse("core:retention_bulk_defer"),
            {"proposal_ids": [str(p.pk) for p in two_pending_proposals], "days": "14"},
        )
        assert resp.status_code == 302
        target = date.today() + timedelta(days=14)
        for p in two_pending_proposals:
            p.refresh_from_db()
            assert p.status == RetentionProposal.Status.DEFERRED
            assert p.deferred_until == target

    def test_bulk_defer_accepts_the_maximum_offered_by_the_form(self, client, lead_user, two_pending_proposals):
        client.force_login(lead_user)
        assert 'name="days" min="1" max="365"' in client.get(reverse("core:retention_dashboard")).content.decode()

        resp = client.post(
            reverse("core:retention_bulk_defer"),
            {"proposal_ids": [str(p.pk) for p in two_pending_proposals], "days": "365"},
        )

        assert resp.status_code == 302
        for p in two_pending_proposals:
            p.refresh_from_db()
            assert p.deferred_until == timezone.localdate() + timedelta(days=365)

    @pytest.mark.parametrize("days", ["366", "9999999", "99999999999"])
    def test_bulk_defer_rejects_more_days_than_the_form_offers(self, client, lead_user, two_pending_proposals, days):
        """Large values left the date range and ended in a server error (Refs #3313)."""
        client.force_login(lead_user)
        resp = client.post(
            reverse("core:retention_bulk_defer"),
            {"proposal_ids": [str(p.pk) for p in two_pending_proposals], "days": days},
            headers={"HX-Request": "true"},
        )

        assert resp.status_code == 400
        assert resp.content.decode() == "Zurückstellen ist für höchstens 365 Tage möglich."
        assert resp["HX-Reswap"] == "none"
        for p in two_pending_proposals:
            p.refresh_from_db()
            assert p.status == RetentionProposal.Status.PENDING
            assert p.deferred_until is None

    @pytest.mark.parametrize("days", ["", " ", "abc", "1.5", "0", "-1", "9" * 5000])
    def test_bulk_defer_rejects_days_that_are_not_a_positive_number(
        self, client, lead_user, two_pending_proposals, days
    ):
        """An unusable number must not turn into 30 days without a word (Refs #3342)."""
        client.force_login(lead_user)
        resp = client.post(
            reverse("core:retention_bulk_defer"),
            {"proposal_ids": [str(p.pk) for p in two_pending_proposals], "days": days},
            headers={"HX-Request": "true"},
        )

        assert resp.status_code == 400
        assert resp.content.decode() == "Bitte eine ganze Zahl von 1 bis 365 Tagen angeben."
        assert resp["HX-Reswap"] == "none"
        for p in two_pending_proposals:
            p.refresh_from_db()
            assert p.status == RetentionProposal.Status.PENDING
            assert p.deferred_until is None

    def test_bulk_defer_rejection_is_translated(self, client, lead_user, two_pending_proposals):
        lead_user.preferred_language = "en"
        lead_user.save(update_fields=["preferred_language"])
        client.force_login(lead_user)
        resp = client.post(
            reverse("core:retention_bulk_defer"),
            {"proposal_ids": [str(two_pending_proposals[0].pk)], "days": "0"},
        )

        assert resp.status_code == 400
        assert resp.content.decode() == "Please enter a whole number of days from 1 to 365."

    @pytest.mark.parametrize(("data", "days"), [({}, 30), ({"days": "1"}, 1)], ids=["default", "minimum"])
    def test_bulk_defer_without_days_uses_the_default(self, client, lead_user, two_pending_proposals, data, days):
        client.force_login(lead_user)
        resp = client.post(
            reverse("core:retention_bulk_defer"),
            {"proposal_ids": [str(p.pk) for p in two_pending_proposals], **data},
        )

        assert resp.status_code == 302
        for p in two_pending_proposals:
            p.refresh_from_db()
            assert p.deferred_until == timezone.localdate() + timedelta(days=days)

    def test_bulk_reject_sets_all_to_rejected(self, client, lead_user, two_pending_proposals):
        client.force_login(lead_user)
        resp = client.post(
            reverse("core:retention_bulk_reject"),
            {"proposal_ids": [str(p.pk) for p in two_pending_proposals]},
        )
        assert resp.status_code == 302
        for p in two_pending_proposals:
            p.refresh_from_db()
            assert p.status == RetentionProposal.Status.REJECTED

    def test_bulk_without_ids_returns_400(self, client, lead_user):
        client.force_login(lead_user)
        resp = client.post(reverse("core:retention_bulk_approve"), {})
        assert resp.status_code == 400

    def test_bulk_forbids_staff(self, client, staff_user, two_pending_proposals):
        client.force_login(staff_user)
        resp = client.post(
            reverse("core:retention_bulk_approve"),
            {"proposal_ids": [str(two_pending_proposals[0].pk)]},
        )
        # LeadOrAdminRequiredMixin denies staff-only users
        assert resp.status_code in (302, 403)
        two_pending_proposals[0].refresh_from_db()
        assert two_pending_proposals[0].status == RetentionProposal.Status.PENDING

    def test_bulk_scopes_by_facility(self, client, lead_user, two_pending_proposals, organization):
        """Proposal IDs from another facility must not be touched."""
        from core.models import Facility

        other_facility = Facility.objects.create(organization=organization, name="Andere")
        other = RetentionProposal.objects.create(
            facility=other_facility,
            target_type=RetentionProposal.TargetType.EVENT,
            target_id=two_pending_proposals[0].target_id,
            deletion_due_at=date.today() + timedelta(days=5),
            status=RetentionProposal.Status.PENDING,
            details={},
            retention_category="anonymous",
        )
        client.force_login(lead_user)
        client.post(
            reverse("core:retention_bulk_approve"),
            {"proposal_ids": [str(other.pk)]},
        )
        other.refresh_from_db()
        assert other.status == RetentionProposal.Status.PENDING


# ---------------------------------------------------------------------------
# Dashboard-Context Helper Tests (#1161)
#
# Pure-logic units extracted from build_retention_dashboard_context. No DB —
# they operate on plain objects / the already-grouped proposal dict, so they
# can assert exactly the tallying, card-shaping and default-settings behavior
# the inline block had before the decomposition.
# ---------------------------------------------------------------------------


class _FakeProposal:
    """Minimal stand-in carrying the status and first-approval metadata."""

    def __init__(self, status):
        self.status = status
        self.first_approved_by_id = None
        self.first_approved_at = None


class TestStatusCounts:
    def test_tallies_every_status_across_categories(self):
        status = RetentionProposal.Status
        grouping = {
            "anonymous": [_FakeProposal(status.PENDING), _FakeProposal(status.HELD)],
            "identified": [
                _FakeProposal(status.PENDING),
                _FakeProposal(status.APPROVED),
                _FakeProposal(status.DEFERRED),
                _FakeProposal(status.REJECTED),
            ],
        }
        assert _status_counts(grouping) == {
            "first_approval": 0,
            "pending": 2,
            "held": 1,
            "approved": 1,
            "deferred": 1,
            "rejected": 1,
        }

    def test_empty_grouping_is_all_zero(self):
        assert _status_counts({}) == {
            "first_approval": 0,
            "pending": 0,
            "held": 0,
            "approved": 0,
            "deferred": 0,
            "rejected": 0,
        }


class TestCategoryCards:
    def test_preserves_order_and_shape(self):
        cards = _category_cards({"anonymous": ["p1", "p2"], "qualified": []})
        assert [c["key"] for c in cards] == ["anonymous", "qualified"]
        assert cards[0]["count"] == 2
        assert cards[0]["proposals"] == ["p1", "p2"]
        assert cards[0]["label"] == DASHBOARD_CATEGORY_LABELS["anonymous"]
        assert cards[1]["count"] == 0

    def test_unknown_category_key_falls_back_to_key_as_label(self):
        cards = _category_cards({"surprise": []})
        assert cards[0]["label"] == "surprise"


@pytest.mark.django_db
class TestRetentionSettingsFor:
    def test_reads_facility_settings_when_present(self, facility):
        # Non-default values (the defaults are 90/365/3650) so a regression
        # that ignores the Settings row and always returns the defaults makes
        # this test fail instead of staying green (#1188).
        Settings.objects.create(
            facility=facility,
            retention_anonymous_days=30,
            retention_identified_days=180,
            retention_qualified_days=1000,
        )
        assert _retention_settings_for(facility) == {
            "anonymous": 30,
            "identified": 180,
            "qualified": 1000,
        }

    def test_defaults_when_no_settings_row(self, facility):
        # No Settings object created → mirrors the enforce_retention defaults.
        assert _retention_settings_for(facility) == {
            "anonymous": DEFAULT_RETENTION_ANONYMOUS_DAYS,
            "identified": DEFAULT_RETENTION_IDENTIFIED_DAYS,
            "qualified": DEFAULT_RETENTION_QUALIFIED_DAYS,
        }
