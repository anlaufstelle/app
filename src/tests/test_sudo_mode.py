"""Tests fuer SudoMode (Refs #683)."""

import re
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.test import RequestFactory
from django.urls import reverse
from django_otp.oath import totp as oath_totp
from django_otp.plugins.otp_totp.models import TOTPDevice

from core.models import AuditLog
from core.services.security import (
    SUDO_SESSION_KEY,
    clear_sudo,
    enter_sudo,
    generate_backup_codes,
    is_in_sudo,
    remaining_backup_codes,
)


@pytest.mark.django_db
def test_config_writes_require_sudo_and_htmx_returns_to_document_type(client, admin_user, doc_type_contact, settings):
    settings.SUDO_MODE_ENABLED = True
    client.force_login(admin_user)

    detail = reverse("core:config_doctype_detail", args=[doc_type_contact.pk])
    assert client.get(detail).status_code == 200
    update = reverse("core:config_doctype_update", args=[doc_type_contact.pk])
    response = client.get(update)
    assert response.status_code == 302
    assert parse_qs(urlsplit(response.url).query)["next"] == [update]

    target = reverse("core:config_doctype_field_add", args=[doc_type_contact.pk])
    response = client.post(target, {}, HTTP_HX_REQUEST="true")
    assert response.status_code == 200
    sudo = urlsplit(response.headers["HX-Redirect"])
    assert sudo.path == reverse("sudo_mode")
    assert parse_qs(sudo.query)["next"] == [detail]


@pytest.mark.django_db
def test_field_activation_sudo_returns_to_list(client, admin_user, field_template, settings):
    settings.SUDO_MODE_ENABLED = True
    client.force_login(admin_user)
    action = reverse("core:config_fieldtemplate_toggle", args=[field_template.pk])

    confirm = client.get(action)
    assert parse_qs(urlsplit(confirm.url).query)["next"] == [action]

    activation = client.post(action, {"active": "1"})
    assert parse_qs(urlsplit(activation.url).query)["next"] == [reverse("core:config_fieldtemplate_list")]


@pytest.mark.django_db
class TestSudoModeService:
    """Service-Level: enter/is_in/clear.

    Refs #2034: Die frühere Attrappe (``class _Sess(dict)``) war keine Session —
    ihr fehlten ``session_key``, ``save()`` und vor allem ``cycle_key()``. Seit
    ``enter_sudo`` die Session-ID rotiert, prüft dieser Block gegen den echten
    DB-Session-Store; die Zusagen der vier Tests bleiben unverändert.
    """

    def _request_with_session(self):
        rf = RequestFactory()
        request = rf.get("/")
        session = SessionStore()
        session.save()
        request.session = session
        return request

    def test_enter_sudo_sets_session_key(self):
        request = self._request_with_session()
        enter_sudo(request)
        assert SUDO_SESSION_KEY in request.session
        assert is_in_sudo(request)

    def test_is_in_sudo_false_without_key(self):
        request = self._request_with_session()
        assert is_in_sudo(request) is False

    def test_is_in_sudo_false_after_ttl(self):
        request = self._request_with_session()
        # TTL in der Vergangenheit setzen
        request.session[SUDO_SESSION_KEY] = int(time.time()) - 10
        assert is_in_sudo(request) is False

    def test_clear_sudo_removes_key(self):
        request = self._request_with_session()
        enter_sudo(request)
        clear_sudo(request)
        assert is_in_sudo(request) is False


@pytest.mark.django_db
class TestSudoModeViewGET:
    def test_get_renders_form(self, client, admin_user):
        client.force_login(admin_user)
        response = client.get(reverse("sudo_mode") + "?next=/clients/")
        assert response.status_code == 200
        body = response.content.decode()
        assert 'name="password"' in body
        assert 'name="next"' in body


@pytest.mark.django_db
class TestSudoModeViewPOST:
    def test_correct_password_enters_sudo(self, client, admin_user):
        admin_user.set_password("test-pw-123")
        admin_user.save()
        client.force_login(admin_user)
        response = client.post(
            reverse("sudo_mode"),
            {"password": "test-pw-123", "next": "/clients/"},
        )
        assert response.status_code == 302
        assert response.url == "/clients/"
        # Session muss SudoMode-Key tragen
        assert SUDO_SESSION_KEY in client.session
        # AuditLog SUDO_MODE_ENTERED geschrieben
        assert AuditLog.objects.filter(
            user=admin_user,
            action=AuditLog.Action.SUDO_MODE_ENTERED,
        ).exists()

    def test_wrong_password_returns_403(self, client, admin_user):
        admin_user.set_password("test-pw-123")
        admin_user.save()
        client.force_login(admin_user)
        response = client.post(
            reverse("sudo_mode"),
            {"password": "WRONG", "next": "/clients/"},
        )
        assert response.status_code == 403
        assert SUDO_SESSION_KEY not in client.session

    def test_wrong_password_writes_sudo_mode_failed_audit(self, client, admin_user):
        """S2 (Refs #1084): fehlgeschlagene Re-Auth muss im Audit-Trail
        sichtbar sein — asymmetrisch zu LOGIN_FAILED/MFA_FAILED wurde bisher
        nur der Erfolg (SUDO_MODE_ENTERED) geloggt."""
        admin_user.set_password("test-pw-123")
        admin_user.save()
        client.force_login(admin_user)
        response = client.post(
            reverse("sudo_mode"),
            {"password": "WRONG", "next": "/clients/"},
        )
        assert response.status_code == 403
        log = AuditLog.objects.filter(
            user=admin_user,
            action=AuditLog.Action.SUDO_MODE_FAILED,
        ).latest("timestamp")
        assert log.detail == {"factor": "password"}
        # Fehlversuch darf keinen Erfolgs-Eintrag erzeugen.
        assert not AuditLog.objects.filter(
            user=admin_user,
            action=AuditLog.Action.SUDO_MODE_ENTERED,
        ).exists()

    def test_wrong_password_does_not_write_login_failed(self, client, admin_user):
        """N7 (Refs #1444): Sudo-Re-Auth darf keinen LOGIN_FAILED-Eintrag
        erzeugen — sonst speisen Sudo-Fehlversuche den Login-Lockout
        (is_locked() in login_lockout.py zaehlt genau diese Action)."""
        admin_user.set_password("test-pw-123")
        admin_user.save()
        client.force_login(admin_user)
        response = client.post(
            reverse("sudo_mode"),
            {"password": "WRONG", "next": "/clients/"},
        )
        assert response.status_code == 403
        assert not AuditLog.objects.filter(
            user=admin_user,
            action=AuditLog.Action.LOGIN_FAILED,
        ).exists()
        # SUDO_MODE_FAILED bleibt das eigene Audit-Signal fuer den Fehlversuch.
        assert AuditLog.objects.filter(
            user=admin_user,
            action=AuditLog.Action.SUDO_MODE_FAILED,
        ).exists()

    def test_sudo_failures_do_not_feed_login_lockout(self, client, admin_user):
        """N7 (Refs #1444): Sudo-Fehlversuche duerfen den Login-Lockout weder
        ausloesen noch daran mitzaehlen — der regulaere Login desselben Users
        muss trotz kurz vor der Schwelle stehender LOGIN_FAILED-Historie
        weiter funktionieren."""
        from core.services.security import LOCKOUT_THRESHOLD, is_locked

        admin_user.set_password("test-pw-123")
        admin_user.save()
        for _ in range(LOCKOUT_THRESHOLD - 1):
            AuditLog.objects.create(
                facility=admin_user.facility,
                user=admin_user,
                action=AuditLog.Action.LOGIN_FAILED,
                detail={"username": admin_user.username},
            )
        client.force_login(admin_user)
        response = client.post(
            reverse("sudo_mode"),
            {"password": "WRONG", "next": "/clients/"},
        )
        assert response.status_code == 403
        assert is_locked(admin_user) is False

        # Regulaerer Login mit korrektem Passwort ist weiterhin moeglich —
        # frischer Client, da der obige bereits eingeloggt ist.
        from django.test import Client

        fresh_client = Client()
        login_response = fresh_client.post(
            reverse("login"),
            {"username": admin_user.username, "password": "test-pw-123"},
        )
        assert login_response.status_code == 302

    def test_open_redirect_protection(self, client, admin_user):
        admin_user.set_password("test-pw-123")
        admin_user.save()
        client.force_login(admin_user)
        response = client.post(
            reverse("sudo_mode"),
            {"password": "test-pw-123", "next": "https://evil.example.com/"},
        )
        assert response.status_code == 302
        assert response.url == "/", "Externer Redirect muss auf '/' gefiltert werden."


@pytest.mark.django_db
class TestSudoModeTwoFactor:
    """A3.2 (Refs #1024): bei aktivem TOTP verlangt der Sudo-Mode zusätzlich
    einen frischen 2. Faktor (OTP oder Backup-Code).

    Ein über eine gestohlene Session + Passwort eindringender Angreifer darf
    sensible Aktionen (MFA-Disable, DSGVO-Export) nicht ohne zweiten Faktor
    freischalten.
    """

    def _login_with_password(self, client, admin_user):
        admin_user.set_password("test-pw-123")
        admin_user.save()
        client.force_login(admin_user)
        # Login-MFA bereits absolviert — sonst fängt die MFAEnforcementMiddleware
        # den Request ab, bevor der Sudo-View greift. A3.2 verlangt darüber hinaus
        # einen FRISCHEN 2. Faktor für die sensible Aktion.
        session = client.session
        session["mfa_verified"] = True
        session.save()

    def test_totp_user_without_otp_is_rejected(self, client, admin_user):
        self._login_with_password(client, admin_user)
        TOTPDevice.objects.create(user=admin_user, name="default", confirmed=True)
        response = client.post(reverse("sudo_mode"), {"password": "test-pw-123", "next": "/clients/"})
        assert response.status_code == 403
        assert SUDO_SESSION_KEY not in client.session
        log = AuditLog.objects.filter(
            user=admin_user,
            action=AuditLog.Action.SUDO_MODE_FAILED,
        ).latest("timestamp")
        assert log.detail == {"factor": "otp"}
        assert not AuditLog.objects.filter(
            user=admin_user,
            action=AuditLog.Action.SUDO_MODE_ENTERED,
        ).exists()

    def test_totp_user_with_valid_otp_enters_sudo(self, client, admin_user):
        self._login_with_password(client, admin_user)
        device = TOTPDevice.objects.create(user=admin_user, name="default", confirmed=True)
        token = str(oath_totp(device.bin_key, step=device.step, t0=device.t0, digits=device.digits)).zfill(
            device.digits
        )
        response = client.post(
            reverse("sudo_mode"),
            {"password": "test-pw-123", "otp_token": token, "next": "/clients/"},
        )
        assert response.status_code == 302
        assert SUDO_SESSION_KEY in client.session

    def test_totp_user_with_wrong_otp_is_rejected(self, client, admin_user):
        self._login_with_password(client, admin_user)
        TOTPDevice.objects.create(user=admin_user, name="default", confirmed=True)
        response = client.post(
            reverse("sudo_mode"),
            {"password": "test-pw-123", "otp_token": "000000", "next": "/clients/"},
        )
        assert response.status_code == 403
        assert SUDO_SESSION_KEY not in client.session

    def test_wrong_otp_writes_sudo_mode_failed_audit(self, client, admin_user):
        """S2 (Refs #1084): auch der OTP-Pfad der Re-Auth muss Fehlversuche
        auditieren (detail.factor unterscheidet Passwort- vs. OTP-Faktor)."""
        self._login_with_password(client, admin_user)
        TOTPDevice.objects.create(user=admin_user, name="default", confirmed=True)
        response = client.post(
            reverse("sudo_mode"),
            {"password": "test-pw-123", "otp_token": "000000", "next": "/clients/"},
        )
        assert response.status_code == 403
        log = AuditLog.objects.filter(
            user=admin_user,
            action=AuditLog.Action.SUDO_MODE_FAILED,
        ).latest("timestamp")
        assert log.detail == {"factor": "otp"}
        assert not AuditLog.objects.filter(
            user=admin_user,
            action=AuditLog.Action.SUDO_MODE_ENTERED,
        ).exists()

    def test_backup_code_enters_sudo(self, client, admin_user):
        self._login_with_password(client, admin_user)
        TOTPDevice.objects.create(user=admin_user, name="default", confirmed=True)
        codes = generate_backup_codes(admin_user)
        response = client.post(
            reverse("sudo_mode"),
            {"password": "test-pw-123", "otp_token": codes[0], "next": "/clients/"},
        )
        assert response.status_code == 302
        assert SUDO_SESSION_KEY in client.session

    def _confirm(self, client, otp_token):
        return client.post(
            reverse("sudo_mode"),
            {"password": "test-pw-123", "otp_token": otp_token, "next": "/clients/"},
            REMOTE_ADDR="203.0.113.65",
        )

    def test_a_used_backup_code_is_audited_once(self, client, admin_user):
        """Like the sign-in and the unlock (Refs #3365)."""
        self._login_with_password(client, admin_user)
        TOTPDevice.objects.create(user=admin_user, name="default", confirmed=True)
        code = generate_backup_codes(admin_user)[0]

        assert self._confirm(client, code).status_code == 302
        # The same code again is a wrong code.
        assert self._confirm(client, code).status_code == 403

        entry = AuditLog.objects.get(action=AuditLog.Action.BACKUP_CODES_USED)
        assert entry.detail == {"flow": "sudo_mode"}
        assert (entry.user_id, entry.facility_id) == (admin_user.pk, admin_user.facility_id)
        assert (entry.target_type, entry.target_id) == ("User", str(admin_user.pk))
        assert entry.ip_address == "203.0.113.65"
        entered = AuditLog.objects.filter(user=admin_user, action=AuditLog.Action.SUDO_MODE_ENTERED)
        assert entered.count() == 1

    @pytest.mark.parametrize("token", ["valid", "000000", "A" * 22, ""])
    def test_no_other_input_is_audited_as_a_backup_code(self, client, admin_user, token):
        self._login_with_password(client, admin_user)
        device = TOTPDevice.objects.create(user=admin_user, name="default", confirmed=True)
        generate_backup_codes(admin_user)
        valid = token == "valid"

        response = self._confirm(client, f"{oath_totp(device.bin_key):06d}" if valid else token)

        assert response.status_code == (302 if valid else 403)
        assert not AuditLog.objects.filter(action=AuditLog.Action.BACKUP_CODES_USED).exists()

    def test_a_backup_code_stays_valid_if_its_entry_cannot_be_written(self, client, admin_user, monkeypatch):
        self._login_with_password(client, admin_user)
        TOTPDevice.objects.create(user=admin_user, name="default", confirmed=True)
        code = generate_backup_codes(admin_user)[0]
        original_save = AuditLog.save

        def fail_for_the_action(entry, *args, **kwargs):
            if entry.action == AuditLog.Action.BACKUP_CODES_USED:
                raise RuntimeError("audit unavailable")
            return original_save(entry, *args, **kwargs)

        with monkeypatch.context() as fault:
            fault.setattr(AuditLog, "save", fail_for_the_action)
            with pytest.raises(RuntimeError, match="audit unavailable"):
                self._confirm(client, code)

        assert SUDO_SESSION_KEY not in client.session
        assert remaining_backup_codes(admin_user) == 10
        assert self._confirm(client, code).status_code == 302

    def test_non_totp_user_needs_only_password(self, client, admin_user):
        """Regression: User ohne TOTP-Gerät kommen weiterhin mit Passwort durch."""
        self._login_with_password(client, admin_user)
        response = client.post(reverse("sudo_mode"), {"password": "test-pw-123", "next": "/clients/"})
        assert response.status_code == 302
        assert SUDO_SESSION_KEY in client.session

    def test_get_shows_otp_field_for_totp_user(self, client, admin_user):
        TOTPDevice.objects.create(user=admin_user, name="default", confirmed=True)
        self._login_with_password(client, admin_user)
        body = client.get(reverse("sudo_mode")).content.decode()
        assert 'name="otp_token"' in body

    def test_code_field_accepts_both_kinds_of_code(self, client, admin_user):
        """Refs #3365: a backup code has letters and is case-sensitive; a keypad or a corrected letter blocks it."""
        TOTPDevice.objects.create(user=admin_user, name="default", confirmed=True)
        self._login_with_password(client, admin_user)
        body = client.get(reverse("sudo_mode")).content.decode()
        field = re.search(r"<input[^>]*\bname=\"otp_token\"[^>]*>", body).group(0)
        assert "inputmode" not in field
        assert "pattern" not in field
        assert 'autocapitalize="none"' in field
        assert 'spellcheck="false"' in field
        assert 'autocomplete="one-time-code"' in field

    def test_get_hides_otp_field_for_non_totp_user(self, client, admin_user):
        client.force_login(admin_user)
        body = client.get(reverse("sudo_mode")).content.decode()
        assert 'name="otp_token"' not in body


@pytest.mark.django_db
class TestDSGVODocsNotSudoGated:
    """Refs #1252: Das DSGVO-Doku-Paket ist bewusst NICHT sudo-pflichtig.

    SUDO_MODE_ENABLED ist in test.py auf False — diese Tests aktivieren es
    explizit per ``settings``-Fixture und belegen, dass die Vorlagen-Views
    auch bei aktivem SudoMode OHNE Re-Auth erreichbar sind (öffentliche
    Templates + Einrichtungsname, niedrige Sensibilität). #683 zielte auf
    den Rohdaten-Export — der bleibt sudo-pflichtig (``ClientDataExport*``).
    """

    def test_dsgvo_package_reachable_without_sudo(self, client, admin_user, settings):
        settings.SUDO_MODE_ENABLED = True
        client.force_login(admin_user)
        response = client.get(reverse("core:dsgvo_package"))
        assert response.status_code == 200

    def test_dsgvo_document_reachable_without_sudo(self, client, admin_user, settings):
        settings.SUDO_MODE_ENABLED = True
        client.force_login(admin_user)
        response = client.get(reverse("core:dsgvo_document", kwargs={"document": "processing-records"}))
        assert response.status_code == 200


@pytest.mark.django_db
class TestSystemViewsRequireSudo:
    """Refs #1253: gezielte SudoMode-Pflicht auf den maechtigsten /system/-Aktionen.

    SUDO_MODE_ENABLED ist in test.py auf False — diese Tests aktivieren es
    explizit. Der Cross-Facility-Audit-Export (inkl. IP-Adressen), der
    Wartungsmodus-Toggle (installationsweites 503) und das Entsperren eines
    Kontos verlangen jetzt eine frische Re-Auth — auch aus einer bestehenden
    super_admin-Session heraus. Das Rollen-Gate greift weiterhin zuerst.
    """

    @staticmethod
    def _enter_sudo(client):
        session = client.session
        session[SUDO_SESSION_KEY] = int(time.time()) + 900
        session.save()

    def test_audit_export_redirects_without_sudo(self, client, super_admin_user, settings):
        settings.SUDO_MODE_ENABLED = True
        client.force_login(super_admin_user)
        response = client.get(reverse("core:system_audit_export"))
        assert response.status_code == 302
        assert "/sudo/" in response.url

    def test_audit_export_passes_with_sudo(self, client, super_admin_user, settings):
        settings.SUDO_MODE_ENABLED = True
        client.force_login(super_admin_user)
        self._enter_sudo(client)
        response = client.get(reverse("core:system_audit_export"))
        assert response.status_code == 200

    def test_maintenance_redirects_without_sudo(self, client, super_admin_user, settings):
        settings.SUDO_MODE_ENABLED = True
        client.force_login(super_admin_user)
        response = client.get(reverse("core:system_maintenance"))
        assert response.status_code == 302
        assert "/sudo/" in response.url

    def test_unlock_redirects_without_sudo(self, client, super_admin_user, settings):
        settings.SUDO_MODE_ENABLED = True
        client.force_login(super_admin_user)
        response = client.post(reverse("core:system_unlock"), {"username": "irgendwer"})
        assert response.status_code == 302
        assert "/sudo/" in response.url

    def test_role_gate_runs_before_sudo(self, client, admin_user, settings):
        """facility_admin -> 403 (Rollen-Gate vor SudoMode), kein /sudo/-Redirect."""
        settings.SUDO_MODE_ENABLED = True
        client.force_login(admin_user)
        response = client.get(reverse("core:system_audit_export"))
        assert response.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize("sudo", [False, True])
def test_system_hold_dismissal_requires_sudo(
    client, super_admin_user, lead_user, client_identified, facility, settings, sudo
):
    from core.models import AuditLog, LegalHold

    settings.SUDO_MODE_ENABLED = True
    hold = LegalHold.objects.create(
        facility=facility,
        target_type="Client",
        target_id=client_identified.pk,
        reason="Preserve evidence",
        created_by=lead_user,
    )
    client.force_login(super_admin_user)
    session = client.session
    session["mfa_verified"] = True
    session.save()
    if sudo:
        TestSystemViewsRequireSudo._enter_sudo(client)
    response = client.post(reverse("core:system_legal_hold_dismiss", args=[hold.pk]))
    assert response.status_code == 302
    hold.refresh_from_db()
    if sudo:
        assert response.url == reverse("core:system_legal_hold_list")
        assert hold.dismissed_by_id == super_admin_user.pk
        assert AuditLog.objects.filter(action=AuditLog.Action.LEGAL_HOLD, target_id=hold.target_id).exists()
    else:
        assert response.url.startswith(reverse("sudo_mode") + "?next=")
        assert hold.dismissed_at is None
        assert not AuditLog.objects.filter(action=AuditLog.Action.LEGAL_HOLD, target_id=hold.target_id).exists()
