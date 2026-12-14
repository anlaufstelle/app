"""Shared cooldowns and their suppression audits across workers (Refs #3232)."""

from uuid import UUID

import pytest
from django.core.cache import cache

from core.models import AuditLog, User
from core.services.security import unlock
from core.services.security.recovery_mail import RESET_FLOW, UNLOCK_FLOW, claim_mail, first_suppression, release_mail
from tests.test_recovery_mail_cooldown_redis import redis_server  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db


def test_suppression_expires_with_each_flows_own_link_or_cooldown(redis_server, staff_user, settings):  # noqa: F811
    settings.PASSWORD_RESET_TIMEOUT = 3
    settings.RECOVERY_MAIL_COOLDOWN_SECONDS = 9

    for flow in (RESET_FLOW, UNLOCK_FLOW):
        assert claim_mail(flow, staff_user)
        assert not claim_mail(flow, staff_user)
        assert first_suppression(flow, staff_user)

    redis_server.now = 2
    for flow in (RESET_FLOW, UNLOCK_FLOW):
        assert not first_suppression(flow, staff_user)

    redis_server.now = 3
    assert claim_mail(RESET_FLOW, staff_user)
    assert not claim_mail(RESET_FLOW, staff_user)
    assert first_suppression(RESET_FLOW, staff_user)
    assert not claim_mail(UNLOCK_FLOW, staff_user)
    assert not first_suppression(UNLOCK_FLOW, staff_user)

    redis_server.now = 9
    assert claim_mail(UNLOCK_FLOW, staff_user)
    assert not claim_mail(UNLOCK_FLOW, staff_user)
    assert first_suppression(UNLOCK_FLOW, staff_user)


@pytest.mark.usefixtures("redis_server")
def test_default_unlock_slot_is_the_working_link_for_claim_audit_and_release(staff_user):
    assert claim_mail(UNLOCK_FLOW, staff_user, link_works=True)
    assert not claim_mail(UNLOCK_FLOW, staff_user)
    assert first_suppression(UNLOCK_FLOW, staff_user, link_works=True)
    assert not first_suppression(UNLOCK_FLOW, staff_user)

    assert claim_mail(UNLOCK_FLOW, staff_user, link_works=False)
    assert not claim_mail(UNLOCK_FLOW, staff_user, link_works=False)
    assert first_suppression(UNLOCK_FLOW, staff_user, link_works=False)
    assert not first_suppression(UNLOCK_FLOW, staff_user, link_works=False)

    release_mail(UNLOCK_FLOW, staff_user)
    assert claim_mail(UNLOCK_FLOW, staff_user, link_works=True)
    assert not claim_mail(UNLOCK_FLOW, staff_user, link_works=False)


@pytest.mark.usefixtures("redis_server")
def test_unlocking_a_colleague_does_not_restart_the_mail_or_audit_window(staff_user, lead_user):
    assert claim_mail(UNLOCK_FLOW, staff_user)
    assert not claim_mail(UNLOCK_FLOW, staff_user)
    assert first_suppression(UNLOCK_FLOW, staff_user)

    unlock(lead_user, unlocked_by=None, trigger="admin")
    assert not claim_mail(UNLOCK_FLOW, staff_user)
    assert not first_suppression(UNLOCK_FLOW, staff_user)

    unlock(staff_user, unlocked_by=None, trigger="admin")
    assert claim_mail(UNLOCK_FLOW, staff_user)
    assert not claim_mail(UNLOCK_FLOW, staff_user)
    assert first_suppression(UNLOCK_FLOW, staff_user)


@pytest.mark.usefixtures("redis_server")
@pytest.mark.parametrize(
    ("working", "digest"),
    [
        (True, "6e95a123491475411248debf6141628141587e8af55de47b1b3a52b763bbdea8"),
        (False, "4f814ad4ba94e8594cfdae0a1fe9645ca2ebf0554eaf01151778d20f137041ec"),
    ],
)
def test_a_second_worker_honours_existing_unlock_mail_and_audit_markers(facility, working, digest):
    # Fixed compatibility vectors for a second worker joining a shared cache.
    # No previous unlock for the working link, one specific unlock for the spent link.
    user = User.objects.create_user(pk=83232, username="cooldown-worker", facility=facility)
    if not working:
        AuditLog.objects.create(
            pk=UUID("00000000-0000-4000-8000-000000003232"),
            action=AuditLog.Action.LOGIN_UNLOCK,
            facility=facility,
            user=user,
        )
    cache.set("recovery-mail-sent:" + digest, True, timeout=60)
    cache.set("recovery-mail-suppressed:" + digest, True, timeout=60)

    assert not claim_mail(UNLOCK_FLOW, user, link_works=working)
    assert not first_suppression(UNLOCK_FLOW, user, link_works=working)
    assert claim_mail(UNLOCK_FLOW, user, link_works=not working)


@pytest.mark.parametrize("flow", [RESET_FLOW, UNLOCK_FLOW])
def test_late_suppression_does_not_hide_the_next_windows_audit(flow, redis_server, staff_user, settings):  # noqa: F811
    settings.RECOVERY_MAIL_COOLDOWN_SECONDS = 30
    for start, first_repeat in ((0, 20), (30, 31)):
        redis_server.now = start
        assert claim_mail(flow, staff_user)
        redis_server.now = first_repeat
        assert not claim_mail(flow, staff_user)
        assert first_suppression(flow, staff_user)
        assert not first_suppression(flow, staff_user)


@pytest.mark.usefixtures("redis_server")
def test_delivery_failure_after_unlock_preserves_the_next_reservation(client, staff_user, monkeypatch):
    from tests.test_lockout_recovery import _lock_account
    from tests.test_recovery_mail_cooldown import _request_unlock, _with_address

    _with_address(staff_user, "delivery@example.org")
    _lock_account(staff_user)
    deliveries = []

    def delayed_failure(*args, **kwargs):
        unlock(staff_user, unlocked_by=None, trigger="admin")
        _lock_account(staff_user)
        deliveries.append(claim_mail(UNLOCK_FLOW, staff_user))
        return 0

    monkeypatch.setattr("core.views.lockout_recovery.send_mail", delayed_failure)
    assert _request_unlock(client, staff_user.email).status_code == 302
    assert deliveries == [True]
    assert not claim_mail(UNLOCK_FLOW, staff_user)


@pytest.mark.usefixtures("redis_server")
def test_no_pending_mail_leaves_no_audit_marker(staff_user):
    assert not first_suppression(RESET_FLOW, staff_user)
    assert claim_mail(RESET_FLOW, staff_user)
    assert first_suppression(RESET_FLOW, staff_user)
    release_mail(RESET_FLOW, staff_user)
    assert claim_mail(RESET_FLOW, staff_user)
    assert first_suppression(RESET_FLOW, staff_user)


@pytest.mark.usefixtures("redis_server")
def test_unlock_during_verification_keeps_the_new_window_available(client, staff_user, monkeypatch):
    from core.services.security import verify_recovery_token
    from tests.test_lockout_recovery import _lock_account
    from tests.test_recovery_mail_cooldown import _request_unlock, _with_address

    _with_address(staff_user, "verification@example.org")
    _lock_account(staff_user)

    def verify_then_unlock(token):
        result = verify_recovery_token(token)
        assert result == staff_user
        unlock(staff_user, unlocked_by=None, trigger="admin")
        return result

    monkeypatch.setattr("core.views.lockout_recovery.verify_recovery_token", verify_then_unlock)
    assert _request_unlock(client, staff_user.email).status_code == 302
    assert claim_mail(UNLOCK_FLOW, staff_user)
