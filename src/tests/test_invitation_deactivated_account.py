"""No new setup link for a deactivated account (Refs #3356).

The setup page answers the link of a deactivated account like an invalid one.
A mail with such a link only sends the person on a detour, and an initial
password was revoked for it. The decision belongs to the locked account: it
may be deactivated while the invitation is on its way.
"""

import pytest
from django.contrib.messages import SUCCESS, get_messages
from django.core import mail
from django.urls import reverse

from core.models import AuditLog, User
from core.services.audit.chain import verify_chain
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_account_change_lock_cycles import CHANGED, PASSWORD, Place, _access_hub, _account_is_locked, _browser
from tests.test_account_permission_races import (
    DONE,
    REFUSED,
    Way,
    _entries,
    _pending,
    both_races,
)
from tests.test_account_permission_races import _access_hub as _access_hub_page
from tests.test_account_permission_races import invite as _admin_action

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

A = AuditLog.Action

each_way = pytest.mark.parametrize(
    ("actor", "way"),
    [
        ("admin_user", Way(_access_hub_page("invite"), 2)),
        ("admin_user", Way(_admin_action, 2)),
        ("super_admin_user", Way(_admin_action, 1)),
    ],
    ids=["access hub", "admin action of the facility", "admin action of the system administration"],
)
each_password = pytest.mark.parametrize("password", [None, PASSWORD], ids=["no password", "initial password"])


@pytest.fixture(autouse=True)
def _mail_in_memory(settings):
    settings.MAILERS = {"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}}


def _assert_nothing_happened(account):
    assert mail.outbox == []
    assert _entries(account, A.USER_INVITE_SENT) == []
    assert _entries(account, A.CREDENTIALS_REVOKED) == []
    assert User.objects.get(pk=account.pk).password == account.password


@each_password
@each_way
class TestADeactivatedAccount:
    def test_gets_no_mail(self, request, facility, actor, way, password):
        account = _pending(facility, "invited-account", password=password)
        User.objects.filter(pk=account.pk).update(is_active=False, offline_key_salt="salt-before")

        assert way.prepare(request.getfixturevalue(actor), account)() == REFUSED

        _assert_nothing_happened(account)
        assert User.objects.get(pk=account.pk).offline_key_salt == "salt-before"

    @both_races
    def test_gets_no_mail_if_it_is_deactivated_meanwhile(self, request, facility, actor, way, password, race):
        account = _pending(facility, "invited-account", password=password)

        assert race(way, request.getfixturevalue(actor), account, is_active=False) == REFUSED

        _assert_nothing_happened(account)

    def test_is_invited_once_it_is_active_again(self, request, facility, actor, way, password):
        account = _pending(facility, "invited-account", password=password)
        invite = way.prepare(request.getfixturevalue(actor), account)
        User.objects.filter(pk=account.pk).update(is_active=False)
        assert invite() == REFUSED
        User.objects.filter(pk=account.pk).update(is_active=True)

        assert invite() == DONE

        assert [message.to for message in mail.outbox] == [[account.email]]
        assert _entries(account, A.USER_INVITE_SENT) == [facility]


class TestTheAnswer:
    """The known answers for a mail that did not leave."""

    def test_in_the_access_hub(self, facility, admin_user):
        account = _pending(facility, "invited-account")
        User.objects.filter(pk=account.pk).update(is_active=False)

        response = _browser(admin_user).post(reverse("core:user_access_invite", args=[account.pk]))

        assert response["Location"] == reverse("core:user_access_update", args=[account.pk])
        assert [str(message) for message in get_messages(response.wsgi_request)] == [
            "Einladung konnte nicht versendet werden."
        ]

    @pytest.mark.parametrize("actor", ["admin_user", "super_admin_user"])
    def test_in_the_admin_the_other_accounts_are_invited(self, request, facility, actor):
        account, other = _pending(facility, "invited-account"), _pending(facility, "other-account")
        User.objects.filter(pk=account.pk).update(is_active=False)
        data = {
            "action": "resend_invitation_for_selected_users",
            "_selected_action": [str(account.pk), str(other.pk)],
        }

        response = _browser(request.getfixturevalue(actor)).post(reverse("admin:core_user_changelist"), data)

        shown = {str(message): message.level for message in get_messages(response.wsgi_request)}
        assert shown.keys() == {
            "Einladung an invited-account@example.invalid konnte nicht versendet werden.",
            "Einladungslink an other-account@example.invalid gesendet",
        }
        assert list(shown.values()).count(SUCCESS) == 1
        assert [message.to for message in mail.outbox] == [[other.email]]

    @pytest.mark.parametrize("active", [True, False])
    def test_the_access_hub_offers_the_invitation_only_for_an_active_account(self, facility, admin_user, active):
        account = _pending(facility, "invited-account")
        User.objects.filter(pk=account.pk).update(is_active=active)
        browser = _browser(admin_user)

        detail = browser.get(reverse("core:user_access_update", args=[account.pk])).content.decode()
        overview = browser.get(reverse("core:user_access_list")).content.decode()

        assert ('data-testid="user-access-resend-invite"' in detail) is active
        assert ("Einrichtung ausstehend" in overview) is active


class TestLockOrder:
    """Account, then chain lock on both sides: neither is aborted, whoever comes first."""

    @pytest.mark.parametrize("invitation_first", [True, False], ids=["invitation first", "deactivation first"])
    @each_way
    def test_the_account_is_deactivated_in_the_access_hub(
        self, request, facility, admin_user, super_admin_user, actor, way, invitation_first
    ):
        account = _pending(facility, "invited-account", password=PASSWORD)
        invite = way.prepare(request.getfixturevalue(actor), account)
        deactivate = _access_hub(is_active=False)(Place(facility, admin_user, account, super_admin_user))
        sessions = [
            Session("invitation", invite, park_after=_account_is_locked if invitation_first else None),
            Session("deactivation", deactivate, park_after=None if invitation_first else _account_is_locked),
        ]

        results = run_sessions(*(sessions if invitation_first else reversed(sessions)))

        assert results == {"invitation": DONE if invitation_first else REFUSED, "deactivation": CHANGED}
        stored = User.objects.get(pk=account.pk)
        assert stored.is_active is False
        assert stored.has_usable_password() is not invitation_first
        assert _entries(account, A.CREDENTIALS_REVOKED) == ([facility] if invitation_first else [])
        assert _entries(account, A.USER_DEACTIVATED) == [facility]
        chain = verify_chain(facility)
        assert chain.ok, chain.breaks
