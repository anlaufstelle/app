"""SudoMode-View — Re-Auth-Form fuer sensible Aktionen (Refs #683)."""

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View

from core.models import AuditLog
from core.services.audit import log_audit_event
from core.services.security import enter_sudo, verify_totp_or_backup
from core.utils.ratelimit import ratelimit
from core.views.utils import safe_redirect_path


@method_decorator(ratelimit(key="user", rate="5/m", method="POST", block=True), name="post")
class SudoModeView(LoginRequiredMixin, View):
    """GET zeigt Form, POST prueft Passwort (+ ggf. 2. Faktor) + setzt SudoMode.

    Rate-Limit 5/min/User: schuetzt gegen Brute-Force des aktuellen
    Passworts ueber eine gestohlene Session.

    A3.2 (Refs #1024): Hat der User ein bestätigtes TOTP-Gerät, verlangt der
    Sudo-Mode zusätzlich einen frischen 2. Faktor (OTP oder Backup-Code) — ein
    über eine gestohlene Session erbeutetes Passwort allein schaltet sensible
    Aktionen dann nicht frei.

    N7 (Refs #1444): Die Passwortpruefung ist bewusst vom Login-Lockout
    entkoppelt — Sudo ist eine Re-Auth der bereits angemeldeten Session,
    kein Login, und Fehlversuche duerfen nicht in den Account-Lockout zaehlen.
    """

    template_name = "auth/sudo_mode.html"

    def _render_form(self, request, next_url, status=200, *, invalid_factor=None):
        return render(
            request,
            self.template_name,
            {
                "next": next_url,
                "needs_otp": request.user.has_confirmed_totp_device,
                "password_error": invalid_factor == "password",
                "otp_error": invalid_factor == "otp",
            },
            status=status,
        )

    @staticmethod
    def _second_factor_is_valid(request) -> bool:
        def audit_backup_use():
            log_audit_event(
                request,
                AuditLog.Action.BACKUP_CODES_USED,
                target_obj=request.user,
                detail={"flow": "sudo_mode"},
                facility=request.user.audit_facility,
            )

        # A backup code is used up only together with its audit entry (Refs #3365).
        with transaction.atomic():
            return verify_totp_or_backup(
                request.user, request.POST.get("otp_token", ""), on_backup_used=audit_backup_use
            )

    def get(self, request):
        return self._render_form(request, safe_redirect_path(request.GET.get("next")))

    def post(self, request):
        next_url = safe_redirect_path(request.POST.get("next"))
        password = request.POST.get("password", "")
        # Security N7 (Refs #1444): KEIN authenticate() — das feuert bei
        # Fehlversuch user_login_failed, der Receiver schreibt LOGIN_FAILED
        # und is_locked() zaehlt das in den LOGIN-Lockout (10/15min). Sudo
        # ist eine Re-Auth der bereits angemeldeten Session, kein Login:
        # Passwort direkt gegen request.user pruefen. is_active-Check
        # erhaelt die authenticate()-Semantik (ModelBackend lehnt inaktive
        # User ab) fuer mid-session deaktivierte Konten.
        if not request.user.is_active or not request.user.check_password(password):
            # S2 (Refs #1084): Fehlversuche auditieren — symmetrisch zu
            # LOGIN_FAILED/MFA_FAILED, sonst bleibt Brute-Force ueber eine
            # gestohlene Session im Audit-Trail unsichtbar.
            log_audit_event(
                request,
                AuditLog.Action.SUDO_MODE_FAILED,
                target_obj=request.user,
                detail={"factor": "password"},
                facility=request.user.audit_facility,
            )
            messages.error(request, _("Passwort ist nicht korrekt."), extra_tags="sudo-auth-error")
            return self._render_form(request, next_url, status=403, invalid_factor="password")

        # A3.2: bei aktivem TOTP zusätzlich einen frischen 2. Faktor verlangen.
        if request.user.has_confirmed_totp_device and not self._second_factor_is_valid(request):
            log_audit_event(
                request,
                AuditLog.Action.SUDO_MODE_FAILED,
                target_obj=request.user,
                detail={"factor": "otp"},
                facility=request.user.audit_facility,
            )
            messages.error(
                request,
                _("Der Bestätigungscode (2FA) ist nicht korrekt."),
                extra_tags="sudo-auth-error",
            )
            return self._render_form(request, next_url, status=403, invalid_factor="otp")

        enter_sudo(request)
        log_audit_event(
            request,
            AuditLog.Action.SUDO_MODE_ENTERED,
            target_obj=request.user,
            detail={"next": next_url},
            facility=request.user.audit_facility,
        )
        return redirect(next_url)
