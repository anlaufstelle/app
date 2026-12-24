"""A failing detector or a slow lock must not cost a breach alarm (Refs #3360).

The scan runs every hour and the short window is one hour long. An alarm
that one run fails to store or to send is usually lost for good: an hour
later its rows have left the short window, and an unsent alarm is only
retried for 24 hours.

- Every detector of a full scan stores its own alarms, the system
  detectors included. A failing detector or facility stops neither the
  other detectors nor the system scan, and the alarms stored so far are
  sent in the same run. The run still ends with the first error and logs
  every further one.
- The final count under the account lock keeps the cutoff of the count
  that named the candidate, so waiting for the lock costs no row.
- Each window counts its own rows, also if the short one is configured
  longer than the long one.
- One alarm per kind and account stands for 24 hours, in any chain, and is
  sent once. Accounts are locked before chains in every transaction.
"""

import logging
import threading
from contextlib import contextmanager, nullcontext
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import CommandError, call_command
from django.db import DatabaseError, DataError, OperationalError, connection, transaction
from django.db.backends.signals import connection_created
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from core.models import AuditLog, Facility, User
from core.services import system as system_service
from core.services.audit import audit_event
from core.services.compliance import breach_detection
from core.services.compliance._types import ComplianceStatus
from core.services.compliance.breach_detection import (
    WEBHOOK_DELIVERY_CATEGORY,
    run_all_detections,
    run_system_detections,
)
from core.services.compliance.cron import _breach_scan_checks
from tests._lock_cycle_helpers import run_in_another_session
from tests._retention_race_helpers import (
    backend_pid,
    park_until_the_other_session_waits,
    session_thread,
    waits_for_a_lock,
)
from tests.test_rls_functional import rls_test_role  # noqa: F401 - fixture
from tests.test_system_account_scope import _backdate

A = AuditLog.Action
WEBHOOK = "https://example.invalid/"


PRIVATE = "private-value-of-a-row"


class _DetectorFailed(RuntimeError):
    """The first failure of a run."""


class _AnotherDetectorFailed(LookupError):
    """A further failure in the same run."""


def _alarms():
    return AuditLog.objects.filter(action=A.SECURITY_VIOLATION)


def _stored():
    return {(alarm.detail["kind"], alarm.detail["count"], alarm.user_id, alarm.facility_id) for alarm in _alarms()}


def _sent(deliver):
    return sorted(call.args[0]["audit_id"] for call in deliver.call_args_list)


def _every_alarm():
    return sorted(str(pk) for pk in _alarms().values_list("pk", flat=True))


def _no_successful_run():
    return not AuditLog.objects.filter(target_type="BreachScanRun", detail__job_run__status="success").exists()


def _fail(name, when, error=_DetectorFailed):
    """Let the detector *name* raise *error* for the calls *when* selects, and only for those."""
    original = getattr(breach_detection, name)

    def detect(*args, **kwargs):
        if when(*args, **kwargs):
            raise error(PRIVATE)
        return original(*args, **kwargs)

    return patch.object(breach_detection, name, detect)


def _end_the_connection():
    """The server ends the connection of the run, as in a restart or a failover."""
    pid = backend_pid()

    def terminate():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_terminate_backend(%s, 5000)", [pid])
            return cursor.fetchone()[0]

    assert run_in_another_session(terminate) is True


@pytest.fixture(autouse=True)
def _a_connection_for_the_cleanup():
    """A test that fails with a lost connection leaves none to the next one."""
    yield
    if connection.connection is not None and connection.connection.closed:
        connection.close()


def _lose_the_connection(name, when):
    """End the connection once, right before the detector *name* reads in a call *when* selects."""
    original, lost = getattr(breach_detection, name), []

    def detect(*args, **kwargs):
        if not lost and when(*args, **kwargs):
            lost.append(name)
            _end_the_connection()
        return original(*args, **kwargs)

    return patch.object(breach_detection, name, detect)


troubles = pytest.mark.parametrize(
    ("trouble", "error"),
    [(_fail, _DetectorFailed), (_lose_the_connection, OperationalError)],
    ids=["error", "lost connection"],
)


def _failed_marker():
    marker = AuditLog.objects.get(target_type="BreachScanRun")
    return marker.detail["job_run"]["status"], marker.detail["job_run"]["failed"]


def _candidates_of(scope):
    """The scan of *scope* for candidates, not the final count about one account."""
    return lambda *args, **kwargs: args[:1] == (scope,) and kwargs.get("user") is None


def _system_candidates(*args, **kwargs):
    return not args and kwargs.get("user") is None


def _always(*args, **kwargs):
    return True


def _rows(action, count, *, user, facility, **extra):
    return [audit_event(action, user=user, facility=facility, **extra) for _ in range(count)]


def _system_account(name="private-system-name"):
    return User.objects.create_user(username=name, role=User.Role.SUPER_ADMIN, facility=None)


@pytest.fixture
def core_log(caplog):
    """Formatted warnings and errors of ``core``, which does not propagate (settings.LOGGING)."""
    core = logging.getLogger("core")
    core.addHandler(caplog.handler)
    caplog.set_level(logging.WARNING)
    plain = logging.Formatter("%(message)s")
    yield lambda: [plain.format(record) for record in caplog.records]
    core.removeHandler(caplog.handler)


# ---------------------------------------------------------------------------
# 1. A failing system detector
# ---------------------------------------------------------------------------

SYSTEM_DETECTORS = {
    "detect_anonymous_login_bursts": ("anonymous_login_burst", _always),
    "detect_super_admin_login_bursts": ("super_admin_bruteforce", _system_candidates),
    "detect_failed_login_burst": ("failed_login_burst", _candidates_of(None)),
    "detect_mfa_failure_burst": ("mfa_failure_burst", _candidates_of(None)),
    "detect_distributed_login_attack": ("distributed_login_attack", _candidates_of(None)),
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("failing", list(SYSTEM_DETECTORS))
def test_a_failing_system_detector_keeps_the_alarms_of_the_others(facility, settings, failing):
    """Each system detector stores its alarms, before and after the one that fails."""
    settings.BREACH_FAILED_LOGIN_THRESHOLD = 10
    settings.BREACH_ANON_LOGIN_IP_THRESHOLD = 2
    system = _system_account()
    for number in range(10):
        audit_event(A.LOGIN_FAILED, user=system, facility=None, ip_address=f"192.0.2.{number + 1}")
    _rows(A.MFA_FAILED, 10, user=system, facility=None)
    _rows(A.LOGIN_FAILED, 2, user=None, facility=None, ip_address="198.51.100.7")
    expected = {
        ("anonymous_login_burst", 2, None, None),
        ("super_admin_bruteforce", 10, system.pk, None),
        ("failed_login_burst", 10, system.pk, None),
        ("mfa_failure_burst", 10, system.pk, None),
        ("distributed_login_attack", 10, system.pk, None),
    }
    kind, when = SYSTEM_DETECTORS[failing]

    with _fail(failing, when), pytest.raises(_DetectorFailed):
        call_command("detect_breaches", stdout=StringIO())

    assert _stored() == {alarm for alarm in expected if alarm[0] != kind}
    assert _no_successful_run()


# ---------------------------------------------------------------------------
# 2. Stored alarms are sent although a detector fails
# ---------------------------------------------------------------------------

FAILURES = {
    "sign-in detector of the facility": ("detect_failed_login_burst", "first", None),
    "export detector": ("detect_mass_export", "first", "mass_export"),
    "deletion detector": ("detect_mass_delete", "first", "mass_delete"),
    "client destruction detector": ("detect_mass_client_destruction", "first", "mass_client_destruction"),
    "detector of a later facility": ("detect_mass_delete", "second", None),
    "system detector": ("detect_anonymous_login_bursts", None, None),
}


@pytest.mark.django_db(transaction=True)
@troubles
@pytest.mark.parametrize("failing", list(FAILURES))
def test_stored_alarms_are_sent_in_the_run_in_which_a_detector_fails(
    facility, second_facility, settings, failing, trouble, error
):
    """The run sends every stored alarm before it ends with the error.

    Covers the last mass detector too: its alarm is kept and sent when an
    earlier one fails, and the others are when it fails itself. If the
    connection to the database is lost, the run goes on with a new one.
    """
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    settings.BREACH_EXPORT_THRESHOLD = settings.BREACH_DELETE_THRESHOLD = 2
    settings.BREACH_CLIENT_DESTRUCTION_THRESHOLD = 2
    first, second = Facility.objects.all()
    exporter = User.objects.create_user(username="private-exporting-name", role=User.Role.STAFF, facility=first)
    _rows(A.EXPORT, 2, user=exporter, facility=first)
    _rows(A.DELETE, 2, user=None, facility=first)
    _rows(A.CLIENT_SOFT_DELETED, 2, user=None, facility=first)
    # An alarm the sign-in path stored before the run; only a scan sends it.
    system = _system_account()
    _rows(A.LOGIN_FAILED, 10, user=system, facility=None)
    breach_detection.record_super_admin_login_alarm(system)
    name, scope, lost = FAILURES[failing]
    scope = {"first": first, "second": second}.get(scope)
    when = _always if scope is None else _candidates_of(scope)

    with (
        trouble(name, when),
        patch.object(breach_detection, "_post_webhook", return_value=True) as deliver,
        pytest.raises(error),
    ):
        call_command("detect_breaches", stdout=StringIO())

    kinds = {kind for kind, *_ in _stored()}
    assert kinds == {"mass_export", "mass_delete", "mass_client_destruction", "super_admin_bruteforce"} - {lost}
    assert _sent(deliver) == _every_alarm()
    assert _failed_marker() == ("failed", 1)


@pytest.mark.django_db(transaction=True)
def test_a_facility_detector_that_fails_in_every_run_holds_back_no_alarm(facility, second_facility, settings):
    """A retry reaches back 24 hours only: an alarm that waited for a successful run longer was never sent."""
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    settings.BREACH_EXPORT_THRESHOLD = 2
    first, second = Facility.objects.all()
    exporter = User.objects.create_user(username="private-exporting-name", role=User.Role.STAFF, facility=first)
    _rows(A.EXPORT, 2, user=exporter, facility=first)
    later = timezone.now() + timedelta(hours=25)

    with (
        _fail("detect_mass_delete", _candidates_of(second)),
        patch.object(breach_detection, "_post_webhook", return_value=True) as deliver,
    ):
        with pytest.raises(_DetectorFailed):
            call_command("detect_breaches", stdout=StringIO())
        (alarm,) = _alarms()
        assert _sent(deliver) == [str(alarm.pk)]
        with pytest.raises(_DetectorFailed):
            call_command("detect_breaches", stdout=StringIO())
        with patch("django.utils.timezone.now", return_value=later), pytest.raises(_DetectorFailed):
            call_command("detect_breaches", stdout=StringIO())

    assert _sent(deliver) == [str(alarm.pk)]
    assert _no_successful_run()


@pytest.mark.django_db(transaction=True)
def test_a_failing_run_attempts_each_alarm_once_and_records_the_attempt_for_the_run(facility, settings):
    """The delivery after a failure carries the run's id, so the same run never tries an alarm twice."""
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    settings.BREACH_EXPORT_THRESHOLD = settings.BREACH_DELETE_THRESHOLD = 2
    exporter = User.objects.create_user(username="private-exporting-name", role=User.Role.STAFF, facility=facility)
    _rows(A.EXPORT, 2, user=exporter, facility=facility)
    _rows(A.DELETE, 2, user=None, facility=facility)

    with (
        _fail("detect_anonymous_login_bursts", _always),
        patch.object(breach_detection, "_post_webhook", return_value=False) as deliver,
        pytest.raises(_DetectorFailed),
    ):
        call_command("detect_breaches", stdout=StringIO())

    assert _sent(deliver) == _every_alarm()
    attempts = AuditLog.objects.filter(detail__category=WEBHOOK_DELIVERY_CATEGORY)
    assert sorted(attempts.values_list("target_id", flat=True)) == _every_alarm()
    (run_id,) = set(attempts.values_list("detail__run_id", flat=True))
    assert run_id
    assert breach_detection.count_failed_webhook_deliveries(run_id) == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("detector", ["succeeds", "fails"])
def test_a_failing_delivery_of_one_chain_holds_back_no_other_chain(
    facility, second_facility, settings, core_log, detector
):
    """The error of the delivery ends the run too, but only after the other chains, and never hides the first."""
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    settings.BREACH_DELETE_THRESHOLD = 2
    first, second = Facility.objects.all()
    for scope in (first, second):
        _rows(A.DELETE, 2, user=None, facility=scope)

    def send(payload, *, error_details=None):
        if payload["facility"] == first.name:
            raise _AnotherDetectorFailed(PRIVATE)
        return True

    fails = detector == "fails"
    with (
        _fail("detect_mass_export", lambda *args, **kwargs: fails and args == (first,)),
        patch.object(breach_detection, "_post_webhook", side_effect=send),
        pytest.raises(_DetectorFailed if fails else _AnotherDetectorFailed),
    ):
        call_command("detect_breaches", stdout=StringIO())

    assert _stored() == {("mass_delete", 2, None, first.pk), ("mass_delete", 2, None, second.pk)}
    delivered = AuditLog.objects.filter(detail__category=WEBHOOK_DELIVERY_CATEGORY)
    assert list(delivered.values_list("facility", "detail__result")) == [(second.pk, "delivered")]
    assert _no_successful_run()
    assert len([line for line in core_log() if "_AnotherDetectorFailed" in line]) == (1 if fails else 0)


# ---------------------------------------------------------------------------
# 3. Failures in two chains, counted together only by the system scan
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_failures_in_two_chains_warn_although_a_facility_step_fails(facility, second_facility):
    """Six failures as a staff account, four after the promotion: no facility step sees ten."""
    account = User.objects.create_user(username="private-promoted-name", role=User.Role.STAFF, facility=facility)
    _rows(A.MFA_FAILED, 6, user=account, facility=facility)
    User.objects.filter(pk=account.pk).update(role=User.Role.SUPER_ADMIN, facility=None)
    _rows(A.MFA_FAILED, 4, user=account, facility=None)

    with _fail("detect_mass_export", _candidates_of(facility)), pytest.raises(_DetectorFailed):
        call_command("detect_breaches", stdout=StringIO())

    assert _stored() == {("mfa_failure_burst", 10, account.pk, None)}


# ---------------------------------------------------------------------------
# 4. The cutoff after waiting for the account lock
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("scan", ["facility scan", "full run", "system scan"])
def test_the_decision_under_the_account_lock_keeps_the_cutoff_of_the_first_count(facility, scan):
    """Ten failures, the oldest 59 minutes and 58 seconds old when counted; the lock takes four seconds.

    Another connection changes the account and holds it while the scan
    waits. The scan's clock moves on during the wait; the rows keep their
    time, since ``AuditLog.timestamp`` binds the real clock as its default.
    """
    system = scan == "system scan"
    account = User.objects.create_user(
        username="private-waiting-name",
        role=User.Role.SUPER_ADMIN if system else User.Role.STAFF,
        facility=None if system else facility,
    )
    chain = account.audit_facility
    rows = _rows(A.MFA_FAILED, 10, user=account, facility=chain)
    _backdate(rows[:1], seconds=30)
    oldest = AuditLog.objects.filter(user=account).earliest("timestamp").timestamp
    clock = {"now": oldest + timedelta(minutes=60, seconds=-2)}
    scan_session = {"pid": backend_pid()}
    holding = threading.Event()
    results, errors = {}, {}

    def change_the_account():
        with transaction.atomic():
            User.objects.filter(pk=account.pk).update(first_name="Changed")
            park_until_the_other_session_waits(holding, scan_session)
            waited = waits_for_a_lock(scan_session["pid"])
            clock["now"] += timedelta(seconds=4)
        return waited

    holder = session_thread("account change", change_the_account, results, errors)
    holder.start()
    try:
        assert holding.wait(timeout=10)
        with patch("django.utils.timezone.now", side_effect=lambda: clock["now"]):
            if scan == "facility scan":
                run_all_detections(facility)
            elif scan == "system scan":
                run_system_detections()
            else:
                call_command("detect_breaches", stdout=StringIO())
    finally:
        holder.join(timeout=30)

    assert errors == {}
    assert results == {"account change": True}
    chain_id = chain.pk if chain is not None else None
    assert _stored() == {("mfa_failure_burst", 10, account.pk, chain_id)}


SIGN_IN_BURSTS = {
    "failed_login_burst": (A.LOGIN_FAILED, 20, 60),
    "mfa_failure_burst": (A.MFA_FAILED, 10, 60),
    "distributed_login_attack": (A.LOGIN_FAILED, 10, 60),
    "super_admin_bruteforce": (A.LOGIN_FAILED, 10, 15),
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", list(SIGN_IN_BURSTS))
def test_every_sign_in_count_reaches_back_from_the_given_time(facility, kind):
    """Two minutes after the window has passed, the count as of an earlier time still sees every row."""
    action, count, minutes = SIGN_IN_BURSTS[kind]
    system = kind == "super_admin_bruteforce"
    account = (
        _system_account()
        if system
        else User.objects.create_user(username="private-staff-name", role=User.Role.STAFF, facility=facility)
    )
    scope = account.audit_facility
    rows = [
        audit_event(action, user=account, facility=scope, ip_address=f"192.0.2.{number + 1}") for number in range(count)
    ]
    _backdate(rows, minutes=minutes + 2)
    as_of = timezone.now() - timedelta(minutes=3)

    finding = breach_detection._sign_in_burst(kind, scope, account, as_of)

    assert (finding["kind"], finding["count"], finding["as_of"]) == (kind, count, as_of)
    assert breach_detection._sign_in_burst(kind, scope, account) is None


@pytest.mark.django_db(transaction=True)
def test_a_former_facility_is_a_scope_as_of_the_given_time(facility, second_facility):
    """Its chain holds the rows of a moved account; they have left the long window since the first count."""
    account = User.objects.create_user(username="private-moved-name", role=User.Role.STAFF, facility=second_facility)
    _backdate(_rows(A.MFA_FAILED, 1, user=account, facility=facility), hours=24, minutes=2)
    as_of = timezone.now() - timedelta(minutes=3)

    assert breach_detection._sign_in_scopes("mfa_failure_burst", account, as_of) == [second_facility, facility]
    assert breach_detection._sign_in_scopes("mfa_failure_burst", account) == [second_facility]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("earlier", ["facility", "system"])
def test_of_two_counts_that_named_an_account_the_earlier_sets_the_cutoff(facility, earlier):
    """Inside an outer transaction one decision follows the facility scan and the system scan."""
    account = User.objects.create_user(username="private-named-name", role=User.Role.STAFF, facility=facility)
    rows = _rows(A.MFA_FAILED, 11, user=account, facility=facility)
    _backdate(rows[:1], seconds=30)
    oldest = AuditLog.objects.get(pk=rows[0].pk).timestamp
    first = oldest + timedelta(minutes=60, seconds=-2)
    second = first + timedelta(seconds=4)
    facility_time, system_time = (first, second) if earlier == "facility" else (second, first)
    named = {
        facility: breach_detection.detect_mfa_failure_burst(facility, candidates=True, now=facility_time),
        None: breach_detection.detect_mfa_failure_burst(None, candidates=True, now=system_time),
    }
    assert sorted(finding["count"] for (finding,) in named.values()) == [10, 11]

    with breach_detection._chain_scope(None):
        (alarm,) = breach_detection._record_candidates(named)

    assert _stored() == {("mfa_failure_burst", 11, account.pk, facility.pk)}
    assert "as_of" not in alarm.detail


# ---------------------------------------------------------------------------
# 5. Swapped window lengths
# ---------------------------------------------------------------------------

WINDOWED = {
    "failed_login_burst": (A.LOGIN_FAILED, "BREACH_FAILED_LOGIN_THRESHOLD"),
    "mfa_failure_burst": (A.MFA_FAILED, "BREACH_MFA_FAILURE_THRESHOLD"),
    "mass_export": (A.EXPORT, "BREACH_EXPORT_THRESHOLD"),
    "mass_delete": (A.DELETE, "BREACH_DELETE_THRESHOLD"),
    "mass_client_destruction": (A.CLIENT_SOFT_DELETED, "BREACH_CLIENT_DESTRUCTION_THRESHOLD"),
}


def _rows_45_minutes_ago(kind, facility):
    action, _ = WINDOWED[kind]
    account = User.objects.create_user(username="private-windowed-name", role=User.Role.STAFF, facility=facility)
    _backdate(_rows(action, 2, user=account, facility=facility), minutes=45)
    return account


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", list(WINDOWED))
def test_a_short_window_longer_than_the_long_one_counts_its_own_rows(facility, settings, kind):
    """Short window 60 minutes, long window 30: rows 45 minutes old belong to the short one."""
    _, threshold = WINDOWED[kind]
    settings.BREACH_DETECTION_WINDOW_MINUTES = 60
    settings.BREACH_DETECTION_LONG_WINDOW_MINUTES = 30
    setattr(settings, threshold, 2)
    setattr(settings, f"{threshold}_LONG", 1000)
    _rows_45_minutes_ago(kind, facility)

    alarms = run_all_detections(facility)

    assert [(alarm.detail["kind"], alarm.detail["count"], alarm.detail["window_minutes"]) for alarm in alarms] == [
        (kind, 2, 60)
    ]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", list(WINDOWED))
def test_a_long_window_shorter_than_the_short_one_counts_only_its_own_rows(facility, settings, kind):
    """Guard for the change above: the wider row set must not reach the long count."""
    _, threshold = WINDOWED[kind]
    settings.BREACH_DETECTION_WINDOW_MINUTES = 60
    settings.BREACH_DETECTION_LONG_WINDOW_MINUTES = 30
    setattr(settings, threshold, 3)
    setattr(settings, f"{threshold}_LONG", 2)
    _rows_45_minutes_ago(kind, facility)

    assert run_all_detections(facility) == []


# ---------------------------------------------------------------------------
# 6. Every further failure is logged
# ---------------------------------------------------------------------------

SECOND_FAILURES = {
    "same facility": ("detect_mass_delete", "first"),
    "later facility": ("detect_mass_delete", "second"),
    "system scan": ("detect_anonymous_login_bursts", None),
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("where", list(SECOND_FAILURES))
def test_every_further_failure_of_a_run_is_logged(facility, second_facility, core_log, where):
    """The run ends with the first error; the log names the class and the stack of every further one."""
    first, second = Facility.objects.all()
    name, scope = SECOND_FAILURES[where]
    scope = {"first": first, "second": second}.get(scope)
    with (
        _fail("detect_mass_export", _candidates_of(first)),
        _fail(name, _always if scope is None else _candidates_of(scope), error=_AnotherDetectorFailed),
        pytest.raises(_DetectorFailed),
    ):
        call_command("detect_breaches", stdout=StringIO())

    (line,) = core_log()
    assert line.startswith("breach_scan_step_failed: _AnotherDetectorFailed\n")
    assert ", in detect\n" in line
    # A database error quotes the values of the row in its message.
    assert PRIVATE not in line


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("delivery", ["succeeds", "fails"])
def test_a_run_with_failed_steps_is_marked_as_failed_with_their_number(facility, second_facility, settings, delivery):
    """The overview reports the failure at once, not only when the last success is hours old."""
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    settings.BREACH_DELETE_THRESHOLD = 2
    first, second = Facility.objects.all()
    _rows(A.DELETE, 2, user=None, facility=second)

    with (
        _fail("detect_mass_export", _candidates_of(first)),
        _fail("detect_anonymous_login_bursts", _always, error=_AnotherDetectorFailed),
        patch.object(breach_detection, "_post_webhook", return_value=delivery == "succeeds"),
        pytest.raises(_DetectorFailed),
    ):
        call_command("detect_breaches", stdout=(out := StringIO()))

    marker = AuditLog.objects.get(target_type="BreachScanRun")
    assert marker.detail["findings"] == 1
    assert marker.detail["job_run"] == {
        "scope": "installation",
        "status": "failed",
        "processed": 2,
        "skipped": 0,
        "failed": 2,
    }
    assert "Run coverage: processed=2, skipped=0, failed=2, system_scan=True." in out.getvalue()
    (check,) = _breach_scan_checks()
    assert check.status == ComplianceStatus.CRITICAL

    with patch.object(breach_detection, "_post_webhook", return_value=True):
        call_command("detect_breaches", stdout=StringIO())
    (check,) = _breach_scan_checks()
    assert check.status == ComplianceStatus.OK


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("detector", ["succeeds", "fails"])
def test_a_failed_delivery_is_named_also_next_to_a_failed_step(facility, second_facility, settings, core_log, detector):
    """The runbook tells how to find a failed delivery by its text; it holds a number and no value of a row."""
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    settings.BREACH_DELETE_THRESHOLD = 2
    first, second = Facility.objects.all()
    _rows(A.DELETE, 2, user=None, facility=second)
    fails = detector == "fails"

    with (
        _fail("detect_mass_export", lambda *args, **kwargs: fails and args == (first,)),
        patch.object(breach_detection, "_post_webhook", return_value=False),
        pytest.raises(_DetectorFailed if fails else CommandError) as ended,
    ):
        call_command("detect_breaches", stdout=StringIO())

    named = [line for line in core_log() if "Breach webhook delivery failed 1 time(s)" in line]
    if fails:
        assert len(named) == 1
        assert not [line for line in core_log() if PRIVATE in line]
    else:
        # The run ends with it, so the log does not repeat it.
        assert named == []
        assert str(ended.value).startswith("Breach webhook delivery failed 1 time(s)")


@pytest.mark.django_db(transaction=True)
def test_a_run_without_a_finding_does_not_claim_success_after_a_failed_step(facility):
    with _fail("detect_mass_export", _always), pytest.raises(_DetectorFailed):
        call_command("detect_breaches", stdout=(out := StringIO()))
    assert "Keine neuen Breach-Findings." not in out.getvalue()
    assert "failed=1" in out.getvalue()


@pytest.mark.django_db(transaction=True)
def test_a_failed_filtered_run_writes_no_marker(facility):
    """It omits the system heuristics, so it says nothing about the state of the hourly job (Refs #2583)."""
    with _fail("detect_mass_export", _always), pytest.raises(_DetectorFailed):
        call_command("detect_breaches", "--facility", facility.name, stdout=StringIO())
    assert not AuditLog.objects.filter(target_type="BreachScanRun").exists()


@pytest.mark.django_db(transaction=True)
def test_a_marker_that_cannot_be_written_does_not_hide_the_first_error(facility, core_log):
    with (
        _fail("detect_mass_export", _always),
        patch("core.management.commands.detect_breaches.audit_event", side_effect=_AnotherDetectorFailed(PRIVATE)),
        pytest.raises(_DetectorFailed),
    ):
        call_command("detect_breaches", stdout=StringIO())
    (line,) = core_log()
    assert line.startswith("breach_scan_step_failed: _AnotherDetectorFailed\n")


# ---------------------------------------------------------------------------
# 7. The database ends one step of the run
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_a_step_the_database_aborts_leaves_the_rest_of_the_run(facility, second_facility, settings):
    """As the victim of a deadlock (``40P01``), the scan loses one step, not the run (Refs #3331).

    Here a lock timeout ends the first facility's export decision: an
    account change holds the exporting account. The second facility, the
    system scan and the delivery still follow.
    """
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    settings.BREACH_EXPORT_THRESHOLD = settings.BREACH_DELETE_THRESHOLD = 2
    settings.BREACH_ANON_LOGIN_IP_THRESHOLD = 2
    first, second = Facility.objects.all()
    exporter = User.objects.create_user(username="private-exporting-name", role=User.Role.STAFF, facility=first)
    _rows(A.EXPORT, 2, user=exporter, facility=first)
    _rows(A.DELETE, 2, user=None, facility=second)
    _rows(A.LOGIN_FAILED, 2, user=None, facility=None, ip_address="198.51.100.7")
    holding, done = threading.Event(), threading.Event()
    results, errors = {}, {}

    def hold_the_exporter():
        with transaction.atomic():
            User.objects.filter(pk=exporter.pk).update(first_name="Changed")
            holding.set()
            assert done.wait(timeout=30)
        return "committed"

    holder = session_thread("account change", hold_the_exporter, results, errors)
    holder.start()
    try:
        assert holding.wait(timeout=10)
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout = '1s'")
        with (
            patch.object(breach_detection, "_post_webhook", return_value=True) as deliver,
            pytest.raises(DatabaseError),
        ):
            call_command("detect_breaches", stdout=StringIO())
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET lock_timeout")
        done.set()
        holder.join(timeout=30)

    assert errors == {}
    assert _stored() == {("mass_delete", 2, None, second.pk), ("anonymous_login_burst", 2, None, None)}
    assert _sent(deliver) == _every_alarm()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("failing", "next_step"),
    [
        ("detect_mass_export", "detect_mass_delete"),
        ("detect_anonymous_login_bursts", "detect_super_admin_login_bursts"),
    ],
    ids=["facility", "system scan"],
)
@pytest.mark.parametrize("connection_is_lost", [False, True], ids=["error", "lost connection"])
def test_inside_an_outer_transaction_the_first_error_ends_the_run(
    facility, settings, failing, next_step, connection_is_lost
):
    """PostgreSQL accepts no statement after an error there: a later step would only hide it behind its own."""
    settings.BREACH_FAILED_LOGIN_THRESHOLD = 2
    _rows(A.LOGIN_FAILED, 2, user=_system_account(), facility=None)

    def fail(*args):
        if connection_is_lost:
            _end_the_connection()
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 / 0")

    with (
        patch.object(breach_detection, failing, fail),
        patch.object(breach_detection, next_step) as later,
        pytest.raises(OperationalError if connection_is_lost else DataError),
        transaction.atomic(),
    ):
        call_command("detect_breaches", stdout=StringIO())

    later.assert_not_called()
    assert _stored() == set()


@contextmanager
def _as_the_app_with_a_bypass_of_the_session(role):
    """Every connection of this thread has the restricted *role*, but only the first one its bypass setting."""
    thread = threading.current_thread()

    def assume_the_role(sender, connection, **kwargs):
        if threading.current_thread() is thread:
            with connection.cursor() as cursor:
                cursor.execute(f"SET ROLE {role}")

    connection.close()
    connection_created.connect(assume_the_role)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.is_super_admin', 'true', false)")
        yield
    finally:
        connection_created.disconnect(assume_the_role)
        connection.close()


@pytest.mark.django_db(transaction=True)
def test_after_a_lost_connection_every_step_sets_its_own_row_access(
    facility,
    second_facility,
    settings,
    rls_test_role,  # noqa: F811
):
    """The setting of the session is gone with it. A detector without access counts no row and reports no error."""
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    settings.BREACH_EXPORT_THRESHOLD = settings.BREACH_DELETE_THRESHOLD = 2
    settings.BREACH_CLIENT_DESTRUCTION_THRESHOLD = settings.BREACH_ANON_LOGIN_IP_THRESHOLD = 2
    first, second = Facility.objects.all()
    exporter = User.objects.create_user(username="private-exporting-name", role=User.Role.STAFF, facility=second)
    _rows(A.EXPORT, 2, user=exporter, facility=second)
    _rows(A.MFA_FAILED, 10, user=exporter, facility=second)
    for scope in (first, second):
        _rows(A.DELETE, 2, user=None, facility=scope)
        _rows(A.CLIENT_SOFT_DELETED, 2, user=None, facility=scope)
    _rows(A.LOGIN_FAILED, 2, user=None, facility=None, ip_address="198.51.100.7")

    with (
        _as_the_app_with_a_bypass_of_the_session(rls_test_role),
        _lose_the_connection("detect_mass_export", _candidates_of(first)),
        patch.object(breach_detection, "_post_webhook", return_value=True) as deliver,
        pytest.raises(OperationalError),
    ):
        call_command("detect_breaches", stdout=StringIO())

    assert _stored() == {
        *(("mass_delete", 2, None, scope.pk) for scope in (first, second)),
        *(("mass_client_destruction", 2, None, scope.pk) for scope in (first, second)),
        ("mass_export", 2, exporter.pk, second.pk),
        ("mfa_failure_burst", 10, exporter.pk, second.pk),
        ("anonymous_login_burst", 2, None, None),
    }
    assert _sent(deliver) == _every_alarm()
    assert _failed_marker() == ("failed", 1)


def _lose_the_connection_before(target, name):
    """End the connection once, right before *name* of *target* is called, and record whether no transaction was open.

    Django drops a dead connection itself when it leaves an ``atomic`` block.
    In autocommit only the step can close it.
    """
    original, outside = getattr(target, name), []

    def losing(*args, **kwargs):
        if not outside:
            outside.append(transaction.get_autocommit())
            _end_the_connection()
        return original(*args, **kwargs)

    return patch.object(target, name, losing), outside


def _two_mass_deletions(settings):
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    settings.BREACH_DELETE_THRESHOLD = 2
    first, second = Facility.objects.all()
    for scope in (first, second):
        _rows(A.DELETE, 2, user=None, facility=scope)
    return first, second


@pytest.mark.django_db(transaction=True)
def test_a_connection_lost_outside_a_transaction_costs_only_the_step_that_reads(facility, second_facility, settings):
    """The first sign-in detector loses it before its read opens a transaction; every other step still runs."""
    first, second = _two_mass_deletions(settings)
    loss, outside = _lose_the_connection_before(system_service, "rls_bypass_for_read")

    with (
        loss,
        patch.object(breach_detection, "_post_webhook", return_value=True) as deliver,
        pytest.raises(OperationalError),
    ):
        call_command("detect_breaches", stdout=StringIO())

    assert outside == [True]
    assert _stored() == {("mass_delete", 2, None, first.pk), ("mass_delete", 2, None, second.pk)}
    assert _sent(deliver) == _every_alarm()
    assert _failed_marker() == ("failed", 1)


@pytest.mark.django_db(transaction=True)
def test_a_connection_lost_before_a_delivery_costs_only_that_chain_its_attempt(facility, second_facility, settings):
    """The lock of the first chain is taken in autocommit; the second chain still sends, the next run catches up."""
    first, second = _two_mass_deletions(settings)
    loss, outside = _lose_the_connection_before(breach_detection, "_deliver")

    with (
        loss,
        patch.object(breach_detection, "_post_webhook", return_value=True) as deliver,
        pytest.raises(OperationalError),
    ):
        call_command("detect_breaches", stdout=StringIO())

    assert outside == [True]
    assert _stored() == {("mass_delete", 2, None, first.pk), ("mass_delete", 2, None, second.pk)}
    assert [call.args[0]["facility"] for call in deliver.call_args_list] == [second.name]
    assert _failed_marker() == ("failed", 1)

    with patch.object(breach_detection, "_post_webhook", return_value=True) as deliver:
        call_command("detect_breaches", stdout=StringIO())
    assert [call.args[0]["facility"] for call in deliver.call_args_list] == [first.name]


@pytest.mark.django_db(transaction=True)
def test_a_connection_lost_during_a_delivery_leaves_the_next_chain_its_own_lock(facility, second_facility, settings):
    """The lock that keeps overlapping deliveries apart ends with the connection; no request follows without it."""
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    settings.BREACH_DELETE_THRESHOLD = 2
    first, second = Facility.objects.all()
    for scope in (first, second):
        _rows(A.DELETE, 2, user=None, facility=scope)
    held = {}

    def send(payload, *, error_details=None):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid() AND granted"
            )
            held[payload["facility"]] = cursor.fetchone()[0]
        if payload["facility"] == first.name:
            _end_the_connection()
        return True

    with patch.object(breach_detection, "_post_webhook", side_effect=send), pytest.raises(OperationalError):
        call_command("detect_breaches", stdout=StringIO())

    assert held == {first.name: 1, second.name: 1}
    receipts = AuditLog.objects.filter(detail__category=WEBHOOK_DELIVERY_CATEGORY)
    assert list(receipts.values_list("facility", "detail__result")) == [(second.pk, "delivered")]
    assert _failed_marker() == ("failed", 1)


@pytest.mark.django_db(transaction=True)
def test_collected_findings_are_decided_also_without_an_outer_transaction(facility, settings):
    """A caller that hands findings over loses none, whatever transaction it is in."""
    settings.BREACH_DELETE_THRESHOLD = 2
    _rows(A.DELETE, 2, user=None, facility=facility)
    collected = {facility: breach_detection.detect_mass_delete(facility)}

    (alarm,) = run_system_detections(collected=collected)

    assert _stored() == {("mass_delete", 2, None, facility.pk)}
    assert alarm.facility == facility


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("scope", ["facility", "system"])
def test_the_chain_scope_reraises_the_database_error_of_its_body(facility, scope):
    """A deadlock or lock timeout in a scan step must surface as itself.

    Resetting the RLS setting in the failed transaction raised a second
    error ("current transaction is aborted") that replaced the first.
    """
    with pytest.raises(DataError), breach_detection._chain_scope(facility if scope == "facility" else None):
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 / 0")


# ---------------------------------------------------------------------------
# 8. A filtered run
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
@troubles
def test_a_filtered_run_keeps_and_sends_the_alarms_found_before_a_detector_fails(facility, settings, trouble, error):
    """``--facility`` decided all findings at the end: one failing detector discarded the others.

    v0.99.14 stored and sent each finding right after its detector.
    """
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    settings.BREACH_EXPORT_THRESHOLD = settings.BREACH_FAILED_LOGIN_THRESHOLD = 2
    exporter = User.objects.create_user(username="private-exporting-name", role=User.Role.STAFF, facility=facility)
    _rows(A.EXPORT, 2, user=exporter, facility=facility)
    _rows(A.LOGIN_FAILED, 2, user=exporter, facility=facility)

    with (
        trouble("detect_mass_delete", _always),
        patch.object(breach_detection, "_post_webhook", return_value=True) as deliver,
        pytest.raises(error),
    ):
        call_command("detect_breaches", "--facility", facility.name, stdout=StringIO())

    assert _stored() == {
        ("failed_login_burst", 2, exporter.pk, facility.pk),
        ("mass_export", 2, exporter.pk, facility.pk),
    }
    assert _sent(deliver) == _every_alarm()


# ---------------------------------------------------------------------------
# Guards that hold today and must keep holding
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_one_alarm_and_one_delivery_per_kind_and_account_across_a_failed_and_a_full_run(facility, settings):
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    staff = User.objects.create_user(username="private-staff-name", role=User.Role.STAFF, facility=facility)
    _rows(A.MFA_FAILED, 10, user=staff, facility=facility)
    system = _system_account()
    _rows(A.MFA_FAILED, 10, user=system, facility=None)

    with patch.object(breach_detection, "_post_webhook", return_value=True) as deliver:
        with _fail("detect_anonymous_login_bursts", _always), pytest.raises(_DetectorFailed):
            call_command("detect_breaches", stdout=StringIO())
        call_command("detect_breaches", stdout=StringIO())

    assert sorted(_alarms().values_list("detail__kind", "user", "facility")) == sorted(
        [("mfa_failure_burst", staff.pk, facility.pk), ("mfa_failure_burst", system.pk, None)]
    )
    assert _sent(deliver) == _every_alarm()
    receipts = AuditLog.objects.filter(detail__category=WEBHOOK_DELIVERY_CATEGORY)
    assert sorted(receipts.values_list("target_id", flat=True)) == _every_alarm()


@pytest.mark.django_db(transaction=True)
def test_every_transaction_of_the_system_scan_locks_accounts_before_chains(facility, settings):
    """Accounts first, then every chain, then the first alarm row; after it only chains held already."""
    from core.services.audit.chain import advisory_lock_name

    settings.BREACH_FAILED_LOGIN_THRESHOLD = 10
    settings.BREACH_ANON_LOGIN_IP_THRESHOLD = 2
    system = _system_account()
    for number in range(10):
        audit_event(A.LOGIN_FAILED, user=system, facility=None, ip_address=f"192.0.2.{number + 1}")
    _rows(A.MFA_FAILED, 10, user=system, facility=None)
    _rows(A.LOGIN_FAILED, 2, user=None, facility=None, ip_address="198.51.100.7")
    names = [advisory_lock_name(None), advisory_lock_name(facility.pk)]

    with CaptureQueriesContext(connection) as queries:
        call_command("detect_breaches", stdout=StringIO())
    assert len(_stored()) == 5

    transactions: list[list[tuple[str, str | None]]] = [[]]
    for query in queries.captured_queries:
        sql = query["sql"]
        if sql == "BEGIN":
            transactions.append([])
        elif 'FROM "core_user"' in sql and "FOR NO KEY" in sql:
            transactions[-1].append(("account", None))
        elif "pg_advisory_xact_lock(hashtext(" in sql:
            transactions[-1].append(("chain", next(name for name in names if f"'{name}'" in sql)))
        elif sql.startswith('INSERT INTO "core_auditlog"') and f"'{A.SECURITY_VIOLATION.value}'" in sql:
            transactions[-1].append(("alarm", None))
    writing = [steps for steps in transactions if ("alarm", None) in steps]
    assert writing
    for steps in writing:
        first_chain = next(index for index, (step, _) in enumerate(steps) if step == "chain")
        first_alarm = steps.index(("alarm", None))
        assert all(index < first_chain for index, (step, _) in enumerate(steps) if step == "account")
        before = {name for step, name in steps[:first_alarm] if step == "chain"}
        assert {name for step, name in steps[first_alarm:] if step == "chain"} <= before


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("connection_is_lost", [False, True], ids=["one connection", "lost connection"])
def test_every_transaction_of_the_system_scan_starts_with_the_serialisation_lock(
    facility, settings, connection_is_lost
):
    """Overlapping system scans stay apart in every detector's transaction, before any other lock (Refs #2719).

    The lock ends with its transaction, so a step on a new connection takes it again.
    """
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    system = _system_account()
    _rows(A.MFA_FAILED, 10, user=system, facility=None)
    settings.BREACH_ANON_LOGIN_IP_THRESHOLD = 2
    _rows(A.LOGIN_FAILED, 2, user=None, facility=None, ip_address="198.51.100.7")

    lost = _lose_the_connection("detect_anonymous_login_bursts", _always) if connection_is_lost else nullcontext()
    with (
        lost,
        patch.object(breach_detection, "_post_webhook", return_value=True),
        CaptureQueriesContext(connection) as queries,
        pytest.raises(OperationalError) if connection_is_lost else nullcontext(),
    ):
        run_system_detections(collected={facility: []})

    transactions: list[list[str]] = [[]]
    for query in queries.captured_queries:
        if query["sql"] == "BEGIN":
            transactions.append([])
        elif breach_detection.SYSTEM_DELIVERY_LOCK in query["sql"] and "_xact_lock(" in query["sql"]:
            transactions[-1].append("serialisation")
        elif "core_auditlog" in query["sql"] or "core_user" in query["sql"] or "_xact_lock(" in query["sql"]:
            transactions[-1].append("other")
    serialised = [steps for steps in transactions if "serialisation" in steps]
    assert len(serialised) == len(SYSTEM_DETECTORS)
    assert all(steps[0] == "serialisation" and steps.count("serialisation") == 1 for steps in serialised)
    kept = {"mfa_failure_burst"} if connection_is_lost else {"mfa_failure_burst", "anonymous_login_burst"}
    assert {kind for kind, *_ in _stored()} == kept
