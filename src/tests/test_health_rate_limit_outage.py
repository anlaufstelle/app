"""The real health rate limiter must not hide a Redis outage."""

import json
from unittest.mock import Mock, patch

import pytest
from django.core.cache import caches
from django.core.management import call_command
from django.db import DEFAULT_DB_ALIAS, InterfaceError, OperationalError, connections
from django_ratelimit.exceptions import Ratelimited
from redis.exceptions import ConnectionError as RedisConnectionError

from core.views import health
from core.views.health import _BACKUP_SIGNAL_CACHE_KEY, HealthView


@pytest.fixture
def clean_cache():
    """Remove cached checks before and after a test, also when the client passes on an exception."""
    caches["default"].clear()
    yield
    caches["default"].clear()


@pytest.mark.parametrize("authorized", [False, True])
def test_health_full_decorated_path_survives_rate_limit_cache_outage(rf, settings, authorized):
    settings.RATELIMIT_ENABLE = True
    settings.HEALTH_DETAIL_TOKEN = "health-test-token"
    settings.CLAMAV_ENABLED = False
    headers = {"HTTP_X_HEALTH_TOKEN": "health-test-token"} if authorized else {}
    request = rf.get("/health/", **headers)
    backend = caches["default"]
    with (
        patch.object(backend, "add", side_effect=RedisConnectionError("redis unavailable")),
        patch.object(backend, "set", side_effect=RedisConnectionError("redis unavailable")),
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
def test_health_detail_does_not_report_programming_errors_as_outage(detail_probe, key, operations):
    """A programming error at the same place stays visible (Refs #3341)."""
    with _fail_cache_access(operations, key, TypeError("programming error")):
        with pytest.raises(TypeError, match="programming error"):
            detail_probe()
