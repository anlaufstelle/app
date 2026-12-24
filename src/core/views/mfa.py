"""TOTP-Zweifaktor-Authentifizierung.

Implementiert drei Views:

* ``MFASetupView`` — QR-Code + Testcode → bestätigtes ``TOTPDevice``.
* ``MFAVerifyView`` — OTP-Eingabe direkt nach Login, markiert die Session
  als ``mfa_verified``.
* ``MFASettingsView`` — Status im Account-Bereich, Button zum
  Deaktivieren (solange nicht facility-weit erzwungen).

Die Views sind bewusst schlank und nutzen den ``django-otp``-Standard;
wir rendern den QR-Code selbst als PNG über die ``qrcode``-Lib, weil die
Standard-Admin-Integration von django-otp nicht in unseren Tailwind-Stack
passt.
"""

from __future__ import annotations

import base64
import io
import json
import logging
from functools import partial
from urllib.parse import urlsplit

import qrcode
from django.conf import settings as django_settings
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.core.mail import mailers, send_mail
from django.db import transaction
from django.shortcuts import redirect
from django.urls import reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.decorators.http import require_http_methods
from django.views.generic import TemplateView
from django_otp import login as otp_login
from django_ratelimit import UNSAFE

from core.constants import RATELIMIT_MUTATION

# Alle TOTP-Zugriffe laufen ueber das Proxy-Modell, das ``key`` at rest
# Fernet-verschluesselt (Refs #1362, ADR-031). Der Alias haelt den restlichen
# View-Code unveraendert; Verify/QR/Provisioning ver-/entschluesseln transparent.
from core.models import AuditLog
from core.models import EncryptedTOTPDevice as TOTPDevice
from core.services.audit import log_audit_event
from core.services.security import (
    BACKUP_CODES_COUNT,
    RequireSudoModeMixin,
    current_totp_device,
    generate_backup_codes,
    remaining_backup_codes,
    verify_backup_code,
    verify_totp_or_backup,
)
from core.services.security.mfa import (
    backup_notification_address,
    confirm_totp_setup,
    disable_mfa,
    draw_backup_codes,
    has_backup_recovery_proof,
    issue_backup_recovery_proof,
    mfa_change_transaction,
    remove_passkey,
)
from core.services.security.mfa_session import mfa_completion_session
from core.services.security.session_rotation import rotate_session_after_privilege_gain
from core.services.security.sudo_mode import is_sudo_required, sudo_redirect_if_required, sudo_url
from core.signals.audit import get_client_ip
from core.utils.ratelimit import ratelimit
from core.views.auth import resolve_post_login_url
from core.views.utils import object_back_link, safe_redirect_path

logger = logging.getLogger(__name__)

# Session-Key, unter dem die frisch generierten Backup-Codes fuer den
# Anzeige-/Quittungs-Zwischenschritt liegen.
_SESSION_BACKUP_CODES_KEY = "mfa_backup_codes"
# Session-Key mit dem Primaerschluessel des Geraets, fuer das der laufende
# Einrichtungsvorgang autorisiert wurde (Refs #2287). Der Setup-Abschluss
# bestaetigt ausschliesslich dieses Geraet — nicht "irgendein" unbestaetigtes.
_SESSION_SETUP_DEVICE_KEY = "mfa_setup_device_pk"
# Session key with the primary key of the unconfirmed device whose secret this
# session was shown. A pending secret belongs to exactly one session; another
# session of the same account gets a fresh one.
_SESSION_PENDING_DEVICE_KEY = "mfa_pending_device_pk"
# Set while the displayed codes are not valid yet: a device change stores them
# only with its acknowledgement (Refs #3365). Without the marker the displayed
# codes are already stored, by a first setup, a renewal, or a ceremony started
# before this marker existed.
_SESSION_CODES_NOT_STORED_KEY = "mfa_backup_codes_not_stored"
# Everything a setup or a device change keeps in the session.
_CEREMONY_KEYS = (
    "mfa_setup_pending",
    _SESSION_CODES_NOT_STORED_KEY,
    _SESSION_SETUP_DEVICE_KEY,
    _SESSION_PENDING_DEVICE_KEY,
    _SESSION_BACKUP_CODES_KEY,
)

# Message tags that carry the rejected input of the renewal form across the
# redirect to the settings page (Refs #3365).
_REGENERATION_ERROR_TAGS = {"password": "mfa-password-error", "token": "mfa-token-error"}

_FACTOR_NOT_CHANGED = _(
    "Der zweite Faktor wurde nicht geändert. Bitte versuche es erneut oder wende dich an die Administration."
)


def _audit_backup_use(request, user) -> int:
    remaining = remaining_backup_codes(user)
    log_audit_event(
        request,
        AuditLog.Action.BACKUP_CODES_USED,
        target_obj=user,
        detail={"remaining": remaining},
        facility=user.audit_facility,
    )
    return remaining


def _send_regeneration_notice(address):
    try:
        mailer = "mfa_backup_regeneration" if "mfa_backup_regeneration" in mailers else "default"
        send_mail(
            str(_("Deine Backup-Codes wurden erneuert")),
            str(
                _(
                    "Die Backup-Codes für dein Anlaufstelle-Konto wurden erneuert. "
                    "Wenn du das nicht selbst warst, wende dich an die Administration."
                )
            ),
            None,
            [address],
            using=mailer,
        )
    except Exception:  # noqa: BLE001 -- transport errors can include the recipient address
        logger.error("The MFA backup code regeneration notification could not be sent.")


def _store_session_backup_codes(request, codes: list[str]) -> None:
    """L2 (Refs #1375): Backup-Codes NICHT im Klartext in der Session ablegen.

    Der Django-Default-Session-Store ist die DB; frueher lagen die frisch
    generierten Klartext-Codes bis zur Quittung transient im DB-Session-Row
    (Leak-Aequivalenz zu DB-Read). Sie werden jetzt — analog zu den TOTP-Keys
    at rest (ADR-031) — Fernet-verschluesselt abgelegt (JSON-serialisierbarer
    Marker-Dict) und beim Lesen entschluesselt. Anzeige-/Quittungs-Flow bleibt
    unveraendert.
    """
    from core.services.file_vault import encrypt_field

    request.session[_SESSION_BACKUP_CODES_KEY] = encrypt_field(json.dumps(codes))


def _read_session_backup_codes(request) -> list[str] | None:
    """Liest die (verschluesselten) Backup-Codes aus der Session zurueck.

    ``None`` wenn keine vorhanden oder nicht entschluesselbar. Ein bereits als
    Liste vorliegender Wert (in-flight-Session aus der Zeit vor der
    Verschluesselung) wird tolerant weitergereicht.
    """
    raw = request.session.get(_SESSION_BACKUP_CODES_KEY)
    if not raw:
        return None
    if isinstance(raw, list):  # Legacy/in-flight (vor L2-Verschluesselung).
        return raw
    from core.services.file_vault import decrypt_field

    try:
        return json.loads(decrypt_field(raw))
    except Exception:
        logger.warning("Backup-Codes konnten nicht aus der Session entschluesselt werden")
        return None


def _totp_png_data_url(device: TOTPDevice) -> str:
    """Render the TOTP device's provisioning URI as a base64-encoded PNG data URL."""
    img = qrcode.make(device.config_url)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _get_unconfirmed_device(request) -> TOTPDevice:
    """Return the pending TOTP device bound to this session, creating one if needed.

    Reloading in the same session keeps the secret, so a code already scanned
    stays valid. An unconfirmed device that does not belong to this session is
    discarded and replaced: its secret may have been shown elsewhere and must
    never be activated from here. Confirmed devices are left untouched.
    """
    user = request.user
    device_pk = request.session.get(_SESSION_PENDING_DEVICE_KEY)
    if device_pk is not None:
        device = TOTPDevice.objects.filter(user=user, pk=device_pk, confirmed=False).first()
        if device is not None:
            return device
    TOTPDevice.objects.filter(user=user, confirmed=False).delete()
    device = TOTPDevice.objects.create(
        user=user,
        name=django_settings.OTP_TOTP_ISSUER,
        confirmed=False,
    )
    request.session[_SESSION_PENDING_DEVICE_KEY] = device.pk
    return device


@method_decorator(
    ratelimit(key="user", rate="10/m", method=UNSAFE, block=True, group="core.views.mfa.MFASetupView.post"),
    name="dispatch",
)
class MFASetupView(LoginRequiredMixin, TemplateView):
    """Initial TOTP-Setup: QR-Code anzeigen und ersten Code bestätigen."""

    template_name = "auth/mfa_setup.html"

    def dispatch(self, request, *args, **kwargs):
        """Refs #2287: Berechtigung fuer ALLE HTTP-Methoden gemeinsam pruefen.

        Bisher gatete nur ``get`` den erneuten Einstieg. ``post`` baute den
        Einrichtungskontext auch dann wieder auf, wenn laengst ein bestaetigter
        zweiter Faktor existierte — eine bloss passwortauthentifizierte Sitzung
        konnte damit ein zusaetzliches Geraet aktivieren, den bestehenden
        Backup-Code-Satz ersetzen und sich ueber den Setup-Abschluss selbst auf
        ``mfa_verified`` heben. Die MFA-Enforcement-Middleware greift hier
        nicht: ``/mfa/`` steht in ihren ``EXEMPT_URLS``, damit die Zeremonie
        erreichbar bleibt.

        Ein erneutes Setup bei bestehendem Faktor ist ein **Faktorwechsel** und
        verlangt deshalb eine MFA-verifizierte Sitzung. Bestandsfaktor ist TOTP
        ODER Passkey (ADR-032, Refs #1492). Die Ablehnung folgt dem Muster von
        ``MFASettingsView.dispatch`` (Refs #1590) bzw.
        rule 1 in ``services/security/mfa_policy.py`` — Weiterleitung nach
        ``/mfa/verify/`` VOR dem Kontextaufbau, fuer GET und POST gleich. Ohne
        bestaetigten Faktor bleibt das Erstsetup unveraendert erreichbar.

        Refs #2328: Replacing an existing factor also requires sudo, matching
        the protection on MFA deactivation and passkey removal. The check is
        conditional so initial setup remains exempt. It runs for every method
        after MFA verification, before any setup state is built.

        Safe requests keep their full return path. Unsafe requests return to
        the setup or device-change page so the user can submit the
        action again without replaying form data (Refs #2640).
        """
        if (
            request.user.is_authenticated
            and request.user.has_confirmed_mfa_device
            and not request.session.get("mfa_verified")
        ):
            return redirect("mfa_verify")
        if request.user.is_authenticated and request.user.has_confirmed_mfa_device:
            sudo_redirect = sudo_redirect_if_required(request, view=self)
            if sudo_redirect is not None:
                return sudo_redirect
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        # Bewusst ein ANDERES Praedikat als im Gate oben: ``dispatch`` ist die
        # Sicherheitsschranke und fragt nach IRGENDEINEM bestaetigten Faktor
        # (``has_confirmed_mfa_device``); diese Zeile ist nur die Komfort-Weiche
        # auf die Einstellungsseite und fragt nach dem TOTP-Geraet, das die
        # Seite dort tatsaechlich anzeigt. Wer hier auf
        # ``has_confirmed_mfa_device`` wechselt, schickt Passkey-Konten ohne
        # TOTP in die Einstellungen statt ins faellige Erstsetup — Passkeys
        # existieren nur NEBEN TOTP (ADR-032, ``check_can_register``).
        if request.user.has_confirmed_totp_device:
            return redirect("mfa_settings")
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        device = _get_unconfirmed_device(self.request)
        context["qr_data_url"] = _totp_png_data_url(device)
        # Authenticator-Apps (FreeOTP+, Google Authenticator, …) erwarten Base32 (RFC 6238/3548).
        context["secret"] = base64.b32encode(device.bin_key).decode("ascii").rstrip("=")
        context["issuer"] = django_settings.OTP_TOTP_ISSUER
        return context

    def post(self, request, *args, **kwargs):
        token = (request.POST.get("token") or "").strip().replace(" ", "")
        device = _get_unconfirmed_device(request)
        if token and device.verify_token(token):
            # 2FA wird hier bewusst NOCH NICHT scharf geschaltet (Refs #1118):
            # Das ``TOTPDevice`` bleibt unbestätigt, bis der Nutzer auf der
            # Backup-Code-Seite die Sicherung der Codes quittiert. Verlässt er
            # den Flow vorher, bleibt der Setup-Status eindeutig unvollständig —
            # ``has_confirmed_totp_device`` ist dann weiterhin False und die
            # Middleware führt beim nächsten Aufruf zurück ins Setup.
            #
            # Refs #2034 (Ort 8): Der TOTP-Nachweis ist bereits erbracht, gleich
            # landen frische Klartext-Codes in der Sitzung — vorher rotieren,
            # damit ein vor dem Setup entwendetes Cookie sie nicht ueber
            # ``/mfa/backup-codes/`` mitliest.
            rotate_session_after_privilege_gain(request)
            if request.user.has_confirmed_mfa_device:
                # Refs #3365: the previous device and its codes stay valid
                # until the acknowledgement replaces both.
                codes = draw_backup_codes()
                request.session[_SESSION_CODES_NOT_STORED_KEY] = True
            else:
                codes = generate_backup_codes(request.user)
                request.session.pop(_SESSION_CODES_NOT_STORED_KEY, None)
                log_audit_event(
                    request,
                    AuditLog.Action.BACKUP_CODES_GENERATED,
                    target_obj=request.user,
                    detail={"count": len(codes)},
                    facility=request.user.audit_facility,
                )
            _store_session_backup_codes(request, codes)
            request.session["mfa_setup_pending"] = True
            # Refs #2287: Der Abschluss wird an genau dieses Geraet gebunden.
            request.session[_SESSION_SETUP_DEVICE_KEY] = device.pk
            messages.info(
                request,
                _("Fast geschafft: Sichere die Backup-Codes und bestätige unten, um die Einrichtung abzuschließen."),
            )
            return redirect("mfa_backup_codes")
        messages.error(
            request,
            _("Der Code ist ungültig. Bitte erneut versuchen."),
            extra_tags="mfa-token-error",
        )
        return self.render_to_response(self.get_context_data(token_error=True))


class MFADeviceChangeView(MFASetupView):
    """Reuse setup's MFA and sudo gates for an explicit TOTP replacement."""

    def get(self, request, *args, **kwargs):
        # Unlike initial setup, replacement must display a new device's QR code.
        return TemplateView.get(self, request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["device_change"] = True
        context["back_link"] = object_back_link("mfa_settings", _("2FA-Einstellungen"))
        return context


class MFAVerifyView(LoginRequiredMixin, TemplateView):
    """OTP-Prompt direkt nach Login, markiert Session als verifiziert."""

    template_name = "auth/mfa_login.html"

    @staticmethod
    def _success_redirect(request):
        raw_redirect_to = request.POST.get("next") or request.GET.get("next")
        redirect_to = raw_redirect_to
        if (
            raw_redirect_to
            and raw_redirect_to.startswith("/")
            and safe_redirect_path(raw_redirect_to) != raw_redirect_to
        ):
            redirect_to = None
        # Kein Ziel auf diese Seite selbst (Refs #2237): eine verifizierte
        # Sitzung wird hier sofort weitergeleitet, ein solches ``next`` kostete
        # also nur einen zusaetzlichen Redirect-Hop — und liesse sich
        # verschachtelt zu einer Kette stapeln. Der Rollen-Default uebernimmt.
        eigener_pfad = reverse("mfa_verify").rstrip("/")
        try:
            ist_eigenes_ziel = redirect_to and urlsplit(redirect_to).path.rstrip("/") == eigener_pfad
        except ValueError:
            redirect_to = None
        else:
            if ist_eigenes_ziel:
                redirect_to = None
        target = resolve_post_login_url(request, redirect_to)
        if url_has_allowed_host_and_scheme(
            target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return redirect(target)
        return redirect(resolve_post_login_url(request, None))

    def get(self, request, *args, **kwargs):
        if request.session.get("mfa_verified"):
            return self._success_redirect(request)
        # Passkey ODER TOTP genuegt als bestaetigter zweiter Faktor (ADR-032).
        if not request.user.has_confirmed_mfa_device:
            return redirect("mfa_setup")
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        # Methoden-Chooser (ADR-032, Refs #1492): sind mehrere Methoden vorhanden,
        # zeigt das Template eine Auswahl (kein fester Vorrang). Ist nur eine
        # Methode bestaetigt, rendert direkt deren Formular.
        context["has_totp"] = user.has_confirmed_totp_device
        context["has_webauthn"] = user.has_confirmed_webauthn_device
        return context

    @method_decorator(ratelimit(key="user", rate="5/m", method="POST", block=True))
    def post(self, request, *args, **kwargs):
        token = (request.POST.get("token") or "").strip().replace(" ", "")
        mode = "backup" if request.POST.get("mode") == "backup" else "totp"
        # Refs #2328: das geltende Geraet (nach einem Faktorwechsel das neue).
        device = current_totp_device(request.user)
        if device is None:
            return redirect("mfa_setup")

        if mode == "backup":
            # Backup codes are case-sensitive; weak legacy formats are rejected.
            with mfa_change_transaction(request.user, require_current_session=True) as locked:
                # The confirmed authenticator was looked up above; removing it revokes this session.
                used = verify_backup_code(locked, token, require_confirmed_factor=False)
                remaining = _audit_backup_use(request, locked) if used else None
            if remaining is not None:
                # Refs #2034: erst rotieren, dann anheben — ein vor dem Verify
                # entwendetes ``sessionid``-Cookie erbt die verifizierte Sitzung
                # sonst mit.
                rotate_session_after_privilege_gain(request)
                otp_login(request, device)
                request.session["mfa_verified"] = True
                if remaining == 0 and request.session.session_key:
                    with mfa_change_transaction(request.user, require_current_session=True) as locked:
                        if backup_notification_address(locked) and remaining_backup_codes(locked) == 0:
                            issue_backup_recovery_proof(locked, request.session.session_key)
                            messages.info(
                                request,
                                _(
                                    "Du hast deinen letzten Backup-Code verwendet. Öffne jetzt die "
                                    "2FA-Einstellungen, um innerhalb von fünf Minuten neue Codes zu erstellen."
                                ),
                            )
                return self._success_redirect(request)
        elif token and device.verify_token(token):
            # Refs #2034: Rotation vor dem Anheben (siehe Backup-Zweig oben).
            rotate_session_after_privilege_gain(request)
            otp_login(request, device)
            log_audit_event(
                request,
                AuditLog.Action.MFA_VERIFIED,
                target_obj=request.user,
                detail={"mode": "totp"},
                facility=request.user.audit_facility,
            )
            request.session["mfa_verified"] = True
            return self._success_redirect(request)

        log_audit_event(
            request,
            AuditLog.Action.MFA_FAILED,
            target_obj=request.user,
            detail={"event": "mfa_token_invalid", "mode": mode},
            facility=request.user.audit_facility,
        )
        messages.error(
            request,
            _("Der Code ist ungültig. Bitte erneut versuchen."),
            extra_tags="mfa-token-error",
        )
        return self.render_to_response(self.get_context_data(token_error=True, last_mode=mode))


@method_decorator(require_http_methods(["GET", "HEAD", "OPTIONS"]), name="dispatch")
class MFASettingsView(LoginRequiredMixin, TemplateView):
    """Account-Seite für Aktivieren/Deaktivieren der 2FA."""

    template_name = "auth/mfa_settings.html"

    def dispatch(self, request, *args, **kwargs):
        # Refs #1590: Info-Disclosure-Gate. Die MFA-Enforcement-Middleware nimmt
        # den gesamten ``/mfa/``-Prefix aus (``EXEMPT_URLS``), damit die Setup-/
        # Verify-Zeremonie erreichbar bleibt. Diese read-only Settings-Seite
        # gehört aber NICHT zur Zeremonie: eine passwort-authentifizierte, aber
        # noch nicht per zweitem Faktor verifizierte Session (bestätigtes Gerät
        # vorhanden, ``session["mfa_verified"]`` fehlt) darf Passkey-Aliasse und
        # Backup-Code-Zahl nicht sehen. Redirect nach ``/mfa/verify/`` VOR dem
        # Kontextaufbau — Logik analog rule 1 in
        # ``services/security/mfa_policy.py``. Ohne bestätigtes Gerät gibt es nichts zu verifizieren; der
        # Erstsetup-Einstieg über die Settings-Seite bleibt erreichbar.
        if (
            request.user.is_authenticated
            and request.user.has_confirmed_mfa_device
            and not request.session.get("mfa_verified")
        ):
            return redirect("mfa_verify")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        context["has_device"] = user.has_confirmed_totp_device
        context["is_mfa_enforced"] = user.is_mfa_enforced
        context["can_disable"] = context["has_device"] and not user.is_mfa_enforced
        context["backup_codes_remaining"] = remaining_backup_codes(user)
        context["backup_codes_total"] = BACKUP_CODES_COUNT
        context["backup_codes_low"] = context["backup_codes_remaining"] <= 3
        context["can_regenerate_backup_codes"] = bool(backup_notification_address(user))
        context["can_continue_backup_recovery"] = has_backup_recovery_proof(user, self.request.session.session_key)
        message_tags = {tag for message in messages.get_messages(self.request) for tag in message.tags.split()}
        for field, tag in _REGENERATION_ERROR_TAGS.items():
            context[f"{field}_error"] = tag in message_tags
        # Passkeys/WebAuthn (ADR-032, Refs #1492): Liste + Verfuegbarkeit der
        # Registrierung. Ein Passkey ist nur ZUSAETZLICH zu TOTP moeglich —
        # ``can_add_passkey`` gated die Registrierungs-UI entsprechend.
        from django_otp_webauthn.models import WebAuthnCredential

        context["passkeys"] = list(WebAuthnCredential.objects.filter(user=user, confirmed=True).order_by("created_at"))
        context["can_add_passkey"] = context["has_device"]
        # Refs #2328: Ein weiterer Passkey verlangt Sudo. Ohne laufendes
        # Sudo-Fenster bietet die Seite statt der Zeremonie den Sudo-Schritt
        # an, der hierher zurueckfuehrt — sonst lehnte der Server die per
        # ``fetch`` gestartete Registrierung erst nach dem Klick ab.
        context["passkey_needs_sudo"] = context["can_add_passkey"] and is_sudo_required(self.request)
        context["passkey_sudo_url"] = sudo_url(reverse("mfa_settings"))
        # Refs #1802: die 2FA-Seite liegt auf der Konto-Ebene, nicht in einem
        # Navigationsbereich — ihre Heimat ist das eigene Profil. Bisher stand
        # der Rueckweg als HTML-Entity-Pfeil in der Fusszeile.
        context["back_link"] = object_back_link("core:account_profile", _("Profil"))
        return context


@method_decorator(
    ratelimit(key="user", rate="10/m", method=UNSAFE, block=True, group="core.views.mfa.MFABackupCodesView.post"),
    name="dispatch",
)
class MFABackupCodesView(LoginRequiredMixin, TemplateView):
    """Anzeige + verbindliche Quittung frisch generierter Backup-Codes (Refs #588, #1118).

    Die Codes liegen — Fernet-verschlüsselt (L2, Refs #1375; nie Klartext im
    DB-Session-Row) — in ``request.session["mfa_backup_codes"]`` und bleiben
    über Reloads sichtbar, bis der Nutzer ihre Sicherung per POST bestätigt
    (Checkbox ``confirm_saved``). Diese Quittung wird **serverseitig** geprüft —
    eine im Frontend umgangene Checkbox schließt das Setup nicht ab. Erst die
    Bestätigung

    * schaltet im Setup-Flow das ``TOTPDevice`` scharf (``confirmed=True``) und
      entfernt beim Faktorwechsel das ersetzte Geraet (Refs #2328),
    * ersetzt beim Faktorwechsel in derselben Transaktion die bisherigen
      Backup-Codes, die bis dahin gueltig bleiben (Refs #3365), und
    * räumt die Codes aus der Session (danach keine Wiederanzeige mehr).

    Solange nicht quittiert wurde, bleibt der Setup-Status unvollständig: das
    Device ist unbestätigt, 2FA gilt nicht als eingerichtet (Refs #1118).
    """

    template_name = "auth/mfa_backup_codes.html"

    def dispatch(self, request, *args, **kwargs):
        """Refs #2328: Berechtigung fuer ALLE HTTP-Methoden gemeinsam pruefen.

        Die Seite zeigt frisch erzeugte Klartext-Codes und schaltet mit der
        Quittung eine laufende Einrichtung scharf. Ihre Sicherheit hing bisher
        allein an Sitzungsmarkern, die an anderer Stelle gesetzt werden. Die
        MFA-Enforcement-Middleware greift hier nicht: ``/mfa/`` steht in ihren
        ``EXEMPT_URLS``, damit die Zeremonie erreichbar bleibt.

        Dieselbe Klausel wie ``MFASetupView.dispatch`` (Refs #2287): bei
        bestaetigtem Bestandsfaktor (TOTP ODER Passkey, ADR-032) und nicht
        verifizierter Sitzung geht es VOR dem Kontextaufbau nach
        ``/mfa/verify/``, fuer GET und POST gleich. Das Erstsetup bleibt
        erreichbar — sein Geraet ist bis zur Quittung unbestaetigt.
        """
        if (
            request.user.is_authenticated
            and request.user.has_confirmed_mfa_device
            and not request.session.get("mfa_verified")
        ):
            return redirect("mfa_verify")
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        codes = _read_session_backup_codes(request)
        if not codes:
            messages.info(
                request,
                _(
                    "Backup-Codes werden nur bis zur Bestätigung angezeigt. "
                    "Neue Codes lassen sich in den 2FA-Einstellungen generieren."
                ),
            )
            return redirect("mfa_settings")
        context = self.get_context_data(
            codes=codes,
            setup_pending=bool(request.session.get("mfa_setup_pending")),
            codes_not_stored=bool(request.session.get(_SESSION_CODES_NOT_STORED_KEY)),
            sessions_will_be_revoked=request.user.has_confirmed_mfa_device,
            **kwargs,
        )
        return self.render_to_response(context)

    def post(self, request, *args, **kwargs):
        codes = _read_session_backup_codes(request)
        if not codes:
            # Nichts zu quittieren (z. B. Reload nach Abschluss) — still zurück.
            return redirect("mfa_settings")

        if not request.POST.get("confirm_saved"):
            # Serverseitiges Gate: ohne Bestätigung kein Abschluss (Refs #1118).
            # Der Hinweis wird inline am Formular gerendert (``confirm_error``).
            context = self.get_context_data(
                codes=codes,
                setup_pending=bool(request.session.get("mfa_setup_pending")),
                codes_not_stored=bool(request.session.get(_SESSION_CODES_NOT_STORED_KEY)),
                sessions_will_be_revoked=request.user.has_confirmed_mfa_device,
                confirm_error=True,
                **kwargs,
            )
            return self.render_to_response(context)

        if request.session.get("mfa_setup_pending"):
            # Keep the ceremony markers and encrypted codes until the transaction commits.
            device_pk = request.session.get(_SESSION_SETUP_DEVICE_KEY)
            new_codes = codes if request.session.get(_SESSION_CODES_NOT_STORED_KEY) else None
            response = redirect("mfa_settings")
            try:
                with mfa_completion_session(request, response):
                    result = confirm_totp_setup(
                        request.user, device_pk, backup_codes=new_codes, ip_address=get_client_ip(request)
                    )
                    for key in _CEREMONY_KEYS:
                        request.session.pop(key, None)
                    if result is None:
                        if new_codes is not None:
                            # The person has just saved codes that will never be valid.
                            messages.error(request, _FACTOR_NOT_CHANGED)
                        response = redirect("mfa_setup")
                    else:
                        request.user.password = result.user.password
                        update_session_auth_hash(request, request.user)
                        otp_login(request, result.device)
                        request.session["mfa_verified"] = True
                        messages.success(request, _("Zwei-Faktor-Authentifizierung aktiviert."))
                        if result.sessions_revoked:
                            messages.info(request, _("Andere angemeldete Geräte wurden abgemeldet."))
                return response
            except Exception:  # noqa: BLE001 -- a failed factor change must preserve the ceremony
                logger.error("Second-factor setup could not be committed.")
                messages.error(request, _FACTOR_NOT_CHANGED)
                return redirect("mfa_backup_codes")
        else:
            messages.success(request, _("Backup-Codes gespeichert."))

        request.session.pop(_SESSION_BACKUP_CODES_KEY, None)
        return redirect("mfa_settings")


@method_decorator(
    ratelimit(
        key="user", rate="5/m", method=UNSAFE, block=True, group="core.views.mfa.MFARegenerateBackupCodesView.post"
    ),
    name="dispatch",
)
class MFARegenerateBackupCodesView(LoginRequiredMixin, View):
    """Replace backup codes after password and second-factor confirmation."""

    def dispatch(self, request, *args, **kwargs):
        """Refs #2328: Berechtigung fuer ALLE HTTP-Methoden gemeinsam pruefen.

        Ein neuer Satz ersetzt den Recovery-Anker des Kontos. Bisher schuetzte
        ihn nur der frische TOTP-Code im ``post``; eine nicht verifizierte
        Sitzung erreichte die View trotzdem, und ``/mfa/`` ist von der
        MFA-Enforcement-Middleware ausgenommen (``EXEMPT_URLS``).

        Dieselbe Klausel wie ``MFASetupView.dispatch`` (Refs #2287): bei
        bestaetigtem Bestandsfaktor (TOTP ODER Passkey, ADR-032) und nicht
        verifizierter Sitzung geht es nach ``/mfa/verify/`` — fuer jede
        Methode, also auch vor der ``405`` auf ``GET``. Eine verifizierte
        Sitzung erhaelt auf ``GET`` weiterhin ``405``.
        """
        if (
            request.user.is_authenticated
            and request.user.has_confirmed_mfa_device
            and not request.session.get("mfa_verified")
        ):
            if request.method == "POST":
                self._audit_denial(request, "unverified_session")
            return redirect("mfa_verify")
        return super().dispatch(request, *args, **kwargs)

    def _audit_denial(self, request, reason):
        log_audit_event(
            request,
            AuditLog.Action.MFA_BACKUP_REGENERATE_DENIED,
            target_obj=request.user,
            detail={"reason": reason},
            facility=request.user.audit_facility,
        )

    def _deny(self, request, reason, message, *, field=None):
        """Reject the renewal; ``field`` names the input the settings page marks and focuses."""
        self._audit_denial(request, reason)
        messages.error(request, message, extra_tags=_REGENERATION_ERROR_TAGS.get(field, ""))
        return redirect("mfa_settings")

    def post(self, request, *args, **kwargs):
        user = request.user
        session_key = request.session.session_key
        use_recovery_proof = request.POST.get("method") == "last_backup"
        try:
            with mfa_change_transaction(user, require_current_session=True) as locked:
                if not locked.has_confirmed_totp_device:
                    self._audit_denial(request, "missing_totp")
                    return redirect("mfa_setup")
                if request.POST.get("confirm_regeneration") != "on":
                    return self._deny(request, "missing_confirmation", _("Bestätige die Erneuerung der Backup-Codes."))
                address = backup_notification_address(locked)
                if address is None:
                    return self._deny(
                        request,
                        "missing_notification_address",
                        _("Bitte die Administration, eine gültige E-Mail-Adresse für dein Konto zu hinterlegen."),
                    )
                if not locked.check_password(request.POST.get("password", ""), rehash=False):
                    return self._deny(
                        request, "invalid_password", _("Das eingegebene Passwort ist ungültig."), field="password"
                    )
                if not use_recovery_proof and not verify_totp_or_backup(
                    locked,
                    request.POST.get("token", ""),
                    on_backup_used=lambda: _audit_backup_use(request, locked),
                ):
                    return self._deny(
                        request,
                        "invalid_factor",
                        _("Der Authenticator- oder Backup-Code fehlt oder ist ungültig."),
                        field="token",
                    )

            # Commit the single-use code and its audit before preparing the new set and session.
            response = redirect("mfa_backup_codes")
            with (
                mfa_completion_session(request, response),
                mfa_change_transaction(user, require_current_session=True) as locked,
            ):
                if not locked.has_confirmed_totp_device or backup_notification_address(locked) != address:
                    raise PermissionDenied
                if use_recovery_proof and not has_backup_recovery_proof(locked, session_key):
                    raise PermissionDenied

                codes = generate_backup_codes(locked)
                _store_session_backup_codes(request, codes)
                # The page now shows valid codes. A device change started before
                # must neither finish with their acknowledgement nor store them
                # a second time (Refs #3365).
                for key in ("mfa_setup_pending", _SESSION_CODES_NOT_STORED_KEY, _SESSION_SETUP_DEVICE_KEY):
                    request.session.pop(key, None)
                log_audit_event(
                    request,
                    AuditLog.Action.BACKUP_CODES_REGENERATED,
                    target_obj=locked,
                    detail={"count": len(codes)},
                    facility=locked.audit_facility,
                )
                transaction.on_commit(
                    partial(_send_regeneration_notice, address),
                    robust=True,
                )
            return response
        except PermissionDenied:
            return self._deny(
                request,
                "invalid_recovery_proof" if use_recovery_proof else "account_changed",
                _("Die Bestätigung ist nicht mehr gültig. Verwende einen aktuellen Authenticator- oder Backup-Code."),
                field="token",
            )
        except Exception:  # noqa: BLE001 -- a failed replacement keeps the previously unused codes
            logger.error("MFA backup code regeneration could not be committed.")
            messages.error(
                request,
                _("Die Backup-Codes konnten nicht erneuert werden. Bitte versuche es erneut."),
            )
            return redirect("mfa_settings")


@method_decorator(
    ratelimit(
        key="user", rate=RATELIMIT_MUTATION, method=UNSAFE, block=True, group="core.views.mfa.MFADisableView.post"
    ),
    name="dispatch",
)
class MFADisableView(LoginRequiredMixin, RequireSudoModeMixin, TemplateView):
    """Deaktiviert 2FA für den aktuellen Nutzer, sofern nicht erzwungen.

    Refs #683: ``RequireSudoModeMixin`` zwingt Re-Auth-Pruefung — eine
    gestohlene Session reicht nicht zum 2FA-Disable.
    """

    template_name = "auth/mfa_disable_confirm.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["back_link"] = object_back_link("mfa_settings", _("2FA-Einstellungen"))
        return context

    def get(self, request, *args, **kwargs):
        if request.user.is_mfa_enforced:
            return redirect("mfa_settings")
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        user = request.user
        if user.is_mfa_enforced:
            messages.error(
                request,
                _("Zwei-Faktor-Authentifizierung ist für dein Konto verpflichtend."),
            )
            return redirect("mfa_settings")
        response = redirect("mfa_settings")
        try:
            with mfa_completion_session(request, response):
                changed_user = disable_mfa(user, ip_address=get_client_ip(request))
                if changed_user is not None:
                    user.password = changed_user.password
                    update_session_auth_hash(request, user)
                    request.session.pop("mfa_verified", None)
                    request.session.pop("otp_device_id", None)
                    # An open device change ends too; its codes will never be valid.
                    for key in _CEREMONY_KEYS:
                        request.session.pop(key, None)
                    messages.success(request, _("Zwei-Faktor-Authentifizierung deaktiviert."))
                    messages.info(request, _("Andere angemeldete Geräte wurden abgemeldet."))
        except Exception:  # noqa: BLE001 -- report failure only after the transaction has rolled back
            logger.error("Second-factor deactivation could not be committed.")
            messages.error(
                request,
                _(
                    "Der zweite Faktor wurde nicht geändert. "
                    "Bitte versuche es erneut oder wende dich an die Administration."
                ),
            )
            return redirect("mfa_settings")
        return response


@method_decorator(
    ratelimit(
        key="user", rate=RATELIMIT_MUTATION, method=UNSAFE, block=True, group="core.views.mfa.MFAPasskeyDeleteView.post"
    ),
    name="dispatch",
)
class MFAPasskeyDeleteView(LoginRequiredMixin, RequireSudoModeMixin, View):
    """Remove an owned passkey under sudo while retaining another second factor."""

    sudo_return_url = reverse_lazy("mfa_settings")

    def post(self, request, *args, **kwargs):
        from django_otp_webauthn.models import WebAuthnCredential

        user = request.user
        response = redirect("mfa_settings")
        try:
            with mfa_completion_session(request, response):
                changed_user = remove_passkey(user, kwargs["pk"], ip_address=get_client_ip(request))
                user.password = changed_user.password
                update_session_auth_hash(request, user)
                messages.success(request, _("Passkey entfernt."))
                messages.info(request, _("Andere angemeldete Geräte wurden abgemeldet."))
        except WebAuthnCredential.DoesNotExist:
            messages.error(request, _("Passkey nicht gefunden."))
            return redirect("mfa_settings")
        except Exception:  # noqa: BLE001 -- report failure only after the transaction has rolled back
            logger.error("Passkey removal could not be committed.")
            messages.error(
                request,
                _(
                    "Der zweite Faktor wurde nicht geändert. "
                    "Bitte versuche es erneut oder wende dich an die Administration."
                ),
            )
            return redirect("mfa_settings")
        return response
