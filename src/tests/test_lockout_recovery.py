"""Tests fuer Lockout-Recovery-Flows (Refs #869).

Drei Pfade jenseits CLI/Admin-Action:
  - B1: Password-Reset-Erfolg hebt Lockout automatisch auf.
  - B2: Dedizierter Recovery-Token-Flow per E-Mail (nur LOGIN_UNLOCK).
  - C:  MFA-Backup-Code als Recovery (setzt aktive MFA voraus).
"""

from __future__ import annotations

import logging
import re
import threading
from smtplib import SMTPException
from unittest import mock

import pytest
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.mail.backends.base import BaseEmailBackend
from django.db import close_old_connections, connection
from django.test import Client as DjangoTestClient
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from core.models import AuditLog, EncryptedTOTPDevice, User
from core.services.security import generate_backup_codes, is_locked, remaining_backup_codes
from tests.test_rls_functional import (  # noqa: F401
    as_rls_role,
    rls_test_role,
)


class ExplodingEmailBackend(BaseEmailBackend):
    """Mail-Backend, das jeden Versand mit einer SMTP-Exception quittiert (Refs #1662).

    Respektiert ``fail_silently`` wie das echte SMTP-Backend: bei
    ``fail_silently=True`` im Aufrufer wirft auch dieses Fake nicht mehr — der
    Test wird dadurch rot, statt den Fehlerpfad-Nachweis zu verlieren.
    """

    def __init__(self, fail_silently=False, **kwargs):
        # Wie Djangos echtes SMTP-Backend: ``fail_silently`` NICHT an
        # ``super().__init__`` durchreichen (unter ``MAILERS`` wuerde das
        # ``InvalidMailer: Unknown options 'fail_silently'`` ausloesen), sondern
        # als eigenes Attribut fuehren.
        super().__init__(**kwargs)
        self.fail_silently = fail_silently

    def send_messages(self, email_messages):
        if not self.fail_silently:
            raise SMTPException("relay down")
        return 0


EXPLODING_MAILERS = {"default": {"BACKEND": "tests.test_lockout_recovery.ExplodingEmailBackend"}}


LOOKALIKE_ADDRESS = "jane@carıtas.de"  # dotless i: UPPER() may fold it onto "I"


class AccountLookupStub:
    """Stands in for ``User`` in a view module during one request.

    ``objects.filter(email__iexact=...).order_by(...)`` returns ``accounts``,
    as a database would whose ``UPPER()`` maps the dotless i to ``I``. Whether
    the test database does that depends on its locale, so the test must not.
    """

    def __init__(self, accounts):
        self.objects = self
        self.accounts = list(accounts)
        self.lookups = []

    def filter(self, **lookup):
        self.lookups.append(lookup)
        return self

    def order_by(self, *fields):
        return list(self.accounts)


def _lock_account(user, count: int = 10):
    """Hilfsfunktion: legt LOCKOUT_THRESHOLD LOGIN_FAILED-Eintraege an."""
    for _ in range(count):
        AuditLog.objects.create(
            user=user,
            facility=user.facility,
            action=AuditLog.Action.LOGIN_FAILED,
            detail={"username": user.username},
        )


@pytest.mark.django_db
class TestPasswordResetUnlocksAccount:
    """B1: Erfolgreicher Password-Reset schreibt LOGIN_UNLOCK + entsperrt Account."""

    def test_password_reset_confirm_writes_login_unlock(self, client, staff_user):
        _lock_account(staff_user)
        assert is_locked(staff_user) is True

        staff_user.email = "staff@example.org"
        staff_user.save(update_fields=["email"])

        uid = urlsafe_base64_encode(force_bytes(staff_user.pk))
        token = default_token_generator.make_token(staff_user)

        # Django's PasswordResetConfirmView leitet GET auf set-password/ um (token in session)
        url = reverse("password_reset_confirm", kwargs={"uidb64": uid, "token": token})
        response = client.get(url, follow=True)
        assert response.status_code == 200

        # POST das neue Passwort auf die set-password/-URL (kommt aus der Redirect-Kette)
        new_password = "NewSecur3Pass!2026"
        response = client.post(
            response.redirect_chain[-1][0] if response.redirect_chain else url,
            {"new_password1": new_password, "new_password2": new_password},
            follow=True,
        )
        assert response.status_code == 200

        unlock_entry = AuditLog.objects.filter(user=staff_user, action=AuditLog.Action.LOGIN_UNLOCK).first()
        assert unlock_entry is not None, "Password-Reset muss LOGIN_UNLOCK schreiben"
        assert unlock_entry.detail.get("trigger") == "password_reset"
        assert is_locked(staff_user) is False

    def test_password_reset_on_unlocked_account_still_logs_unlock(self, client, staff_user):
        """Auch ohne aktiven Lockout schreibt der Reset einen LOGIN_UNLOCK-Eintrag.

        Vereinfacht die Logik: ein erfolgreicher Reset ist immer auch ein
        Vertrauensanker — ein vorheriger Lockout im naechsten Fenster soll
        nicht hinterhereilen koennen.
        """
        staff_user.email = "staff@example.org"
        staff_user.save(update_fields=["email"])
        uid = urlsafe_base64_encode(force_bytes(staff_user.pk))
        token = default_token_generator.make_token(staff_user)
        url = reverse("password_reset_confirm", kwargs={"uidb64": uid, "token": token})
        response = client.get(url, follow=True)
        new_password = "AnotherStr0ng!Pwd"
        client.post(
            response.redirect_chain[-1][0] if response.redirect_chain else url,
            {"new_password1": new_password, "new_password2": new_password},
        )
        assert AuditLog.objects.filter(user=staff_user, action=AuditLog.Action.LOGIN_UNLOCK).exists()


@pytest.mark.django_db
class TestRecoveryTokenFlow:
    """B2: Dedizierter Lockout-Recovery-Token via /account/recovery/."""

    def test_get_recovery_request_form(self, client):
        response = client.get(reverse("core:lockout_recovery_request"))
        assert response.status_code == 200
        assert b'name="email"' in response.content

    def test_post_known_email_sends_recovery_link(self, client, staff_user):
        staff_user.email = "lockedout@example.org"
        staff_user.save(update_fields=["email"])
        _lock_account(staff_user)

        response = client.post(
            reverse("core:lockout_recovery_request"),
            {"email": "lockedout@example.org"},
        )
        # Anti-Enumeration: gleiche Response wie bei unbekannter E-Mail.
        assert response.status_code == 302
        assert response.url.endswith("/account/recovery/sent/")

        # E-Mail wurde verschickt, AuditLog steht
        assert len(mail.outbox) == 1
        message = mail.outbox[0]
        assert "lockedout@example.org" in message.to
        assert "/account/recovery/confirm/" in message.body

    def test_mail_goes_to_the_stored_address_not_the_input(self, client, staff_user):
        """The lookup ignores case; the mail goes to the address stored on the
        account, never to the spelling somebody typed."""
        staff_user.email = "jane@example.org"
        staff_user.save(update_fields=["email"])
        _lock_account(staff_user)

        response = client.post(reverse("core:lockout_recovery_request"), {"email": "JANE@EXAMPLE.ORG"})

        assert response.status_code == 302
        assert [message.to for message in mail.outbox] == [["jane@example.org"]]

    def test_lookalike_address_gets_no_mail_and_no_audit_row(self, client, staff_user, monkeypatch):
        """Like Django's password reset, a match needs NFKC + casefold equality:
        an address that only collides under ``UPPER()`` reveals nothing."""
        staff_user.email = "jane@caritas.de"
        staff_user.save(update_fields=["email"])
        _lock_account(staff_user)
        lookup = AccountLookupStub([staff_user])
        monkeypatch.setattr("core.views.lockout_recovery.User", lookup)

        response = client.post(reverse("core:lockout_recovery_request"), {"email": LOOKALIKE_ADDRESS})

        assert lookup.lookups == [{"email__iexact": LOOKALIKE_ADDRESS, "is_active": True}]
        assert response.status_code == 302
        assert response.url.endswith("/account/recovery/sent/")
        assert mail.outbox == []
        assert not AuditLog.objects.filter(user=staff_user, action=AuditLog.Action.PASSWORD_RESET_REQUESTED).exists()

    @pytest.mark.parametrize(
        ("entered", "stored", "same"),
        [
            ("JANE@caritas.de", "jane@caritas.de", True),
            ("jane@ｃaritas.de", "jane@caritas.de", True),  # full-width c
            ("Straße@example.org", "strasse@example.org", True),  # casefold of sharp s
            (LOOKALIKE_ADDRESS, "jane@caritas.de", False),
            ("jane@caritas.de", "jana@caritas.de", False),
        ],
    )
    def test_address_comparison_follows_unicode_casefolding(self, entered, stored, same):
        from core.utils.formatting import same_email_address

        assert same_email_address(entered, stored) is same

    def test_backend_error_is_caught_and_logged_without_leaking_the_flow(self, client, staff_user, caplog, settings):
        """Refs #1662: ``fail_silently=False`` ist mit Django 6.1 entfallen. Der
        Fehlerpfad bleibt unveraendert der vorhandene ``try/except``: ein
        Backend-Fehler wird geloggt, die Response bleibt anti-enumerativ
        identisch, der Audit-Eintrag steht trotzdem. Der Fehler entsteht
        bewusst im Mailer selbst — nicht per Patch auf ``send_mail`` —, damit
        der Test das Nicht-Schlucken auf Backend-Ebene belegt."""
        staff_user.email = "brokenrelay@example.org"
        staff_user.save(update_fields=["email"])
        _lock_account(staff_user)
        settings.MAILERS = EXPLODING_MAILERS

        with caplog.at_level(logging.ERROR, logger="core.views.lockout_recovery"):
            response = client.post(
                reverse("core:lockout_recovery_request"),
                {"email": "brokenrelay@example.org"},
            )

        assert response.status_code == 302
        assert response.url.endswith("/account/recovery/sent/")
        assert len(mail.outbox) == 0
        assert any("Sending the recovery mail failed" in record.message for record in caplog.records)
        assert AuditLog.objects.filter(
            user=staff_user,
            action=AuditLog.Action.PASSWORD_RESET_REQUESTED,
            detail__flow="lockout_recovery_token",
        ).exists()

    def test_post_unknown_email_renders_same_response_no_mail(self, client, db):
        response = client.post(
            reverse("core:lockout_recovery_request"),
            {"email": "ghost@example.org"},
        )
        assert response.status_code == 302
        assert response.url.endswith("/account/recovery/sent/")
        # Kein Mail-Versand fuer unbekannte Adresse — Anti-Enumeration.
        assert len(mail.outbox) == 0

    def test_recovery_confirm_get_shows_form_without_unlocking(self, client, staff_user):
        """GET ist zustandsneutral: zeigt nur die Bestaetigungsseite, entsperrt nicht (Refs #1273)."""
        from core.services.security import build_recovery_token

        staff_user.email = "locked@example.org"
        staff_user.save(update_fields=["email"])
        _lock_account(staff_user)
        token = build_recovery_token(staff_user)

        response = client.get(reverse("core:lockout_recovery_confirm", kwargs={"token": token}))
        assert response.status_code == 200
        # Bestaetigungsseite mit POST-Formular — der GET aendert keinen Zustand.
        assert b"recovery-confirm-form" in response.content
        assert is_locked(staff_user) is True
        assert not AuditLog.objects.filter(user=staff_user, action=AuditLog.Action.LOGIN_UNLOCK).exists()

    def test_recovery_confirm_post_unlocks_account(self, client, staff_user):
        from core.services.security import build_recovery_token

        staff_user.email = "locked@example.org"
        staff_user.save(update_fields=["email"])
        _lock_account(staff_user)
        token = build_recovery_token(staff_user)

        response = client.post(
            reverse("core:lockout_recovery_confirm", kwargs={"token": token}),
            REMOTE_ADDR="203.0.113.211",
        )
        assert response.status_code == 302
        assert response.url.endswith("/login/?recovered=1")
        assert is_locked(staff_user) is False
        unlock_entry = AuditLog.objects.filter(user=staff_user, action=AuditLog.Action.LOGIN_UNLOCK).first()
        assert unlock_entry is not None
        assert unlock_entry.detail.get("trigger") == "recovery_token"
        assert unlock_entry.ip_address == "203.0.113.211"

    def test_recovery_token_is_single_use(self, client, staff_user):
        """Replay desselben Tokens im 30-Min-Fenster wird abgewiesen (Refs #1273)."""
        from core.services.security import build_recovery_token

        staff_user.email = "locked@example.org"
        staff_user.save(update_fields=["email"])
        _lock_account(staff_user)
        token = build_recovery_token(staff_user)
        confirm_url = reverse("core:lockout_recovery_confirm", kwargs={"token": token})

        first = client.post(confirm_url)
        assert first.status_code == 302

        # Zweiter POST mit demselben Token: abgewiesen, kein zweiter LOGIN_UNLOCK.
        second = client.post(confirm_url)
        assert second.status_code == 400
        assert AuditLog.objects.filter(user=staff_user, action=AuditLog.Action.LOGIN_UNLOCK).count() == 1

        # Auch ein GET-Replay zeigt die Invalid-Seite statt der Bestaetigung.
        third = client.get(confirm_url)
        assert third.status_code == 400

    def test_recovery_token_rejected_after_other_unlock(self, client, staff_user):
        """An den letzten Fehlversuch gebunden: eine andere Entsperrung verbraucht den Link (Refs #1273)."""
        from core.services.security import build_recovery_token
        from core.services.security import unlock as unlock_user

        staff_user.email = "locked@example.org"
        staff_user.save(update_fields=["email"])
        _lock_account(staff_user)
        token = build_recovery_token(staff_user)

        # Zwischenzeitliche Admin-/CLI-Entsperrung.
        unlock_user(staff_user, unlocked_by=None, trigger="admin")

        response = client.post(reverse("core:lockout_recovery_confirm", kwargs={"token": token}))
        assert response.status_code == 400

    def test_token_binds_to_latest_failed_login_uuid_anchor(self, staff_user):
        """Refs #1294: Anker ist die UUID des juengsten LOGIN_FAILED (kein int-Roundtrip).

        ``AuditLog.id`` ist eine UUID; der Token muss direkt (Service-Ebene) an
        den juengsten Fehlversuch binden und nach einer spaeteren Entsperrung
        verfallen — ohne von der frueheren ``int(uuid)``-Kodierung abzuhaengen.
        """
        from core.services.security import build_recovery_token
        from core.services.security import unlock as unlock_user
        from core.services.security.lockout_recovery import verify_recovery_token

        _lock_account(staff_user)  # echte LOGIN_FAILED-Eintraege mit UUID-PKs
        token = build_recovery_token(staff_user)
        assert verify_recovery_token(token) == staff_user
        unlock_user(staff_user, unlocked_by=None, trigger="admin")
        assert verify_recovery_token(token) is None

    def test_recovery_confirm_with_invalid_token_404s(self, client, staff_user):
        response = client.get(
            reverse(
                "core:lockout_recovery_confirm",
                kwargs={"token": "obviously-invalid-token-xxxx"},
            )
        )
        assert response.status_code == 400


@pytest.mark.django_db
class TestBackupCodeRecovery:
    """C: MFA-Backup-Code entsperrt den Account."""

    def test_get_backup_code_form(self, client):
        response = client.get(reverse("core:lockout_recovery_backup_code"))
        assert response.status_code == 200
        assert b'name="username"' in response.content
        assert b'name="backup_code"' in response.content

    def test_the_code_field_leaves_the_input_unchanged(self, client):
        """Codes are case-sensitive: no automatic capitals and no spell check (Refs #3365)."""
        html = client.get(reverse("core:lockout_recovery_backup_code")).content.decode()
        field = re.search(r'<input[^>]*name="backup_code"[^>]*>', html).group()
        assert 'autocapitalize="none"' in field
        assert 'spellcheck="false"' in field
        assert 'autocomplete="one-time-code"' in field

    def test_valid_backup_code_unlocks_and_consumes(self, client, staff_user):
        EncryptedTOTPDevice.objects.create(user=staff_user, name="test", confirmed=True)
        codes = generate_backup_codes(staff_user)
        _lock_account(staff_user)
        assert is_locked(staff_user) is True

        response = client.post(
            reverse("core:lockout_recovery_backup_code"),
            {"username": staff_user.username, "backup_code": codes[0]},
            REMOTE_ADDR="203.0.113.212",
        )
        assert response.status_code == 302
        assert response.url.endswith("/login/?recovered=1")
        assert is_locked(staff_user) is False

        # Audit: backup_codes_used + login_unlock
        actions = list(AuditLog.objects.filter(user=staff_user).values_list("action", flat=True))
        assert AuditLog.Action.LOGIN_UNLOCK in actions
        assert AuditLog.Action.BACKUP_CODES_USED in actions
        unlock_entry = AuditLog.objects.get(user=staff_user, action=AuditLog.Action.LOGIN_UNLOCK)
        assert unlock_entry.ip_address == "203.0.113.212"

    def test_invalid_backup_code_keeps_lockout(self, client, staff_user):
        EncryptedTOTPDevice.objects.create(user=staff_user, name="test", confirmed=True)
        generate_backup_codes(staff_user)
        _lock_account(staff_user)

        response = client.post(
            reverse("core:lockout_recovery_backup_code"),
            {"username": staff_user.username, "backup_code": "definitely-wrong"},
        )
        assert response.status_code == 200
        assert b"Code ung" in response.content  # "Code ungültig" (UTF-8)
        assert is_locked(staff_user) is True

    @pytest.mark.parametrize("failing", [AuditLog.Action.LOGIN_UNLOCK, AuditLog.Action.BACKUP_CODES_USED])
    def test_an_entry_that_cannot_be_written_leaves_code_and_lock_as_they_were(
        self, client, staff_user, monkeypatch, failing
    ):
        """Code, unlock and both entries take effect together or not at all (Refs #3365)."""
        EncryptedTOTPDevice.objects.create(user=staff_user, name="test", confirmed=True)
        code = generate_backup_codes(staff_user)[0]
        _lock_account(staff_user)
        data = {"username": staff_user.username, "backup_code": code}
        written = [AuditLog.Action.LOGIN_UNLOCK, AuditLog.Action.BACKUP_CODES_USED]
        entries = AuditLog.objects.filter(user=staff_user, action__in=written)
        original_save = AuditLog.save

        def fail_for_the_action(entry, *args, **kwargs):
            if entry.action == failing:
                raise RuntimeError("audit unavailable")
            return original_save(entry, *args, **kwargs)

        with monkeypatch.context() as fault:
            fault.setattr(AuditLog, "save", fail_for_the_action)
            with pytest.raises(RuntimeError, match="audit unavailable"):
                client.post(reverse("core:lockout_recovery_backup_code"), data)

        assert remaining_backup_codes(staff_user) == 10
        assert staff_user.staticdevice_set.get().last_used_at is None
        assert is_locked(staff_user) is True
        assert not entries.exists()

        assert client.post(reverse("core:lockout_recovery_backup_code"), data).status_code == 302
        assert remaining_backup_codes(staff_user) == 9
        assert is_locked(staff_user) is False
        assert sorted(entries.values_list("action", flat=True)) == sorted(written)

    @pytest.mark.parametrize("assigned", [True, False], ids=["assigned", "unassigned"])
    def test_a_code_of_a_system_account_stays_valid(self, client, super_admin_user, facility, assigned):
        """There is never a lock to remove, so the code is neither used up nor recorded as used (Refs #3365)."""
        if assigned:
            super_admin_user.facility = facility
            super_admin_user.save()
        EncryptedTOTPDevice.objects.create(user=super_admin_user, name="test", confirmed=True)
        code = generate_backup_codes(super_admin_user)[0]
        data = {"username": super_admin_user.username, "backup_code": code}
        before = AuditLog.objects.count()

        for _attempt in range(2):
            response = client.post(reverse("core:lockout_recovery_backup_code"), data)
            assert (response.status_code, response.url) == (302, "/login/?recovered=1")

        assert remaining_backup_codes(super_admin_user) == 10
        assert super_admin_user.staticdevice_set.get().last_used_at is None
        assert AuditLog.objects.count() == before

        client.force_login(super_admin_user)
        client.post(reverse("mfa_verify"), {"mode": "backup", "token": code})
        assert client.session["mfa_verified"] is True
        assert remaining_backup_codes(super_admin_user) == 9

    def test_the_answers_do_not_tell_a_system_account_from_another(self, client, super_admin_user, staff_user):
        """Right and wrong code get the same status, headers and page for both accounts (Refs #3365)."""

        def answers(user):
            EncryptedTOTPDevice.objects.create(user=user, name="test", confirmed=True)
            seen = []
            for code in (generate_backup_codes(user)[0], "A" * 22):
                data = {"username": user.username, "backup_code": code}
                with CaptureQueriesContext(connection) as queries:
                    response = DjangoTestClient().post(reverse("core:lockout_recovery_backup_code"), data)
                html = response.content.decode().replace(user.username, "").replace(code, "")
                html = re.sub(r'name="csrfmiddlewaretoken" value="[^"]*"', "", html)
                headers = {name: re.sub(r"nonce-[^']*", "", value) for name, value in response.headers.items()}
                headers.pop("Content-Length", None)
                seen.append(
                    (response.status_code, headers, sorted(response.cookies), re.sub(r'nonce="[^"]*"', "", html))
                )
            return seen, len(queries)

        assert answers(super_admin_user) == answers(staff_user)

    @pytest.mark.parametrize("role", [role for role in User.Role if role != User.Role.SUPER_ADMIN])
    def test_a_code_of_any_other_role_is_used_up_without_a_lock(self, client, staff_user, role):
        staff_user.role = role
        staff_user.save()
        EncryptedTOTPDevice.objects.create(user=staff_user, name="test", confirmed=True)
        code = generate_backup_codes(staff_user)[0]
        assert is_locked(staff_user) is False

        data = {"username": staff_user.username, "backup_code": code}
        response = client.post(reverse("core:lockout_recovery_backup_code"), data)

        assert (response.status_code, response.url) == (302, "/login/?recovered=1")
        assert remaining_backup_codes(staff_user) == 9
        for action in (AuditLog.Action.LOGIN_UNLOCK, AuditLog.Action.BACKUP_CODES_USED):
            assert AuditLog.objects.filter(user=staff_user, action=action).count() == 1

    def test_unknown_user_renders_same_invalid_response(self, client, db):
        # Anti-Enumeration: gleiche Antwort wie falscher Code.
        response = client.post(
            reverse("core:lockout_recovery_backup_code"),
            {"username": "ghost", "backup_code": "anycode"},
        )
        assert response.status_code == 200
        assert b"Code ung" in response.content


@pytest.mark.django_db(transaction=True)
@pytest.mark.postgres
class TestRecoveryTokenConsumptionRace:
    """Refs #2111: Derselbe Recovery-Token hat parallel genau einen Gewinner.

    Die Barrier erzwingt den Vorzustand deterministisch. Nach dem Fix laeuft
    der Guard als Naturrennen; seine Schutzwirkung ist zusaetzlich durch die
    Mutantensonde ohne Anker-Re-Check unter dem User-Lock belegt.
    """

    def test_concurrent_posts_create_one_unlock_and_reject_loser(self, staff_user):
        from core.services.security import build_recovery_token
        from core.services.security.lockout_recovery import verify_recovery_token as real_verify

        _lock_account(staff_user)
        token = build_recovery_token(staff_user)
        url = reverse("core:lockout_recovery_confirm", kwargs={"token": token})
        ready = threading.Barrier(2, timeout=20)
        both_verified = threading.Barrier(2, timeout=20)
        statuses = [None, None]
        errors = []

        def synchronized_verify(candidate):
            user = real_verify(candidate)
            if user is not None:
                # Im alten View-Pfad muessen beide Checks abgeschlossen sein,
                # bevor einer den zustandsaendernden Unlock erreicht.
                both_verified.wait(timeout=20)
            return user

        def worker(slot):
            try:
                connection.close()
                ready.wait(timeout=20)
                http = DjangoTestClient()
                response = http.post(url, REMOTE_ADDR=f"203.0.113.21{slot}")
                statuses[slot] = response.status_code
            except Exception as exc:  # pragma: no cover - Sammelassertion
                errors.append(exc)
            finally:
                close_old_connections()

        with mock.patch("core.views.lockout_recovery.verify_recovery_token", side_effect=synchronized_verify):
            threads = [threading.Thread(target=worker, args=(slot,)) for slot in (0, 1)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)

        assert not any(thread.is_alive() for thread in threads), "Deadlock beim parallelen Recovery-Token-Consume"
        assert not errors, f"Worker-Fehler: {errors!r}"
        assert sorted(statuses) == [302, 400], statuses
        unlocks = AuditLog.objects.filter(user=staff_user, action=AuditLog.Action.LOGIN_UNLOCK)
        assert unlocks.count() == 1
        assert unlocks.get().ip_address in {"203.0.113.210", "203.0.113.211"}


def _recovered_accounts_from_outbox():
    """Resolve the account of every unlock link that was mailed."""
    import re

    from core.services.security import verify_recovery_token

    accounts = []
    for message in mail.outbox:
        match = re.search(r"/account/recovery/confirm/([^/\s]+)/", message.body)
        assert match, message.body
        accounts.append(verify_recovery_token(match.group(1)))
    return accounts


@pytest.mark.django_db
class TestRecoveryMailForSharedAddress:
    """An address shared by several active accounts mails one link per locked account."""

    SHARED = "shared@example.org"

    def _share_address(self, *users):
        for user in users:
            user.email = self.SHARED
            user.save(update_fields=["email"])
        return sorted(users, key=lambda user: user.pk)

    def _request(self, client):
        response = client.post(reverse("core:lockout_recovery_request"), {"email": self.SHARED})
        assert response.status_code == 302
        assert response.url.endswith("/account/recovery/sent/")

    def test_only_the_locked_account_gets_a_link(self, client, staff_user, second_facility_user):
        unlocked, locked = self._share_address(staff_user, second_facility_user)
        _lock_account(locked)

        self._request(client)

        assert _recovered_accounts_from_outbox() == [locked]
        requested = AuditLog.objects.filter(
            action=AuditLog.Action.PASSWORD_RESET_REQUESTED, detail__flow="lockout_recovery_token"
        )
        assert list(requested.values_list("user_id", flat=True)) == [locked.pk]

    def test_every_locked_account_gets_its_own_link(self, client, staff_user, second_facility_user):
        first, second = self._share_address(staff_user, second_facility_user)
        _lock_account(first)
        _lock_account(second)

        self._request(client)

        assert _recovered_accounts_from_outbox() == [first, second]
        assert all(message.to == [self.SHARED] for message in mail.outbox)

    def test_unique_address_still_gets_one_link(self, client, staff_user):
        staff_user.email = "unique@example.org"
        staff_user.save(update_fields=["email"])

        response = client.post(reverse("core:lockout_recovery_request"), {"email": "unique@example.org"})

        assert response.status_code == 302
        assert _recovered_accounts_from_outbox() == [staff_user]


@pytest.mark.django_db
@pytest.mark.postgres
class TestRecoveryMailForSharedAddressUnderAppRole:
    """The anonymous request must see the lock under the row-level security of the app role."""

    def test_only_the_locked_account_gets_a_link(
        self,
        client,
        staff_user,
        second_facility_user,
        rls_test_role,  # noqa: F811
    ):
        unlocked, locked = sorted((staff_user, second_facility_user), key=lambda user: user.pk)
        for user in (unlocked, locked):
            user.email = "shared-rls@example.org"
            user.save(update_fields=["email"])
        _lock_account(locked)

        with as_rls_role(rls_test_role, facility_id=""):
            response = client.post(reverse("core:lockout_recovery_request"), {"email": "shared-rls@example.org"})

        assert response.status_code == 302
        assert _recovered_accounts_from_outbox() == [locked]
        requested = AuditLog.objects.filter(
            action=AuditLog.Action.PASSWORD_RESET_REQUESTED, detail__flow="lockout_recovery_token"
        )
        assert list(requested.values_list("user_id", "facility_id")) == [(locked.pk, locked.facility_id)]


@pytest.mark.django_db
@pytest.mark.postgres
class TestRecoveryLinkAfterEarlierUnlockUnderAppRole:
    """A fresh link must unlock an account that was already unlocked once before."""

    def test_fresh_link_unlocks_a_relocked_account(
        self,
        client,
        staff_user,
        rls_test_role,  # noqa: F811
    ):
        from core.services.security.login_lockout import unlock

        staff_user.email = "relocked@example.org"
        staff_user.save(update_fields=["email"])
        _lock_account(staff_user)
        unlock(staff_user, unlocked_by=None, trigger="admin")
        assert not is_locked(staff_user)
        _lock_account(staff_user)
        assert is_locked(staff_user)

        with as_rls_role(rls_test_role, facility_id=""):
            requested = client.post(reverse("core:lockout_recovery_request"), {"email": "relocked@example.org"})
        assert requested.status_code == 302
        assert len(mail.outbox) == 1
        token = re.search(r"/account/recovery/confirm/([^/\s]+)/", mail.outbox[0].body).group(1)

        with as_rls_role(rls_test_role, facility_id=""):
            confirmed = DjangoTestClient().post(reverse("core:lockout_recovery_confirm", kwargs={"token": token}))

        assert confirmed.status_code == 302
        assert not is_locked(staff_user)
        unlocks = AuditLog.objects.filter(user=staff_user, action=AuditLog.Action.LOGIN_UNLOCK)
        assert sorted(unlocks.values_list("detail__trigger", flat=True)) == ["admin", "recovery_token"]
