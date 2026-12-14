"""Per-account cooldown for password-reset and unlock mails (Refs #3232).

A caller can request either mail for a known address as often as the IP
limit allows. Each account and flow therefore gets at most one mail per
cooldown; the answer to the caller never shows whether a mail went out.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.cache import cache
from django.urls import reverse

from core.forms.password_reset import CooldownPasswordResetForm
from core.models import AuditLog
from core.services.security import verify_recovery_token
from tests.test_lockout_recovery import EXPLODING_MAILERS, _lock_account

pytestmark = pytest.mark.django_db

COOLDOWN = 15 * 60
RESET_URL = "/password-reset/"


@pytest.fixture(autouse=True)
def _isolated_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def cache_clock(monkeypatch):
    """Drive the expiry of cache entries without touching any other clock."""
    clock = SimpleNamespace(now=1_000_000.0)
    fake_time = SimpleNamespace(time=lambda: clock.now)
    monkeypatch.setattr("django.core.cache.backends.base.time", fake_time)
    monkeypatch.setattr("django.core.cache.backends.locmem.time", fake_time)
    return clock


def _with_address(user, address):
    user.email = address
    user.save(update_fields=["email"])
    return user


def _request_reset(client, address, ip="10.61.0.1"):
    return client.post(RESET_URL, {"email": address}, REMOTE_ADDR=ip)


def _request_unlock(client, address, ip="10.62.0.1"):
    return client.post(reverse("core:lockout_recovery_request"), {"email": address}, REMOTE_ADDR=ip)


def _answer(response):
    return response.status_code, response.get("Location")


def _reset_audit_rows():
    return AuditLog.objects.filter(action=AuditLog.Action.PASSWORD_RESET_REQUESTED, detail__has_key="email_hash")


def _unlock_audit_rows():
    return AuditLog.objects.filter(
        action=AuditLog.Action.PASSWORD_RESET_REQUESTED, detail__flow="lockout_recovery_token"
    )


@pytest.mark.parametrize("send_request", [_request_reset, _request_unlock])
def test_zero_deliveries_allow_retry_until_one_mail_is_sent(client, staff_user, monkeypatch, send_request):
    address = "retry@example.org"
    _with_address(staff_user, address)
    _lock_account(staff_user)
    with monkeypatch.context() as patch:
        patch.setattr("django.core.mail.backends.locmem.EmailBackend.send_messages", lambda self, messages: 0)
        first = send_request(client, address)

    retry = send_request(client, address)
    repeated = send_request(client, address)
    assert _answer(first) == _answer(retry) == _answer(repeated)
    assert [message.to for message in mail.outbox] == [[address]]


class TestPasswordResetCooldown:
    def test_second_request_within_the_cooldown_sends_nothing_and_answers_alike(self, client, staff_user):
        _with_address(staff_user, "reset-repeat@example.org")

        first = _request_reset(client, "reset-repeat@example.org")
        second = _request_reset(client, "reset-repeat@example.org", ip="10.61.0.2")

        assert len(mail.outbox) == 1
        assert _answer(second) == _answer(first) == (302, reverse("password_reset_done"))

    def test_cooldown_ends_after_fifteen_minutes(self, client, staff_user, cache_clock):
        _with_address(staff_user, "reset-expiry@example.org")
        _request_reset(client, "reset-expiry@example.org")

        cache_clock.now += COOLDOWN - 1
        _request_reset(client, "reset-expiry@example.org", ip="10.61.0.2")
        assert len(mail.outbox) == 1

        cache_clock.now += 1
        _request_reset(client, "reset-expiry@example.org", ip="10.61.0.3")
        assert len(mail.outbox) == 2

    def test_link_of_the_first_mail_stays_valid_through_the_cooldown(self, client, staff_user):
        _with_address(staff_user, "reset-link@example.org")
        _request_reset(client, "reset-link@example.org")
        _request_reset(client, "reset-link@example.org", ip="10.61.0.2")

        (message,) = mail.outbox
        token = re.search(r"/password-reset/[^/\s]+/([^/\s]+)/", message.body).group(1)
        staff_user.refresh_from_db()
        assert default_token_generator.check_token(staff_user, token)

    def test_cooldown_never_outlasts_a_shorter_reset_link(self, client, staff_user, cache_clock, settings):
        settings.PASSWORD_RESET_TIMEOUT = 10 * 60
        _with_address(staff_user, "reset-short@example.org")
        _request_reset(client, "reset-short@example.org")

        cache_clock.now += 10 * 60 - 1
        _request_reset(client, "reset-short@example.org", ip="10.61.0.2")
        assert len(mail.outbox) == 1

        cache_clock.now += 1
        _request_reset(client, "reset-short@example.org", ip="10.61.0.3")
        assert len(mail.outbox) == 2

    def test_changed_address_gets_a_mail_within_the_cooldown(self, client, staff_user):
        """The earlier link no longer works once the address changed."""
        _with_address(staff_user, "reset-old@example.org")
        _request_reset(client, "reset-old@example.org")

        _with_address(staff_user, "reset-new@example.org")
        _request_reset(client, "reset-new@example.org", ip="10.61.0.2")

        assert [message.to for message in mail.outbox] == [["reset-old@example.org"], ["reset-new@example.org"]]

    def test_other_account_is_not_held_back(self, client, staff_user, second_facility_user):
        _with_address(staff_user, "reset-first@example.org")
        _with_address(second_facility_user, "reset-second@example.org")

        _request_reset(client, "reset-first@example.org")
        _request_reset(client, "reset-second@example.org", ip="10.61.0.2")

        assert [message.to for message in mail.outbox] == [["reset-first@example.org"], ["reset-second@example.org"]]

    def test_shared_address_mails_each_account_once(self, client, staff_user, second_facility_user):
        for user in (staff_user, second_facility_user):
            _with_address(user, "reset-shared@example.org")

        _request_reset(client, "reset-shared@example.org")
        _request_reset(client, "reset-shared@example.org", ip="10.61.0.2")

        assert len(mail.outbox) == 2

    def test_shared_address_counts_each_account_and_keeps_multipart_mail(
        self, staff_user, second_facility_user, settings
    ):
        address = "reset-shared@example.org"
        for user in (staff_user, second_facility_user):
            _with_address(user, address)
        templates = {"subject": "Reset\n {{ domain }}", "body": "Hello {{ user.pk }}", "html": "<p>{{ user.pk }}</p>"}
        settings.TEMPLATES = [
            {
                "BACKEND": "django.template.backends.django.DjangoTemplates",
                "OPTIONS": {"loaders": [("django.template.loaders.locmem.Loader", templates)]},
            }
        ]

        for sent, suppressed in ((2, 0), (0, 2)):
            form = CooldownPasswordResetForm({"email": address})
            assert form.is_valid()
            assert form.suppression_to_audit is False
            form.save(
                domain_override="reset.example.org",
                from_email="support@example.org",
                subject_template_name="subject",
                email_template_name="body",
                html_email_template_name="html",
            )
            assert (form.mails_attempted, form.mails_suppressed) == (sent, suppressed)
            assert form.suppression_to_audit is bool(suppressed)

        assert len(mail.outbox) == 2
        messages = {msg.body: msg for msg in mail.outbox}
        for user in (staff_user, second_facility_user):
            msg = messages[f"Hello {user.pk}"]
            assert msg.to == [address]
            assert msg.from_email == "support@example.org"
            assert msg.subject == "Reset reset.example.org"
            assert msg.alternatives == [(f"<p>{user.pk}</p>", "text/html")]

    def test_failed_delivery_starts_no_cooldown(self, client, staff_user, settings):
        _with_address(staff_user, "reset-relay@example.org")
        mailers = settings.MAILERS
        settings.MAILERS = EXPLODING_MAILERS
        _request_reset(client, "reset-relay@example.org")
        assert mail.outbox == []

        settings.MAILERS = mailers
        _request_reset(client, "reset-relay@example.org", ip="10.61.0.2")
        assert len(mail.outbox) == 1

    def test_unknown_address_answers_and_audits_as_before(self, client, staff_user, db):
        _with_address(staff_user, "reset-known@example.org")
        known = _request_reset(client, "reset-known@example.org")

        unknown = [_request_reset(client, "reset-nobody@example.org", ip=f"10.61.1.{n}") for n in (1, 2)]

        assert len(mail.outbox) == 1
        assert {_answer(response) for response in unknown} == {_answer(known)}
        assert _reset_audit_rows().filter(user__isnull=True).count() == 2

    def test_suppressed_requests_leave_one_audit_row_per_cooldown(self, client, staff_user):
        _with_address(staff_user, "reset-audit@example.org")

        for n in range(4):
            _request_reset(client, "reset-audit@example.org", ip=f"10.61.2.{n + 1}")

        rows = list(_reset_audit_rows().order_by("timestamp").values_list("user_id", "detail"))
        assert [user_id for user_id, _ in rows] == [staff_user.pk, staff_user.pk]
        assert "reason" not in rows[0][1]
        assert rows[1][1]["reason"] == "mail_cooldown"
        assert rows[0][1]["email_hash"] == rows[1][1]["email_hash"]

    def test_ip_limit_still_applies(self, client, staff_user, ratelimit_enabled):
        for n in range(5):
            assert _request_reset(client, f"reset-ip-{n}@example.org").status_code == 302
        assert _request_reset(client, "reset-ip-5@example.org").status_code == 429


class TestUnlockMailCooldown:
    def test_second_request_within_the_cooldown_sends_nothing_and_answers_alike(self, client, staff_user):
        _with_address(staff_user, "unlock-repeat@example.org")
        _lock_account(staff_user)

        first = _request_unlock(client, "unlock-repeat@example.org")
        second = _request_unlock(client, "unlock-repeat@example.org", ip="10.62.0.2")

        assert len(mail.outbox) == 1
        assert _answer(second) == _answer(first) == (302, reverse("core:lockout_recovery_sent"))

    def test_cooldown_ends_after_fifteen_minutes(self, client, staff_user, cache_clock):
        _with_address(staff_user, "unlock-expiry@example.org")
        _request_unlock(client, "unlock-expiry@example.org")

        cache_clock.now += COOLDOWN - 1
        _request_unlock(client, "unlock-expiry@example.org", ip="10.62.0.2")
        assert len(mail.outbox) == 1

        cache_clock.now += 1
        _request_unlock(client, "unlock-expiry@example.org", ip="10.62.0.3")
        assert len(mail.outbox) == 2

    def test_used_link_allows_a_fresh_one_within_the_cooldown(self, client, staff_user):
        """Once the mailed link unlocked the account it is spent; a new lock needs a new link."""
        _with_address(staff_user, "unlock-reuse@example.org")
        _lock_account(staff_user)
        _request_unlock(client, "unlock-reuse@example.org")
        token = re.search(r"/account/recovery/confirm/([^/\s]+)/", mail.outbox[0].body).group(1)
        client.post(reverse("core:lockout_recovery_confirm", kwargs={"token": token}), REMOTE_ADDR="10.62.0.9")
        _lock_account(staff_user)

        _request_unlock(client, "unlock-reuse@example.org", ip="10.62.0.2")

        assert len(mail.outbox) == 2
        fresh = re.search(r"/account/recovery/confirm/([^/\s]+)/", mail.outbox[1].body).group(1)
        assert verify_recovery_token(fresh) == staff_user

    def test_other_account_is_not_held_back(self, client, staff_user, second_facility_user):
        _with_address(staff_user, "unlock-first@example.org")
        _with_address(second_facility_user, "unlock-second@example.org")

        _request_unlock(client, "unlock-first@example.org")
        _request_unlock(client, "unlock-second@example.org", ip="10.62.0.2")

        assert [message.to for message in mail.outbox] == [["unlock-first@example.org"], ["unlock-second@example.org"]]

    def test_failed_delivery_starts_no_cooldown(self, client, staff_user, settings):
        _with_address(staff_user, "unlock-relay@example.org")
        mailers = settings.MAILERS
        settings.MAILERS = EXPLODING_MAILERS
        _request_unlock(client, "unlock-relay@example.org")
        assert mail.outbox == []

        settings.MAILERS = mailers
        _request_unlock(client, "unlock-relay@example.org", ip="10.62.0.2")
        assert len(mail.outbox) == 1

    def test_unknown_address_answers_as_before(self, client, staff_user):
        _with_address(staff_user, "unlock-known@example.org")
        known = _request_unlock(client, "unlock-known@example.org")

        unknown = _request_unlock(client, "unlock-nobody@example.org", ip="10.62.1.1")

        assert len(mail.outbox) == 1
        assert _answer(unknown) == _answer(known)
        assert _unlock_audit_rows().count() == 1

    def test_suppressed_requests_leave_one_audit_row_per_cooldown(self, client, staff_user):
        _with_address(staff_user, "unlock-audit@example.org")

        for n in range(4):
            _request_unlock(client, "unlock-audit@example.org", ip=f"10.62.2.{n + 1}")

        details = list(
            _unlock_audit_rows().filter(user=staff_user).order_by("timestamp").values_list("detail", flat=True)
        )
        assert details == [
            {"flow": "lockout_recovery_token"},
            {"flow": "lockout_recovery_token", "reason": "mail_cooldown"},
        ]

    def test_ip_limit_still_applies(self, client, staff_user, ratelimit_enabled):
        for n in range(5):
            assert _request_unlock(client, f"unlock-ip-{n}@example.org").status_code == 302
        assert _request_unlock(client, "unlock-ip-5@example.org").status_code == 429


def _fail_login(client, user, times=1):
    for _ in range(times):
        client.post("/login/", {"username": user.username, "password": "wrong"}, REMOTE_ADDR="10.63.0.1")


def _unlock_links():
    return [re.search(r"/account/recovery/confirm/([^/\s]+)/", message.body).group(1) for message in mail.outbox]


class TestUnlockCooldownKeepsAWorkingLink:
    """A link that is already spent when mailed must not hold back a working one.

    The unlock token is spent once an unlock is newer than the latest failed
    login it anchors on. Without a failed login since the last unlock, the
    mailed link is dead from the start.
    """

    ADDRESS = "unlock-dead@example.org"

    def _unlocked_once(self, user):
        from core.services.security import unlock

        _with_address(user, self.ADDRESS)
        _lock_account(user)
        unlock(user, unlocked_by=None, trigger="admin")

    def test_lock_after_a_dead_link_gets_a_working_link_at_once(self, client, staff_user):
        from core.services.security import is_locked

        self._unlocked_once(staff_user)
        _request_unlock(client, self.ADDRESS)
        assert verify_recovery_token(_unlock_links()[0]) is None  # spent when mailed

        _fail_login(client, staff_user, times=10)
        assert is_locked(staff_user)
        _request_unlock(client, self.ADDRESS, ip="10.62.0.2")

        assert len(mail.outbox) == 2
        client.post(
            reverse("core:lockout_recovery_confirm", kwargs={"token": _unlock_links()[1]}), REMOTE_ADDR="10.62.0.9"
        )
        assert not is_locked(staff_user)

    def test_repeated_requests_without_lock_send_one_mail(self, client, staff_user):
        self._unlocked_once(staff_user)

        for n in range(3):
            _request_unlock(client, self.ADDRESS, ip=f"10.62.3.{n + 1}")

        assert len(mail.outbox) == 1

    def test_repeated_requests_with_lock_send_one_working_link(self, client, staff_user):
        self._unlocked_once(staff_user)
        _fail_login(client, staff_user, times=10)

        for n in range(3):
            _request_unlock(client, self.ADDRESS, ip=f"10.62.4.{n + 1}")

        assert len(mail.outbox) == 1
        assert verify_recovery_token(_unlock_links()[0]) == staff_user

    def test_alternating_failed_login_and_request_sends_at_most_two_mails(self, client, staff_user):
        self._unlocked_once(staff_user)

        for n in range(6):
            _request_unlock(client, self.ADDRESS, ip=f"10.62.5.{n + 1}")
            _fail_login(client, staff_user)

        assert len(mail.outbox) == 2

    def test_last_mailed_link_works_after_every_held_back_request_while_locked(self, client, staff_user):
        """Invariant over a mixed sequence: a held-back request never leaves only a dead link."""
        from core.services.security import is_locked

        self._unlocked_once(staff_user)
        steps = ["request", "fail10", "request", "request", "fail1", "request", "use", "request"]
        steps += ["fail10", "request", "request", "fail1", "request"]
        for n, step in enumerate(steps):
            if step.startswith("fail"):
                _fail_login(client, staff_user, times=int(step[4:]))
            elif step == "use":
                token = _unlock_links()[-1]
                client.post(reverse("core:lockout_recovery_confirm", kwargs={"token": token}), REMOTE_ADDR="10.62.6.99")
            else:
                sent = len(mail.outbox)
                _request_unlock(client, self.ADDRESS, ip=f"10.62.6.{n + 1}")
                if len(mail.outbox) == sent and is_locked(staff_user):
                    assert verify_recovery_token(_unlock_links()[-1]) == staff_user, (n, steps[: n + 1])


class TestFlowsAreSeparate:
    def test_reset_mail_does_not_hold_back_the_unlock_mail(self, client, staff_user):
        _with_address(staff_user, "both-flows@example.org")

        _request_reset(client, "both-flows@example.org")
        _request_unlock(client, "both-flows@example.org")

        assert len(mail.outbox) == 2
        assert "/password-reset/" in mail.outbox[0].body
        assert "/account/recovery/confirm/" in mail.outbox[1].body

    def test_unlock_mail_does_not_hold_back_the_reset_mail(self, client, staff_user):
        _with_address(staff_user, "both-flows-reverse@example.org")

        _request_unlock(client, "both-flows-reverse@example.org")
        _request_reset(client, "both-flows-reverse@example.org")

        assert len(mail.outbox) == 2
        assert "/account/recovery/confirm/" in mail.outbox[0].body
        assert "/password-reset/" in mail.outbox[1].body


def test_cooldown_is_one_named_setting(settings):
    assert settings.RECOVERY_MAIL_COOLDOWN_SECONDS == COOLDOWN
