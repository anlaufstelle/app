"""Middleware: TOTP-2FA-Enforcement nach erfolgreichem Login.

Logik analog zu ForcePasswordChangeMiddleware. Zwei Fälle:

1. User ist authentifiziert, MFA ist aktiv (``is_mfa_enforced``), und es
   existiert noch kein bestätigter zweiter Faktor (TOTP oder Passkey) →
   Redirect zu ``/mfa/setup/``.
2. User hat einen bestätigten zweiten Faktor, aber die aktuelle Session ist
   noch nicht als 2FA-verifiziert markiert → Redirect zu ``/mfa/verify/``.

Die Session-Flag ``mfa_verified`` wird gesetzt, wenn der Nutzer
erfolgreich einen OTP eingibt. Sie lebt so lange wie die Session —
bei Logout oder Session-Expiry ist die 2FA-Verifikation neu nötig.

The decision itself is the shared policy in
:mod:`core.services.security.mfa_policy` (Refs #2568); this middleware turns
its step into a redirect and starts a missing grace period.
"""

from dataclasses import replace
from datetime import timedelta
from urllib.parse import urlencode

from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone

from core.constants import MFA_SETUP_GRACE_DAYS
from core.services.security.mfa_policy import MFAStep, decide_mfa_step, read_mfa_state

# Pfade, die auch bei offenem MFA-Setup/Verify erreichbar sein müssen —
# sonst gerät der Nutzer in eine Redirect-Schleife.
EXEMPT_URLS = [
    "/login/",
    "/logout/",
    "/password-change/",
    "/password-reset/",
    # Invite and unlock links are handled by their own guard: a signed-in
    # session gets a notice with the sign-out form there, also while its second
    # factor is pending, instead of a redirect to /mfa/verify/ (Refs #2391).
    # Anonymous sessions never reach the redirect below anyway.
    "/invite/",
    "/account/recovery/",
    "/static/",
    "/mfa/",
    # Passkey-Ceremony-Endpoints (ADR-032, Refs #1492): die WebAuthn-Assertion
    # muss VOR gesetztem ``mfa_verified`` erreichbar sein (analog ``/mfa/``),
    # sonst wuerde die Verify-Seite den Assertion-Fetch auf sich selbst umleiten.
    "/webauthn/",
    "/i18n/",
    "/health/",
    "/sw.js",
    "/manifest.json",
    # Post-Login Salt-Fetch für client-seitige Offline-Crypto (Refs #573/#588).
    # Der Endpoint liefert nur den User-spezifischen Salt (kein MFA-Gate nötig);
    # wenn er auf /mfa/verify/ umgeleitet würde, scheitert der auth-bootstrap
    # am HTML-Response und fällt auf native form.submit mit rotiertem CSRF
    # zurück — Ergebnis ist eine CSRF-Fehlerseite statt des MFA-Prompts.
    "/auth/offline-key-salt/",
]

# Route names, reversed per request so the targets carry a ``SCRIPT_NAME``
# prefix (Refs #2036).
_REDIRECT_ROUTES = {MFAStep.SETUP: "mfa_setup", MFAStep.VERIFY: "mfa_verify"}


class MFAEnforcementMiddleware:
    """Redirects to MFA setup or verify as long as the session lacks 2FA."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            # Exemptions compare the routed path (``path_info``), so they also
            # hold below a ``SCRIPT_NAME`` prefix; the redirect targets are
            # reversed for the same reason (Refs #2036).
            if request.path_info.startswith("/password-change/"):
                # Exempt for setup only: with a confirmed factor the password
                # alone must not be enough to set a new one (Refs #3029).
                # Read-only: this page must not start a grace period.
                step = decide_mfa_step(read_mfa_state(user, request.session), now=timezone.now())
                step = step if step is MFAStep.VERIFY else None
            elif any(request.path_info.startswith(url) for url in EXEMPT_URLS):
                step = None
            else:
                step = self._required_step(request, user)
            if step is not None:
                redirect_url = reverse(_REDIRECT_ROUTES[step])
                target = request.get_full_path()
                # ``next`` only for GET targets worth preserving. No separate
                # ``/mfa/`` exception is needed (Refs #2237): ``EXEMPT_URLS``
                # contains ``/mfa/``. Only the home address ``/`` (also the
                # PWA start URL) stays without ``next``: it is the default
                # ``resolve_post_login_url`` uses after the second factor
                # (Refs #2991). The second address ``/start/`` keeps its ``next``.
                if step is MFAStep.VERIFY and request.method == "GET" and target != reverse("core:home"):
                    redirect_url = f"{redirect_url}?{urlencode({'next': target})}"
                return redirect(redirect_url)
        return self.get_response(request)

    @staticmethod
    def _required_step(request, user):
        """Return the MFA step *user* still has to take, or ``None`` for access.

        The decision is the shared policy (Refs #2568). The one write of this
        path happens here and nowhere in the policy: a grace-enforced account
        without a deadline gets its grace period started now (Refs #689), and
        the decision then runs on the stamped value.
        """
        now = timezone.now()
        state = read_mfa_state(user, request.session)
        if state.grace_period_missing:
            state = replace(state, setup_deadline=_start_grace_period(user, now))
        step = decide_mfa_step(state, now=now)
        return step if step in _REDIRECT_ROUTES else None


def _start_grace_period(user, now):
    """Stamp the MFA setup deadline of *user* (first enforcement contact)."""
    from core.models import User

    deadline = now + timedelta(days=MFA_SETUP_GRACE_DAYS)
    # ``user`` is wrapped in a SimpleLazyObject on the request, hence the
    # concrete model instead of ``type(user)``.
    User.objects.filter(pk=user.pk).update(mfa_setup_deadline=deadline)
    # Visible to the rest of this request (e.g. the setup reminder context).
    user.mfa_setup_deadline = deadline
    return deadline
