"""A mass alarm states the count under the chain lock (Refs #3347).

The scan counts the rows of a facility and then waits for the facility's
audit chain lock before it writes the alarm. A writer that holds that lock
while the scan counts commits its row before the scan gets the lock. The
alarm must state the count as it is under the lock, not the count read
before the wait. Two real PostgreSQL sessions: the writer parks with the
chain lock held until the scan is observed waiting for a lock.

The recount keeps the window start of the first count: the wait itself takes
no row out of the window. The alarms about failed sign-ins with unknown names
are counted again in the same way, under the lock of the system chain
(Refs #3360).
"""

import threading
import time
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.db import connection, connections, transaction

from core.models import AuditLog, User
from core.services.audit import audit_event
from core.services.compliance import breach_detection
from core.services.compliance.breach_detection import WEBHOOK_DELIVERY_CATEGORY
from tests._retention_race_helpers import (
    JOIN_TIMEOUT,
    PARK_SECONDS,
    backend_pid,
    park_until_the_other_session_waits,
    session_thread,
    waits_for_a_lock,
)
from tests.test_system_account_scope import _backdate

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


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("path", ["facility", "full", "nested"])
@pytest.mark.parametrize("kind", list(KINDS))
def test_the_wait_for_the_chain_lock_takes_no_row_out_of_the_window(facility, staff_user, settings, kind, path):
    """Three rows reach the threshold; the oldest is 59 minutes and 58 seconds old when counted.

    Another entry of the facility holds the chain lock for four seconds of
    the scan's clock. The rows keep their time, since ``AuditLog.timestamp``
    binds the real clock as its default.
    """
    _, threshold = KINDS[kind]
    setattr(settings, threshold, 3)
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = None
    rows = [_row(kind, facility, staff_user) for _ in range(3)]
    _backdate(rows[:1], seconds=30)
    oldest = AuditLog.objects.get(pk=rows[0].pk).timestamp
    clock = {"now": oldest + timedelta(minutes=settings.BREACH_DETECTION_WINDOW_MINUTES, seconds=-2)}
    scan_session = {"pid": backend_pid()}
    holding = threading.Event()
    results, errors = {}, {}

    def hold_the_chain_lock():
        with transaction.atomic():
            # Counts towards none of the three alarms.
            audit_event(A.LOGIN, user=None, facility=facility)
            park_until_the_other_session_waits(holding, scan_session)
            waited = waits_for_a_lock(scan_session["pid"])
            clock["now"] += timedelta(seconds=4)
        return waited

    holder = session_thread("other entry", hold_the_chain_lock, results, errors)
    holder.start()
    try:
        assert holding.wait(timeout=JOIN_TIMEOUT)
        with patch("django.utils.timezone.now", side_effect=lambda: clock["now"]):
            _scan(path, facility)
    finally:
        holder.join(timeout=JOIN_TIMEOUT)

    assert errors == {}
    assert results == {"other entry": True}
    alarms = AuditLog.objects.filter(action=A.SECURITY_VIOLATION)
    assert list(alarms.values_list("detail__kind", "detail__count")) == [(kind, 3)]


ADDRESS = "198.51.100.7"
ANONYMOUS = {
    "anonymous_login_burst": ("BREACH_ANON_LOGIN_IP_THRESHOLD", ADDRESS),
    "anonymous_login_flood": ("BREACH_ANON_LOGIN_TOTAL_THRESHOLD", None),
}


def _anonymous_failure(address=ADDRESS):
    """A failed sign-in with an unknown name; its row takes the lock of the system chain."""
    return audit_event(A.LOGIN_FAILED, user=None, facility=None, ip_address=address)


def _scan_while_the_system_chain_is_held(path, write, *, clock=None):
    """Run the scan; another session writes with *write* and commits once the scan waits for its lock."""
    scan_session = {"pid": backend_pid()}
    holding = threading.Event()
    results, errors = {}, {}

    def hold_the_chain_lock():
        with transaction.atomic():
            write()
            park_until_the_other_session_waits(holding, scan_session)
            waited = waits_for_a_lock(scan_session["pid"])
            if clock is not None:
                clock["now"] += timedelta(seconds=4)
        return waited

    holder = session_thread("writer", hold_the_chain_lock, results, errors)
    holder.start()
    try:
        assert holding.wait(timeout=JOIN_TIMEOUT)
        if path == "system":
            breach_detection.run_system_detections()
        else:
            _scan(path, None)
    finally:
        holder.join(timeout=JOIN_TIMEOUT)
    assert errors == {}
    assert results == {"writer": True}


def _anonymous_alarms():
    alarms = AuditLog.objects.filter(action=A.SECURITY_VIOLATION, facility__isnull=True, user__isnull=True)
    return set(alarms.values_list("detail__kind", "detail__count", "detail__source_ip"))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("path", ["system", "full", "nested"])
@pytest.mark.parametrize("kind", list(ANONYMOUS))
def test_an_anonymous_failure_committed_while_the_scan_waits_is_counted(facility, settings, kind, path):
    """The alarm in the system chain states the count under the lock of that chain (Refs #3360)."""
    threshold, address = ANONYMOUS[kind]
    setattr(settings, threshold, 2)
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = None
    for _ in range(2):
        _anonymous_failure()

    _scan_while_the_system_chain_is_held(path, _anonymous_failure)

    assert _anonymous_alarms() == {(kind, 3, address)}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("path", ["system", "full", "nested"])
@pytest.mark.parametrize("kind", list(ANONYMOUS))
def test_the_wait_for_the_system_chain_takes_no_anonymous_failure_out_of_the_window(facility, settings, kind, path):
    threshold, address = ANONYMOUS[kind]
    setattr(settings, threshold, 3)
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = None
    rows = [_anonymous_failure() for _ in range(3)]
    _backdate(rows[:1], seconds=30)
    oldest = AuditLog.objects.get(pk=rows[0].pk).timestamp
    clock = {"now": oldest + timedelta(minutes=settings.BREACH_DETECTION_WINDOW_MINUTES, seconds=-2)}

    def write_an_entry_that_does_not_count():
        audit_event(A.LOGIN, user=None, facility=None)

    with patch("django.utils.timezone.now", side_effect=lambda: clock["now"]):
        _scan_while_the_system_chain_is_held(path, write_an_entry_that_does_not_count, clock=clock)

    assert _anonymous_alarms() == {(kind, 3, address)}


@pytest.mark.django_db(transaction=True)
def test_the_anonymous_recount_covers_the_named_addresses_once(facility, settings):
    """Two addresses and the total are named, a third address only reaches the threshold under the lock."""
    settings.BREACH_ANON_LOGIN_IP_THRESHOLD = 2
    settings.BREACH_ANON_LOGIN_TOTAL_THRESHOLD = 5
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = None
    addresses = ["198.51.100.7", "198.51.100.8"]
    for address in [*addresses, *addresses, "198.51.100.9"]:
        _anonymous_failure(address)

    def more_failures():
        _anonymous_failure(addresses[0])
        _anonymous_failure("198.51.100.9")

    original = breach_detection.detect_anonymous_login_bursts
    with (
        _before_the_chain_lock(lambda: _commit_from_another_session(more_failures)),
        patch.object(breach_detection, "detect_anonymous_login_bursts", side_effect=original) as counts,
    ):
        breach_detection.run_system_detections()

    assert _anonymous_alarms() == {
        ("anonymous_login_burst", 3, addresses[0]),
        ("anonymous_login_burst", 2, addresses[1]),
        ("anonymous_login_flood", 7, None),
    }
    assert counts.call_count == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", list(ANONYMOUS))
def test_an_anonymous_finding_handed_to_record_system_finding_keeps_its_count(facility, settings, kind):
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = None
    finding = {"kind": kind, "user_id": None, "count": 7, "threshold": 5, "window_minutes": 60}

    breach_detection.record_system_finding({**finding, "source_ip": ANONYMOUS[kind][1]})

    assert _anonymous_alarms() == {(kind, 7, ANONYMOUS[kind][1])}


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
    """Patch ``lock_chains`` so that ``action`` runs once before the scan takes its chain locks."""
    lock_chains = breach_detection.lock_chains
    done = []

    def lock(facility_ids):
        if not done:
            done.append(True)
            action()
        return lock_chains(facility_ids)

    return patch.object(breach_detection, "lock_chains", side_effect=lock)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", list(KINDS))
def test_a_candidate_the_recount_no_longer_reaches_raises_no_alarm(facility, staff_user, settings, kind):
    """The same rule as for the first count: below both thresholds there is no finding, hence no alarm.

    Changed requirement (Refs #3360): time alone takes no row out of the
    recount any more, so here the rows themselves leave both windows.
    """
    _, threshold = KINDS[kind]
    setattr(settings, threshold, 2)
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = None
    rows = [_row(kind, facility, staff_user) for _ in range(2)]
    gone = []

    def the_rows_leave_both_windows():
        _commit_from_another_session(lambda: _backdate(rows, days=3))
        gone.append(True)

    with _before_the_chain_lock(the_rows_leave_both_windows):
        call_command("detect_breaches", "--facility", facility.name, stdout=StringIO())
    assert gone, "the scan did not reach its chain lock"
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
        def detect(scope, *, now=None):
            recounted.append((scope.pk, kind))
            return detectors[kind](scope, now=now)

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
