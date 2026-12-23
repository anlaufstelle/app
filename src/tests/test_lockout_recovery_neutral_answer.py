"""An unlock link that does not apply gets one answer, whatever the account is (Refs #3330).

A system account is never locked, so its link unlocks nothing. The page must
not report success, and it must not tell the account apart from an ordinary
one whose link is already used.
"""

import re

import pytest
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import AuditLog, User
from core.services.security import lockout_recovery, unlock
from core.services.security.login_lockout import LOCKOUT_THRESHOLD, is_locked
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgres]
IP = "192.0.2.34"
SYSTEM_EMAIL = "system@example.org"
ORDINARY_EMAIL = "ordinary@example.org"


@pytest.fixture(autouse=True)
def _isolated_cache():
    cache.clear()
    yield
    cache.clear()


def _account(facility, username, email, role):
    user = User.objects.create_user(username=username, email=email, role=role, facility=facility)
    for _ in range(LOCKOUT_THRESHOLD):
        AuditLog.objects.create(
            user=user, facility=user.audit_facility, action=AuditLog.Action.LOGIN_FAILED, ip_address=IP
        )
    return user


@pytest.fixture(params=["assigned", "unassigned", "promoted"])
def system_account(request, facility):
    """``promoted`` was an ordinary account when its link was mailed."""
    role = User.Role.STAFF if request.param == "promoted" else User.Role.SUPER_ADMIN
    user = _account(facility if request.param != "unassigned" else None, "system-account", SYSTEM_EMAIL, role)
    user.promoted_after_the_mail = request.param == "promoted"
    return user


@pytest.fixture
def spent_link(client, facility, mailoutbox):
    """Link of an ordinary account that was unlocked some other way in the meantime."""
    user = _account(facility, "ordinary-account", ORDINARY_EMAIL, User.Role.STAFF)
    path = _mailed_link(client, mailoutbox, user)
    unlock(user, unlocked_by=None)
    return path


def _mailed_link(client, mailoutbox, user):
    response = client.post(reverse("core:lockout_recovery_request"), {"email": user.email}, REMOTE_ADDR=IP)
    assert response.status_code == 302
    return re.search(r"/account/recovery/confirm/[^/\s]+/", mailoutbox[-1].body).group()


def _answer(response):
    """What the reader of the page gets; the script nonce differs in every answer."""
    html = re.sub(r'nonce="[^"]*"', "", response.content.decode())
    texts = [str(message) for message in get_messages(response.wsgi_request)]
    return response.status_code, response.headers.get("Location"), texts, html


@pytest.mark.parametrize("method", ["get", "post"])
def test_a_link_without_effect_gets_the_answer_of_a_used_one(
    client,
    system_account,
    spent_link,
    mailoutbox,
    rls_test_role,  # noqa: F811
    method,
):
    path = _mailed_link(client, mailoutbox, system_account)
    if system_account.promoted_after_the_mail:
        system_account.role = User.Role.SUPER_ADMIN
        system_account.save()
    call = getattr(client, method)
    with as_rls_role(rls_test_role, facility_id=""):
        used = _answer(call(spent_link, REMOTE_ADDR=IP))
        first = _answer(call(path, REMOTE_ADDR=IP))
        again = _answer(call(path, REMOTE_ADDR=IP))
    assert used[0] == 400
    assert first == used
    assert again == used
    assert not AuditLog.objects.filter(user=system_account, action=AuditLog.Action.LOGIN_UNLOCK).exists()


@pytest.mark.parametrize("method", ["get", "post"])
def test_a_link_without_effect_asks_the_database_the_same_questions(
    client,
    system_account,
    spent_link,
    mailoutbox,
    rls_test_role,  # noqa: F811
    method,
):
    """An earlier refusal would answer faster for a system account."""
    path = _mailed_link(client, mailoutbox, system_account)
    if system_account.promoted_after_the_mail:
        User.objects.filter(pk=system_account.pk).update(role=User.Role.SUPER_ADMIN)
    call = getattr(client, method)

    def queries(link):
        with CaptureQueriesContext(connection) as captured:
            assert call(link, REMOTE_ADDR=IP).status_code == 400
        # Without values and savepoint names, which differ in every request.
        return [re.sub(r"'[^']*'|\b\d+\b|\"s\d+_x\d+\"", "?", query["sql"]) for query in captured]

    with as_rls_role(rls_test_role, facility_id=""):
        assert queries(path) == queries(spent_link)


def test_a_system_account_still_gets_its_mail(client, system_account, mailoutbox):
    """Whether the mailbox belongs to a system account must not show in the mail either."""
    ordinary = _account(system_account.facility, "ordinary-account", ORDINARY_EMAIL, User.Role.STAFF)
    for _ in range(2):
        for account in (system_account, ordinary):
            answer = client.post(reverse("core:lockout_recovery_request"), {"email": account.email}, REMOTE_ADDR=IP)
            assert (answer.status_code, answer.url) == (302, reverse("core:lockout_recovery_sent"))
    # One each; the repeated requests fall into the cooldown.
    assert [mail.to for mail in mailoutbox] == [[system_account.email], [ordinary.email]]
    assert mailoutbox[0].subject == mailoutbox[1].subject


def test_a_promotion_after_opening_the_link_is_seen_when_confirming(
    client,
    facility,
    spent_link,
    mailoutbox,
    rls_test_role,  # noqa: F811
):
    user = _account(facility, "promoted-account", SYSTEM_EMAIL, User.Role.STAFF)
    path = _mailed_link(client, mailoutbox, user)
    with as_rls_role(rls_test_role, facility_id=""):
        assert client.get(path, REMOTE_ADDR=IP).status_code == 200
    User.objects.filter(pk=user.pk).update(role=User.Role.SUPER_ADMIN)
    with as_rls_role(rls_test_role, facility_id=""):
        assert _answer(client.post(path, REMOTE_ADDR=IP)) == _answer(client.post(spent_link, REMOTE_ADDR=IP))
    assert not AuditLog.objects.filter(user=user, action=AuditLog.Action.LOGIN_UNLOCK).exists()


def test_a_promotion_during_the_confirmation_is_seen_under_the_lock(
    client,
    facility,
    spent_link,
    mailoutbox,
    monkeypatch,
    rls_test_role,  # noqa: F811
):
    """The first check still saw an ordinary account; the one under the lock decides."""
    user = _account(facility, "promoted-account", SYSTEM_EMAIL, User.Role.STAFF)
    path = _mailed_link(client, mailoutbox, user)
    check = lockout_recovery.verify_recovery_token
    seen = []

    def promote_after_the_first_check(token):
        found = check(token)
        seen.append(found)
        if len(seen) == 1:
            User.objects.filter(pk=user.pk).update(role=User.Role.SUPER_ADMIN)
        return found

    with as_rls_role(rls_test_role, facility_id=""):
        used = _answer(client.post(spent_link, REMOTE_ADDR=IP))
        monkeypatch.setattr(lockout_recovery, "verify_recovery_token", promote_after_the_first_check)
        assert _answer(client.post(path, REMOTE_ADDR=IP)) == used
    assert seen == [user, None]
    assert not AuditLog.objects.filter(user=user, action=AuditLog.Action.LOGIN_UNLOCK).exists()


def test_a_link_that_applies_still_unlocks(
    client,
    facility,
    mailoutbox,
    rls_test_role,  # noqa: F811
):
    user = _account(facility, "ordinary-account", ORDINARY_EMAIL, User.Role.STAFF)
    path = _mailed_link(client, mailoutbox, user)
    with as_rls_role(rls_test_role, facility_id=""):
        assert client.get(path, REMOTE_ADDR=IP).status_code == 200
        assert client.post(path, REMOTE_ADDR=IP).status_code == 302
        assert not is_locked(user)
