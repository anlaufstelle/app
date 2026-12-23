"""Custom AdminSite mit Rollen-Gate + Sudo-Mode-Pflicht (Refs #785).

Default-Django-AdminSite prueft nur ``is_staff``. Anlaufstelle erweitert:

- Rolle muss ``super_admin`` oder ``facility_admin`` sein
  (``lead``/``staff``/``assistant`` werden geblockt, auch wenn ``is_staff=True``).
- Sudo-Mode muss aktiv sein (Re-Auth-Schutz, Refs #683).

Modelle werden mit dem Singleton ``anlaufstelle_admin_site`` registriert
(``@admin.register(Model, site=anlaufstelle_admin_site)``). URL-Hookup in
``src/anlaufstelle/urls.py`` zeigt ``/admin-mgmt/`` auf diese Site.

Refs #958 — ``has_role_permission`` und ``scope_to_facility`` zentralisieren
die Rollen-/Facility-Logik, die vorher in den Mixins (``core/admin/mixins.py``)
dupliziert war. Die Mixins delegieren jetzt an diese Site-Methoden, damit es
nur eine Definition pro Regel gibt.
"""

from __future__ import annotations

from functools import wraps

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import Q, TextField
from django.db.models.functions import Cast
from django.shortcuts import redirect
from django.urls import URLPattern, URLResolver, reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_http_methods
from django_ratelimit import UNSAFE
from unfold.forms import AuthenticationForm as UnfoldAuthenticationForm
from unfold.sites import UnfoldAdminSite

from core.services.security import is_in_sudo
from core.services.security.sudo_mode import sudo_url
from core.utils.ratelimit import login_username_key, ratelimit

# Ratelimit key of the admin login (Refs #2020): the same function as the app
# login (``core.views.auth._login_username_key``), taken from ``core.utils``
# because this module loads early and must not depend on the view module.
_admin_login_username_key = login_username_key


class AdminLockoutAuthenticationForm(UnfoldAuthenticationForm):
    """Login form of the admin site with the account lockout check (Refs #2020).

    The app login checks the lockout in ``CustomLoginView.form_valid``
    (``views/auth.py``); before #2020 the admin login fell back to Django's
    stock authentication, so an account locked after 10 failed attempts still
    got in there with the correct password.

    ``confirm_login_allowed`` is the right hook for this rather than a view
    override: ``AuthenticationForm.clean()`` calls it exactly between
    ``authenticate()`` and ``auth_login()``, the same point in the flow as the
    check in ``form_valid``. No bound session exists yet, and the ``is_staff``
    check of the Django/Unfold base class stays in place via ``super()``.

    The effect mirrors ``CustomLoginView``: a locked account gets the answer
    of a wrong password, every failed attempt carries the fixed lockout hint,
    and the attempt is logged as ``LOGIN_FAILED`` with ``reason="locked"``
    without revoking offline key or sessions (Refs #3232). A lock with other
    consequences depending on the login form would be exactly the asymmetry
    this class closes.

    An account without the staff flag is refused before these checks. Its
    ``LOGIN_FAILED`` entry is no failed attempt, see ``IS_FAILED_ATTEMPT``
    in ``core.services.audit.filters`` (Refs #3330).
    """

    def clean(self):
        # Refs #3232: every failed attempt carries the same fixed lockout hint,
        # whatever the reason (field error, unknown name, wrong password, lock,
        # no admin access), so the hint itself reveals nothing about the
        # account. The password hash upgrade is held back until the login is
        # allowed, so a refused login changes nothing.
        from core.forms.login import record_stale_password_failure
        from core.models.user import deferred_password_rehash
        from core.services.security.login_lockout import lockout_hint

        hint = ValidationError(lockout_hint(), code="lockout_hint")
        try:
            with deferred_password_rehash():
                cleaned_data = super().clean()
        except ValidationError as error:
            if self.user_cache is not None:
                self.user_cache.discard_deferred_rehash()
            raise ValidationError([error, hint]) from error
        if self._errors:
            raise hint
        # A password changed after the check refuses the login like a wrong one.
        if self.user_cache is not None and not self.user_cache.apply_deferred_rehash():
            record_stale_password_failure(self.request, cleaned_data.get("username"))
            raise ValidationError([self.get_invalid_login_error(), hint])
        return cleaned_data

    def confirm_login_allowed(self, user):
        # Lazy: ``core.admin_site`` wird beim App-Start vor ``AppConfig.ready()``
        # importiert (die ModelAdmins registrieren sich an dieser Site).
        from core.models import AuditLog
        from core.services.audit import log_audit_event
        from core.services.audit.filters import NO_ADMIN_ACCESS
        from core.services.security import is_locked
        from core.signals.audit import get_client_ip

        try:
            super().confirm_login_allowed(user)
        except ValidationError:
            log_audit_event(
                self.request,
                AuditLog.Action.LOGIN_FAILED,
                user=user,
                facility=user.audit_facility,
                detail={
                    "message": "Login blockiert — kein Zugang zur Administration",
                    "username": user.username,
                    "reason": NO_ADMIN_ACCESS,
                },
                refused_login=True,
            )
            raise

        # N9 (Refs #1446): Lockout je Quell-IP — fremde Falschpassworter sperren
        # den Admin-Login des Opfers von dessen eigener IP nicht.
        ip_address = get_client_ip(self.request)
        if is_locked(user, ip_address=ip_address):
            log_audit_event(
                self.request,
                AuditLog.Action.LOGIN_FAILED,
                user=user,
                facility=user.audit_facility,
                detail={
                    "message": "Login blockiert durch Account-Lockout",
                    "username": user.username,
                    "reason": "locked",
                },
                refused_login=True,
            )
            raise self.get_invalid_login_error()

        self._confirm_facility_active(user, log_audit_event, AuditLog.Action.LOGIN_FAILED)

    def _confirm_facility_active(self, user, log_audit_event, login_failed_action):
        """Refs #2067: archivierte Einrichtung sperrt AUCH diesen Login.

        Bis hierher prueste nur ``CustomLoginView.form_valid`` das Flag. Ein
        ``facility_admin`` einer archivierten Einrichtung konnte sich unter
        ``/admin-mgmt/login/`` also authentifizieren und bekam eine Session;
        geblockt wurde erst der Folgerequest durch die Middleware. Fachzugriff
        entstand dadurch nicht, die geforderte Login-Verweigerung samt
        Protokollzeile fehlte auf dieser zweiten Login-Oberflaeche aber.

        Wirkung spiegelt ``CustomLoginView`` bewusst vollstaendig (Muster des
        Lockout-Zweigs darueber): dieselbe Meldung, dieselbe ``LOGIN_FAILED``-
        Zeile mit ``reason="facility_inactive"``, KEIN Credential-Widerruf —
        Archivieren ist ein organisatorischer Vorgang, kein
        Kompromittierungsverdacht. ``super_admin`` bleibt ausgenommen, weil die
        Rolle der Reaktivierungspfad ist (``FacilityAdmin`` ist super-only, L1/
        Refs #1375).

        Die Pruefung ist bewusst dupliziert statt aus ``core.views.auth``
        importiert — wie ``_admin_login_username_key`` oben: dieses Modul wird
        sehr frueh geladen und darf nicht am View-Modul haengen. Gegen
        Auseinanderlaufen sichert ein Paritaets-Test
        (``test_facility_lifecycle.py``), nicht die Konvention.
        """
        facility = getattr(user, "facility", None)
        if facility is None or facility.is_active or getattr(user, "is_super_admin", False):
            return

        log_audit_event(
            self.request,
            login_failed_action,
            user=user,
            facility=facility,
            detail={
                "message": "Login blockiert — Einrichtung archiviert",
                "username": user.username,
                "reason": "facility_inactive",
            },
            refused_login=True,
        )
        raise self.get_invalid_login_error()


class AnlaufstelleAdminSite(UnfoldAdminSite):
    """AdminSite mit Rollen-Gate (super_admin/facility_admin) + Sudo-Pflicht.

    Erbt von ``UnfoldAdminSite``, damit das Unfold-Theme (Search-Endpoint,
    each_context-Variablen, Login-Form) ohne Brueche funktioniert.
    """

    site_header = _("Anlaufstelle Verwaltung")
    site_title = "Anlaufstelle"
    index_title = _("Datenverwaltung")
    # Refs #2020: Lockout-Pruefung am Admin-Login. ``UnfoldAdminSite.__init__``
    # setzt seine eigene Form nur, wenn hier ``None`` steht — die Unfold-
    # Widget-Klassen erben wir ueber die Basisklasse.
    login_form = AdminLockoutAuthenticationForm

    # These endpoints expose only navigation, static assets or authentication status.
    # New site endpoints require an audit unless explicitly reviewed here.
    audit_exempt_site_routes = frozenset({"app_list", "login", "logout", "password_change_done", "jsi18n", None})

    def _audited_site_view(self, view, route_name):
        from core.admin.mixins import require_admin_read_audit

        @wraps(view)
        def audited(request, *args, **kwargs):
            require_admin_read_audit(request, target_type="AdminSite", admin_view=route_name)
            return view(request, *args, **kwargs)

        return self.admin_view(audited)

    def get_urls(self):
        """Protect data-capable site endpoints before they evaluate or render data."""
        routes = super().get_urls()
        for route in routes:
            if isinstance(route, URLPattern) and route.name not in self.audit_exempt_site_routes:
                route.callback = self._audited_site_view(route.callback, route.name)
        self._limit_registered_routes(routes)
        return routes

    def _limit_registered_routes(self, routes):
        """Limit each concrete admin entry, including ModelAdmin URLs (Refs #2529)."""
        for route in routes:
            if isinstance(route, URLResolver):
                self._limit_registered_routes(route.url_patterns)
            elif isinstance(route, URLPattern):
                if route.name == "logout":
                    route.callback = require_http_methods(["GET", "HEAD", "POST", "OPTIONS"])(route.callback)
                    continue
                if route.name == "login":
                    route.callback = ratelimit(
                        group="admin.login.username",
                        key=_admin_login_username_key,
                        rate="10/h",
                        method=UNSAFE,
                        block=True,
                    )(route.callback)
                route.callback = ratelimit(
                    group=f"admin.{route.name or 'fallback'}",
                    key="ip" if route.name == "login" else "user_or_ip",
                    rate="5/m" if route.name == "login" else "60/h",
                    method=UNSAFE,
                    block=True,
                )(route.callback)

    def password_change(self, request, extra_context=None):
        """Keep the Unfold form while using the audited credential lifecycle."""
        from unfold.forms import AdminOwnPasswordChangeForm

        from core.views.auth import CustomPasswordChangeView

        request.current_app = self.name
        return CustomPasswordChangeView.as_view(
            form_class=AdminOwnPasswordChangeForm,
            template_name=self.password_change_template or "registration/password_change_form.html",
            success_url=reverse(f"{self.name}:password_change_done", current_app=self.name),
            extra_context={**self.each_context(request), **(extra_context or {})},
        )(request)

    @staticmethod
    def _has_admin_role(user) -> bool:
        """Single source of truth: hat der User eine Admin-Rolle?"""
        if not user.is_authenticated:
            return False
        return user.is_super_admin or user.is_facility_admin

    def has_role_permission(self, request) -> bool:
        """Public API fuer ModelAdmin-Mixins.

        ModelAdmin-Klassen rufen ``self.admin_site.has_role_permission(request)``
        in ``has_view/add/change/delete_permission`` auf — so wird die Rollen-
        Logik nur an einer Stelle gepflegt.
        """
        return self._has_admin_role(request.user)

    def has_super_admin_permission(self, request) -> bool:
        """Public API fuer ModelAdmin-Mixins: nur super_admin (A2.3, Refs #1021).

        Fuer installationsweite Modelle oberhalb der Facility-Ebene (z.B.
        ``Organization``), die ein facility_admin nicht verwalten darf. Single
        Source of Truth analog ``has_role_permission``/``assignable_roles``.
        """
        user = request.user
        return user.is_authenticated and user.is_super_admin

    def scope_to_facility(self, queryset, request):
        """Public API fuer ModelAdmin.get_queryset() bei facility-gescopten Models.

        super_admin sieht alles, facility_admin sieht nur ``request.current_facility``.
        Konsistent mit ``FacilityScopedManager`` in den Models.
        """
        if request.user.is_super_admin:
            return queryset
        return queryset.filter(facility=request.current_facility)

    def assignable_roles(self, request):
        """Welche Rollen darf der eingeloggte Admin vergeben? (A2.1, Refs #1020).

        super_admin vergibt alle Rollen; facility_admin alles **ausser**
        super_admin — verhindert Privilege-Escalation auf die installationsweite
        super_admin-Rolle. Single Source of Truth fuer die Rollen-Hierarchie
        (analog ``scope_to_facility``); konsumiert von
        ``UserAdmin.formfield_for_choice_field('role')``.
        """
        from core.models import User

        if request.user.is_super_admin:
            return list(User.Role.choices)
        return [choice for choice in User.Role.choices if choice[0] != User.Role.SUPER_ADMIN]

    def get_log_entries(self, request):
        """Leave out entries on accounts the facility may not see (Refs #3330).

        Every entry stores the name its object had. "Recent actions" cuts the
        list to 20 entries afterwards, so visible ones move up. The login page
        asks as well, with nobody signed in.
        """
        from core.models import User
        from core.services.account_labels import visible_account_q

        entries = super().get_log_entries(request)
        if getattr(request.user, "is_super_admin", False):
            return entries
        visible = User.objects.filter(visible_account_q("", getattr(request, "current_facility", None)))
        on_account = Q(content_type__app_label=User._meta.app_label, content_type__model=User._meta.model_name)
        return entries.filter(~on_account | Q(object_id__in=visible.values(key=Cast("pk", TextField()))))

    def has_permission(self, request):
        """Zugriff nur fuer super_admin/facility_admin mit aktivem Sudo-Mode."""
        if not self._has_admin_role(request.user):
            return False
        if not getattr(settings, "SUDO_MODE_ENABLED", True):
            return True
        return is_in_sudo(request)

    @method_decorator(ratelimit(key="ip", rate="5/m", method="POST", block=True))
    @method_decorator(ratelimit(key=_admin_login_username_key, rate="10/h", method="POST", block=True))
    def login(self, request, extra_context=None):
        """Login-View: wenn User eingeloggt + Rolle OK, aber Sudo fehlt -> /sudo/.

        Refs #2020: Zwei-Ebenen-Ratelimit auf dem POST, identisch zum App-Login
        (``CustomLoginView``, Refs #598) — 5/m je IP gegen klassischen
        Brute-Force, 10/h je Username gegen verteilte Versuche von rotierenden
        IPs. Bis hierher delegierte diese Methode ungebremst an Djangos
        Stock-Login; die nachgelagerten Gates (sofort pflichtige MFA,
        Sudo-Mode) begrenzten den Schaden, aber Raten gegen dieses Formular war
        gratis, und die Fehlversuche fuellen dieselben ``LOGIN_FAILED``-Zeilen,
        aus denen Lockout und Breach-Detection ihre Signale ziehen.

        ``block=True`` wirft ``Ratelimited``; ``handler403``
        (``core/views/errors.py``) beantwortet das mit HTTP 429 (Refs #1354).
        Die Eimer sind von denen des App-Logins getrennt (django-ratelimit
        gruppiert je dekorierter Funktion) — jede der beiden Flaechen traegt
        ihre eigene Schranke, statt dass ein Angriff auf die eine die andere
        fuer legitime Anmeldungen zusperrt.

        Der ``method="POST"``-Filter haelt die Login-SEITE erreichbar: ein GET
        zaehlt nicht mit.
        """
        if (
            self._has_admin_role(request.user)
            and getattr(settings, "SUDO_MODE_ENABLED", True)
            and not is_in_sudo(request)
        ):
            # Refs #2328: ``next`` kodiert — der Pfad der Admin-Anmeldung
            # traegt selbst ein kodiertes ``next`` mit Query, das sonst beim
            # Sudo-Schritt zerfiele.
            return redirect(sudo_url(request.get_full_path()))
        return super().login(request, extra_context)


# Namespace "admin" — Unfold-Theme-Templates verwenden {% url 'admin:...' %},
# das nur mit diesem Namespace aufgeloest werden kann. Das ist OK, weil wir die
# Default-django.contrib.admin.site aus dem URLconf entfernen (kein Konflikt).
anlaufstelle_admin_site = AnlaufstelleAdminSite(name="admin")
