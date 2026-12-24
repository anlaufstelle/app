"""The real health rate limiter must not hide a Redis outage."""

import json
import time
from unittest.mock import Mock, patch

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.core.cache import caches
from django.core.management import call_command
from django.db import DEFAULT_DB_ALIAS, InterfaceError, InternalError, OperationalError, ProgrammingError, connections
from django_ratelimit.exceptions import Ratelimited
from redis._parsers import BaseParser
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import DataError, InvalidResponse, OutOfMemoryError, ReadOnlyError, ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError

from core.middleware.session_idle import ABSOLUTE_DEADLINE_KEY, LAST_RENEWAL_KEY
from core.models.mfa import EncryptedTOTPDevice
from core.views import health
from core.views.health import _BACKUP_SIGNAL_CACHE_KEY, HealthView


@pytest.fixture
def clean_cache():
    """Remove cached checks before and after a test, also when the client passes on an exception."""
    caches["default"].clear()
    yield
    caches["default"].clear()


@pytest.mark.parametrize("error_class", [RedisConnectionError, OutOfMemoryError, InvalidResponse])
@pytest.mark.parametrize("authorized", [False, True])
def test_health_full_decorated_path_survives_rate_limit_cache_outage(rf, settings, authorized, error_class):
    settings.RATELIMIT_ENABLE = True
    settings.HEALTH_DETAIL_TOKEN = "health-test-token"
    settings.CLAMAV_ENABLED = False
    headers = {"HTTP_X_HEALTH_TOKEN": "health-test-token"} if authorized else {}
    request = rf.get("/health/", **headers)
    backend = caches["default"]
    with (
        patch.object(backend, "add", side_effect=error_class("redis unavailable")),
        patch.object(backend, "set", side_effect=error_class("redis unavailable")),
        patch("core.views.health._check_database", return_value=("connected", True)) as database,
        patch("core.views.health._check_encryption_key", return_value="ok"),
        patch("core.views.health._query_runtime_role_posture", return_value=(False, False)),
        patch("core.views.health._check_smtp", return_value={"status": "ok"}),
        patch("core.views.health._check_backup_signal", return_value={"state": "fresh", "age_hours": 1}),
        patch("core.views.health._check_disk_free_pct", return_value=50),
        patch("core.views.health._check_stale_jobs", return_value=[]),
    ):
        response = HealthView.as_view()(request)
    import json

    payload = json.loads(response.content)
    assert response.status_code == 200
    assert payload["status"] == "degraded"
    database.assert_called_once()
    if authorized:
        assert payload["cache"]["status"] == "error"
    else:
        assert payload == {"status": "degraded"}


def test_health_recovery_reinstates_blocking_rate_limit(rf, ratelimit_enabled):
    backend = caches["default"]
    view = HealthView.as_view()
    with (
        patch("core.views.health._check_database", return_value=("connected", True)),
        patch("core.views.health._check_encryption_key", return_value="ok"),
        patch("core.views.health._query_runtime_role_posture", return_value=(False, False)),
        patch.object(backend, "add", side_effect=RedisConnectionError("redis unavailable")),
    ):
        assert view(rf.get("/health/")).status_code == 200
    with (
        patch("core.views.health._check_database", return_value=("connected", True)),
        patch("core.views.health._check_encryption_key", return_value="ok"),
        patch("core.views.health._query_runtime_role_posture", return_value=(False, False)),
    ):
        for _ in range(120):
            assert view(rf.get("/health/")).status_code == 200
        with pytest.raises(Ratelimited):
            view(rf.get("/health/"))


def test_health_rate_limit_does_not_hide_programming_errors(rf, settings):
    settings.RATELIMIT_ENABLE = True
    with patch.object(caches["default"], "add", side_effect=DataError("programming error")):
        with pytest.raises(DataError):
            HealthView.as_view()(rf.get("/health/"))


# Replies of a Redis that works but cannot serve the request.
REDIS_OUTAGE_REPLIES = [
    "OOM command not allowed when used memory > 'maxmemory'.",
    "READONLY You can't write against a read only replica.",
    "LOADING Redis is loading the dataset in memory",
    "MISCONF Redis is configured to save RDB snapshots, but it's currently unable to persist to disk.",
    "MASTERDOWN Link with MASTER is down and replica-serve-stale-data is set to 'no'.",
    "BUSY Redis is busy running a script.",
    "NOAUTH Authentication required.",
    "WRONGPASS invalid username-password pair or user is disabled.",
    "NOPERM this user has no permissions to run the 'set' command",
    "ERR invalid password",
    "ERR max number of clients reached",
]
# Replies to a command that is wrong itself.
REDIS_COMMAND_ERROR_REPLIES = [
    "ERR unknown command 'STE', with args beginning with: ",
    "ERR wrong number of arguments for 'set' command",
    "ERR syntax error",
    "ERR value is not an integer or out of range",
    "WRONGTYPE Operation against a key holding the wrong kind of value",
]


def _reply_code(reply):
    return reply.split(" ")[0] + "-" + str(len(reply))


@pytest.mark.parametrize("reply", REDIS_OUTAGE_REPLIES, ids=_reply_code)
def test_health_reports_a_redis_that_cannot_serve_as_degraded(rf, settings, reply):
    settings.RATELIMIT_ENABLE = True
    settings.CLAMAV_ENABLED = False
    with (
        patch.object(caches["default"], "add", side_effect=BaseParser.parse_error(reply)),
        patch("core.views.health._check_database", return_value=("connected", True)),
        patch("core.views.health._check_encryption_key", return_value="ok"),
        patch("core.views.health._query_runtime_role_posture", return_value=(False, False)),
    ):
        response = HealthView.as_view()(rf.get("/health/"))

    assert response.status_code == 200
    assert json.loads(response.content) == {"status": "degraded"}


@pytest.mark.parametrize("reply", REDIS_COMMAND_ERROR_REPLIES, ids=_reply_code)
def test_health_rate_limit_does_not_hide_a_wrong_redis_command(rf, settings, reply):
    """The generic code of Redis for a wrong command is a programming error, not an outage (Refs #3341)."""
    settings.RATELIMIT_ENABLE = True
    with patch.object(caches["default"], "add", side_effect=BaseParser.parse_error(reply)):
        with pytest.raises(ResponseError):
            HealthView.as_view()(rf.get("/health/"))


def test_other_rate_limits_still_propagate_backend_failure(rf, settings):
    from core.utils.ratelimit import ratelimit

    settings.RATELIMIT_ENABLE = True

    @ratelimit(key="ip", rate="1/m", method="GET", block=True)
    def protected(request):
        return None

    with patch.object(caches["default"], "add", side_effect=RedisConnectionError("redis unavailable")):
        with pytest.raises(RedisConnectionError):
            protected(rf.get("/protected/"))


def test_health_view_survives_database_backed_rate_limit_outage(rf, settings):
    """A database cache behind the limiter fails with the database (Refs #3312)."""
    from django.db import OperationalError

    settings.RATELIMIT_ENABLE = True
    settings.CLAMAV_ENABLED = False
    with (
        patch.object(caches["default"], "add", side_effect=OperationalError("database unavailable")),
        patch("core.views.health._check_database", return_value=("unavailable", False)),
        patch("core.views.health._check_encryption_key", return_value="ok"),
        patch("core.views.health._query_runtime_role_posture", return_value=(None, None)),
    ):
        response = HealthView.as_view()(rf.get("/health/"))
    assert response.status_code == 503
    assert response["Content-Type"] == "application/json"
    assert json.loads(response.content) == {"status": "error"}


@pytest.mark.django_db
def test_health_detail_reports_database_outage_after_tenant_scope(client, settings, clean_cache):
    """A database that fails after the tenant scope still yields 503 JSON for token callers (Refs #3312)."""
    from django.db import OperationalError

    settings.HEALTH_DETAIL_TOKEN = "health-test-token"
    settings.CLAMAV_ENABLED = False
    client.raise_request_exception = False
    with (
        patch("core.middleware.facility_scope.connection", vendor="postgresql"),
        patch.object(connections[DEFAULT_DB_ALIAS], "cursor", side_effect=OperationalError("database unavailable")),
        patch("core.views.health._check_smtp", return_value={"status": "ok"}),
        patch("core.views.health._check_backup_signal", return_value={"state": "ok", "age_hours": 1}),
        patch("core.views.health._check_disk_free_pct", return_value=50),
    ):
        response = client.get("/health/", HTTP_X_HEALTH_TOKEN="health-test-token")
    assert response.status_code == 503
    assert response["Content-Type"] == "application/json"
    payload = response.json()
    assert payload["status"] == "error"
    assert payload["database"] == "unavailable"
    assert payload["stale_jobs"] is None


@pytest.mark.django_db
@pytest.mark.parametrize("error_class", ["OperationalError", "InterfaceError"])
def test_health_detail_reports_outage_in_scheduler_check_only(client, settings, clean_cache, error_class):
    """The database check passes, only the scheduler check fails: still 503 JSON (Refs #3312)."""
    from django import db

    settings.HEALTH_DETAIL_TOKEN = "health-test-token"
    settings.CLAMAV_ENABLED = False
    with (
        patch("core.views.health._check_database", return_value=("connected", True)),
        patch("core.views.health._check_encryption_key", return_value="ok"),
        patch("core.views.health._query_runtime_role_posture", return_value=(False, False)),
        patch("core.views.health._check_smtp", return_value={"status": "ok"}),
        patch("core.views.health._check_backup_signal", return_value={"state": "ok", "age_hours": 1}),
        patch("core.views.health._check_disk_free_pct", return_value=50),
        patch(
            "core.views.health._check_stale_jobs",
            side_effect=getattr(db, error_class)("database unavailable"),
        ) as stale_jobs,
    ):
        response = client.get("/health/", HTTP_X_HEALTH_TOKEN="health-test-token")
    stale_jobs.assert_called_once()
    assert response.status_code == 503
    assert response["Content-Type"] == "application/json"
    payload = response.json()
    assert payload["status"] == "error"
    assert payload["database"] == "connected"
    assert payload["stale_jobs"] is None


DETAIL_CHECKS = {
    "_check_smtp": {"status": "ok"},
    "_check_backup_signal": {"state": "ok", "age_hours": 1},
    "_check_disk_free_pct": 50,
    "_check_stale_jobs": [],
}


@pytest.fixture
def detail_probe(client, settings, clean_cache):
    """Token probe with fixed check results."""
    settings.HEALTH_DETAIL_TOKEN = "health-test-token"
    settings.CLAMAV_ENABLED = False
    with (
        patch("core.views.health._check_database", return_value=("connected", True)),
        patch("core.views.health._check_encryption_key", return_value="ok"),
        patch("core.views.health._query_runtime_role_posture", return_value=(False, False)),
        patch.multiple(
            "core.views.health", **{name: Mock(return_value=value) for name, value in DETAIL_CHECKS.items()}
        ),
    ):
        yield lambda: client.get("/health/", HTTP_X_HEALTH_TOKEN="health-test-token")


def _fail_cache_access(operations, key, error):
    """Let the shared cache fail for one key only, so that the cache probe still passes."""
    backend = caches["default"]

    def failing(original):
        def access(requested_key, *args, **kwargs):
            if requested_key == key:
                raise error
            return original(requested_key, *args, **kwargs)

        return access

    return patch.multiple(backend, **{name: failing(getattr(backend, name)) for name in operations})


def _assert_detail_outage(response):
    assert response.status_code == 503
    assert response["Content-Type"] == "application/json"
    assert "private connection details" not in response.content.decode()
    payload = response.json()
    assert payload["status"] == "error"
    assert payload["cache"]["status"] == "error"
    assert payload["smtp"] == {"status": "ok"}
    assert payload["backup"] == "ok"
    assert payload["last_backup_age_hours"] == 1
    assert payload["disk_free_pct"] == 50
    return payload


@pytest.mark.django_db
@pytest.mark.parametrize("error_class", [OperationalError, InterfaceError])
@pytest.mark.parametrize("operations", [("get",), ("add", "set")], ids=["read", "write"])
@pytest.mark.parametrize("key", ["health:smtp", _BACKUP_SIGNAL_CACHE_KEY, "health:disk_free_pct"])
def test_health_detail_reports_outage_of_database_cache(detail_probe, key, operations, error_class):
    """The cache probe passes, then reading or writing one cached check fails: 503 JSON (Refs #3341)."""
    with _fail_cache_access(operations, key, error_class("private connection details")):
        response = detail_probe()
    _assert_detail_outage(response)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "last_working_step",
    ["_check_cache", "_check_smtp", "_check_backup_signal", "_check_disk_free_pct"],
)
def test_health_detail_survives_connection_loss_with_real_database_cache(detail_probe, settings, last_working_step):
    """The connection breaks right after one step of the detail path (Refs #3341).

    After the cache probe the next access is a read; after a check it is the
    write of that check's result.
    """
    settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": "health_outage_cache",
        }
    }
    call_command("createcachetable", verbosity=0)
    step = getattr(health, last_working_step)
    outage = patch.object(
        connections[DEFAULT_DB_ALIAS], "cursor", side_effect=OperationalError("private connection details")
    )

    def step_then_outage():
        result = step()
        if not outage_started:
            outage_started.append(True)
            outage.start()
        return result

    outage_started = []
    try:
        with (
            patch.object(health, last_working_step, side_effect=step_then_outage),
            patch.object(health, "_check_stale_jobs", side_effect=OperationalError("private connection details")),
        ):
            response = detail_probe()
    finally:
        if outage_started:
            outage.stop()
    assert outage_started
    assert _assert_detail_outage(response)["stale_jobs"] is None


@pytest.mark.django_db
@pytest.mark.parametrize("operations", [("get",), ("add", "set")], ids=["read", "write"])
@pytest.mark.parametrize("key", ["health:smtp", _BACKUP_SIGNAL_CACHE_KEY, "health:disk_free_pct", "health:stale_jobs"])
@pytest.mark.parametrize("error_class", [TypeError, DataError])
def test_health_detail_does_not_report_programming_errors_as_outage(detail_probe, key, operations, error_class):
    """A programming error at the same place stays visible, also a value Redis cannot store (Refs #3341)."""
    with _fail_cache_access(operations, key, error_class("programming error")):
        with pytest.raises(error_class, match="programming error"):
            detail_probe()


@pytest.mark.django_db
@pytest.mark.parametrize("operations", [("get",), ("add", "set")], ids=["read", "write"])
@pytest.mark.parametrize("key", ["health:smtp", _BACKUP_SIGNAL_CACHE_KEY, "health:disk_free_pct", "health:stale_jobs"])
@pytest.mark.parametrize("reply", REDIS_COMMAND_ERROR_REPLIES, ids=_reply_code)
def test_health_detail_does_not_report_a_wrong_redis_command_as_outage(detail_probe, key, operations, reply):
    with _fail_cache_access(operations, key, BaseParser.parse_error(reply)):
        with pytest.raises(ResponseError):
            detail_probe()


CACHE_PROBE_ERRORS = [TypeError("mistake"), DataError("mistake")] + [
    BaseParser.parse_error(reply) for reply in REDIS_COMMAND_ERROR_REPLIES
]
CACHE_PROBE_OUTAGES = [
    *(error("lost") for error in (OperationalError, InterfaceError, RedisConnectionError, RedisTimeoutError)),
    ConnectionResetError("lost"),
    # The cache table is missing, or the server accepts no writes.
    ProgrammingError("lost"),
    InternalError("lost"),
    InvalidResponse("lost"),
    *(BaseParser.parse_error(reply) for reply in REDIS_OUTAGE_REPLIES),
]


@pytest.mark.django_db
@pytest.mark.parametrize("operation", ["get", "set"])
@pytest.mark.parametrize("error", CACHE_PROBE_ERRORS, ids=lambda error: f"{type(error).__name__}-{error}"[:40])
def test_cache_probe_does_not_report_its_own_mistake_as_outage(detail_probe, operation, error):
    """A wrong command in the probe itself used to show as "degraded" (Refs #3341)."""
    with _fail_cache_access((operation,), "health:cache_probe", error):
        with pytest.raises(type(error)):
            detail_probe()


@pytest.mark.django_db
@pytest.mark.parametrize("operation", ["get", "set"])
@pytest.mark.parametrize("error", CACHE_PROBE_OUTAGES, ids=lambda error: f"{type(error).__name__}-{error}"[:40])
def test_cache_probe_reports_an_outage_as_degraded(detail_probe, operation, error):
    with _fail_cache_access((operation,), "health:cache_probe", error):
        response = detail_probe()

    assert response.status_code == 200
    assert response.json()["status"] == "degraded"
    assert response.json()["cache"]["status"] == "error"


@pytest.mark.django_db
@pytest.mark.parametrize("key", ["health:smtp", "health:stale_jobs"])
@pytest.mark.parametrize("reply", REDIS_OUTAGE_REPLIES, ids=_reply_code)
def test_health_detail_reports_a_redis_that_cannot_serve_as_degraded(detail_probe, key, reply):
    with _fail_cache_access(("get",), key, BaseParser.parse_error(reply)):
        response = detail_probe()

    assert response.status_code == 200
    assert response.json()["status"] == "degraded"
    assert response.json()["cache"]["status"] == "error"


@pytest.mark.django_db
@pytest.mark.parametrize("key", ["health:smtp", "health:stale_jobs"])
@pytest.mark.parametrize("check", ["_check_disk_free_pct", "_check_stale_jobs"])
def test_late_redis_error_does_not_hide_a_programming_error_in_a_check(detail_probe, key, check):
    getattr(health, check).side_effect = TypeError("programming error")
    with _fail_cache_access(("add", "set"), key, OutOfMemoryError("private connection details")):
        with pytest.raises(TypeError, match="programming error"):
            detail_probe()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "error_class", [RedisConnectionError, RedisTimeoutError, OutOfMemoryError, ReadOnlyError, InvalidResponse]
)
@pytest.mark.parametrize("operations", [("get",), ("add", "set")], ids=["read", "write"])
@pytest.mark.parametrize("key", ["health:smtp", _BACKUP_SIGNAL_CACHE_KEY, "health:disk_free_pct", "health:stale_jobs"])
def test_health_detail_answers_late_redis_outage_like_an_early_one(detail_probe, key, operations, error_class):
    """Redis is lost or answers with an error after the cache probe: same answer as before it (Refs #3341)."""
    with _fail_cache_access(("get", "set"), "health:cache_probe", error_class("private connection details")):
        early = detail_probe()
    caches["default"].clear()
    with _fail_cache_access(operations, key, error_class("private connection details")):
        late = detail_probe()

    assert late.status_code == early.status_code == 200
    assert late["Content-Type"] == "application/json"
    assert late.json() == early.json()
    assert late.json()["status"] == "degraded"
    assert late.json()["cache"]["status"] == "error"
    assert "private connection details" not in late.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("key", ["health:smtp", "health:stale_jobs"])
def test_late_redis_outage_does_not_hide_a_database_outage(detail_probe, key):
    """The scheduler check still runs without the cache, and its failure stays an error (Refs #3341)."""
    health._check_stale_jobs.side_effect = OperationalError("private connection details")
    with _fail_cache_access(("get",), key, RedisConnectionError("private connection details")):
        response = detail_probe()

    assert response.status_code == 503
    payload = response.json()
    assert payload["status"] == "error"
    assert payload["cache"]["status"] == "error"
    assert payload["stale_jobs"] is None


@pytest.fixture
def signed_in_probe(detail_probe, client, staff_user):
    """The same probe from a signed-in browser, without a token."""
    client.force_login(staff_user)
    return lambda: client.get("/health/")


@pytest.mark.django_db
@pytest.mark.parametrize("error_class", [OperationalError, InterfaceError])
def test_signed_in_probe_withholds_details_when_the_second_factor_cannot_be_checked(signed_in_probe, error_class):
    """An unverifiable login counts as not authorised: 503 with the public answer only (Refs #3341)."""
    assert "database" in signed_in_probe().json()
    health._check_smtp.reset_mock()

    with patch(
        "core.services.security.session_state.read_mfa_state", side_effect=error_class("private connection details")
    ):
        response = signed_in_probe()

    assert response.status_code == 503
    assert response["Content-Type"] == "application/json"
    assert response.json() == {"status": "error"}
    health._check_smtp.assert_not_called()


@pytest.mark.django_db
def test_signed_in_probe_does_not_report_programming_errors_as_outage(signed_in_probe):
    with patch("core.services.security.session_state.read_mfa_state", side_effect=TypeError("programming error")):
        with pytest.raises(TypeError, match="programming error"):
            signed_in_probe()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("session_state", ["first_request", "second_factor", "expired"])
def test_signed_in_probe_reports_outage_at_every_database_access(
    client, staff_user, settings, clean_cache, _encryption_key, session_state
):
    """Lose the database before the first, second, ... statement: always 503 JSON, never a 500 (Refs #3341).

    ``first_request`` stamps the session, so it is saved after the view;
    ``second_factor`` loads the device that verified the login; ``expired``
    ends the session at its absolute deadline. The role check is fixed because
    it reports a failed query as unknown on purpose (Refs #793).
    """
    settings.CLAMAV_ENABLED = False
    device = EncryptedTOTPDevice.objects.create(user=staff_user, confirmed=True)
    session_data = {
        "first_request": {},
        "second_factor": {
            ABSOLUTE_DEADLINE_KEY: time.time() + 3600,
            LAST_RENEWAL_KEY: time.time(),
            "otp_device_id": device.persistent_id,
        },
        "expired": {ABSOLUTE_DEADLINE_KEY: time.time() - 1},
    }[session_state]

    def probe(working_statements):
        """Return the answer and whether the database was lost during the request."""
        caches["default"].clear()
        client.force_login(staff_user)
        session = SessionStore(client.session.session_key)
        session.update({"mfa_verified": True, **session_data})
        session.save()
        statements = 0

        def execute(run, sql, params, many, context):
            nonlocal statements
            statements += 1
            if statements > working_statements:
                raise OperationalError("private connection details")
            return run(sql, params, many, context)

        with (
            connections[DEFAULT_DB_ALIAS].execute_wrapper(execute),
            patch("core.views.health._query_runtime_role_posture", return_value=(False, False)),
        ):
            response = client.get("/health/")
        return response, statements > working_statements

    working_statements = 0
    response, lost = probe(working_statements)
    while lost:
        assert response.status_code == 503, working_statements
        assert response["Content-Type"] == "application/json"
        assert response.json()["status"] == "error"
        assert "private connection details" not in response.content.decode()
        working_statements += 1
        response, lost = probe(working_statements)

    assert response.status_code == 200
    assert ("database" in response.json()) is (session_state != "expired")
    assert working_statements > 5


@pytest.mark.parametrize("answer", ["view", "outage answer"])
def test_health_head_requests_count_against_the_get_limit(rf, ratelimit_enabled, answer):
    """HEAD and GET share one bucket of 120 per minute (Refs #3341)."""
    respond = HealthView.as_view() if answer == "view" else health.health_unavailable
    with (
        patch("core.views.health._check_database", return_value=("connected", True)),
        patch("core.views.health._check_encryption_key", return_value="ok"),
        patch("core.views.health._query_runtime_role_posture", return_value=(False, False)),
    ):
        for index in range(120):
            request = rf.head("/health/") if index % 2 else rf.get("/health/")
            assert respond(request).status_code in (200, 503)
        for method in ("head", "get"):
            with pytest.raises(Ratelimited):
                respond(getattr(rf, method)("/health/"))


SYSTEM_CHECK_KEYS = ["health:smtp", _BACKUP_SIGNAL_CACHE_KEY, "health:disk_free_pct"]
LATE_CACHE_FAILURES = [
    *((key, error_class) for key in SYSTEM_CHECK_KEYS for error_class in (OperationalError, RedisConnectionError)),
    ("health:stale_jobs", RedisConnectionError),
]


@pytest.mark.django_db
@pytest.mark.parametrize("operations", [("get",), ("add", "set")], ids=["read", "write"])
@pytest.mark.parametrize(("key", "error_class"), LATE_CACHE_FAILURES)
def test_each_detail_check_runs_once_when_the_cache_fails_late(detail_probe, key, error_class, operations):
    """A cache that fails after the probe does not repeat a check, so SMTP waits for its timeout once (Refs #3341)."""
    with _fail_cache_access(operations, key, error_class("private connection details")):
        response = detail_probe()

    assert response["Content-Type"] == "application/json"
    assert response.json()["cache"]["status"] == "error"
    for check in DETAIL_CHECKS:
        assert getattr(health, check).call_count == 1, check


CACHE_OPERATIONS = ("get", "set", "add", "delete", "get_many", "set_many", "has_key", "incr", "touch")


@pytest.fixture
def cache_lost_after_probe():
    """A shared cache that answers the probe and then fails every access; returns the attempted accesses."""
    backend = caches["default"]
    attempts = []
    state = {"error": None}

    def recording(name, original):
        def access(*args, **kwargs):
            key = args[0] if args else None
            if state["error"] is None or key == "health:cache_probe":
                return original(*args, **kwargs)
            attempts.append((name, key))
            raise state["error"]

        return access

    with patch.multiple(backend, **{name: recording(name, getattr(backend, name)) for name in CACHE_OPERATIONS}):
        yield state, attempts


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("error_class", "status_code", "status"),
    [(RedisConnectionError, 200, "degraded"), (OperationalError, 503, "error")],
)
def test_no_cache_access_after_the_cache_failed_late(
    detail_probe, cache_lost_after_probe, error_class, status_code, status
):
    """Once a cached check failed, the remaining checks, the scheduler check too, skip the cache (Refs #3341)."""
    state, attempts = cache_lost_after_probe
    state["error"] = error_class("private connection details")

    response = detail_probe()

    assert attempts == [("get", "health:smtp")]
    assert response.status_code == status_code
    assert response["Content-Type"] == "application/json"
    payload = response.json()
    assert payload["status"] == status
    assert payload["cache"]["status"] == "error"
    assert payload["smtp"] == {"status": "ok"}
    assert payload["disk_free_pct"] == 50
    assert payload["stale_jobs"] == []
    health._check_stale_jobs.assert_called_once()
