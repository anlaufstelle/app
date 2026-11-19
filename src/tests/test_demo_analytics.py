"""Public demo measurement stays separate from the consent-gated application."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.contrib.auth.models import AnonymousUser
from django.http import HttpResponse
from django.test import Client, RequestFactory, override_settings
from django.urls import resolve, reverse

from core.context_processors import umami
from core.demo import DEMO_ENTRY_CONVERSION_NONCE
from core.middleware.demo_umami_csp_relax import DemoUmamiCSPRelaxMiddleware

PUBLIC_ID = "11111111-1111-1111-1111-111111111111"
APP_ID = "22222222-2222-2222-2222-222222222222"
STRICT = "default-src 'self'; script-src 'self'; connect-src 'self'"


@pytest.fixture(autouse=True)
def analytics_settings(settings):
    settings.DEMO_MODE = True
    settings.UMAMI_PUBLIC_WEBSITE_ID = PUBLIC_ID
    settings.UMAMI_WEBSITE_ID = APP_ID
    settings.UMAMI_SCRIPT_SRC = "https://analytics.example.org/main.js"
    settings.UMAMI_RECORDER_SRC = "https://recorder.example.org/recorder.js"
    settings.UMAMI_REQUIRE_CONSENT = True


def request_for(path="/", *, authenticated=False, method="get"):
    request = getattr(RequestFactory(), method)(path)
    request.user = SimpleNamespace(is_authenticated=True) if authenticated else AnonymousUser()
    request.session = {}
    request.resolver_match = resolve(path)
    return request


@pytest.mark.parametrize("method", ["get", "head"])
def test_public_selection_uses_only_public_analytics(method):
    request = request_for("/demo/", method=method)
    context = umami(request)
    assert context["UMAMI_WEBSITE_ID"] == PUBLIC_ID
    assert context["UMAMI_PUBLIC_SELECTION"] is True
    assert context["UMAMI_REQUIRE_CONSENT"] is False
    assert context["UMAMI_RECORDER_SRC"] == ""
    response = HttpResponse("selection", headers={"Content-Security-Policy": STRICT})
    output = DemoUmamiCSPRelaxMiddleware(lambda req: response)(request)
    assert "https://analytics.example.org" in output["Content-Security-Policy"]
    assert "recorder.example.org" not in output["Content-Security-Policy"]


@pytest.mark.parametrize("path", ["/login/", "/demo/start/", "/datenschutzerklaerung/", "/impressum/"])
def test_other_anonymous_pages_receive_no_analytics(path):
    context = umami(request_for(path))
    assert context["UMAMI_WEBSITE_ID"] is None
    assert context["UMAMI_SCRIPT_SRC"] == ""
    assert context["UMAMI_RECORDER_SRC"] == ""


@pytest.mark.parametrize("path", ["/datenschutzerklaerung/", "/impressum/", "/offline/", "/offline/client-shell/"])
def test_neutral_pages_suppress_authenticated_analytics(path):
    request = request_for(path, authenticated=True)
    context = umami(request)
    assert context["UMAMI_WEBSITE_ID"] is None
    response = HttpResponse("neutral", headers={"Content-Security-Policy": STRICT})
    output = DemoUmamiCSPRelaxMiddleware(lambda req: response)(request)
    assert output["Content-Security-Policy"] == STRICT


def test_application_retains_opt_in_and_both_configured_origins():
    request = request_for(authenticated=True)
    context = umami(request)
    assert context["UMAMI_WEBSITE_ID"] == APP_ID
    assert context["UMAMI_REQUIRE_CONSENT"] is True
    response = HttpResponse("application", headers={"Content-Security-Policy": STRICT})
    output = DemoUmamiCSPRelaxMiddleware(lambda req: response)(request)
    assert "https://analytics.example.org" in output["Content-Security-Policy"]
    assert "https://recorder.example.org" in output["Content-Security-Policy"]


def test_public_opt_out_keeps_selection_strict_and_ignores_a_pending_conversion():
    request = request_for("/demo/")
    request.COOKIES["umami_public_optout"] = "1"
    assert umami(request)["UMAMI_WEBSITE_ID"] is None
    response = HttpResponse("selection", headers={"Content-Security-Policy": STRICT})
    assert DemoUmamiCSPRelaxMiddleware(lambda req: response)(request)["Content-Security-Policy"] == STRICT

    landing = request_for(authenticated=True)
    landing.COOKIES["umami_public_optout"] = "1"
    landing.session["demo_entry_conversion"] = {"szenario": "kontaktladen", "rolle": "staff"}
    landing.session[DEMO_ENTRY_CONVERSION_NONCE] = uuid4().hex
    assert umami(landing)["UMAMI_ENTRY_CONVERSION"] is None
    assert "demo_entry_conversion" not in landing.session
    assert DEMO_ENTRY_CONVERSION_NONCE not in landing.session
    assert umami(landing)["UMAMI_WEBSITE_ID"] == APP_ID


def test_conversion_consumes_server_state_once_on_application_get():
    request = request_for(authenticated=True)
    nonce = uuid4().hex
    request.session["demo_entry_conversion"] = {"szenario": "kontaktladen", "rolle": "staff"}
    request.session[DEMO_ENTRY_CONVERSION_NONCE] = nonce
    stale_session = request.session.copy()
    context = umami(request)
    assert context["UMAMI_ENTRY_CONVERSION"] == {"szenario": "kontaktladen", "rolle": "staff"}
    assert context["UMAMI_PUBLIC_WEBSITE_ID"] == PUBLIC_ID
    assert nonce not in repr(context)
    assert "demo_entry_conversion" not in request.session
    assert DEMO_ENTRY_CONVERSION_NONCE not in request.session
    following = request_for(authenticated=True)
    following.session = stale_session
    assert umami(following)["UMAMI_ENTRY_CONVERSION"] is None


@pytest.mark.parametrize(
    "path,method,htmx", [("/datenschutzerklaerung/", "get", False), ("/", "head", False), ("/", "get", True)]
)
def test_conversion_survives_ineligible_intermediate_requests(path, method, htmx):
    request = request_for(path, authenticated=True, method=method)
    if htmx:
        request.META["HTTP_HX_REQUEST"] = "true"
    request.session["demo_entry_conversion"] = {"szenario": "kontaktladen", "rolle": "staff"}
    request.session[DEMO_ENTRY_CONVERSION_NONCE] = uuid4().hex
    assert umami(request).get("UMAMI_ENTRY_CONVERSION") is None
    assert "demo_entry_conversion" in request.session
    assert DEMO_ENTRY_CONVERSION_NONCE in request.session


@override_settings(UMAMI_WEBSITE_ID=None, UMAMI_PUBLIC_WEBSITE_ID=None)
def test_no_ids_leaves_csp_strict():
    request = request_for(authenticated=True)
    response = HttpResponse("disabled", headers={"Content-Security-Policy": STRICT})
    output = DemoUmamiCSPRelaxMiddleware(lambda req: response)(request)
    assert output["Content-Security-Policy"] == STRICT


def test_public_selection_post_error_stays_untracked():
    request = request_for("/demo/", method="post")
    assert umami(request)["UMAMI_WEBSITE_ID"] is None
    response = HttpResponse("invalid", status=405, headers={"Content-Security-Policy": STRICT})
    output = DemoUmamiCSPRelaxMiddleware(lambda req: response)(request)
    assert output["Content-Security-Policy"] == STRICT


@pytest.mark.django_db
@pytest.mark.parametrize("route,status", [("core:config_doctype_detail", 403), ("core:client_detail", 404)])
def test_authenticated_errors_have_no_tracking_and_do_not_consume_entry(client, staff_user, route, status):
    client.force_login(staff_user)
    session = client.session
    session["demo_entry_conversion"] = {"szenario": "kontaktladen", "rolle": "staff"}
    session[DEMO_ENTRY_CONVERSION_NONCE] = uuid4().hex
    session.save()

    response = client.get(reverse(route, args=[uuid4()]))

    assert response.status_code == status
    assert b"data-demo-analytics" not in response.content
    assert b'id="umami-consent"' not in response.content
    assert "analytics.example.org" not in response.get("Content-Security-Policy", "")
    assert "demo_entry_conversion" in client.session


@pytest.mark.django_db
def test_authenticated_csrf_error_has_no_tracking(staff_user):
    client = Client(enforce_csrf_checks=True)
    client.force_login(staff_user)

    response = client.post(reverse("core:client_create"))

    assert response.status_code == 403
    assert b'id="umami-consent"' not in response.content
    assert "analytics.example.org" not in response.get("Content-Security-Policy", "")
