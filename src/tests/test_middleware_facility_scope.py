"""Dedizierte Unit-Tests für FacilityScopeMiddleware (Refs #598).

Ergänzt die Coverage aus ``test_rls.py::TestRLSFunctional`` um explizite
Behavioral-Tests auf der Middleware-Grenze (request.current_facility,
DB-Variable, Cursor-Auf-Schluss).
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth.models import AnonymousUser
from django.db import connection
from django.test import RequestFactory
from django.test.utils import override_script_prefix

from core.middleware.facility_scope import FacilityScopeMiddleware


def _call_middleware(request):
    """Middleware auf *request* laufen lassen und die Response zurückgeben.

    ``get_response`` ist ein Sentinel — die Tests interessieren sich primär
    für die Mutation von ``request.current_facility`` und die DB-Variable,
    nicht für den Return-Wert.
    """
    return FacilityScopeMiddleware(lambda r: "ok")(request)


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
