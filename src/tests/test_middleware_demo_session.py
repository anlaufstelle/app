"""Stale session keys must not wipe the new session cookie on the demo (Refs #2531).

Switching the demo scenario replaces the session key. Requests the old tab had
already sent (the service worker fetching the ``/offline/*`` shells right after
a page load) reach the server after the switch with the replaced key. Django's
``SessionMiddleware`` answers such a request with a deletion of the session
cookie because the session behind the key is empty, and the browser applies
that deletion to the cookie the switch has just set: the visitor lands on the
login page.

These tests drive the whole stack through the test client; the stale request is
a separate client that still holds the replaced key.
"""

from unittest.mock import patch

import pytest
from django.conf import settings as django_settings
from django.contrib.auth.views import LoginView
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.exceptions import SessionInterrupted
from django.contrib.sessions.models import Session
from django.db import DEFAULT_DB_ALIAS, InterfaceError, OperationalError, connections
from django.http import HttpResponse
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone
from django_otp import login as otp_login
from django_otp.oath import totp

from core.middleware.demo_session import DemoSessionMiddleware
from core.middleware.session_idle import ABSOLUTE_DEADLINE_KEY
from core.models import EncryptedTOTPDevice, User

pytestmark = pytest.mark.django_db

SESSION_COOKIE = django_settings.SESSION_COOKIE_NAME


def _is_deleted(response):
    """True when the response expires the session cookie (``Max-Age=0``)."""
    morsel = response.cookies.get(SESSION_COOKIE)
    return morsel is not None and morsel.value == "" and morsel["max-age"] == 0


def _stale_client(session_key):
    client = Client()
    client.cookies[SESSION_COOKIE] = session_key
    return client


@pytest.fixture
def demo_mode(settings):
    settings.DEMO_MODE = True
    return settings


@pytest.fixture
def replaced_session_key(client, staff_user, lead_user):
    """Session key that a second login on the same client has replaced."""
    client.force_login(staff_user)
    old_key = client.session.session_key
    client.force_login(lead_user)
    assert client.session.session_key != old_key
    return old_key


class TestStaleSessionKeyOnDemo:
    def test_stale_request_does_not_delete_session_cookie(self, demo_mode, replaced_session_key):
        response = _stale_client(replaced_session_key).get(reverse("core:offline_workitem_list_shell"))

        assert response.status_code == 200
        assert not _is_deleted(response), "a response to a stale key must not touch the session cookie"

    def test_stale_request_stays_anonymous(self, demo_mode, replaced_session_key):
        """The replaced key never regains an authenticated session."""
        response = _stale_client(replaced_session_key).get(reverse("core:dashboard"))

        assert response.status_code == 302
        assert reverse("login") in response["Location"]

    def test_logout_still_deletes_session_cookie(self, demo_mode, client, staff_user):
        client.force_login(staff_user)

        response = client.post(reverse("logout"))

        assert _is_deleted(response)

    def test_unknown_key_cookie_is_preserved_outside_demo_mode(self, settings, replaced_session_key):
        settings.DEMO_MODE = False

        response = _stale_client(replaced_session_key).get(reverse("core:offline_workitem_list_shell"))

        assert SESSION_COOKIE not in response.cookies


@pytest.mark.parametrize("demo_enabled", [False, True])
class TestSessionCookieInvariants:
    @pytest.fixture(autouse=True)
    def session_mode(self, settings, demo_enabled):
        settings.DEMO_MODE = demo_enabled

    def test_logout_deletes_cookie_and_revokes_session(self, client, staff_user):
        client.force_login(staff_user)
        key = client.session.session_key

        response = client.post(reverse("logout"))

        assert _is_deleted(response)
        assert not Session.objects.filter(session_key=key).exists()
        assert response.wsgi_request.session.modified
        assert response.wsgi_request.user.is_anonymous

    @pytest.mark.parametrize("operation", ["flush", "clear"])
    def test_explicit_empty_session_clear_deletes_cookie(self, replaced_session_key, operation):
        request = RequestFactory().get("/", HTTP_COOKIE=f"{SESSION_COOKIE}={replaced_session_key}")
        middleware = DemoSessionMiddleware(lambda request: HttpResponse())
        middleware.process_request(request)

        assert not request.session.items()
        getattr(request.session, operation)()
        response = middleware.process_response(request, HttpResponse())

        assert request.session.modified
        assert _is_deleted(response)

    def test_unknown_key_session_write_sets_fresh_cookie(self, replaced_session_key):
        request = RequestFactory().get("/", HTTP_COOKIE=f"{SESSION_COOKIE}={replaced_session_key}")
        middleware = DemoSessionMiddleware(lambda request: HttpResponse())
        middleware.process_request(request)
        assert not request.session.items()
        request.session["value"] = "created"

        response = middleware.process_response(request, HttpResponse())

        key = response.cookies[SESSION_COOKIE].value
        assert key and key != replaced_session_key
        assert Session.objects.get(session_key=key).get_decoded()["value"] == "created"
        assert not Session.objects.filter(session_key=replaced_session_key).exists()

    def test_absolute_expiry_flushes_session_and_deletes_cookie(self, client, staff_user):
        client.force_login(staff_user)
        session = client.session
        session[ABSOLUTE_DEADLINE_KEY] = timezone.now().timestamp() - 1
        session.save()
        key = session.session_key

        response = client.get("/clients/")

        assert response.status_code == 302
        assert response.url.startswith("/login/")
        assert response.wsgi_request.user.is_anonymous
        assert response.wsgi_request.session.modified
        assert _is_deleted(response)
        assert not Session.objects.filter(session_key=key).exists()

    def test_idle_expiry_keeps_request_anonymous(self, client, staff_user):
        client.force_login(staff_user)
        key = client.session.session_key
        Session.objects.filter(session_key=key).update(expire_date=timezone.now() - timezone.timedelta(seconds=1))

        response = client.get("/clients/")

        assert response.status_code == 302
        assert response.url.startswith("/login/")
        assert response.wsgi_request.user.is_anonymous
        assert response.wsgi_request.session.is_empty()
        assert not response.wsgi_request.session.modified
        assert SESSION_COOKIE not in response.cookies

    def test_clear_of_existing_session_keeps_django_save_behavior(self, client, staff_user):
        client.force_login(staff_user)
        key = client.session.session_key
        request = RequestFactory().get("/", HTTP_COOKIE=f"{SESSION_COOKIE}={key}")
        middleware = DemoSessionMiddleware(lambda request: HttpResponse())
        middleware.process_request(request)

        request.session.clear()
        response = middleware.process_response(request, HttpResponse())

        assert request.session.modified
        assert response.cookies[SESSION_COOKIE].value == key
        assert Session.objects.get(session_key=key).get_decoded() == {}
        next_response = _stale_client(key).get("/clients/")
        assert next_response.status_code == 302
        assert next_response.wsgi_request.user.is_anonymous


class TestSessionDeletedBeforeTheAnswer:
    """A session deleted while the request ran (Refs #3356).

    Only a signed-in key this request wrote itself keeps the view's answer;
    every other deleted session keeps Django's ``SessionInterrupted``.
    """

    @staticmethod
    def _request(key=None):
        cookie = {"HTTP_COOKIE": f"{SESSION_COOKIE}={key}"} if key else {}
        request = RequestFactory().post("/password-change/", **cookie)
        middleware = DemoSessionMiddleware(lambda request: HttpResponse())
        middleware.process_request(request)
        return middleware, request

    def test_a_new_signed_in_key_keeps_the_answer_without_a_cookie(self, signed_in_client, staff_user):
        old_key = signed_in_client.session.session_key
        middleware, request = self._request(old_key)
        request.session.cycle_key()
        new_key = request.session.session_key
        Session.objects.filter(pk=new_key).delete()

        response = middleware.process_response(request, HttpResponse("Changed", status=204))

        assert (response.status_code, response.content) == (204, b"Changed")
        assert SESSION_COOKIE not in response.cookies
        assert "Cookie" in response.get("Vary", "")
        assert not Session.objects.filter(pk__in=[old_key, new_key]).exists()

    def test_a_new_anonymous_key_still_raises(self):
        middleware, request = self._request()
        request.session["link_token"] = "handover"
        request.session.save()
        Session.objects.filter(pk=request.session.session_key).delete()
        request.session["link_token"] = "changed"

        with pytest.raises(SessionInterrupted):
            middleware.process_response(request, HttpResponse())

    def test_an_anonymous_key_from_the_cookie_still_raises(self, anonymous_session_client):
        key = anonymous_session_client.cookies[SESSION_COOKIE].value
        middleware, request = self._request(key)
        request.session["link_token"] = "changed"
        Session.objects.filter(pk=key).delete()

        with pytest.raises(SessionInterrupted):
            middleware.process_response(request, HttpResponse())

    def test_a_role_change_during_the_second_factor_keeps_the_answer(self, settings, staff_user):
        """The second step of a sign-in stores a new key, and the new role deletes it."""
        settings.RATELIMIT_ENABLE = False
        device = EncryptedTOTPDevice.objects.create(user=staff_user, name="Authenticator", confirmed=True)
        browser = Client(raise_request_exception=False)
        browser.force_login(staff_user)
        old_key = browser.session.session_key
        new_keys = []

        def role_changed_right_after(request, device):
            otp_login(request, device)
            new_keys.append(request.session.session_key)
            account = User.objects.get(pk=staff_user.pk)
            account.role = User.Role.ASSISTANT
            account.save()

        with patch("core.views.mfa.otp_login", role_changed_right_after):
            response = browser.post(reverse("mfa_verify"), {"token": f"{totp(device.bin_key):06d}"})

        assert new_keys != [old_key]
        self._assert_answered_without_a_session(browser, response, [old_key, *new_keys])

    def test_a_sign_in_whose_new_session_is_deleted_keeps_the_answer(self, staff_user):
        """The row holds no account before the answer, so a new role does not find it; something else can delete it."""
        browser = Client(raise_request_exception=False)
        new_keys = []
        form_valid = LoginView.form_valid

        def deleted_right_after(view, form):
            response = form_valid(view, form)
            new_keys.append(view.request.session.session_key)
            assert Session.objects.filter(pk=new_keys[0]).delete()[0] == 1
            return response

        with patch.object(LoginView, "form_valid", deleted_right_after):
            response = browser.post(reverse("login"), {"username": staff_user.username, "password": "testpass123"})

        self._assert_answered_without_a_session(browser, response, new_keys)

    @staticmethod
    def _assert_answered_without_a_session(browser, response, keys):
        """The page answers as usual and sets no cookie; the next request is anonymous."""
        assert response.status_code == 302
        assert not response["Location"].startswith((reverse("login"), reverse("mfa_verify")))
        assert SESSION_COOKIE not in response.cookies
        assert not Session.objects.filter(pk__in=keys).exists()
        following = browser.get(reverse("core:account_profile"))
        assert following.status_code == 302
        assert following["Location"].startswith(reverse("login"))
        assert not following.wsgi_request.user.is_authenticated


@pytest.fixture
def anonymous_session_client():
    """Browser that opened an invitation or reset link: a session cookie without a login."""
    session = SessionStore()
    session["link_token"] = "handover"
    session.save()
    return _stale_client(session.session_key)


@pytest.fixture
def signed_in_client(staff_user):
    client = Client()
    client.force_login(staff_user)
    return client


def _database_outage(error_class=OperationalError):
    return patch.object(connections[DEFAULT_DB_ALIAS], "cursor", side_effect=error_class("private connection details"))


class TestHealthProbeWithSessionCookieDuringOutage:
    """The session is loaded before the tenant scope, so its failure needs the same answer (Refs #3341)."""

    @pytest.mark.parametrize("error_class", [OperationalError, InterfaceError])
    @pytest.mark.parametrize("method", ["GET", "HEAD"])
    def test_anonymous_session_gets_public_outage_answer(self, anonymous_session_client, method, error_class):
        with _database_outage(error_class):
            response = anonymous_session_client.generic(method, "/health/", SCRIPT_NAME="/sub")

        assert response.status_code == 503
        assert response["Content-Type"] == "application/json"
        assert SESSION_COOKIE not in response.cookies
        assert "Cookie" in response["Vary"]
        if method == "GET":
            assert response.json() == {"status": "error"}
        else:
            assert not response.content

    def test_answer_skips_the_view_and_ignores_session_and_token(self, signed_in_client, settings):
        """Neither an unverifiable login nor a valid token widens the answer."""
        settings.HEALTH_DETAIL_TOKEN = "health-test-token"
        with _database_outage(), patch("core.views.health._check_database") as health_view_check:
            response = signed_in_client.get("/health/", HTTP_X_HEALTH_TOKEN="health-test-token")

        health_view_check.assert_not_called()
        assert response.status_code == 503
        assert response.json() == {"status": "error"}

    def test_session_survives_the_outage(self, signed_in_client):
        with _database_outage():
            assert signed_in_client.get("/health/").status_code == 503

        assert signed_in_client.get(reverse("core:dashboard")).status_code == 200

    def test_outage_is_logged_and_rate_limit_still_blocks(self, anonymous_session_client, caplog):
        with _database_outage(), caplog.at_level("WARNING", logger="core.middleware.demo_session"):
            assert anonymous_session_client.get("/health/").status_code == 503
            assert [r.exc_info[0] for r in caplog.records if r.name == "core.middleware.demo_session"] == [
                OperationalError
            ]
            caplog.clear()
            with patch("django_ratelimit.decorators.is_ratelimited", return_value=True):
                assert anonymous_session_client.get("/health/").status_code == 429

        assert not [r for r in caplog.records if r.name == "core.middleware.demo_session"]

    @pytest.mark.parametrize(
        ("method", "path"),
        [("GET", "/login/"), ("GET", "/start/"), ("GET", "/health/extra/"), ("POST", "/health/")],
    )
    @pytest.mark.parametrize("client_fixture", ["anonymous_session_client", "signed_in_client"])
    def test_other_requests_keep_failing(self, request, client_fixture, method, path):
        client = request.getfixturevalue(client_fixture)
        with _database_outage(), pytest.raises(OperationalError):
            client.generic(method, path)

    def test_programming_error_stays_visible(self, anonymous_session_client):
        with patch("core.middleware.demo_session.get_user", side_effect=TypeError("programming error")):
            with pytest.raises(TypeError, match="programming error"):
                anonymous_session_client.get("/health/")


def _lose_database_in_view(error_class=OperationalError):
    """Outage that starts after the view has answered, before the session is saved."""
    return patch(
        "core.middleware.demo_session.SessionMiddleware.process_response",
        side_effect=error_class("private connection details"),
    )


class TestHealthProbeWithOutageWhileSavingTheSession:
    """The session is saved after the view, so a finished answer can still fail (Refs #3341)."""

    @pytest.mark.parametrize("error_class", [OperationalError, InterfaceError])
    def test_health_probe_gets_public_outage_answer(self, signed_in_client, error_class, caplog):
        with _lose_database_in_view(error_class), caplog.at_level("WARNING", logger="core.middleware.demo_session"):
            response = signed_in_client.get("/health/")

        assert response.status_code == 503
        assert response.json() == {"status": "error"}
        assert SESSION_COOKIE not in response.cookies
        assert "Cookie" in response["Vary"]
        assert [r.exc_info[0] for r in caplog.records if r.name == "core.middleware.demo_session"] == [error_class]

    def test_probe_counts_once_when_only_saving_fails(self, signed_in_client, ratelimit_enabled):
        """The view and the outage answer belong to one request (Refs #3341)."""
        with _lose_database_in_view():
            statuses = [signed_in_client.get("/health/").status_code for _ in range(121)]

        assert statuses == [503] * 120 + [429]

    def test_probe_counts_once_when_loading_and_saving_fail(self, signed_in_client, ratelimit_enabled):
        with _database_outage(), _lose_database_in_view():
            statuses = [signed_in_client.get("/health/").status_code for _ in range(121)]

        assert statuses == [503] * 120 + [429]

    def test_rejected_probe_stays_rejected_when_saving_fails(self, signed_in_client, ratelimit_enabled):
        """An outage does not turn a rejection by the view into an answer."""
        for _ in range(120):
            assert signed_in_client.get("/health/").status_code == 200

        with _lose_database_in_view():
            assert signed_in_client.get("/health/").status_code == 429

    def test_other_pages_keep_failing(self, signed_in_client):
        with _lose_database_in_view(), pytest.raises(OperationalError):
            signed_in_client.get("/start/")

    def test_programming_error_stays_visible(self, signed_in_client):
        with _lose_database_in_view(TypeError), pytest.raises(TypeError):
            signed_in_client.get("/health/")
