"""Dedizierte Unit-Tests für FacilityScopeMiddleware (Refs #598).

Ergänzt die Coverage aus ``test_rls.py::TestRLSFunctional`` um explizite
Behavioral-Tests auf der Middleware-Grenze (request.current_facility,
DB-Variable, Cursor-Auf-Schluss).
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth.models import AnonymousUser
from django.db import DEFAULT_DB_ALIAS, InterfaceError, OperationalError, connection, connections
from django.test import RequestFactory
from django.test.utils import override_script_prefix
from django_ratelimit.exceptions import Ratelimited

from core.middleware.facility_scope import FacilityScopeMiddleware


def _call_middleware(request):
    """Middleware auf *request* laufen lassen und die Response zurückgeben.

    ``get_response`` ist ein Sentinel — die Tests interessieren sich primär
    für die Mutation von ``request.current_facility`` und die DB-Variable,
    nicht für den Return-Wert.
    """
    return FacilityScopeMiddleware(lambda r: "ok")(request)


@pytest.fixture
def unreachable_database():
    """A real PostgreSQL wrapper whose connection attempt is refused (Refs #3312)."""
    working = connections[DEFAULT_DB_ALIAS]
    settings_dict = {
        **working.settings_dict,
        "HOST": "127.0.0.1",
        "PORT": "1",
        "OPTIONS": {**working.settings_dict.get("OPTIONS", {}), "connect_timeout": 2},
    }
    broken = type(working)(settings_dict, alias=DEFAULT_DB_ALIAS)
    yield broken
    broken.close()


@pytest.mark.django_db
@pytest.mark.postgres
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_health_reports_refused_database_connection_before_dispatch(client, unreachable_database, method):
    """A refused connection while setting the tenant scope yields the public 503, not an HTML 500."""
    with (
        patch("core.middleware.facility_scope.connection", unreachable_database),
        patch("core.views.health._check_database") as health_view_check,
    ):
        response = client.generic(method, "/health/")
    health_view_check.assert_not_called()
    assert response.status_code == 503
    assert response["Content-Type"] == "application/json"
    if method == "GET":
        assert response.json() == {"status": "error"}
    else:
        assert not response.content


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_health_reports_database_outage_before_dispatch(client, method):
    with patch("core.middleware.facility_scope.connection", vendor="postgresql") as db:
        db.cursor.side_effect = OperationalError("private connection details")
        response = client.generic(method, "/health/", SCRIPT_NAME="/sub")
    db.cursor.assert_called_once()
    assert response.status_code == 503
    assert response["Content-Type"] == "application/json"
    if method == "GET":
        assert response.json() == {"status": "error"}
    else:
        assert not response.content


def test_health_scope_failure_does_not_dispatch_and_is_logged(rf, caplog):
    def application_view(request):
        raise AssertionError("no view may run without a tenant scope")

    with patch("core.middleware.facility_scope.connection", vendor="postgresql") as db:
        db.cursor.side_effect = OperationalError
        with caplog.at_level("WARNING", logger="core.middleware.facility_scope"):
            response = FacilityScopeMiddleware(application_view)(rf.get("/health/"))
    assert response.status_code == 503
    assert any(record.exc_info and record.exc_info[0] is OperationalError for record in caplog.records)


@pytest.mark.parametrize(
    ("method", "path", "authenticated"),
    [
        ("GET", "/login/", False),
        ("GET", "/health/extra/", False),
        ("POST", "/health/", False),
        ("GET", "/start/", True),
        ("GET", "/health/extra/", True),
        ("POST", "/health/", True),
    ],
)
def test_scope_failure_still_propagates_outside_health_probes(rf, method, path, authenticated):
    request = rf.generic(method, path)
    request.user = SimpleNamespace(is_authenticated=authenticated)
    with patch("core.middleware.facility_scope.connection", vendor="postgresql") as db:
        db.cursor.side_effect = OperationalError
        with pytest.raises(OperationalError):
            _call_middleware(request)


class _UnverifiableUser:
    """A user whose login cannot be checked, like the lazy user of the OTP middleware (Refs #3341)."""

    def __init__(self, error):
        self.error = error

    @property
    def is_authenticated(self):
        raise self.error


class _UserWithoutReadableFacility:
    """A signed-in user whose facility row cannot be read (Refs #3341)."""

    is_authenticated = True

    def __init__(self, error):
        self.error = error

    @property
    def facility(self):
        raise self.error


@pytest.mark.parametrize("error_class", [OperationalError, InterfaceError])
def test_signed_in_health_probe_gets_public_answer_when_the_scope_fails(rf, error_class):
    request = rf.get("/health/")
    request.user = SimpleNamespace(is_authenticated=True)
    with patch("core.middleware.facility_scope.connection", vendor="postgresql") as db:
        db.cursor.side_effect = error_class("private connection details")
        response = _call_middleware(request)
    assert response.status_code == 503
    assert response.content == b'{"status": "error"}'


@pytest.mark.parametrize("user_class", [_UnverifiableUser, _UserWithoutReadableFacility])
def test_health_probe_is_anonymous_when_the_user_cannot_be_read(rf, user_class):
    """Outer middlewares read ``request.user`` again; they must not repeat the failing query."""
    request = rf.get("/health/")
    request.user = user_class(OperationalError("private connection details"))
    response = _call_middleware(request)
    assert response.status_code == 503
    assert response.content == b'{"status": "error"}'
    assert not request.user.is_authenticated
    assert request.current_facility is None


@pytest.mark.parametrize("user_class", [_UnverifiableUser, _UserWithoutReadableFacility])
@pytest.mark.parametrize(
    ("path", "error"),
    [("/start/", OperationalError("database unavailable")), ("/health/", TypeError("programming error"))],
)
def test_unreadable_user_still_propagates_otherwise(rf, user_class, path, error):
    """Other pages keep the error of the outage, and a programming error stays visible on every path."""
    request = rf.get(path)
    request.user = user_class(error)
    with pytest.raises(type(error)):
        _call_middleware(request)


def test_scope_failure_outside_database_errors_still_propagates(rf):
    with patch("core.middleware.facility_scope.connection", vendor="postgresql") as db:
        db.cursor.side_effect = RuntimeError
        with pytest.raises(RuntimeError):
            _call_middleware(rf.get("/health/"))


def test_health_scope_failure_with_database_cache_unavailable(rf):
    with (
        patch("core.middleware.facility_scope.connection", vendor="postgresql") as db,
        patch("django_ratelimit.decorators.is_ratelimited", side_effect=OperationalError),
    ):
        db.cursor.side_effect = OperationalError
        assert _call_middleware(rf.get("/health/")).status_code == 503


def test_health_scope_failure_keeps_blocking_rate_limit(rf):
    with (
        patch("core.middleware.facility_scope.connection", vendor="postgresql") as db,
        patch("django_ratelimit.decorators.is_ratelimited", return_value=True),
    ):
        db.cursor.side_effect = InterfaceError
        with pytest.raises(Ratelimited):
            _call_middleware(rf.get("/health/"))


def test_health_scope_failure_skips_own_warning_once_rate_limited(rf, caplog):
    """A rejected probe adds no warning of the middleware during an outage."""
    with (
        patch("core.middleware.facility_scope.connection", vendor="postgresql") as db,
        patch("django_ratelimit.decorators.is_ratelimited", return_value=True),
    ):
        db.cursor.side_effect = OperationalError
        with caplog.at_level("WARNING", logger="core.middleware.facility_scope"):
            with pytest.raises(Ratelimited):
                _call_middleware(rf.get("/health/"))
    assert not [record for record in caplog.records if record.name == "core.middleware.facility_scope"]


def _exception_chain(exc):
    while exc is not None:
        yield exc
        exc = exc.__cause__ or exc.__context__


@pytest.mark.django_db
def test_rate_limited_health_probe_logs_no_database_traceback(client, caplog):
    """The 429 for a rejected probe is logged without the database error as its context."""
    with (
        patch("core.middleware.facility_scope.connection", vendor="postgresql") as db,
        patch("django_ratelimit.decorators.is_ratelimited", return_value=True),
        caplog.at_level("WARNING", logger="django.request"),
    ):
        db.cursor.side_effect = OperationalError("private connection details")
        response = client.get("/health/")
    assert response.status_code == 429
    request_records = [record for record in caplog.records if record.name == "django.request"]
    assert [record.exc_info[0] for record in request_records] == [Ratelimited]
    for record in caplog.records:
        if record.exc_info:
            chain = list(_exception_chain(record.exc_info[1]))
            assert not [exc for exc in chain if isinstance(exc, (InterfaceError, OperationalError))]


@pytest.mark.django_db
def test_health_outage_answer_stays_minimal_with_valid_token(client, rf, settings):
    """A valid detail token does not widen the early outage answer."""
    from core.views.health import _detail_authorized

    settings.HEALTH_DETAIL_TOKEN = "health-test-token"
    assert _detail_authorized(rf.get("/health/", HTTP_X_HEALTH_TOKEN="health-test-token"))
    with patch("core.middleware.facility_scope.connection", vendor="postgresql") as db:
        db.cursor.side_effect = OperationalError("private connection details")
        response = client.get("/health/", HTTP_X_HEALTH_TOKEN="health-test-token")
    assert response.status_code == 503
    assert response["Content-Type"] == "application/json"
    assert response.json() == {"status": "error"}


def test_health_scope_failure_shares_the_health_rate_limit_bucket(rf, ratelimit_enabled):
    """The outage answer counts against the same 120/m bucket as the health view."""
    from core.views.health import HealthView

    with patch("core.middleware.facility_scope.connection", vendor="postgresql") as db:
        db.cursor.side_effect = OperationalError
        for _ in range(120):
            assert _call_middleware(rf.get("/health/")).status_code == 503
        with pytest.raises(Ratelimited):
            _call_middleware(rf.get("/health/"))
    with pytest.raises(Ratelimited):
        HealthView.as_view()(rf.get("/health/"))


@pytest.mark.django_db
class TestFacilityScopeRequestAttribute:
    def test_authenticated_user_sets_request_current_facility(self, facility, staff_user):
        rf = RequestFactory()
        request = rf.get("/")
        request.user = staff_user  # fixture: facility = facility

        _call_middleware(request)

        assert request.current_facility == facility

    def test_anonymous_user_sets_none(self):
        rf = RequestFactory()
        request = rf.get("/login/")
        request.user = AnonymousUser()

        _call_middleware(request)

        assert request.current_facility is None

    def test_authenticated_user_without_facility_sets_none(self, staff_user):
        staff_user.facility = None
        staff_user.save(update_fields=["facility"])

        rf = RequestFactory()
        request = rf.get("/")
        request.user = staff_user

        _call_middleware(request)

        assert request.current_facility is None


@pytest.mark.django_db
@pytest.mark.postgres
class TestFacilityScopeDbVariable:
    """Prüft, dass die Postgres-Session-Variable korrekt gesetzt wird.

    Echtes RLS-Filtering wird in Tests durch Superuser-Bypass umgangen; die
    Session-Variable ist trotzdem der Policy-Input für Produktion.
    """

    def test_db_session_variable_is_set_for_authenticated_user(self, facility, staff_user):
        rf = RequestFactory()
        request = rf.get("/")
        request.user = staff_user

        _call_middleware(request)

        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('app.current_facility_id', true)")
            value = cursor.fetchone()[0]
        assert value == str(facility.pk)

    def test_db_session_variable_cleared_for_user_without_facility(self, staff_user):
        staff_user.facility = None
        staff_user.save(update_fields=["facility"])

        # Vorher einen Marker setzen, damit wir sehen, ob die Middleware
        # ihn ueberschreibt (muss sie, sonst Leak).
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.current_facility_id', 'leak-marker', false)")

        rf = RequestFactory()
        request = rf.get("/")
        request.user = staff_user

        _call_middleware(request)

        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('app.current_facility_id', true)")
            value = cursor.fetchone()[0]
        assert value == ""


@pytest.mark.django_db
@pytest.mark.postgres
class TestFacilityScopeCursorHygiene:
    """Defense-in-Depth (Refs #733): Variable pro Request
    stets neu setzen — auch fuer anonyme Requests, damit Connection-Pooling
    keinen stehengebliebenen Wert aus einer frueheren authentifizierten
    Request leaken kann.

    Ersetzt die fruehere Perf-Optimierung aus #591 (ffb5666), die anonymen
    Requests den SET-Roundtrip ersparte. Der Connection-Pool-Leak wiegt
    schwerer als ein zusaetzlicher SET-Statement pro anonymer Request.
    """

    def test_anonymous_request_clears_stale_facility_id(self):
        # Stale-Wert simulieren, wie ihn eine frühere authentifizierte
        # Request bei Connection-Reuse hinterlassen koennte.
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.current_facility_id', 'stale-leak', false)")

        rf = RequestFactory()
        request = rf.get("/login/")
        request.user = AnonymousUser()

        _call_middleware(request)

        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('app.current_facility_id', true)")
            value = cursor.fetchone()[0]
        assert value == "", (
            "Anonyme Request muss app.current_facility_id leeren, "
            "sonst leakt Connection-Pool den Wert einer fruehren authentifizierten Request."
        )

    def test_anonymous_request_opens_cursor_for_clearing(self):
        rf = RequestFactory()
        request = rf.get("/login/")
        request.user = AnonymousUser()

        with patch.object(connection, "cursor", wraps=connection.cursor) as cursor_spy:
            _call_middleware(request)

        assert cursor_spy.call_count >= 1, (
            "Anonyme Request muss Cursor oeffnen, um app.current_facility_id "
            "explizit auf '' zu setzen (Defense-in-Depth gegen Connection-Pool-Leak)."
        )

    def test_authenticated_request_opens_cursor(self, facility, staff_user):
        rf = RequestFactory()
        request = rf.get("/")
        request.user = staff_user

        with patch.object(connection, "cursor", wraps=connection.cursor) as cursor_spy:
            _call_middleware(request)

        assert cursor_spy.call_count >= 1, (
            "Authenticated Request muss Cursor öffnen, um app.current_facility_id zu setzen."
        )


SCRIPT_PREFIX = "/sub"
_MEMBER = SimpleNamespace(is_super_admin=False)


def _prefixed_request(path, script_name=SCRIPT_PREFIX):
    request = RequestFactory().get(path, SCRIPT_NAME=script_name)
    request.user = _MEMBER
    return request


class TestFacilityGuardsBelowAScriptPrefix:
    """The dead-end exemptions of both facility guards compare the routed path
    (``path_info``), so they hold below a ``SCRIPT_NAME`` prefix and the mount
    point exempts nothing (Refs #2036)."""

    @pytest.mark.parametrize("path", ["/logout/", "/mfa/verify/", "/account/", "/offline/", "/demo/start/"])
    def test_missing_facility_exemption_holds_below_the_prefix(self, path):
        request = _prefixed_request(path)

        assert request.path == SCRIPT_PREFIX + path
        assert FacilityScopeMiddleware._is_facility_missing_blocked(request, None, True) is False

    @pytest.mark.parametrize(
        ("path", "script_name"),
        [
            ("/clients/", SCRIPT_PREFIX),
            # Exact paths stay exact: a facility-bound route below /offline/.
            ("/offline/clients/00000000-0000-0000-0000-000000000000/", SCRIPT_PREFIX),
            # The prefix inside the routed path is no exempt path.
            (SCRIPT_PREFIX + "/logout/", SCRIPT_PREFIX),
            # Mounted at an exempt prefix: the mount point exempts nothing.
            ("/clients/", "/account"),
        ],
        ids=["page", "offline-pk-route", "prefix-inside-routed-path", "mounted-at-exempt-prefix"],
    )
    def test_missing_facility_blocks_other_paths_below_a_prefix(self, path, script_name):
        request = _prefixed_request(path, script_name)

        assert FacilityScopeMiddleware._is_facility_missing_blocked(request, None, True) is True

    @pytest.mark.parametrize("path", ["/logout/", "/login/", "/static/css/app.css", "/sw.js"])
    def test_archived_exemption_holds_below_the_prefix(self, path):
        request = _prefixed_request(path)

        assert FacilityScopeMiddleware._is_archived_blocked(request, SimpleNamespace(is_active=False)) is False

    @pytest.mark.parametrize(
        ("path", "script_name"),
        [
            ("/clients/", SCRIPT_PREFIX),
            (SCRIPT_PREFIX + "/logout/", SCRIPT_PREFIX),
            ("/clients/", "/static"),
        ],
        ids=["page", "prefix-inside-routed-path", "mounted-at-exempt-prefix"],
    )
    def test_archived_facility_blocks_other_paths_below_a_prefix(self, path, script_name):
        request = _prefixed_request(path, script_name)

        assert FacilityScopeMiddleware._is_archived_blocked(request, SimpleNamespace(is_active=False)) is True

    @pytest.mark.django_db
    def test_facility_less_account_can_sign_out_below_the_prefix(self, client, facility_less_admin):
        client.force_login(facility_less_admin)

        with override_script_prefix(SCRIPT_PREFIX + "/"):
            blocked = client.get("/clients/", SCRIPT_NAME=SCRIPT_PREFIX)
            response = client.post("/logout/", SCRIPT_NAME=SCRIPT_PREFIX)

        assert blocked.status_code == 403
        assert response.status_code == 302
        assert "_auth_user_id" not in client.session
