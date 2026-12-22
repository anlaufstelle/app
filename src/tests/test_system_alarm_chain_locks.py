"""The system scan takes every chain lock before its first alarm row (Refs #3258, #3316).

After a demotion the scan writes alarms to several chains. The audit prune
holds the chain lock of one chain and then needs SHARE ROW EXCLUSIVE on
``core_auditlog``. A scan that wrote its first row holds ROW EXCLUSIVE there
and must not wait for a further chain lock: the two would wait for each
other. So the scan takes the locks of all its chains in key order first, as
the admin actions do.

Every account a finding names is locked before those chain locks. A password
change holds the account and then needs the chain lock for its audit row; a
scan that holds the chain lock must not wait for the account any more.
"""

import re
import threading
from unittest.mock import patch

import pytest
from django.db import connection, connections
from django.test.utils import CaptureQueriesContext

from core.admin.users import UserAdmin
from core.models import AuditLog, Facility, User, WorkItem
from core.services.audit import audit_event
from core.services.audit.chain import advisory_lock_id, advisory_lock_name
from core.services.case import workitems
from core.services.compliance import breach_detection
from core.services.compliance.breach_detection import run_system_detections
from tests._retention_race_helpers import (
    park_until_the_other_session_waits,
    run_threads,
    session_thread,
    waits_for_a_lock,
)

A = AuditLog.Action


def _held_by_the_scan(names):
    """Which chain locks another session cannot take."""
    outcome = {}
    other = connections.create_connection("default")
    try:
        with other.cursor() as cursor:
            cursor.execute("BEGIN")
            for name in names:
                cursor.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s))", [name])
                outcome[name] = not cursor.fetchone()[0]
            cursor.execute("ROLLBACK")
    finally:
        other.close()
    return outcome


@pytest.mark.django_db(transaction=True)
def test_the_scan_holds_every_chain_lock_before_its_first_alarm_row(facility, second_facility):
    system = User.objects.create_user(username="private-chain-system", role=User.Role.SUPER_ADMIN, facility=None)
    first = User.objects.create_user(username="private-chain-first", role=User.Role.SUPER_ADMIN, facility=facility)
    second = User.objects.create_user(
        username="private-chain-second", role=User.Role.SUPER_ADMIN, facility=second_facility
    )
    for account in (system, first, second):
        for _ in range(10):
            audit_event(A.MFA_FAILED, user=account, facility=None)
    scopes = [None, facility, second_facility]
    names = [advisory_lock_name(scope.pk if scope is not None else None) for scope in scopes]
    facility_ids = [None, facility.pk, second_facility.pk]
    in_key_order = [
        advisory_lock_name(pk) for pk in sorted(facility_ids, key=lambda pk: (advisory_lock_id(pk), str(pk)))
    ]
    original_lock = breach_detection._lock_finding_accounts
    original_write = breach_detection._write_alarm
    observed: dict[str, object] = {}

    def demote():
        try:
            User.objects.filter(pk__in=[first.pk, second.pk]).update(role=User.Role.STAFF)
            observed["demotion"] = "committed"
        finally:
            connections.close_all()

    def lock_after_the_demotion(findings):
        if "demotion" not in observed:
            demoting = threading.Thread(target=demote)
            demoting.start()
            demoting.join(timeout=30)
        return original_lock(findings)

    def write(scope, account, finding):
        if "held_at_the_first_row" not in observed:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT count(*) FROM pg_locks l JOIN pg_class c ON c.oid = l.relation "
                    "WHERE l.pid = pg_backend_pid() AND c.relname = 'core_auditlog' AND l.mode = 'RowExclusiveLock'"
                )
                observed["wrote_before_the_first_row"] = cursor.fetchone()[0] > 0
            observed["held_at_the_first_row"] = _held_by_the_scan(names)
        return original_write(scope, account, finding)

    with (
        patch.object(breach_detection, "_lock_finding_accounts", side_effect=lock_after_the_demotion),
        patch.object(breach_detection, "_write_alarm", side_effect=write),
        CaptureQueriesContext(connection) as queries,
    ):
        alarms = run_system_detections()

    assert observed["demotion"] == "committed"
    assert sorted(str(alarm.facility_id) for alarm in alarms) == sorted(
        str(scope.pk if scope is not None else None) for scope in scopes
    )
    assert observed["wrote_before_the_first_row"] is False
    assert observed["held_at_the_first_row"] == dict.fromkeys(names, True)
    statements = [query["sql"] for query in queries.captured_queries]
    first_row = next(index for index, sql in enumerate(statements) if sql.startswith('INSERT INTO "core_auditlog"'))
    taken_before = [
        name
        for sql in statements[:first_row]
        if "pg_advisory_xact_lock(hashtext(" in sql
        for name in names
        if f"'{name}'" in sql
    ]
    # AuditLog.save takes the first writer's already held chain lock again.
    assert taken_before == [*in_key_order, advisory_lock_name(alarms[0].facility_id)]


@pytest.mark.django_db(transaction=True)
def test_a_nested_command_locks_facility_and_system_chains_before_writing(facility, second_facility):
    """The transaction also holds locks across facility scans and the final run marker."""
    from io import StringIO

    from django.core.management import call_command
    from django.db import transaction

    for scope in (facility, second_facility):
        account = User.objects.create_user(username=str(scope.pk), role=User.Role.STAFF, facility=scope)
        for _ in range(10):
            audit_event(A.MFA_FAILED, user=account, facility=scope)
    names = [advisory_lock_name(scope) for scope in (facility.pk, second_facility.pk, None)]
    observed = []

    def observe(execute, sql, params, many, context):
        if not observed and sql.startswith('INSERT INTO "core_auditlog"'):
            observed.append(_held_by_the_scan(names))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(observe), transaction.atomic():
        call_command("detect_breaches", stdout=StringIO())
    assert AuditLog.objects.filter(action=A.SECURITY_VIOLATION).count() == 2
    assert observed == [dict.fromkeys(names, True)]


def _run_outcomes():
    """Status and number of failed steps of every full scan; a failed one is marked as such (Refs #3360)."""
    markers = AuditLog.objects.filter(target_type="BreachScanRun").order_by("timestamp")
    return [(marker.detail["job_run"]["status"], marker.detail["job_run"]["failed"]) for marker in markers]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("stage", ["scan", "write"])
def test_a_failure_in_a_later_facility_preserves_the_first_mass_alarm(facility, second_facility, settings, stage):
    from io import StringIO

    from django.core.management import call_command

    from core.models import Facility

    settings.BREACH_NOTIFICATION_WEBHOOK_URL = "https://example.invalid/"
    settings.BREACH_DELETE_THRESHOLD = 2
    first, second = Facility.objects.all()
    for scope in (first, second):
        for _ in range(2):
            audit_event(AuditLog.Action.DELETE, facility=scope, user=None)
    name = "detect_mass_delete" if stage == "scan" else "_write_alarm"
    original = getattr(breach_detection, name)
    visited = []

    def fail_later(scope, *args):
        visited.append(scope)
        if scope == second:
            raise RuntimeError("Second facility failed")
        return original(scope, *args)

    with patch.object(breach_detection, name, fail_later), pytest.raises(RuntimeError, match="Second facility"):
        call_command("detect_breaches", stdout=StringIO())
    assert visited[0] == first and visited[-1] == second
    assert _run_outcomes() == [("failed", 1)]
    alarms = AuditLog.objects.filter(action=AuditLog.Action.SECURITY_VIOLATION)
    assert list(alarms.values_list("facility_id", "detail__kind", "detail__count")) == [(first.pk, "mass_delete", 2)]

    with patch.object(breach_detection, "_post_webhook", return_value=True) as deliver:
        call_command("detect_breaches", stdout=StringIO())
        call_command("detect_breaches", stdout=StringIO())
    assert deliver.call_count == 2
    assert {call.args[0]["audit_id"] for call in deliver.call_args_list} == {
        str(pk) for pk in alarms.values_list("pk", flat=True)
    }
    assert alarms.count() == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("role", [User.Role.STAFF, User.Role.SUPER_ADMIN], ids=["staff", "system"])
@pytest.mark.parametrize(
    "failing", ["later facility", "mass scan of the same facility", "system scan", "next sign-in", "next mass"]
)
def test_an_aborted_full_scan_keeps_the_alarms_it_found(facility, second_facility, settings, role, failing):
    """An hour later the failures and exports are outside the short window. Only the aborted run can warn.

    Changed requirement (Refs #3360): the failing step stops no other, so the
    run stores every alarm and sends it before it ends with the error.
    """
    from datetime import timedelta
    from io import StringIO

    from django.core.management import call_command
    from django.utils import timezone

    settings.BREACH_NOTIFICATION_WEBHOOK_URL = "https://example.invalid/"
    first, second = Facility.objects.all()
    account = User.objects.create_user(username="private-aborted-name", role=role, facility=first)
    chain = account.audit_facility
    for _ in range(10):
        audit_event(A.MFA_FAILED, user=account, facility=chain)
    for number in range(20):
        audit_event(A.LOGIN_FAILED, user=account, facility=chain, ip_address=f"192.0.2.{number + 1}")
    destination = None if role == User.Role.SUPER_ADMIN else first.pk
    expected = [
        ("failed_login_burst", 20, account.pk, destination),
        ("distributed_login_attack", 20, account.pk, destination),
        ("mfa_failure_burst", 10, account.pk, destination),
    ]
    if role == User.Role.SUPER_ADMIN:
        # From the system scan, which follows the failed step.
        expected.append(("super_admin_bruteforce", 20, account.pk, None))
    if failing == "next mass":
        exporter = User.objects.create_user(username="exporter", role=User.Role.STAFF, facility=first)
        for _ in range(10):
            audit_event(A.EXPORT, user=exporter, facility=first)
        expected.append(("mass_export", 10, exporter.pk, first.pk))
    name, scopes = {
        "next sign-in": ("detect_mfa_failure_burst", (first,)),
        "next mass": ("detect_mass_delete", (first,)),
        "later facility": ("detect_failed_login_burst", (second,)),
        "mass scan of the same facility": ("detect_mass_export", (first,)),
        "system scan": ("detect_anonymous_login_bursts", ()),
    }[failing]
    original = getattr(breach_detection, name)

    def fail(*args, **kwargs):
        # The scan for candidates, not the final count of one account under the lock.
        if args == scopes and kwargs.get("user") is None:
            raise RuntimeError("Scan aborted")
        return original(*args, **kwargs)

    alarms = AuditLog.objects.filter(action=A.SECURITY_VIOLATION).order_by("detail__kind")
    with (
        patch.object(breach_detection, name, fail),
        patch.object(breach_detection, "_post_webhook", return_value=True) as deliver,
        pytest.raises(RuntimeError, match="Scan aborted"),
    ):
        call_command("detect_breaches", stdout=StringIO())
    stored = list(alarms.values_list("detail__kind", "detail__count", "user", "facility"))
    assert stored == sorted(expected)
    sent = [call.args[0]["audit_id"] for call in deliver.call_args_list]
    assert sorted(sent) == sorted(str(alarm.pk) for alarm in alarms)
    assert _run_outcomes() == [("failed", 1)]

    later = timezone.now() + timedelta(minutes=61)
    with (
        patch("django.utils.timezone.now", return_value=later),
        patch.object(breach_detection, "_post_webhook", return_value=True) as deliver,
    ):
        call_command("detect_breaches", stdout=StringIO())
        call_command("detect_breaches", stdout=StringIO())
    assert list(alarms.values_list("detail__kind", "detail__count", "user", "facility")) == stored
    deliver.assert_not_called()


@pytest.mark.django_db(transaction=True)
def test_a_failed_distributed_login_scan_preserves_the_export_alarm(facility, settings):
    """Changed requirement (Refs #3360): the failing run sends the stored alarm itself, not the next one."""
    from datetime import timedelta
    from io import StringIO

    from django.core.management import call_command
    from django.utils import timezone

    settings.BREACH_NOTIFICATION_WEBHOOK_URL = "https://example.invalid/"
    exporter = User.objects.create_user(username="exporter", role=User.Role.STAFF, facility=facility)
    for _ in range(10):
        audit_event(A.EXPORT, user=exporter, facility=facility)

    failure = RuntimeError("Distributed login scan failed")
    with (
        patch.object(breach_detection, "detect_distributed_login_attack", side_effect=failure),
        patch.object(breach_detection, "detect_mass_delete", side_effect=ValueError("Delete scan failed")) as delete,
        patch.object(breach_detection, "_post_webhook", return_value=True) as deliver,
        pytest.raises(RuntimeError) as error,
    ):
        call_command("detect_breaches", stdout=StringIO())
    assert error.value is failure
    # The distributed sign-in detector fails in the facility and in the system scan.
    assert _run_outcomes() == [("failed", 3)]
    alarm = AuditLog.objects.get(action=A.SECURITY_VIOLATION)
    assert [call.args[0]["audit_id"] for call in deliver.call_args_list] == [str(alarm.pk)]
    assert (alarm.facility, alarm.user, alarm.detail["kind"], alarm.detail["count"]) == (
        facility,
        exporter,
        "mass_export",
        10,
    )
    delete.assert_called_once_with(facility)

    later = timezone.now() + timedelta(minutes=61)
    with (
        patch("django.utils.timezone.now", return_value=later),
        patch.object(breach_detection, "_post_webhook", return_value=True) as deliver,
    ):
        call_command("detect_breaches", stdout=StringIO())
        call_command("detect_breaches", stdout=StringIO())
    deliver.assert_not_called()


@pytest.mark.django_db(transaction=True)
def test_each_transaction_of_a_full_scan_locks_accounts_then_chains_then_writes(facility, second_facility, settings):
    from io import StringIO

    from django.core.management import call_command

    settings.BREACH_EXPORT_THRESHOLD = settings.BREACH_FAILED_LOGIN_THRESHOLD = (
        settings.BREACH_MFA_FAILURE_THRESHOLD
    ) = 2
    for scope in (facility, second_facility):
        _account_with_rows(f"sign-in-{scope.pk}", scope, A.LOGIN_FAILED, A.MFA_FAILED)
        _account_with_rows(f"export-{scope.pk}", scope, A.EXPORT)
    with CaptureQueriesContext(connection) as queries:
        call_command("detect_breaches", stdout=StringIO())
    assert AuditLog.objects.get(target_type="BreachScanRun").detail["findings"] == 6

    transactions: list[list[str]] = [[]]
    for query in queries.captured_queries:
        sql = query["sql"]
        if sql == "BEGIN":
            transactions.append([])
        elif 'FROM "core_user"' in sql and "FOR NO KEY" in sql:
            transactions[-1].append("account")
        elif "pg_advisory_xact_lock(hashtext(" in sql:
            transactions[-1].append("chain")
        elif sql.startswith('INSERT INTO "core_auditlog"') and f"'{A.SECURITY_VIOLATION.value}'" in sql:
            transactions[-1].append("alarm")
    writing = [steps for steps in transactions if "alarm" in steps]
    # Each detector commits separately. A sign-in decision also covers the system chain;
    # the insert takes its own chain lock again.
    sign_in = ["account", "chain", "chain", "chain", "alarm"]
    mass = ["account", "chain", "chain", "alarm"]
    assert writing == [sign_in, sign_in, mass] * 2


def _account_with_rows(name, facility, *actions):
    """A staff account that reaches a threshold of two for every one of *actions*."""
    account = User.objects.create_user(username=name, role=User.Role.STAFF, facility=facility)
    for action in actions:
        for _ in range(2):
            audit_event(action, user=account, facility=facility)
    return account


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("run", ["full", "filtered"])
def test_a_password_change_of_an_exporting_account_costs_no_alarm(
    client, admin_user, facility, second_facility, settings, run
):
    """The password change holds the account before the scan needs it, then asks for the chain lock.

    The scan used to hold the chain lock while it waited for the account.
    PostgreSQL ended it, and the alarms of every later facility, the
    deletion alarm and all sign-in alarms were lost with it.
    """
    from io import StringIO

    from django.core.management import call_command

    settings.BREACH_NOTIFICATION_WEBHOOK_URL = "https://example.invalid/"
    settings.BREACH_EXPORT_THRESHOLD = settings.BREACH_DELETE_THRESHOLD = settings.BREACH_FAILED_LOGIN_THRESHOLD = 2
    admin_user.facility = first = Facility.objects.first()
    admin_user.save()
    exporting = {}
    for scope in (facility, second_facility):
        exporting[scope] = _account_with_rows(f"export-{scope.pk}", scope, A.EXPORT)
        _account_with_rows(f"sign-in-{scope.pk}", scope, A.LOGIN_FAILED, A.DELETE)
    account = exporting[first]
    client.force_login(admin_user)
    new_password = "Wirbelsturm-9182-xy"
    arguments = [] if run == "full" else ["--facility", first.name]
    account_locked = threading.Event()
    scan_session, results, errors = {}, {}, {}
    lock_account = UserAdmin._locked_user

    def lock_and_wait_for_the_scan(admin, request, object_id):
        locked = lock_account(admin, request, object_id)
        assert locked == account
        park_until_the_other_session_waits(account_locked, scan_session)
        return locked

    def change_password():
        data = {"password1": new_password, "password2": new_password, "usable_password": "true"}
        return client.post(f"/admin-mgmt/core/user/{account.pk}/password/", data).status_code

    def scan():
        assert account_locked.wait(timeout=10)
        call_command("detect_breaches", *arguments, stdout=StringIO())
        return "finished"

    with (
        patch.object(UserAdmin, "_locked_user", lock_and_wait_for_the_scan),
        patch.object(breach_detection, "_post_webhook", return_value=True) as deliver,
    ):
        run_threads(
            [
                session_thread("password change", change_password, results, errors),
                session_thread("scan", scan, results, errors, scan_session),
            ]
        )
        assert errors == {}
        assert results == {"password change": 302, "scan": "finished"}
        alarms = AuditLog.objects.filter(action=A.SECURITY_VIOLATION)
        stored = {(alarm.facility, alarm.detail["kind"], alarm.detail["count"]): alarm for alarm in alarms}
        call_command("detect_breaches", *arguments, stdout=StringIO())

    scanned = [facility, second_facility] if run == "full" else [first]
    kinds = ["failed_login_burst", "mass_export", "mass_delete"]
    assert set(stored) == {(scope, kind, 2) for scope in scanned for kind in kinds}
    assert {stored[scope, "mass_export", 2].user for scope in scanned} == {exporting[scope] for scope in scanned}
    assert alarms.count() == len(stored)
    sent = [call.args[0]["audit_id"] for call in deliver.call_args_list]
    assert sorted(sent) == sorted(str(alarm.pk) for alarm in stored.values())
    account.refresh_from_db()
    assert account.check_password(new_password)
    assert AuditLog.objects.filter(action=A.CREDENTIALS_REVOKED, user=account).count() == 1


@pytest.mark.django_db(transaction=True)
def test_every_account_of_a_finding_locks_in_key_order_before_any_chain(facility, settings):
    """Changed requirement (Refs #3360): each detector of a filtered scan commits on its own, so per transaction."""
    settings.BREACH_EXPORT_THRESHOLD = settings.BREACH_FAILED_LOGIN_THRESHOLD = 2
    accounts = [
        _account_with_rows("first-export", facility, A.EXPORT),
        _account_with_rows("then-sign-in", facility, A.LOGIN_FAILED),
        _account_with_rows("last-export", facility, A.EXPORT),
    ]
    with CaptureQueriesContext(connection) as queries:
        alarms = breach_detection.run_all_detections(facility)

    assert {alarm.user for alarm in alarms} == set(accounts)
    transactions: list[list[str]] = [[]]
    for query in queries.captured_queries:
        if query["sql"] == "BEGIN":
            transactions.append([])
        transactions[-1].append(query["sql"])
    deciding = [steps for steps in transactions if any("pg_advisory_xact_lock(hashtext(" in sql for sql in steps)]
    locked = []
    for statements in deciding:
        account_locks = [
            index for index, sql in enumerate(statements) if 'FROM "core_user"' in sql and "FOR NO KEY" in sql
        ]
        first_chain = next(index for index, sql in enumerate(statements) if "pg_advisory_xact_lock(hashtext(" in sql)
        assert len(account_locks) == 1
        assert account_locks[0] < first_chain
        (locking,) = [statements[index] for index in account_locks]
        assert 'ORDER BY "core_user"."id" ASC FOR NO KEY UPDATE' in locking
        in_clause = re.search(r'"core_user"\."id" IN \(([^)]*)\)', locking)
        locked.append({int(pk) for pk in in_clause.group(1).split(",")})
    first_export, then_sign_in, last_export = accounts
    assert locked == [{then_sign_in.pk}, {first_export.pk, last_export.pk}]


@pytest.mark.django_db(transaction=True)
def test_an_alarm_without_an_account_waits_for_none(facility, settings):
    """A deletion alarm names no account, so a locked account that deleted does not hold it back."""
    settings.BREACH_DELETE_THRESHOLD = 2
    account = _account_with_rows("deleting", facility, A.DELETE)
    other = connections.create_connection("default")
    try:
        with other.cursor() as cursor, connection.cursor() as own:
            cursor.execute("BEGIN")
            cursor.execute("SELECT id FROM core_user WHERE id = %s FOR UPDATE", [account.pk])
            own.execute("SET lock_timeout = '2s'")
            (alarm,) = breach_detection.run_all_detections(facility)
            own.execute("RESET lock_timeout")
            cursor.execute("ROLLBACK")
    finally:
        other.close()
    assert (alarm.detail["kind"], alarm.user, alarm.facility) == ("mass_delete", None, facility)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("bulk", [False, True], ids=["single", "bulk"])
def test_completing_recurring_tasks_during_the_alarm_scan(
    facility, client_identified, lead_user, staff_user, assistant_user, settings, bulk
):
    """The scan needs the last task's assignee, then the chain held since the first completion."""
    from io import StringIO

    from django.core.management import call_command

    settings.BREACH_EXPORT_THRESHOLD = 2
    assignees = [staff_user, assistant_user] if bulk else [staff_user]
    items = [
        WorkItem.objects.create(
            facility=facility,
            client=client_identified,
            created_by=lead_user,
            assigned_to=assignee,
            title=f"Recurring task {index}",
            recurrence=WorkItem.Recurrence.WEEKLY,
        )
        for index, assignee in enumerate(assignees)
    ]
    exporter = max(items, key=lambda item: item.pk).assigned_to
    for _ in range(2):
        audit_event(A.EXPORT, user=exporter, facility=facility)
    first_write = threading.Event()
    scan_session, results, errors = {}, {}, {}

    def pause_after_first_write(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if not first_write.is_set() and sql.startswith('INSERT INTO "core_auditlog"'):
            park_until_the_other_session_waits(first_write, scan_session)
            assert waits_for_a_lock(scan_session["pid"])
        return result

    def complete():
        with connection.execute_wrapper(pause_after_first_write):
            if bulk:
                return workitems.bulk_update_workitem_status(items, lead_user, WorkItem.Status.DONE)
            return workitems.update_workitem_status(items[0], WorkItem.Status.DONE, lead_user).status

    def scan():
        assert first_write.wait(timeout=10)
        call_command("detect_breaches", stdout=StringIO())
        return "finished"

    run_threads(
        [
            session_thread("completion", complete, results, errors),
            session_thread("scan", scan, results, errors, scan_session),
        ]
    )
    if errors:
        # Keep the original database exception even if transaction cleanup also failed.
        raise next(iter(errors.values()))
    assert results == {"completion": len(items) if bulk else WorkItem.Status.DONE, "scan": "finished"}
    (alarm,) = AuditLog.objects.filter(action=A.SECURITY_VIOLATION)
    assert (alarm.user, alarm.facility, alarm.detail["kind"]) == (exporter, facility, "mass_export")
    assert WorkItem.objects.filter(status=WorkItem.Status.DONE).count() == len(items)
    follow_ups = WorkItem.objects.exclude(pk__in=[item.pk for item in items])
    assert sorted(follow_ups.values_list("assigned_to_id", flat=True)) == sorted(user.pk for user in assignees)


@pytest.mark.django_db
@pytest.mark.parametrize("bulk", [False, True], ids=["single", "bulk"])
def test_nonrecurring_tasks_do_not_lock_the_assignee(facility, lead_user, staff_user, bulk):
    item = WorkItem.objects.create(facility=facility, created_by=lead_user, assigned_to=staff_user, title="One task")
    with CaptureQueriesContext(connection) as queries:
        if bulk:
            workitems.bulk_update_workitem_status([item], lead_user, WorkItem.Status.DONE)
        else:
            workitems.update_workitem_status(item, WorkItem.Status.DONE, lead_user)
    assert not any('FROM "core_user"' in q["sql"] and "FOR " in q["sql"] for q in queries.captured_queries)
    assert WorkItem.objects.get().status == WorkItem.Status.DONE


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("bulk", [False, True], ids=["single", "bulk"])
def test_completion_never_locks_a_former_assignee_after_the_first_audit_row(
    facility, second_facility, lead_user, staff_user, bulk
):
    """An account outside the facility at lock time may return before duplication."""
    item = WorkItem.objects.create(
        facility=facility,
        created_by=lead_user,
        assigned_to=staff_user,
        title="Weekly task",
        recurrence=WorkItem.Recurrence.WEEKLY,
    )
    User.objects.filter(pk=staff_user.pk).update(facility=second_facility)
    original = workitems._maybe_duplicate_recurring

    def return_before_duplication(*args, **kwargs):
        other = connections.create_connection("default")
        try:
            with other.cursor() as cursor:
                cursor.execute("SET lock_timeout = '2s'")
                cursor.execute("UPDATE core_user SET facility_id = %s WHERE id = %s", [facility.pk, staff_user.pk])
        finally:
            other.close()
        return original(*args, **kwargs)

    with patch.object(workitems, "_maybe_duplicate_recurring", return_before_duplication):
        if bulk:
            workitems.bulk_update_workitem_status([item], lead_user, WorkItem.Status.DONE)
        else:
            workitems.update_workitem_status(item, WorkItem.Status.DONE, lead_user)
    staff_user.refresh_from_db()
    assert staff_user.facility == facility
    assert WorkItem.objects.exclude(pk=item.pk).get().assigned_to_id is None
