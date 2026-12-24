"""Two accounts on one device: the entries of the first stay its own (Refs #3361).

A device encrypts entries with a key made of the password and the salt of the
account. When another account signs in, that key opens none of them, although
the key of the first account has not ended. The device can only tell the two
cases apart if the server names them: next to the salt it gets one mark for the
account and one for the state of its key. Both are opaque and open nothing.

The marks are hints for entries the device cannot open, never the proof of
whose an entry is: the server computes them with its own key, and replacing
that key gives the same account other marks. An entry belongs to the account
whose key opens it. The transfer therefore states the mark of the sign-in whose
key opened the entry, and the server refuses an entry stated for somebody else
before any other check. The device then leaves the entry as it is.
``tests/js/offline-other-account.test.mjs`` covers that side.
"""

import hashlib
import re

import pytest
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from core.models import User, WorkItem
from core.services.security.offline_keys import offline_account_mark, offline_key_state_mark
from core.views._offline_replay import OFFLINE_REPLAY_RESULT_HEADER, OFFLINE_REPLAY_RESULT_SAVED
from tests.offline.test_offline_facility_change import KEY, PASSWORD, TITLE, signed_in

pytestmark = pytest.mark.django_db

ANOTHER_SERVER_KEY = "another-synthetic-server-key-" + "z" * 40


def marks(browser):
    """What the device learns about the key when it signs in."""
    answer = browser.post(reverse("offline_key_salt"))
    assert answer.status_code == 200
    cache.clear()
    return answer.json()


def changed(user, **values):
    account = User.objects.get(pk=user.pk)
    for name, value in values.items():
        setattr(account, name, value)
    account.save()


def transfer_task(browser, *, account=None, facility=None):
    """The body ``replayNewWorkItem`` sends for a task without a person."""
    stated = {"HTTP_X_OFFLINE_ACCOUNT": account, "HTTP_X_OFFLINE_FACILITY": facility and str(facility.pk)}
    return browser.post(
        reverse("core:workitem_create"),
        {"item_type": "task", "title": TITLE, "priority": "normal", "recurrence": "none"},
        **{name: value for name, value in stated.items() if value},
        HTTP_ACCEPT="application/json",
        HTTP_X_OFFLINE_REPLAY="2",
        HTTP_X_IDEMPOTENCY_KEY=KEY,
    )


def authors():
    return list(WorkItem.objects.filter(title=TITLE).values_list("created_by", flat=True))


class TestTheMarksOfTheKey:
    def test_they_tell_accounts_apart(self, staff_user, lead_user):
        first, second = marks(signed_in(staff_user)), marks(signed_in(lead_user))

        assert first["account"] != second["account"]
        assert first["key_state"] != second["key_state"]
        for answer in (first, second):
            assert answer["account"] != answer["key_state"]

    @pytest.mark.parametrize("number", [1, 12, 123])
    def test_they_name_neither_the_account_nor_the_person(self, facility, number):
        """Nobody can tell from a mark, or compute without the server key, whose it is.

        Looking for the number inside a mark proves nothing: 32 hexadecimal
        digits nearly always contain a ``1``. A mark is opaque because it has
        one shape for every account, because the name is no part of it, and
        because it cannot be computed from the number without the server key.
        """
        account = User.objects.create_user(
            pk=number, username=f"zoe-quartz-{number}", role=User.Role.STAFF, facility=facility, is_staff=True
        )
        account.set_password(PASSWORD)
        account.save()
        answer = marks(signed_in(account))
        mark_values = (answer["account"], answer["key_state"])

        for mark in mark_values:
            assert re.fullmatch(r"[0-9a-f]{32}", mark)
        # Nothing the device gets is the number or the name itself.
        assert not {str(number), account.username} & {str(value) for value in answer.values()}
        # The name is no part of a mark: another one leaves both as they are.
        changed(account, username=f"yann-topaz-{number}", display_name="Synthetic name")
        account.refresh_from_db()
        renamed = marks(signed_in(account))
        assert (renamed["account"], renamed["key_state"]) == mark_values
        # The number alone does not give a mark: without the server key no digest of it does,
        with override_settings(SECRET_KEY=ANOTHER_SERVER_KEY):
            assert offline_account_mark(account) != answer["account"]
            assert offline_key_state_mark(account) != answer["key_state"]
        # and it is no plain digest of the number either.
        for algorithm in ("md5", "sha1", "sha256", "sha512"):
            assert hashlib.new(algorithm, str(number).encode()).hexdigest()[:32] not in mark_values

    def test_a_new_sign_in_and_other_changes_keep_them(self, staff_user):
        before = marks(signed_in(staff_user))
        changed(staff_user, display_name="Synthetic name")
        after = marks(signed_in(staff_user))

        assert (after["salt"], after["account"], after["key_state"]) == (
            before["salt"],
            before["account"],
            before["key_state"],
        )

    @pytest.mark.parametrize("ending", ["role", "facility", "password"])
    def test_the_end_of_the_key_changes_its_state_only(self, staff_user, second_facility, ending):
        before = marks(signed_in(staff_user))
        if ending == "password":
            # Set by somebody else: the salt stays, the password alone ends the key.
            staff_user.refresh_from_db()
            staff_user.set_password(PASSWORD)
            staff_user.save()
        else:
            changed(staff_user, **{ending: User.Role.LEAD if ending == "role" else second_facility})
        after = marks(signed_in(staff_user))

        assert after["account"] == before["account"]
        assert after["key_state"] != before["key_state"]
        assert (after["salt"] == before["salt"]) is (ending == "password")


class TestTheTransferOfAnotherAccount:
    def test_the_own_entry_is_stored(self, staff_user, facility):
        browser = signed_in(staff_user)
        answer = transfer_task(browser, account=marks(browser)["account"], facility=facility)

        assert answer.headers[OFFLINE_REPLAY_RESULT_HEADER] == OFFLINE_REPLAY_RESULT_SAVED
        assert authors() == [staff_user.pk]

    @pytest.mark.parametrize("elsewhere", [False, True])
    def test_nothing_is_stored_under_the_account_signed_in_now(
        self, staff_user, lead_user, facility, second_facility, elsewhere
    ):
        """The account decides before the facility: only that answer leaves the entry as it is."""
        account = marks(signed_in(staff_user))["account"]
        if elsewhere:
            changed(lead_user, facility=second_facility)

        answer = transfer_task(signed_in(lead_user), account=account, facility=facility)

        assert answer.status_code == 401
        assert answer.headers[OFFLINE_REPLAY_RESULT_HEADER] == "other-account"
        assert answer.json() == {"error": "other_account"}
        assert authors() == []
        # The refusal used up nothing: the first account still saves its entry once.
        saved = transfer_task(signed_in(staff_user), account=account, facility=facility)
        assert saved.headers[OFFLINE_REPLAY_RESULT_HEADER] == OFFLINE_REPLAY_RESULT_SAVED
        assert authors() == [staff_user.pk]

    def test_the_answer_does_not_tell_whether_the_account_exists(self, staff_user, lead_user):
        existing = marks(signed_in(lead_user))["account"]
        browser = signed_in(staff_user)
        answers = [transfer_task(browser, account=value) for value in (existing, "0" * 32, "kein-konto", "ä")]

        assert {answer.status_code for answer in answers} == {401}
        assert len({answer.content for answer in answers}) == 1

    def test_the_mark_outlives_the_end_of_the_key(self, staff_user, facility, second_facility):
        """A moved account is still the same one; its old entry fails because of the facility."""
        account = marks(signed_in(staff_user))["account"]
        changed(staff_user, facility=second_facility)

        answer = transfer_task(signed_in(staff_user), account=account, facility=facility)

        assert answer.status_code == 422
        assert authors() == []

    def test_an_entry_without_a_mark_is_treated_as_before(self, staff_user, facility):
        answer = transfer_task(signed_in(staff_user), facility=facility)

        assert answer.headers[OFFLINE_REPLAY_RESULT_HEADER] == OFFLINE_REPLAY_RESULT_SAVED
        assert authors() == [staff_user.pk]

    def test_nobody_is_signed_in(self, staff_user, client):
        account = marks(signed_in(staff_user))["account"]
        answer = transfer_task(client, account=account)

        assert answer.status_code == 302
        assert "/login/" in answer.url


class TestAReplacedServerKey:
    """``DJANGO_SECRET_KEY`` may be replaced. Password and salt stay, the marks do not.

    The key of the device is made of password and salt alone, so it still opens
    the waiting entries. The device states the mark it got with the sign-in
    whose key opened an entry, not the one stored at the entry.
    """

    def test_the_marks_change_and_the_key_of_the_device_stays(self, staff_user):
        before = marks(signed_in(staff_user))
        with override_settings(SECRET_KEY=ANOTHER_SERVER_KEY):
            after = marks(signed_in(staff_user))

        assert after["salt"] == before["salt"]
        assert after["account"] != before["account"]
        assert after["key_state"] != before["key_state"]

    def test_the_own_entry_is_stored_with_the_mark_of_the_new_sign_in(self, staff_user, facility):
        marks(signed_in(staff_user))
        with override_settings(SECRET_KEY=ANOTHER_SERVER_KEY):
            browser = signed_in(staff_user)
            answer = transfer_task(browser, account=marks(browser)["account"], facility=facility)

        assert answer.headers[OFFLINE_REPLAY_RESULT_HEADER] == OFFLINE_REPLAY_RESULT_SAVED
        assert authors() == [staff_user.pk]

    def test_a_mark_of_the_old_key_proves_nothing(self, staff_user, lead_user, facility):
        """The server cannot tell it from the mark of somebody else, so the device never states it."""
        old = marks(signed_in(staff_user))["account"]
        with override_settings(SECRET_KEY=ANOTHER_SERVER_KEY):
            own, other = signed_in(staff_user), signed_in(lead_user)
            answers = [transfer_task(browser, account=old, facility=facility) for browser in (own, other)]

            assert [answer.status_code for answer in answers] == [401, 401]
            assert answers[0].content == answers[1].content
            assert authors() == []
            # The refusal used up nothing.
            saved = transfer_task(own, account=marks(own)["account"], facility=facility)
        assert saved.headers[OFFLINE_REPLAY_RESULT_HEADER] == OFFLINE_REPLAY_RESULT_SAVED
        assert authors() == [staff_user.pk]
