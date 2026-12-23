"""The account actions of the Django admin speak the language of the administrator (Refs #3359)."""

from unittest.mock import patch

import pytest
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.messages import constants as message_levels
from django.contrib.messages import get_messages
from django.core import mail
from django.http import Http404
from django.urls import reverse
from django.utils.translation import override

from core.admin.users import UserAdmin, resend_invitation_for_selected_users
from core.admin_site import anlaufstelle_admin_site
from core.models import AuditLog, User
from core.services.security import LOCKOUT_THRESHOLD
from tests.test_admin_mfa_bulk_audit import _request

pytestmark = pytest.mark.django_db

UNLOCK = "unlock_selected_users"
RESEND = "resend_invitation_for_selected_users"

NAMES = {
    "de": {UNLOCK: "Account-Sperre aufheben (Login freigeben)", RESEND: "Einladung erneut senden (Setup-Link)"},
    "en": {UNLOCK: "Unlock account (allow sign-in)", RESEND: "Resend invitation (setup link)"},
}

languages = pytest.mark.parametrize("language", ["de", "en"])


@pytest.fixture
def admin_browser(client, admin_user, language):
    admin_user.preferred_language = language
    admin_user.save(update_fields=["preferred_language"])
    client.force_login(admin_user)
    return client


def _invited(facility, name="invited", **values):
    account = User(
        username=name, email=f"{name}@example.invalid", facility=facility, must_change_password=True, **values
    )
    account.set_unusable_password()
    account.save()
    return account


def _notices(admin_browser, action, *accounts):
    data = {"action": action, ACTION_CHECKBOX_NAME: [str(account.pk) for account in accounts]}
    response = admin_browser.post(reverse("admin:core_user_changelist"), data)
    return [(message.level, str(message)) for message in get_messages(response.wsgi_request)]


@languages
def test_the_names_of_the_actions(admin_browser, language):
    page = admin_browser.get(reverse("admin:core_user_changelist"))

    choices = dict(page.context["action_form"].fields["action"].choices)
    assert {name: str(choices[name]) for name in (UNLOCK, RESEND)} == NAMES[language]


@languages
def test_unlocking_accounts(admin_browser, facility, staff_user, lead_user, language):
    for account in (staff_user, lead_user):
        for _ in range(LOCKOUT_THRESHOLD):
            AuditLog.objects.create(facility=facility, user=account, action=AuditLog.Action.LOGIN_FAILED)

    unlocked = _notices(admin_browser, UNLOCK, staff_user, lead_user)
    # The messages of the first request stay in the session until a page shows them.
    nothing_to_do = _notices(admin_browser, UNLOCK, staff_user, lead_user)[-1]

    assert unlocked == [
        (message_levels.SUCCESS, {"de": "2 Account-Sperre(n) aufgehoben.", "en": "Accounts unlocked: 2."}[language])
    ]
    assert nothing_to_do == (
        message_levels.INFO,
        {
            "de": "Keiner der ausgewählten Accounts war gesperrt.",
            "en": "None of the selected accounts was locked.",
        }[language],
    )


@languages
def test_an_invitation_is_sent(admin_browser, facility, language):
    account = _invited(facility)

    assert _notices(admin_browser, RESEND, account) == [
        (
            message_levels.SUCCESS,
            {
                "de": "Einladungslink an invited@example.invalid gesendet",
                "en": "Invitation link sent to invited@example.invalid",
            }[language],
        )
    ]
    assert [message.to for message in mail.outbox] == [[account.email]]


@languages
def test_an_invitation_does_not_leave(admin_browser, facility, language):
    assert _notices(admin_browser, RESEND, _invited(facility, is_active=False)) == [
        (
            message_levels.ERROR,
            {
                "de": "Einladung an invited@example.invalid konnte nicht versendet werden.",
                "en": "The invitation to invited@example.invalid could not be sent.",
            }[language],
        )
    ]
    assert mail.outbox == []


@languages
def test_an_account_that_is_set_up_already(admin_browser, staff_user, language):
    [(level, text)] = _notices(admin_browser, RESEND, staff_user)

    assert level == message_levels.WARNING
    assert (
        text
        == {
            "de": "teststaff: Ein Setup-Link kann nur für einen noch nicht eingerichteten Zugang versendet werden.",
            "en": "teststaff: A setup link can only be sent for an account that has not yet been set up.",
        }[language]
    )


_NOT_ALLOWED = {
    "de": "invited: Erneuter Einladungsversand nicht erlaubt.",
    "en": "invited: resending the invitation is not allowed.",
}


@languages
def test_an_account_that_left_the_reach_meanwhile(admin_browser, facility, language):
    account = _invited(facility)

    with patch("core.admin.users.resend_user_invitation", side_effect=Http404):
        notices = _notices(admin_browser, RESEND, account)

    assert notices == [(message_levels.WARNING, _NOT_ALLOWED[language])]


@languages
def test_an_account_of_another_facility(rf, admin_user, second_facility, language):
    """The list does not offer it; the action refuses it nevertheless."""
    account = _invited(second_facility)
    request = _request(rf, admin_user)
    request.current_facility = admin_user.facility

    with override(language):
        resend_invitation_for_selected_users(
            UserAdmin(User, anlaufstelle_admin_site), request, User.objects.filter(pk=account.pk)
        )

    assert [(message.level, str(message)) for message in get_messages(request)] == [
        (message_levels.WARNING, _NOT_ALLOWED[language])
    ]
    assert mail.outbox == []
