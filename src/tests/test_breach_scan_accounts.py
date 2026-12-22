"""Whose rows a scan counts, under which context, and for which run it delivers (Refs #3345).

Gaps a mutation run found in ``breach_detection``. Each test names the wrong
variant that used to stay unnoticed:

- the final count takes the rows of every account instead of the one account;
- a full scan names only the accounts the system chain counts already, so an
  account that changes during the run is lost;
- a decision or a delivery runs in the RLS context of another chain;
- the run's id is missing in the delivery and in its receipt.
"""

import threading
from contextlib import ExitStack, contextmanager, nullcontext
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.db import connection, connections, transaction

from core.models import AuditLog, Facility, User
from core.services.audit import audit_event
from core.services.compliance import breach_detection
from core.services.compliance.breach_detection import (
    WEBHOOK_DELIVERY_CATEGORY,
    record_finding,
    record_system_finding,
    run_all_detections,
    run_system_detections,
)
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)

A = AuditLog.Action
WEBHOOK = "https://example.invalid/"
ACTIONS = {
    "failed_login_burst": A.LOGIN_FAILED,
    "mfa_failure_burst": A.MFA_FAILED,
    "distributed_login_attack": A.LOGIN_FAILED,
    "super_admin_bruteforce": A.LOGIN_FAILED,
}


@pytest.fixture
def thresholds(settings):
    """Ten failures, or ten addresses, reach each of the four sign-in alarms."""
    settings.BREACH_FAILED_LOGIN_THRESHOLD = 10
    settings.BREACH_MFA_FAILURE_THRESHOLD = 10
    settings.BREACH_DISTRIBUTED_LOGIN_IP_THRESHOLD = 10
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = None


def _account(name, facility, role=User.Role.STAFF):
    return User.objects.create_user(username=f"private-{name}-name", role=role, facility=facility)


def _failures(kind, account, chain, count):
    for number in range(count):
        audit_event(ACTIONS[kind], user=account, facility=chain, ip_address=f"192.0.2.{number + 1}")


def _alarms(kind):
    alarms = AuditLog.objects.filter(action=A.SECURITY_VIOLATION, detail__kind=kind)
    return sorted(alarms.values_list("user", "facility", "detail__count"))


def _commit(work):
    """Run *work* on a connection of its own and commit it before returning."""

    def run():
        try:
            work()
        finally:
            connections.close_all()

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(timeout=30)
    assert not thread.is_alive()


# ---------------------------------------------------------------------------
# Two conspicuous accounts at once
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("scan", "kind"),
    # super_admin_bruteforce concerns system accounts only.
    [("facility", kind) for kind in ACTIONS if kind != "super_admin_bruteforce"]
    + [("system", kind) for kind in ACTIONS],
)
def test_each_of_two_accounts_warns_with_its_own_count(facility, thresholds, kind, scan):
    system = scan == "system"
    role, chain = (User.Role.SUPER_ADMIN, None) if system else (User.Role.STAFF, facility)
    accounts = {_account(name, chain, role): count for name, count in (("first", 11), ("second", 13))}
    for account, count in accounts.items():
        _failures(kind, account, chain, count)

    if system:
        run_system_detections()
    else:
        run_all_detections(facility)

    chain_id = chain.pk if chain is not None else None
    assert _alarms(kind) == sorted((account.pk, chain_id, count) for account, count in accounts.items())


# ---------------------------------------------------------------------------
# An account that changes during a full scan
# ---------------------------------------------------------------------------


def _full_scan(path):
    if path == "nested":
        with transaction.atomic():
            call_command("detect_breaches", stdout=StringIO())
    else:
        call_command("detect_breaches", stdout=StringIO())


paths = pytest.mark.parametrize("path", ["steps", "nested"])


@paths
@pytest.mark.parametrize("kind", ["failed_login_burst", "mfa_failure_burst", "distributed_login_attack"])
def test_a_move_past_both_facility_scans_costs_no_alarm(facility, second_facility, thresholds, kind, path):
    """Moved into the facility scanned already, out of the one not scanned yet: only the system scan sees it."""
    scanned_first, scanned_later = Facility.objects.all()  # the command's order
    account = _account("moved", scanned_later)
    _failures(kind, account, None, 10)
    moved = []

    def scan(scanned, **kwargs):
        entries = run_all_detections(scanned, **kwargs)
        if not moved:
            _commit(lambda: moved.append(User.objects.filter(pk=account.pk).update(facility=scanned_first)))
        return entries

    with patch("core.management.commands.detect_breaches.run_all_detections", side_effect=scan):
        _full_scan(path)

    assert moved == [1]
    assert _alarms(kind) == [(account.pk, scanned_first.pk, 10)]


@paths
def test_a_promotion_right_before_the_lock_raises_the_alarm_for_a_system_account(facility, thresholds, path):
    """Still a staff account when the system scan reads the failures, a system account when it decides."""
    kind = "super_admin_bruteforce"
    account = _account("promoted", facility)
    _failures(kind, account, facility, 10)
    lock_accounts = breach_detection._lock_finding_accounts
    promoted = []

    def lock(findings):
        if not promoted and any(finding["kind"] == kind for finding in findings):
            _commit(lambda: promoted.append(User.objects.filter(pk=account.pk).update(role=User.Role.SUPER_ADMIN)))
        return lock_accounts(findings)

    with patch.object(breach_detection, "_lock_finding_accounts", side_effect=lock):
        _full_scan(path)

    assert promoted == [1]
    assert _alarms(kind) == [(account.pk, None, 10)]


def test_a_system_scan_on_its_own_names_only_the_accounts_it_counts(facility, thresholds):
    """Guard for the two tests above: without the facility scans the candidates stay with their facility."""
    account = _account("staying", facility)
    _failures("mfa_failure_burst", account, None, 10)

    with patch.object(
        breach_detection, "_lock_finding_accounts", wraps=breach_detection._lock_finding_accounts
    ) as lock:
        assert run_system_detections() == []

    lock.assert_called_once_with([])


# ---------------------------------------------------------------------------
# The RLS context of a chain
# ---------------------------------------------------------------------------


@contextmanager
def _as_the_app_in(facility, role):
    """The restricted role with one facility's context and without the bypass setting."""
    with as_rls_role(role, facility_id=facility.pk) as cursor:
        cursor.execute("SELECT set_config('app.is_super_admin', '', false)")
        try:
            yield
        finally:
            cursor.execute("SELECT set_config('app.current_facility_id', '', false)")


def _context():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT coalesce(current_setting('app.is_super_admin', true), ''), "
            "coalesce(current_setting('app.current_facility_id', true), '')"
        )
        return cursor.fetchone()


@contextmanager
def _observed(*names):
    """The RLS context in which each of the named functions of the scan is called."""
    contexts: dict = {name: set() for name in names}

    def observe(name, function):
        def call(*args, **kwargs):
            contexts[name].add(_context())
            return function(*args, **kwargs)

        return patch.object(breach_detection, name, call)

    with ExitStack() as patches:
        for name in names:
            patches.enter_context(observe(name, getattr(breach_detection, name)))
        yield contexts


@pytest.mark.parametrize("path", ["step of a full scan", "facility alone", "inside a transaction"])
def test_the_restricted_role_counts_the_central_rows_of_a_facility_account(
    facility,
    thresholds,
    settings,
    rls_test_role,  # noqa: F811
    path,
):
    """Half of the failures are in the system chain, which only the bypass setting shows; the exports need none."""
    settings.BREACH_EXPORT_THRESHOLD = 2
    account = _account("split", facility)
    _failures("mfa_failure_burst", account, facility, 5)
    _failures("mfa_failure_burst", account, None, 5)
    for _ in range(2):
        audit_event(A.EXPORT, user=account, facility=facility)

    with _as_the_app_in(facility, rls_test_role), _observed("_write_alarm", "detect_mass_export") as contexts:
        with transaction.atomic() if path == "inside a transaction" else nullcontext():
            run_all_detections(facility, collect={} if path == "step of a full scan" else None)
        assert _context() == ("", str(facility.pk))

    assert _alarms("mfa_failure_burst") == [(account.pk, facility.pk, 10)]
    assert _alarms("mass_export") == [(account.pk, facility.pk, 2)]
    # The bypass setting covers the sign-in counts. Outside a transaction a mass alarm is written without it.
    plain, bypass = ("", str(facility.pk)), ("true", str(facility.pk))
    assert plain in contexts["detect_mass_export"]
    assert contexts["_write_alarm"] == ({bypass} if path == "inside a transaction" else {plain, bypass})


@pytest.mark.parametrize("scope", ["facility", "system"])
def test_the_restricted_role_decides_and_delivers_a_single_finding_in_the_context_of_its_chain(
    facility,
    second_facility,
    settings,
    rls_test_role,  # noqa: F811
    scope,
):
    """The session is in another facility: without the context of the chain, no row is written or read."""
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    finding = {"user_id": None, "count": 7, "threshold": 5, "window_minutes": 60}
    steps = ("_write_alarm", "_open_deliveries", "_record_delivery")

    with (
        _as_the_app_in(second_facility, rls_test_role),
        _observed(*steps) as contexts,
        patch.object(breach_detection, "_post_webhook", return_value=True) as send,
    ):
        if scope == "facility":
            entry = record_finding(facility, {"kind": "mass_delete", **finding})
        else:
            entry = record_system_finding({"kind": "anonymous_login_flood", "source_ip": None, **finding})
        assert _context() == ("", str(second_facility.pk))

    chain, context = (
        (facility.pk, ("", str(facility.pk))) if scope == "facility" else (None, ("true", str(second_facility.pk)))
    )
    assert contexts == {step: {context} for step in steps}
    assert [call.args[0]["audit_id"] for call in send.call_args_list] == [str(entry.pk)]
    receipts = AuditLog.objects.filter(detail__category=WEBHOOK_DELIVERY_CATEGORY)
    assert list(receipts.values_list("target_id", "facility", "detail__result")) == [
        (str(entry.pk), chain, "delivered")
    ]


def test_the_restricted_role_decides_a_single_sign_in_finding_over_every_chain(
    facility,
    thresholds,
    rls_test_role,  # noqa: F811
):
    """Its rows and an earlier alarm can be in another chain than the finding."""
    account = _account("split", facility)
    _failures("mfa_failure_burst", account, facility, 5)
    _failures("mfa_failure_burst", account, None, 5)
    finding = {"kind": "mfa_failure_burst", "user_id": account.pk, "count": 5, "threshold": 5, "window_minutes": 60}

    with _as_the_app_in(facility, rls_test_role):
        record_finding(facility, finding)

    assert _alarms("mfa_failure_burst") == [(account.pk, facility.pk, 10)]


# ---------------------------------------------------------------------------
# The id of the run
# ---------------------------------------------------------------------------


def _single_finding(facility, run_id):
    return record_finding(
        facility,
        {"kind": "mass_delete", "user_id": None, "count": 2, "threshold": 2, "window_minutes": 60},
        run_id=run_id,
    )


def _single_system_finding(facility, run_id):
    return record_system_finding(
        {"kind": "anonymous_login_flood", "user_id": None, "count": 2, "threshold": 2, "window_minutes": 60},
        run_id=run_id,
    )


def _facility_scan(facility, run_id):
    for _ in range(2):
        audit_event(A.DELETE, user=None, facility=facility)
    return run_all_detections(facility, run_id=run_id)


def _nested_facility_scan(facility, run_id):
    with transaction.atomic():
        return _facility_scan(facility, run_id)


def _system_scan(facility, run_id):
    _failures("mfa_failure_burst", _account("system", None, User.Role.SUPER_ADMIN), None, 10)
    return run_system_detections(run_id=run_id)


def _full_scan_steps(facility, run_id):
    collected = {}
    for _ in range(2):
        audit_event(A.DELETE, user=None, facility=facility)
    run_all_detections(facility, run_id=run_id, collect=collected)
    return run_system_detections(run_id=run_id, collected=collected)


@pytest.mark.parametrize(
    "deliver",
    [
        _single_finding,
        _single_system_finding,
        _facility_scan,
        _nested_facility_scan,
        _system_scan,
        _full_scan_steps,
    ],
)
def test_every_delivery_is_recorded_for_its_run_and_tried_once_in_it(facility, thresholds, settings, deliver):
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    settings.BREACH_DELETE_THRESHOLD = 2

    with patch.object(breach_detection, "_post_webhook", return_value=False) as send:
        deliver(facility, "this-run")
        alarm = AuditLog.objects.get(action=A.SECURITY_VIOLATION)
        receipts = AuditLog.objects.filter(detail__category=WEBHOOK_DELIVERY_CATEGORY).order_by("timestamp")
        assert list(receipts.values_list("target_id", "detail__run_id")) == [(str(alarm.pk), "this-run")]

        # The same run does not try the alarm again, the next one does.
        breach_detection._deliver(alarm.facility, run_id="this-run")
        assert send.call_count == 1
        breach_detection._deliver(alarm.facility, run_id="next-run")
        assert send.call_count == 2
    assert list(receipts.values_list("detail__run_id", flat=True)) == ["this-run", "next-run"]
