"""SudoMode-Service (Refs #683).

Re-Authentication-Fenster fuer sensible Aktionen (MFA-Disable, DSGVO-
Export, Pseudonym-Daten-Download). Schutz gegen Session-Hijack: ein
gestohlenes Session-Cookie reicht nicht — der Angreifer braucht
zusaetzlich das aktuelle Passwort, das in einem zeitlich begrenzten
Fenster (Default 15 Min) gegen Re-Auth-Eingabe geprueft wird.

Pattern: ``enter_sudo(request)`` setzt ``session['sudo_until']`` auf
``now + SUDO_MODE_TTL_SECONDS``. ``is_in_sudo(request)`` prueft den
Wert; ``clear_sudo(request)`` ist fuer Logout/Session-Invalidate.

Mixin ``RequireSudoModeMixin`` redirected zu ``/sudo/`` mit ``?next=``
wenn der User noch nicht oder nicht mehr in SudoMode ist.
"""

from __future__ import annotations

import time
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import redirect
from django.urls import Resolver404, get_script_prefix, resolve, reverse

from core.services.security.session_rotation import rotate_session_after_privilege_gain

SUDO_SESSION_KEY = "sudo_until"


def _ttl_seconds() -> int:
    return int(getattr(settings, "SUDO_MODE_TTL_SECONDS", 900))


def enter_sudo(request) -> None:
    """Markiert die Session als ``sudo`` fuer ``SUDO_MODE_TTL_SECONDS``.

    Aufrufer ist verantwortlich, vorher das Passwort + ggf. MFA zu
    pruefen — diese Funktion vertraut dem Caller und setzt nur den
    Timestamp.

    Refs #2034: Der Grant ist eine Rechteanhebung, also rotiert die
    Django-Session-ID zuerst; erst danach wird der Stempel geschrieben.
    Die Rotation sitzt bewusst hier und nicht in ``SudoModeView.post`` —
    sie gilt damit fuer JEDEN kuenftigen Aufrufer von ``enter_sudo``.
    """
    rotate_session_after_privilege_gain(request)
    request.session[SUDO_SESSION_KEY] = int(time.time()) + _ttl_seconds()


def is_in_sudo(request) -> bool:
    """True, wenn die aktuelle Session noch im SudoMode-Fenster ist."""
    until = request.session.get(SUDO_SESSION_KEY)
    if not isinstance(until, int):
        return False
    return time.time() < until


def clear_sudo(request) -> None:
    """Beendet SudoMode — z.B. bei Logout oder nach kritischer Aktion."""
    request.session.pop(SUDO_SESSION_KEY, None)


# --- SudoMode-Policy (Refs #683, #1252, #1253) ------------------------------
# Damit neue sensible Endpoints die Entscheidung nicht wieder vergessen,
# gilt: ``RequireSudoModeMixin`` (per-View, nach dem Login-/Rollen-Gate)
# GEHOERT AUF
#   * Auth-Schwaechung (MFA-Disable),
#   * Faktorwechsel (erneutes MFA-Setup bei bestehendem Faktor; bedingt ueber
#     ``sudo_redirect_if_required``, Refs #2328),
#   * Bulk-/Rohdaten-Exporte (Klienten-PII Art. 15/20, Cross-Facility-
#     Audit-Export inkl. IP-Adressen),
#   * destruktive installationsweite Toggles (Wartungsmodus, Konto-Unlock),
#   * schreibende Typ-/Feldkonfiguration und das Übernehmen eines Datenimports.
# NICHT AUF
#   * routinemaessige Fallarbeit,
#   * aggregierte/k-anon Daten (ADR-023, Statistik-/Sachbericht-Exporte),
#   * oeffentliche Vorlagen (DSGVO-Doku-Paket, #1252),
#   * Aktionen mit eigenem Step-up (altes Passwort, frischer OTP,
#     Vier-Augen-Loeschung #1053, sudo-gegatete Admin-Site).
# Jede ``sudo=True/False``-Zeile in ``src/tests/_authz_expectations.py`` ist
# die test-erzwungene Verankerung dieser Policy.
class RequireSudoModeMixin:
    """Require re-authentication after the login and role gates.

    Safe requests keep their full target. Unsafe requests return to a GET
    page so the user can submit the action again without replaying data.
    Override ``sudo_return_url`` or ``get_sudo_return_url`` for POST-only views.
    """

    sudo_return_url = None

    def get_sudo_return_url(self) -> str | None:
        """Declare the return page for a POST-only action."""
        return str(self.sudo_return_url) if self.sudo_return_url is not None else None

    def get_sudo_redirect_path(self, request: HttpRequest) -> str:
        return _sudo_return_path(request, self.get_sudo_return_url(), view=self)

    def dispatch(self, request, *args, **kwargs):
        # Setting-Toggle: kann pro Umgebung deaktiviert werden (z.B. in
        # ``settings/test.py`` auf False, damit bestehende RBAC-Tests ohne
        # Sudo-Session durchlaufen). Default True = aktiv in Prod/Dev.
        if not getattr(settings, "SUDO_MODE_ENABLED", True):
            return super().dispatch(request, *args, **kwargs)
        if not request.user.is_authenticated:
            return super().dispatch(request, *args, **kwargs)
        if is_in_sudo(request):
            return super().dispatch(request, *args, **kwargs)
        target = sudo_url(self.get_sudo_redirect_path(request))
        if request.headers.get("HX-Request") == "true":
            return HttpResponse(headers={"HX-Redirect": target})
        return redirect(target)


def _supports_get(view) -> bool:
    """Require both an allowed method and an actual GET handler."""
    return "get" in getattr(view, "http_method_names", ()) and callable(getattr(view, "get", None))


def _sudo_return_path(request: HttpRequest, fallback: str | None = None, *, view=None) -> str:
    """Use the action page, its declared GET return page, or the home page.

    Referers never select a return route. Unsafe request bodies are neither
    retained nor replayed (Refs #2640).
    """
    from core.views.utils import safe_redirect_path

    if request.method in {"GET", "HEAD", "OPTIONS", "TRACE"} or _supports_get(view):
        return request.get_full_path()

    target = safe_redirect_path(fallback)
    path = urlsplit(target).path
    prefix = get_script_prefix().rstrip("/")
    home = f"{prefix}/"
    # Reverse returns the installed URL. The resolver sees only PATH_INFO.
    if prefix and not path.startswith(home):
        return home
    try:
        target_view = resolve(path[len(prefix) :]).func
    except Resolver404:
        return home
    return target if _supports_get(getattr(target_view, "view_class", None)) else home


def sudo_redirect_if_required(request, *, sudo_return_url: str | None = None, view=None) -> HttpResponseRedirect | None:
    """Apply conditional sudo with the same return policy as the mixin.

    MFA setup requires sudo only when replacing an existing factor. The
    caller checks that condition; this helper checks the setting, login and
    current sudo window. Unsafe requests return to a local GET page.
    """
    if not is_sudo_required(request):
        return None
    return HttpResponseRedirect(sudo_url(_sudo_return_path(request, sudo_return_url, view=view)))


def is_sudo_required(request) -> bool:
    """True, wenn eine sudo-pflichtige Aktion jetzt erst den Sudo-Schritt braucht.

    Dieselbe Semantik wie ``RequireSudoModeMixin.dispatch``: bei abgeschaltetem
    Setting-Toggle, anonymer Anfrage oder laufendem Sudo-Fenster ``False``.
    Fuer Endpunkte, die statt einer Weiterleitung einen JSON-Fehler liefern
    (Passkey-Registrierung, Refs #2328), und fuer Seiten, die den Sudo-Schritt
    vorab als Link anbieten.
    """
    if not getattr(settings, "SUDO_MODE_ENABLED", True):
        return False
    if not request.user.is_authenticated:
        return False
    return not is_in_sudo(request)


def sudo_url(next_path: str) -> str:
    """URL der Sudo-Seite mit URL-kodiertem ``next``.

    Kodiert, damit ein Ziel mit mehreren Query-Parametern, ``#`` oder ``%``
    den Sudo-Schritt vollstaendig uebersteht. Ob das Ziel akzeptiert wird,
    entscheidet die Sudo-Seite (nur eigene Pfade).
    """
    return reverse("sudo_mode") + "?" + urlencode({"next": next_path})
