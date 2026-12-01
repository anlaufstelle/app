"""Dedizierte Unit-Tests für ForcePasswordChangeMiddleware (Refs #598).

Prüft: Ein User mit ``must_change_password=True`` wird auf die Password-
Change-Seite umgeleitet — außer auf einer Whitelist von Exempt-URLs
(``/login/``, ``/logout/``, ``/password-change/``, ``/password-reset/``,
``/static/``).
"""

from types import SimpleNamespace

import pytest
from django.contrib.auth.models import AnonymousUser
from django.http import HttpResponse
from django.test import RequestFactory
from django.test.utils import override_script_prefix
from django_otp.plugins.otp_totp.models import TOTPDevice

from core.middleware.password_change import EXEMPT_URLS, ForcePasswordChangeMiddleware


def _make_middleware():
    return ForcePasswordChangeMiddleware(lambda r: HttpResponse("ok", status=200))


@pytest.mark.django_db
class TestForcePasswordChangeRedirect:
    def test_user_with_must_change_is_redirected(self, staff_user):
        staff_user.must_change_password = True
        staff_user.save(update_fields=["must_change_password"])

        rf = RequestFactory()
        request = rf.get("/clients/")
        request.user = staff_user

        response = _make_middleware()(request)

        assert response.status_code == 302
        # Django redirectet mit "password_change" → URL aus settings/URL-conf.
        assert response["Location"].startswith("/password-change/") or "/password-change/" in response["Location"]

    def test_user_without_must_change_is_not_redirected(self, staff_user):
        staff_user.must_change_password = False
        staff_user.save(update_fields=["must_change_password"])

        rf = RequestFactory()
        request = rf.get("/clients/")
        request.user = staff_user

        response = _make_middleware()(request)

        assert response.status_code == 200

    def test_anonymous_user_is_not_redirected(self):
        rf = RequestFactory()
        request = rf.get("/clients/")
        request.user = AnonymousUser()

        response = _make_middleware()(request)

        assert response.status_code == 200


@pytest.mark.django_db
class TestForcePasswordChangeExemptUrls:
    @pytest.fixture(autouse=True)
    def _staff_with_must_change(self, staff_user):
        staff_user.must_change_password = True
        staff_user.save(update_fields=["must_change_password"])
        return staff_user

    @pytest.mark.parametrize("path", EXEMPT_URLS)
    def test_exempt_url_passes_through(self, path, _staff_with_must_change):
        rf = RequestFactory()
        request = rf.get(path)
        request.user = _staff_with_must_change

        response = _make_middleware()(request)

        assert response.status_code == 200, (
            f"Pfad {path} sollte exempt sein (in EXEMPT_URLS), Middleware hat aber zu /password-change/ umgeleitet."
        )

    def test_exempt_url_prefix_matches(self, _staff_with_must_change):
        """Exempt-URL ist Prefix-Match (nicht exakt) — ``/static/foo.css``
        ebenso wie ``/static/`` selbst muss durchgelassen werden."""
        rf = RequestFactory()
        request = rf.get("/static/css/app.css")
        request.user = _staff_with_must_change

        response = _make_middleware()(request)

        assert response.status_code == 200

    def test_non_exempt_path_redirects_despite_similar_prefix(self, _staff_with_must_change):
        """`/login-history/` ist **kein** exempt (anderes Prefix als
        `/login/`) — muss redirecten."""
        rf = RequestFactory()
        request = rf.get("/login-history/")
        request.user = _staff_with_must_change

        response = _make_middleware()(request)

        assert response.status_code == 302


class TestOfflineKeySaltExempt:
    """Refs #2025: der Salt-Endpunkt bleibt auch unter Zwangswechsel erreichbar."""

    def test_offline_key_salt_is_exempt(self):
        assert "/auth/offline-key-salt/" in EXEMPT_URLS

    def test_offline_key_salt_is_not_redirected(self, rf):
        request = rf.post("/auth/offline-key-salt/")
        request.user = SimpleNamespace(is_authenticated=True, must_change_password=True)
        sentinel = object()
        middleware = ForcePasswordChangeMiddleware(lambda req: sentinel)
        assert middleware(request) is sentinel


SCRIPT_PREFIX = "/sub"


@pytest.mark.django_db
class TestForcePasswordChangeBelowAScriptPrefix:
    """Exemptions compare the routed path (``path_info``), so the forced change
    stays reachable below a ``SCRIPT_NAME`` prefix instead of redirecting to
    itself (Refs #2036)."""

    @pytest.fixture(autouse=True)
    def _prefix(self):
        with override_script_prefix(SCRIPT_PREFIX + "/"):
            yield

    @staticmethod
    def _call(user, path, script_name=SCRIPT_PREFIX, session=None):
        request = RequestFactory().get(path, SCRIPT_NAME=script_name)
        request.user = user
        request.session = session if session is not None else {}
        return request, _make_middleware()(request)

    @pytest.fixture
    def must_change_user(self, staff_user):
        staff_user.must_change_password = True
        staff_user.save(update_fields=["must_change_password"])
        return staff_user

    @pytest.mark.parametrize("path", ["/password-change/", "/login/", "/static/css/app.css", "/auth/offline-key-salt/"])
    def test_exempt_path_passes_below_the_prefix(self, must_change_user, path):
        request, response = self._call(must_change_user, path)

        assert request.path == SCRIPT_PREFIX + path
        assert response.status_code == 200

    @pytest.mark.parametrize(
        ("path", "script_name"),
        [
            ("/clients/", SCRIPT_PREFIX),
            # The prefix inside the routed path is no exempt path.
            (SCRIPT_PREFIX + "/login/", SCRIPT_PREFIX),
            # Mounted at an exempt prefix: the mount point exempts nothing.
            ("/clients/", "/static"),
        ],
        ids=["page", "prefix-inside-routed-path", "mounted-at-exempt-prefix"],
    )
    def test_other_paths_redirect_to_the_prefixed_password_change(self, must_change_user, path, script_name):
        _, response = self._call(must_change_user, path, script_name)

        assert response.status_code == 302
        assert response["Location"] == SCRIPT_PREFIX + "/password-change/"

    def test_verify_ceremony_stays_reachable_below_the_prefix(self, must_change_user):
        TOTPDevice.objects.create(user=must_change_user, name="test", confirmed=True)

        _, response = self._call(must_change_user, "/mfa/verify/", session={"mfa_verified": False})

        assert response.status_code == 200

    def test_verify_ceremony_is_not_exempt_without_a_pending_factor(self, must_change_user):
        _, response = self._call(must_change_user, "/mfa/verify/")

        assert response.status_code == 302
        assert response["Location"] == SCRIPT_PREFIX + "/password-change/"
