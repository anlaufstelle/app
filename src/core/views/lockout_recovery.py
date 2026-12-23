"""Views fuer Lockout-Recovery (Refs #869).

Drei Pfade:
  - ``LockoutRecoveryRequestView`` (B2): Form fuer E-Mail-Eingabe, versendet
    Token-Mail; Anti-Enumeration via konstanter Response.
  - ``LockoutRecoverySentView``: statische Bestaetigungsseite.
  - ``LockoutRecoveryConfirmView``: Token-Validation + LOGIN_UNLOCK.
  - ``LockoutRecoveryBackupCodeView`` (C): Username + MFA-Backup-Code ->
    LOGIN_UNLOCK + BACKUP_CODES_USED.
"""

from __future__ import annotations

import logging
from functools import partial

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.mail import send_mail
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.loader import render_to_string
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_http_methods
from django.views.generic import FormView, TemplateView, View
from django_ratelimit import UNSAFE

from core.models import AuditLog, User
from core.services.audit import log_audit_event
from core.services.security import (
    build_recovery_token,
    is_locked,
    verify_backup_code,
    verify_recovery_token,
)
from core.services.security import unlock as unlock_user
from core.services.security.lockout_recovery import consume_recovery_token
from core.services.security.origin import build_external_url
from core.services.security.recovery_mail import (
    COOLDOWN_REASON,
    UNLOCK_FLOW,
    mail_decision,
    release_mail,
    unlock_mail_anchor,
)
from core.signals.audit import _set_session_vars, get_client_ip
from core.utils.formatting import same_email_address
from core.utils.ratelimit import ratelimit
from core.views.auth import _login_username_key
from core.views.mixins import anonymous_session_required

logger = logging.getLogger(__name__)


class _RecoveryEmailForm(forms.Form):
    email = forms.EmailField(
        label=_("E-Mail-Adresse"),
        widget=forms.EmailInput(
            attrs={
                "class": "block w-full rounded-md border border-subtle bg-canvas text-[14px] text-ink px-3 py-2.5",
                "autocomplete": "email",
                "required": "required",
            }
        ),
    )


def _recovery_recipients(email: str) -> list[User]:
    """Return the active accounts of ``email`` that get their own unlock link.

    An address may belong to several accounts. Each locked one gets a link
    for itself only, so no link ever unlocks a different account than the
    one that needs it. When none of them is locked, every account keeps its
    link as before, so the confirmation text stays true.
    """
    accounts = [
        account
        for account in User.objects.filter(email__iexact=email, is_active=True).order_by("pk")
        if same_email_address(email, account.email)
    ]
    locked = [account for account in accounts if _is_locked_in_own_context(account)]
    return locked or accounts


def _is_locked_in_own_context(account: User) -> bool:
    # The anonymous request starts without a facility context; the failed
    # logins of the account are only visible in its own one (Refs #2111).
    _set_session_vars(getattr(account, "facility", None), is_super_admin=False)
    return is_locked(account)


# Refs #2391: the request writes an audit row for the account of the entered
# address, possibly in another facility; a signed-in session gets a notice.
@method_decorator(ratelimit(key="ip", rate="5/m", method=UNSAFE, block=True), name="dispatch")
@method_decorator(anonymous_session_required, name="dispatch")
class LockoutRecoveryRequestView(FormView):
    """Form: E-Mail eingeben, Recovery-Token-Mail versenden (Anti-Enumeration)."""

    template_name = "auth/lockout_recovery_request.html"
    form_class = _RecoveryEmailForm
    success_url = reverse_lazy("core:lockout_recovery_sent")

    def post(self, request: HttpRequest, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        email = form.cleaned_data["email"]
        for user in _recovery_recipients(email):
            self._send_recovery_mail(user)
        # Anti-Enumeration: gleiche Response, egal ob die E-Mail existiert.
        return super().form_valid(form)

    def _send_recovery_mail(self, user) -> None:
        # The token anchors on the latest failed login of this account.
        _set_session_vars(getattr(user, "facility", None), is_super_admin=False)
        token = build_recovery_token(user)
        # Refs #3232: one unlock mail per account within the cooldown, counted
        # apart for links already spent when mailed (no failed login since the
        # last unlock), so such a link never holds back a working one. Only
        # the first suppressed request of a cooldown is audited, so repeated
        # requests cannot flood the audit log; the caller sees no difference.
        # An unlock during verification or delivery starts a separate cooldown.
        anchor = unlock_mail_anchor(user)
        link_works = verify_recovery_token(token) is not None
        send, audit_suppression = mail_decision(UNLOCK_FLOW, user, link_works=link_works, anchor=anchor)
        if not send:
            if audit_suppression:
                log_audit_event(
                    self.request,
                    AuditLog.Action.PASSWORD_RESET_REQUESTED,
                    user=user,
                    facility=user.audit_facility,
                    detail={"flow": "lockout_recovery_token", "reason": COOLDOWN_REASON},
                )
            return
        confirm_path = reverse_lazy("core:lockout_recovery_confirm", kwargs={"token": token})
        # Refs #1967: scheme and host come from EXTERNAL_ORIGIN, not from the
        # request -- the unlock link carries a token and must not point to a
        # host chosen by the caller.
        confirm_url = build_external_url(str(confirm_path))
        body = render_to_string(
            "auth/lockout_recovery_email.txt",
            {"user": user, "confirm_url": confirm_url},
        )
        subject = str(_("Konto entsperren — Anlaufstelle"))
        try:
            # The stored address, never the entered spelling: the link and the
            # account's name go only to the mailbox the account belongs to.
            sent = send_mail(
                subject,
                body,
                settings.DEFAULT_FROM_EMAIL,
                [user.email],
            )
        except Exception:
            logger.exception("Sending the recovery mail failed")
            sent = 0
        if not sent:
            release_mail(UNLOCK_FLOW, user, link_works=link_works, anchor=anchor)
        log_audit_event(
            self.request,
            AuditLog.Action.PASSWORD_RESET_REQUESTED,
            user=user,
            facility=user.audit_facility,
            detail={"flow": "lockout_recovery_token"},
        )


# Refs #2391: the confirmation belongs to the request above; a signed-in
# session gets the same notice there as on every other unlock page.
@method_decorator(anonymous_session_required, name="dispatch")
@method_decorator(require_http_methods(["GET", "HEAD", "OPTIONS"]), name="dispatch")
class LockoutRecoverySentView(TemplateView):
    template_name = "auth/lockout_recovery_sent.html"


# Refs #2391: a valid token switches the database context to the account of
# the link (already on GET); a signed-in session gets a notice instead.
@method_decorator(
    ratelimit(
        key="ip",
        rate="10/m",
        method=UNSAFE,
        block=True,
        group="core.views.lockout_recovery.LockoutRecoveryConfirmView.post",
    ),
    name="dispatch",
)
@method_decorator(anonymous_session_required, name="dispatch")
class LockoutRecoveryConfirmView(View):
    """Token-Klick: GET zeigt eine Bestaetigungsseite, POST entsperrt (Refs #1273).

    Die Entsperrung ist zustandsaendernd und erfolgt ausschliesslich per
    **POST** (CSRF-geschuetzt). Der per E-Mail versendete GET-Link landet auf
    einer kleinen Bestaetigungsseite, deren Button den POST ausloest — so kann
    weder ein Mail-Prefetch noch ein Crawler die Entsperrung ungewollt
    triggern. Der Token ist zudem einmalig nutzbar (siehe
    :func:`verify_recovery_token`): ein Replay im 30-Min-Fenster wird
    abgewiesen.
    """

    @method_decorator(ratelimit(key="ip", rate="10/m", method="GET", block=True))
    def get(self, request: HttpRequest, token: str, *args, **kwargs) -> HttpResponse:
        if verify_recovery_token(token) is None:
            return self._invalid(request)
        return HttpResponse(
            render_to_string("auth/lockout_recovery_confirm.html", {"token": token}, request=request),
        )

    def post(self, request: HttpRequest, token: str, *args, **kwargs) -> HttpResponse:
        user = consume_recovery_token(token, ip_address=get_client_ip(request))
        if user is None:
            return self._invalid(request)
        messages.success(request, _("Konto entsperrt. Sie können sich jetzt anmelden."))
        return HttpResponseRedirect("/login/?recovered=1")

    @staticmethod
    def _invalid(request: HttpRequest) -> HttpResponse:
        return HttpResponse(
            render_to_string("auth/lockout_recovery_invalid.html", {}, request=request),
            status=400,
        )


class _BackupCodeForm(forms.Form):
    username = forms.CharField(
        label=_("Benutzername"),
        max_length=150,
        widget=forms.TextInput(
            attrs={
                "class": "block w-full rounded-md border border-subtle bg-canvas text-[14px] text-ink px-3 py-2.5",
                "autocomplete": "username",
                "required": "required",
            }
        ),
    )
    backup_code = forms.CharField(
        label=_("Backup-Code"),
        max_length=64,
        widget=forms.TextInput(
            attrs={
                "class": "block w-full rounded-md border border-subtle bg-canvas text-[14px] text-ink px-3 py-2.5",
                "autocomplete": "one-time-code",
                "autocapitalize": "none",
                "spellcheck": "false",
                "required": "required",
            }
        ),
    )


class _NeverLockedError(Exception):
    """``unlock`` has nothing to do for this account; undoes the use of its backup code."""


# Refs #2391: a valid code switches the database context to the account it
# belongs to; a signed-in session gets a notice instead.
@method_decorator(ratelimit(key="ip", rate="5/m", method=UNSAFE, block=True), name="dispatch")
@method_decorator(ratelimit(key=_login_username_key, rate="10/h", method=UNSAFE, block=True), name="dispatch")
@method_decorator(anonymous_session_required, name="dispatch")
class LockoutRecoveryBackupCodeView(FormView):
    """User + MFA-Backup-Code -> LOGIN_UNLOCK + BACKUP_CODES_USED (Refs #869, Var. C).

    An account that is never locked keeps its code and gets neither entry (Refs #3365).
    """

    template_name = "auth/lockout_recovery_backup_code.html"
    form_class = _BackupCodeForm

    def post(self, request: HttpRequest, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        username = form.cleaned_data["username"]
        code = form.cleaned_data["backup_code"]
        user = User.objects.filter(username=username, is_active=True).first()
        if user is not None and self._code_is_right(user, code):
            return HttpResponseRedirect("/login/?recovered=1")

        # Anti-Enumeration: gleicher Fehler, egal ob User existiert oder Code falsch ist.
        form.add_error(None, _("Code ungültig oder Konto nicht gefunden."))
        return self.form_invalid(form)

    def _code_is_right(self, user: User, code: str) -> bool:
        """Check the code; it is used up only together with the unlock and both entries (Refs #3365)."""
        try:
            return verify_backup_code(
                user, code, throttle_failures=False, require_confirmed_factor=True, on_used=partial(self._unlock, user)
            )
        except _NeverLockedError:
            # The code is right and stays valid. The answer is the usual one,
            # so it does not tell which accounts are never locked.
            return True

    def _unlock(self, user: User) -> None:
        _set_session_vars(getattr(user, "facility", None), is_super_admin=False)
        entry = unlock_user(
            user,
            unlocked_by=None,
            ip_address=get_client_ip(self.request),
            trigger="backup_code",
        )
        if entry is None:
            raise _NeverLockedError
        log_audit_event(
            self.request,
            AuditLog.Action.BACKUP_CODES_USED,
            user=user,
            facility=user.audit_facility,
            detail={"flow": "lockout_recovery"},
        )
