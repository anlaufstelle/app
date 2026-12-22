"""A mass alarm states the count under the chain lock (Refs #3347).

The scan counts the rows of a facility and then waits for the facility's
audit chain lock before it writes the alarm. A writer that holds that lock
while the scan counts commits its row before the scan gets the lock. The
alarm must state the count as it is under the lock, not the count read
before the wait. Two real PostgreSQL sessions: the writer parks with the
chain lock held until the scan is observed waiting for a lock.
"""

import threading
import time
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.utils import timezone

from core.models import AuditLog, User
from core.services.audit import audit_event
from core.services.compliance import breach_detection
from core.services.compliance.breach_detection import WEBHOOK_DELIVERY_CATEGORY
from tests._retention_race_helpers import JOIN_TIMEOUT, PARK_SECONDS, backend_pid, waits_for_a_lock

A = AuditLog.Action

KINDS = {
    "mass_export": (A.EXPORT, "BREACH_EXPORT_THRESHOLD"),
    "mass_delete": (A.DELETE, "BREACH_DELETE_THRESHOLD"),
    "mass_client_destruction": (A.CLIENT_SOFT_DELETED, "BREACH_CLIENT_DESTRUCTION_THRESHOLD"),
}


def _row(kind, facility, account):
    action, _ = KINDS[kind]
    return audit_event(action, user=account if kind == "mass_export" else None, facility=facility)


def _scan(path, facility):
    if path == "facility":
        call_command("detect_breaches", "--facility", facility.name, stdout=StringIO())
    elif path == "full":
        call_command("detect_breaches", stdout=StringIO())
    else:
        with transaction.atomic():
            call_command("detect_breaches", stdout=StringIO())


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("path", ["facility", "full", "nested"])
@pytest.mark.parametrize("kind", list(KINDS))
def test_a_row_committed_while_the_scan_waits_for_the_chain_lock_is_counted(facility, staff_user, settings, kind, path):
    _, threshold = KINDS[kind]
    setattr(settings, threshold, 2)
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = "https://webhook.example.org/"
    for _ in range(2):
        _row(kind, facility, staff_user)

    scan_session = {"pid": backend_pid()}
    written = threading.Event()
    observed: dict[str, object] = {}

    def write_while_holding_the_chain_lock():
        connection.close()
        try:
            with transaction.atomic():
                # The insert takes the facility's chain lock and keeps it until the commit.
                _row(kind, facility, staff_user)
                written.set()
                deadline = time.monotonic() + PARK_SECONDS
                observed["scan_waited"] = False
                while time.monotonic() < deadline:
                    if waits_for_a_lock(scan_session["pid"]):
                        observed["scan_waited"] = True
                        break
                    time.sleep(0.05)
            observed["writer"] = "committed"
        except Exception as exc:  # noqa: BLE001 — reported by the test
            observed["writer"] = exc
        finally:
            connections.close_all()

    writer = threading.Thread(target=write_while_holding_the_chain_lock, name="writer")
    writer.start()
    try:
        assert written.wait(timeout=JOIN_TIMEOUT)
        with patch.object(breach_detection, "_post_webhook", return_value=True) as send:
            _scan(path, facility)
    finally:
        writer.join(timeout=JOIN_TIMEOUT)
    assert not writer.is_alive()

    assert observed == {"scan_waited": True, "writer": "committed"}
    alarms = AuditLog.objects.filter(action=A.SECURITY_VIOLATION, detail__kind=kind)
    expected_user = staff_user.pk if kind == "mass_export" else None
    assert list(alarms.values_list("facility", "user", "detail__count", "detail__threshold")) == [
        (facility.pk, expected_user, 3, 2)
    ]
    # One alarm, one delivery, and the webhook states the count of the alarm.
    assert [(call.args[0]["audit_id"], call.args[0]["count"]) for call in send.call_args_list] == [
        (str(alarms.get().pk), 3)
    ]
    receipts = AuditLog.objects.filter(detail__category=WEBHOOK_DELIVERY_CATEGORY)
    assert list(receipts.values_list("target_id", "detail__result")) == [(str(alarms.get().pk), "delivered")]


def _commit_from_another_session(work):
    """Run ``work`` on a second connection and commit it before returning."""
    errors = []

    def run():
        connection.close()
        try:
            work()
        except Exception as exc:  # noqa: BLE001 — reported by the test
            errors.append(exc)
        finally:
            connections.close_all()

    thread = threading.Thread(target=run, name="second-session")
    thread.start()
    thread.join(timeout=JOIN_TIMEOUT)
    assert not thread.is_alive() and errors == []


def _before_the_chain_lock(action):
    """Patch ``_lock_chains`` so that ``action`` runs once before the scan takes its chain locks."""
    lock_chains = breach_detection._lock_chains
    done = []

    def lock(scopes):
        if not done:
            done.append(True)
            action()
        return lock_chains(scopes)

    return patch.object(breach_detection, "_lock_chains", side_effect=lock)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", list(KINDS))
def test_a_candidate_the_recount_no_longer_reaches_raises_no_alarm(facility, staff_user, settings, kind):
    """The same rule as for the first count: below both thresholds there is no finding, hence no alarm."""
    _, threshold = KINDS[kind]
    setattr(settings, threshold, 2)
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = None
    for _ in range(2):
        _row(kind, facility, staff_user)
    later = timezone.now() + timedelta(minutes=settings.BREACH_DETECTION_WINDOW_MINUTES + 1)

    def the_short_window_passes():
        # The rows leave the short window while the scan waits; the long threshold stays above them.
        patcher = patch.object(breach_detection.timezone, "now", return_value=later)
        patcher.start()
        passed.append(patcher)

    passed: list = []
    try:
        with _before_the_chain_lock(the_short_window_passes):
            call_command("detect_breaches", "--facility", facility.name, stdout=StringIO())
    finally:
        for patcher in passed:
            patcher.stop()
    assert passed, "the scan did not reach its chain lock"
    assert not AuditLog.objects.filter(action=A.SECURITY_VIOLATION).exists()


@pytest.mark.django_db(transaction=True)
def test_the_recount_raises_no_alarm_for_an_account_the_first_count_did_not_name(facility, staff_user, settings):
    settings.BREACH_EXPORT_THRESHOLD = 2
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = None
    other = User.objects.create_user(username="private-recount-other", role=User.Role.STAFF, facility=facility)
    for _ in range(2):
        _row("mass_export", facility, staff_user)
    _row("mass_export", facility, other)

    def more_exports():
        _row("mass_export", facility, staff_user)
        _row("mass_export", facility, other)

    with _before_the_chain_lock(lambda: _commit_from_another_session(more_exports)):
        call_command("detect_breaches", "--facility", facility.name, stdout=StringIO())
    alarms = AuditLog.objects.filter(action=A.SECURITY_VIOLATION)
    assert list(alarms.values_list("user", "detail__kind", "detail__count")) == [(staff_user.pk, "mass_export", 3)]


@pytest.mark.django_db(transaction=True)
def test_each_facility_and_kind_is_recounted_once(facility, second_facility, staff_user, settings):
    settings.BREACH_EXPORT_THRESHOLD = 2
    settings.BREACH_DELETE_THRESHOLD = 2
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = None
    other = User.objects.create_user(username="private-recount-second", role=User.Role.STAFF, facility=facility)
    for scope in (facility, second_facility):
        for account in (staff_user, other):
            for _ in range(2):
                _row("mass_export", scope, account)
        for _ in range(2):
            _row("mass_delete", scope, None)
    recounted = []
    detectors = dict(breach_detection.MASS_DETECTORS)

    def counting(kind):
        def detect(scope):
            recounted.append((scope.pk, kind))
            return detectors[kind](scope)

        return detect

    with (
        patch.dict(breach_detection.MASS_DETECTORS, {kind: counting(kind) for kind in detectors}),
        transaction.atomic(),
    ):
        # Inside an outer transaction all facilities are decided together, under the system scan.
        call_command("detect_breaches", stdout=StringIO())
    assert sorted(recounted, key=str) == sorted(
        [(facility.pk, "mass_export"), (facility.pk, "mass_delete")]
        + [(second_facility.pk, "mass_export"), (second_facility.pk, "mass_delete")],
        key=str,
    )
    alarms = AuditLog.objects.filter(action=A.SECURITY_VIOLATION)
    assert alarms.count() == 6
    assert set(alarms.values_list("detail__count", flat=True)) == {2}


@pytest.mark.django_db(transaction=True)
def test_a_finding_handed_to_record_finding_keeps_its_count(facility, staff_user, settings):
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = None
    entry = breach_detection.record_finding(
        facility, {"kind": "mass_export", "user_id": staff_user.pk, "count": 7, "threshold": 5, "window_minutes": 60}
    )
    assert (entry.detail["kind"], entry.detail["count"]) == ("mass_export", 7)
