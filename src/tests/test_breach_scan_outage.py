"""A database that stays away after a failing step does not hide the first error of a run (Refs #3360).

The scan asked the database for its transaction state between the steps, and the
delivery released its lock there. Both failed as well, and the run then ended with
that error instead of the one that started the trouble.
"""

from contextlib import nullcontext
from io import StringIO
from unittest.mock import patch

import psycopg
import pytest
from django.core.management import call_command
from django.db import OperationalError, connection, connections

from core.models import AuditLog, Facility
from core.services.compliance import breach_detection
from core.services.compliance.breach_detection import run_all_detections, run_system_detections
from tests._retention_race_helpers import backend_pid
from tests.test_breach_scan_failures import (  # noqa: F401 - fixtures
    PRIVATE,
    WEBHOOK,
    _a_connection_for_the_cleanup,
    _DetectorFailed,
    _end_the_connection,
    _rows,
    core_log,
)

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

A = AuditLog.Action


class _StillAway(OperationalError):
    """Every attempt to connect again."""


@pytest.fixture
def lose_the_database():
    """End the connection and refuse every new one until the test is over."""
    refuse = patch.object(connections["default"], "get_new_connection", side_effect=_StillAway(PRIVATE))
    started = []

    def lose():
        _end_the_connection()
        refuse.start()
        started.append(True)

    yield lose
    if started:
        refuse.stop()
        connection.close()


def _failing_detector(name, lose):
    """Let the detector *name* lose the database in its first call and end with an error of its own."""
    original, lost = getattr(breach_detection, name), []

    def detect(*args, **kwargs):
        if lost:
            return original(*args, **kwargs)
        lost.append(name)
        lose()
        raise _DetectorFailed(PRIVATE)

    return patch.object(breach_detection, name, detect)


@pytest.mark.parametrize("webhook", ["", WEBHOOK], ids=["no webhook", "webhook"])
@pytest.mark.parametrize("filtered", [False, True], ids=["full run", "one facility"])
@pytest.mark.parametrize(
    "detector", ["detect_failed_login_burst", "detect_mass_export", "detect_mass_client_destruction"]
)
def test_the_run_ends_with_the_error_of_the_detector(
    facility,
    second_facility,
    settings,
    core_log,  # noqa: F811
    lose_the_database,
    detector,
    filtered,
    webhook,
):
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = webhook
    arguments = ["--facility", facility.name] if filtered else []

    with _failing_detector(detector, lose_the_database), pytest.raises(_DetectorFailed):
        call_command("detect_breaches", *arguments, stdout=StringIO())

    lines = core_log()
    assert lines
    assert all(line.startswith("breach_scan_step_failed: _StillAway\n") for line in lines)
    assert PRIVATE not in "".join(lines)


def test_a_failing_system_detector_ends_the_run_with_its_error(facility, settings, lose_the_database):
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    with (
        _failing_detector("detect_anonymous_login_bursts", lose_the_database),
        pytest.raises(_DetectorFailed),
    ):
        call_command("detect_breaches", stdout=StringIO())


def test_the_steps_collect_the_errors_of_an_outage_for_their_caller(facility, second_facility, lose_the_database):
    errors, collected = [], {}
    first, second = Facility.objects.all()

    with _failing_detector("detect_mass_client_destruction", lose_the_database):
        run_all_detections(first, collect=collected, errors=errors)
        run_all_detections(second, collect=collected, errors=errors)
        run_system_detections(collected=collected, errors=errors)

    assert [type(error) for error in errors] == [_DetectorFailed] + [_StillAway] * (len(errors) - 1)
    assert set(collected) == {first, second}


def _an_open_alarm(facility, settings):
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = ""
    settings.BREACH_DELETE_THRESHOLD = 2
    _rows(A.DELETE, 2, user=None, facility=facility)
    (alarm,) = run_all_detections(facility)
    settings.BREACH_NOTIFICATION_WEBHOOK_URL = WEBHOOK
    return alarm


def test_a_delivery_ends_with_its_first_error(facility, settings, core_log, lose_the_database):  # noqa: F811
    _an_open_alarm(facility, settings)

    def send(payload, *, error_details=None):
        lose_the_database()
        raise _DetectorFailed(PRIVATE)

    with patch.object(breach_detection, "_post_webhook", side_effect=send), pytest.raises(_DetectorFailed):
        breach_detection._deliver(facility)

    (line,) = core_log()
    assert line.startswith("breach_delivery_unlock_failed: ")
    assert PRIVATE not in line


def test_a_delivery_that_cannot_be_recorded_ends_with_the_lost_connection(facility, settings, lose_the_database):
    """The first error is the one of the ended connection, not the refusal of the closed one."""
    _an_open_alarm(facility, settings)

    def send(payload, *, error_details=None):
        lose_the_database()
        return True

    with (
        patch.object(breach_detection, "_post_webhook", side_effect=send),
        pytest.raises(OperationalError) as raised,
    ):
        call_command("detect_breaches", "--facility", facility.name, stdout=StringIO())

    assert isinstance(raised.value.__cause__, psycopg.errors.AdminShutdown)


def _held_session_locks():
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = %s", [backend_pid()])
        return cursor.fetchone()[0]


@pytest.mark.parametrize(
    "error", [None, _DetectorFailed(PRIVATE), KeyboardInterrupt()], ids=["sent", "failed", "stopped"]
)
def test_a_delivery_releases_its_lock_on_a_working_connection(facility, settings, error):
    _an_open_alarm(facility, settings)
    held = []

    def send(payload, *, error_details=None):
        held.append(_held_session_locks())
        if error is not None:
            raise error
        return True

    with patch.object(breach_detection, "_post_webhook", side_effect=send):
        if error is None:
            breach_detection._deliver(facility)
        else:
            with pytest.raises(type(error)):
                breach_detection._deliver(facility)

    assert held == [1]
    assert _held_session_locks() == 0


def test_an_unreleased_lock_is_an_error_of_its_own(facility, settings, lose_the_database):
    """Without an earlier error the failing release still ends the delivery."""
    _an_open_alarm(facility, settings)

    def nothing_to_send(scope, *, run_id=None):
        lose_the_database()
        return []

    with (
        patch.object(breach_detection, "_open_deliveries", nothing_to_send),
        patch.object(breach_detection, "_chain_scope", lambda scope: nullcontext()),
        pytest.raises(OperationalError),
    ):
        breach_detection._deliver(facility)
