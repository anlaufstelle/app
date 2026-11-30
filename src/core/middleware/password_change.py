"""Middleware: Forces password change when must_change_password is set."""

from django.shortcuts import redirect
from django.utils import timezone

from core.services.security.mfa_policy import MFAStep, decide_mfa_step, read_mfa_state

EXEMPT_URLS = [
    "/login/",
    "/logout/",
    "/password-change/",
    "/password-reset/",
    # Invite and unlock links are handled by their own guard: a signed-in
    # session gets a notice with the sign-out form there, also while it still
    # has to change its password, instead of a redirect to /password-change/
    # (Refs #2391). Anonymous sessions never reach the redirect below anyway.
    "/invite/",
    "/account/recovery/",
    "/static/",
    # Refs #2025: der Offline-Login-Bootstrap holt den Schluessel-Salt direkt
    # nach dem Login per fetch(). Wuerde der Aufruf auf /password-change/
    # umgeleitet, bekaeme das Skript HTML statt JSON, fiele auf einen nativen
    # Re-Submit mit dem beim Login rotierten CSRF-Token zurueck und der erste
    # Login eines Kontos mit Zwangswechsel endete auf der 403-Seite. Dieselbe
    # Ausnahme nimmt die MFA-Middleware (Refs #573/#588).
    "/auth/offline-key-salt/",
]

# Refs #3029: an account with a confirmed second factor has to verify it before
# it may change the password, so that ceremony stays reachable until then.
VERIFY_CEREMONY_URLS = ("/mfa/verify/", "/webauthn/authentication/", "/webauthn/jsi18n/")


class ForcePasswordChangeMiddleware:
    """Redirects to password change when the user must change their password."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            hasattr(request, "user")
            and request.user.is_authenticated
            and request.user.must_change_password
            # Routed path (``path_info``), so the exemptions also hold below a
            # ``SCRIPT_NAME`` prefix instead of redirecting to themselves (Refs #2036).
            and not any(request.path_info.startswith(url) for url in EXEMPT_URLS)
            and not self._verifies_second_factor(request)
        ):
            return redirect("password_change")
        return self.get_response(request)

    @staticmethod
    def _verifies_second_factor(request):
        if not request.path_info.startswith(VERIFY_CEREMONY_URLS):
            return False
        step = decide_mfa_step(read_mfa_state(request.user, request.session), now=timezone.now())
        return step is MFAStep.VERIFY
