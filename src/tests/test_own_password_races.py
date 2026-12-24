"""A person sets the own password while somebody else changes the account (Refs #3356).

Four ways end with a password the person chose: the change page, the same page
of the admin site, the reset link and the invitation link. Checking and hashing
a password takes long, and meanwhile the administration may deactivate the
account, move it or give it another role. The new password must not bring the
old state back, and it is only stored if the proof still holds: an active
account, an unspent link, a session that is still signed in.

The races run real transactions on two PostgreSQL connections. The way is held
right before it locks or writes the account, or it waits behind a change that
is not committed yet.
"""

import time
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.hashers import make_password
from django.contrib.auth.tokens import default_token_generator
from django.contrib.sessions.models import Session as StoredSession
from django.db import connection, transaction
from django.test import Client as HttpClient
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from core.models import AuditLog, Facility, User
from core.services.audit import audit_event
from core.services.audit.chain import verify_chain
from core.services.security import SUDO_SESSION_KEY, invite_token_generator, is_locked
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_account_change_lock_cycles import (
    CHANGED,
    PASSWORD,
    Place,
    _access_hub,
    _account_is_locked,
    _admin_form,
    _browser,
    _failed_sign_in,
    _is_delete_from,
    _is_insert_into,
    _is_update_of,
    _lock_out,
    _saving_the_facility,
    _saving_the_settings,
    _saving_the_settings_in_the_admin,
    _status,
)
from tests.test_account_permission_races import (
    DONE,
    REFUSED,
    Way,
    _entries,
    _held,
    _meanwhile,
    both_races,
)
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401 - fixture

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

A = AuditLog.Action
NEW = "Own-Passphrase-3356"
OTHER = "Second-Passphrase-3356"
MOMENT = datetime(2026, 1, 2, 3, 4, tzinfo=UTC)

WRONG_OLD_PASSWORD = "Das alte Passwort war falsch."  # noqa: S105 - the message of the form
SPENT_LINK = "Der Link zum Zurücksetzen des Passworts ist ungültig oder abgelaufen."


@pytest.fixture
def account(facility):
    """An administrator of the facility, because the page of the admin site takes nobody else."""
    return User.objects.create_user(
        username="own-account",
        password=PASSWORD,
        email="own-account@example.invalid",
        facility=facility,
        role=User.Role.FACILITY_ADMIN,
        offline_key_salt="salt-before",
    )


# --- the ways ------------------------------------------------------------------------------------


def _outcome(response, refusal):
    """A refusal shows the known page and names nothing that was changed about the account."""
    status = _status(response)
    if status == 302:
        assert not response["Location"].startswith((reverse("login"), reverse("password_change")))
        return DONE
    page = response.content.decode()
    assert status == 200, status
    assert refusal in page
    assert not any(word in page for word in ("deaktiviert", "Zweite Stelle", "Rolle", "gesperrt"))
    return REFUSED


def _has_to_change_the_password(account):
    User.objects.filter(pk=account.pk).update(must_change_password=True)


def _change_on(route):
    def prepare(user, account, password=NEW):
        if route == "password_change":  # no other page answers before the forced change
            _has_to_change_the_password(account)
        browser = _browser(account)
        data = {"old_password": PASSWORD, "new_password1": password, "new_password2": password}
        return lambda: _outcome(browser.post(reverse(route), data), WRONG_OLD_PASSWORD)

    return prepare


def _path(route, tokens, account):
    return reverse(route, args=[urlsafe_base64_encode(force_bytes(account.pk)), tokens.make_token(account)])


def _link_to(route, tokens):
    def prepare(user, account, password=NEW):
        _has_to_change_the_password(account)
        browser = HttpClient(raise_request_exception=False)
        form = browser.get(_path(route, tokens, account))["Location"]
        data = {"new_password1": password, "new_password2": password}
        return lambda: _outcome(browser.post(form, data), SPENT_LINK)

    return prepare


ROUTES = {"own change": "password_change", "own change in the admin": "admin:password_change"}
TOKENS = {
    "reset link": ("password_reset_confirm", default_token_generator),
    "invitation link": ("invite_confirm", invite_token_generator),
}
CHANGES = {name: _change_on(route) for name, route in ROUTES.items()}
LINKS = {name: _link_to(*link) for name, link in TOKENS.items()}
WAYS = CHANGES | LINKS
FORCED = {name: name != "own change in the admin" for name in WAYS}
REASONS = dict(zip(WAYS, ["password_change", "password_change", "password_reset", "invite_setup"], strict=True))


def _each(ways):
    return pytest.mark.parametrize("name", ways)


def _reasons(account):
    entries = AuditLog.objects.filter(action=A.CREDENTIALS_REVOKED, target_id=str(account.pk))
    return [entry.detail["reason"] for entry in entries.order_by("timestamp")]


# --- nothing else falls back ---------------------------------------------------------------------

# What somebody else stores meanwhile; together with the three below every column of an account.
COLUMNS = {
    "last_login": MOMENT,
    "is_superuser": True,
    "username": "renamed-meanwhile",
    "first_name": "Changed",
    "last_name": "Meanwhile",
    "email": "corrected@example.invalid",
    "is_staff": True,
    "date_joined": MOMENT,
    "role": User.Role.LEAD,
    "facility": None,
    "display_name": "Changed Meanwhile",
    "phone": "030 0000000",
    "notes": "Changed meanwhile",
    "must_change_password": True,
    "mfa_required": True,
    "mfa_setup_deadline": MOMENT,
    "mfa_backup_recovery_digest": "a" * 64,
    "mfa_backup_recovery_expires_at": MOMENT,
    "preferred_language": "en",
    "show_quick_exit_button": False,
    "can_confirm_deletion": True,
    "offline_key_salt": "salt-meanwhile",
    "ban_details_fingerprint": "b" * 64,
}
# Part of the token: a change of them voids the link, see TestTheProofIsSpent.
IN_THE_TOKEN = ("last_login", "email")


class TestNothingElseFallsBack:
    @both_races
    @pytest.mark.parametrize("column", ["role", "mfa_required", "facility", "offline_key_salt", "every other column"])
    @_each(WAYS)
    def test_a_change_meanwhile_stays(self, second_facility, super_admin_user, account, name, column, race):
        values = {name: value for name, value in COLUMNS.items() if column in (name, "every other column")}
        if "facility" in values:
            values["facility"] = second_facility
        if name in LINKS:
            values = {column: value for column, value in values.items() if column not in IN_THE_TOKEN}

        assert race(Way(WAYS[name], None), super_admin_user, account, **values) == DONE

        account.refresh_from_db()
        assert account.check_password(NEW)
        # The two columns a new password changes itself; a link leaves the salt alone, a new role empties it.
        expected = values | {"must_change_password": False}
        if name in CHANGES or "role" in values:
            expected["offline_key_salt"] = ""
        assert {column: getattr(account, column) for column in expected} == expected
        # The entry is in the chain of the account as it is now.
        assert _entries(account, A.CREDENTIALS_REVOKED) == [account.facility]
        assert _reasons(account) == [REASONS[name]]

    def test_every_column_is_accounted_for(self):
        columns = {field.name for field in User._meta.concrete_fields}
        assert columns == COLUMNS.keys() | {"id", "password", "is_active"}

    @_each(WAYS)
    def test_only_the_columns_of_a_new_password_are_written(self, super_admin_user, account, name):
        """Holds for a later column as well: no statement names more than these three."""
        submit = WAYS[name](super_admin_user, account)

        with CaptureQueriesContext(connection) as queries:
            assert submit() == DONE

        writes = [query["sql"] for query in queries if query["sql"].startswith('UPDATE "core_user" SET ')]
        columns = {
            assignment.split(" = ")[0].strip('" ')
            for sql in writes
            for assignment in sql.removeprefix('UPDATE "core_user" SET ').split(" WHERE ")[0].split(', "')
        }
        assert columns == {
            "password",
            *(["must_change_password"] if FORCED[name] else []),
            *(["offline_key_salt"] if name in CHANGES else []),
        }


# --- a deactivated account -----------------------------------------------------------------------


class TestADeactivatedAccount:
    @both_races
    @_each(WAYS)
    def test_meanwhile(self, super_admin_user, account, name, race):
        assert race(Way(WAYS[name], None), super_admin_user, account, is_active=False) == REFUSED

        stored = User.objects.get(pk=account.pk)
        assert (stored.is_active, stored.password) == (False, account.password)
        # The deactivation emptied the salt, so the offline data stays unreadable.
        assert (stored.must_change_password, stored.offline_key_salt) == (FORCED[name], "")
        assert _reasons(account) == []

    @pytest.mark.parametrize("opened_before", [True, False])
    @_each(LINKS)
    def test_a_link_without_any_race(self, client, place, account, name, opened_before):
        """Neither the form nor a new password, whether the link was opened before or not."""
        path = _path(*TOKENS[name], account)
        submit = WAYS[name](place.system_admin, account)
        assert _access_hub(is_active=False)(place)() == CHANGED

        if opened_before:
            assert submit() == REFUSED
        else:
            assert _outcome(client.get(path), SPENT_LINK) == REFUSED

        assert User.objects.get(pk=account.pk).password == account.password
        assert _reasons(account) == []
        # The link is not used up: it counts again once the account is active.
        assert _access_hub(is_active=True)(place)() == CHANGED
        assert WAYS[name](place.system_admin, account)() == DONE


# --- a proof that does not hold any more ---------------------------------------------------------


def _set_by_somebody_else():
    return {"password": make_password(OTHER, hasher="md5")}


def _sessions_revoked():
    current = User(password=make_password(PASSWORD, hasher="md5"))
    current.revoke_sessions()
    return {"password": current.password}


class TestTheProofIsSpent:
    @both_races
    @pytest.mark.parametrize(
        "password", [_set_by_somebody_else, _sessions_revoked], ids=["set by somebody else", "sessions revoked"]
    )
    @_each(WAYS)
    def test_the_password_was_replaced_meanwhile(self, super_admin_user, account, name, password, race):
        values = password()

        assert race(Way(WAYS[name], None), super_admin_user, account, **values) == REFUSED

        assert User.objects.get(pk=account.pk).password == values["password"]
        assert _reasons(account) == []

    @both_races
    @pytest.mark.parametrize("column", IN_THE_TOKEN)
    @_each(LINKS)
    def test_the_link_was_voided_meanwhile(self, super_admin_user, account, name, column, race):
        """The person signed in, or the administration corrected the address the link went to."""
        values = {column: COLUMNS[column]}

        assert race(Way(WAYS[name], None), super_admin_user, account, **values) == REFUSED

        stored = User.objects.get(pk=account.pk)
        assert (stored.password, getattr(stored, column)) == (account.password, values[column])
        assert _reasons(account) == []

    @pytest.mark.parametrize("behind_the_lock", [False, True], ids=["committed", "waiting"])
    @_each(WAYS)
    def test_the_same_proof_is_used_twice(self, super_admin_user, account, name, behind_the_lock):
        """One link, or one old password: the first use that holds the account counts."""
        first = WAYS[name](super_admin_user, account, NEW)
        second = WAYS[name](super_admin_user, account, OTHER)

        if behind_the_lock:
            sessions = [Session("winner", second, park_after=_account_is_locked), Session("late", first)]
        else:
            sessions = [_held("late", first, account), Session("winner", second)]
        results = run_sessions(*sessions)

        assert results == {"winner": DONE, "late": REFUSED}
        account.refresh_from_db()
        assert account.check_password(OTHER)
        assert _reasons(account) == [REASONS[name]]

    @_each(CHANGES)
    def test_the_sessions_were_revoked_again_before_the_old_password_was_checked(self, super_admin_user, account, name):
        """The check reads a revoked hash again from storage; the session itself is no longer signed in."""
        User.objects.filter(pk=account.pk).update(**_sessions_revoked())
        account.refresh_from_db()
        revoked = _sessions_revoked()

        results = run_sessions(
            _held("password", WAYS[name](super_admin_user, account), account, look=1),
            Session("administration", _meanwhile(account, **revoked)),
        )

        assert results == {"password": REFUSED, "administration": CHANGED}
        assert User.objects.get(pk=account.pk).password == revoked["password"]
        assert _reasons(account) == []


# --- password, revocation and entry belong together ----------------------------------------------


class TestAllOrNothing:
    @_each(WAYS)
    def test_without_the_entry_nothing_changes(self, super_admin_user, account, name):
        """The person can submit again; a link is not used up."""
        _lock_out(account)
        submit = WAYS[name](super_admin_user, account)

        with patch("core.services.security.credentials.log_audit_event", side_effect=RuntimeError("no entry")):
            with pytest.raises(RuntimeError, match="no entry"):
                submit()

        stored = User.objects.get(pk=account.pk)
        assert (stored.password, stored.must_change_password) == (account.password, FORCED[name])
        assert stored.offline_key_salt == "salt-before"
        assert is_locked(account)
        assert not AuditLog.objects.filter(action=A.LOGIN_UNLOCK).exists()

        assert submit() == DONE

        assert User.objects.get(pk=account.pk).check_password(NEW)
        assert _reasons(account) == [REASONS[name]]
        assert is_locked(account) is (name in CHANGES)

    @_each(CHANGES)
    def test_the_own_session_stays_and_every_other_one_ends(self, account, name):
        own, other = _browser(account), _browser(account)
        data = {"old_password": PASSWORD, "new_password1": NEW, "new_password2": NEW}
        profile = reverse("core:account_profile")
        assert other.get(profile).status_code == 200

        assert own.post(reverse(ROUTES[name]), data).status_code == 302

        assert own.get(profile).status_code == 200
        assert other.get(profile)["Location"].startswith(reverse("login"))


# --- a new role meanwhile ------------------------------------------------------------------------


class TestTheRoleChangesDuringTheOwnChange:
    """A new role deletes every session of the account; the own change then writes its session anew.

    So the person stays signed in, having just proved to know the password.
    That gives nothing the new role does not have: role and mandatory second
    factor are read from the account with every request, not from the session.
    """

    @staticmethod
    def _meet(name, race, account, administrator, **values):
        """Change the password while *values* are stored; return the own browser and another one of the person."""
        own, other = _browser(account), _browser(account)
        session = own.session
        session[SUDO_SESSION_KEY] = int(time.time()) + 900
        session.save()
        assert own.get(reverse("core:user_access_list")).status_code == 200
        data = {"old_password": PASSWORD, "new_password1": NEW, "new_password2": NEW}

        def way(user, account):
            return lambda: _outcome(own.post(reverse(ROUTES[name]), data), WRONG_OLD_PASSWORD)

        assert race(Way(way, None), administrator, account, **values) == DONE
        assert User.objects.get(pk=account.pk).check_password(NEW)
        return own, other

    @both_races
    @_each(CHANGES)
    def test_the_new_role_counts_in_the_session_that_stays(self, super_admin_user, account, name, race):
        own, other = self._meet(name, race, account, super_admin_user, role=User.Role.ASSISTANT)

        assert own.get(reverse("core:account_profile")).status_code == 200
        assert own.get(reverse("core:user_access_list")).status_code == 403
        assert own.get(reverse("admin:core_user_changelist")).status_code in (302, 403)
        assert SUDO_SESSION_KEY not in own.session
        assert other.get(reverse("core:account_profile"))["Location"].startswith(reverse("login"))

    @both_races
    @pytest.mark.parametrize(
        ("values", "by_role"),
        [
            ({"role": User.Role.LEAD, "mfa_required": True}, False),
            ({"mfa_required": True}, False),
            ({"role": User.Role.SUPER_ADMIN}, True),
        ],
        ids=["with the new role", "alone", "from the new role"],
    )
    @_each(CHANGES)
    def test_a_new_mandatory_second_factor_is_asked_for(
        self, settings, super_admin_user, account, name, values, by_role, race
    ):
        """The session says verified, but the account has no second factor yet."""
        own, _other = self._meet(name, race, account, super_admin_user, **values)
        settings.MFA_ENFORCE_PRIVILEGED_ROLES = by_role

        assert own.session["mfa_verified"] is True
        for route in ("core:account_profile", "core:home"):
            assert own.get(reverse(route))["Location"].startswith(reverse("mfa_setup"))

    @_each(CHANGES)
    def test_a_role_changed_after_the_session_was_written_ends_it(self, super_admin_user, account, name):
        """The other order: the new session is deleted with the others before the answer is sent."""
        own = _browser(account)
        data = {"old_password": PASSWORD, "new_password1": NEW, "new_password2": NEW}

        results = run_sessions(
            Session(
                "password",
                lambda: _status(own.post(reverse(ROUTES[name]), data)),
                # Django stores the new session before it deletes the old one.
                park_before=_is_delete_from("django_session"),
            ),
            Session("administration", _meanwhile(account, role=User.Role.ASSISTANT)),
        )

        assert results == {"password": 302, "administration": CHANGED}
        assert own.get(reverse("core:account_profile"))["Location"].startswith(reverse("login"))
        stored = User.objects.get(pk=account.pk)
        assert (stored.role, stored.check_password(NEW), stored.offline_key_salt) == (User.Role.ASSISTANT, True, "")
        assert _reasons(account) == [REASONS[name]]

    @pytest.mark.parametrize("scripted", [False, True], ids=["form", "scripted submit"])
    @_each(CHANGES)
    def test_the_answer_of_a_changed_password_stays_when_its_new_session_is_deleted(
        self, settings, super_admin_user, account, name, scripted
    ):
        """The role is changed after the password is committed and before the answer stores the new session.

        The person gets the answer of a changed password instead of a bare 400
        page, and no cookie of the deleted session; the next page asks for the
        sign-in. The scripted submit reads 204 as "the old offline key is spent".
        """
        own = _browser(account)
        old_key = own.session.session_key
        headers = {"X-Scripted-Submit": "1"} if scripted else {}
        data = {"old_password": PASSWORD, "new_password1": NEW, "new_password2": NEW}
        write_session = update_session_auth_hash

        def role_changed_right_after(request, user):
            write_session(request, user)
            assert StoredSession.objects.filter(pk=request.session.session_key).exists()
            _meanwhile(account, role=User.Role.ASSISTANT)()

        with patch("core.views.auth.update_session_auth_hash", role_changed_right_after):
            response = own.post(reverse(ROUTES[name]), data, headers=headers)

        assert _status(response) == (204 if scripted else 302)
        if not scripted:
            assert not response["Location"].startswith((reverse("login"), reverse("password_change")))
        assert settings.SESSION_COOKIE_NAME not in response.cookies
        assert not StoredSession.objects.filter(pk=old_key).exists()
        assert own.get(reverse("core:account_profile"))["Location"].startswith(reverse("login"))
        stored = User.objects.get(pk=account.pk)
        assert (stored.role, stored.check_password(NEW), stored.offline_key_salt) == (User.Role.ASSISTANT, True, "")
        assert _reasons(account) == [REASONS[name]]


# --- the database role of the application --------------------------------------------------------


class TestUnderTheRoleOfTheApplication:
    """Reset and invitation run without a sign-in; row level security must not hide the locked account."""

    @staticmethod
    def _restricted(job, role):
        def run():
            with as_rls_role(role, facility_id="") as cursor:
                result = job()
                cursor.execute("SELECT current_user, row_security_active('core_auditlog')")
                assert cursor.fetchone() == (role, True)
            return result

        return run

    @pytest.mark.parametrize(
        ("values", "outcome"),
        [
            ({}, DONE),
            ({"facility": "second"}, DONE),
            ({"facility": None}, DONE),
            ({"role": User.Role.SUPER_ADMIN}, DONE),
            ({"is_active": False}, REFUSED),
        ],
        ids=["unchanged", "moved", "taken out of the facility", "promoted", "deactivated"],
    )
    @_each(WAYS)
    def test_the_account_is_found_and_the_entry_accepted(
        self,
        rls_test_role,  # noqa: F811
        second_facility,
        super_admin_user,
        account,
        name,
        values,
        outcome,
    ):
        _lock_out(account)
        if values.get("facility") == "second":
            values = {"facility": second_facility}
        submit = self._restricted(WAYS[name](super_admin_user, account), rls_test_role)

        results = run_sessions(
            _held("password", submit, account),
            Session("administration", _meanwhile(account, **values) if values else lambda: CHANGED),
        )

        assert results == {"password": outcome, "administration": CHANGED}
        stored = User.objects.get(pk=account.pk)
        assert stored.check_password(NEW if outcome == DONE else PASSWORD)
        assert {column: getattr(stored, column) for column in values} == values
        assert _entries(account, A.CREDENTIALS_REVOKED) == ([stored.audit_facility] if outcome == DONE else [])
        unlocked = outcome == DONE and name in LINKS and not stored.is_super_admin
        assert _entries(account, A.LOGIN_UNLOCK) == ([stored.facility] if unlocked else [])
        for scope in (account.facility, second_facility, None):
            chain = verify_chain(scope)
            assert chain.ok, chain.breaks


# --- lock order ----------------------------------------------------------------------------------


@pytest.fixture
def place(facility, super_admin_user, account):
    """The person with the new password, a second administrator of the facility and the system administration."""
    administrator = User.objects.create_user(
        username="second-administrator", password=PASSWORD, facility=facility, role=User.Role.FACILITY_ADMIN
    )
    return Place(facility, administrator, account, super_admin_user)


def _saving_the_settings_oneself(place):
    """The entry of the settings then names the account whose password changes."""
    return _saving_the_settings(replace(place, administrator=place.account))


password_first = pytest.mark.parametrize("password_first", [True, False], ids=["password first", "other change first"])


class TestLockOrder:
    """Account, facility row, chain lock: neither side is aborted, whoever comes first."""

    @staticmethod
    def _meet(name, place, other, *, password_first, password_holds, other_holds):
        password = WAYS[name](place.system_admin, place.account)
        # The other page was opened with this value and refuses an account that differs from it.
        User.objects.filter(pk=place.account.pk).update(must_change_password=False)
        sessions = [
            Session("password", password, park_after=password_holds if password_first else None),
            Session("other", other, park_after=None if password_first else other_holds),
        ]
        return run_sessions(*(sessions if password_first else reversed(sessions)))

    @password_first
    @pytest.mark.parametrize(
        ("changes", "holds"),
        [
            ({"display_name": "Edited"}, _account_is_locked),
            ({"role": "lead"}, _account_is_locked),
            ({"username": "renamed-{}"}, _is_update_of("core_user")),
        ],
        ids=["another field", "role", "sign-in name"],
    )
    @_each(WAYS)
    def test_the_account_is_saved_meanwhile(self, place, name, changes, holds, password_first):
        results = self._meet(
            name,
            place,
            _admin_form(**changes)(place),
            password_first=password_first,
            password_holds=_account_is_locked,
            other_holds=holds,
        )

        assert results == {"password": DONE, "other": CHANGED}
        stored = User.objects.get(pk=place.account.pk)
        assert stored.check_password(NEW)
        expected = {column: value.format("own-account") for column, value in changes.items()}
        assert {column: getattr(stored, column) for column in changes} == expected
        chain = verify_chain(place.facility)
        assert chain.ok, chain.breaks

    @password_first
    @pytest.mark.parametrize(
        "password_holds", [_account_is_locked, _is_insert_into("core_auditlog")], ids=["account held", "chain held"]
    )
    @pytest.mark.parametrize(
        ("save", "table"),
        [
            (_saving_the_facility, "core_facility"),
            (_saving_the_settings_in_the_admin, "core_settings"),
            (_saving_the_settings, "core_settings"),
            (_saving_the_settings_oneself, "core_settings"),
        ],
        ids=["facility", "settings in the admin", "settings", "settings by the person"],
    )
    @_each(WAYS)
    def test_the_facility_is_saved_meanwhile(self, place, name, save, table, password_holds, password_first):
        results = self._meet(
            name,
            place,
            save(place),
            password_first=password_first,
            password_holds=password_holds,
            other_holds=_is_update_of(table),
        )

        assert results == {"password": DONE, "other": CHANGED}
        assert User.objects.get(pk=place.account.pk).check_password(NEW)
        assert _reasons(place.account) == [REASONS[name]]
        chain = verify_chain(place.facility)
        assert chain.ok, chain.breaks

    @password_first
    @_each(WAYS)
    def test_the_facility_row_is_held_before_the_chain_lock(self, place, name, password_first):
        """The entry of the new password needs the facility row at commit, by then behind the chain lock.

        The other side holds that row and asks for the chain lock, so the
        password has to take the row first.
        """

        def rename_and_record():
            with transaction.atomic():
                Facility.objects.filter(pk=place.facility.pk).update(name="Renamed meanwhile")
                audit_event(A.SETTINGS_CHANGE, user=place.system_admin, facility=place.facility)
            return CHANGED

        results = self._meet(
            name,
            place,
            rename_and_record,
            password_first=password_first,
            password_holds=_is_insert_into("core_auditlog"),
            other_holds=_is_update_of("core_facility"),
        )

        assert results == {"password": DONE, "other": CHANGED}
        assert User.objects.get(pk=place.account.pk).check_password(NEW)
        assert Facility.objects.get(pk=place.facility.pk).name == "Renamed meanwhile"
        assert _reasons(place.account) == [REASONS[name]]
        chain = verify_chain(place.facility)
        assert chain.ok, chain.breaks

    @password_first
    @_each(WAYS)
    def test_somebody_mistypes_the_password_meanwhile(self, place, name, password_first):
        """That entry holds the chain lock and needs a key share lock on the account at commit."""
        results = self._meet(
            name,
            place,
            _failed_sign_in(place.account),
            password_first=password_first,
            password_holds=_account_is_locked,
            other_holds=_is_insert_into("core_auditlog"),
        )

        assert results == {"password": DONE, "other": 200}
        assert User.objects.get(pk=place.account.pk).check_password(NEW)
        assert _reasons(place.account) == [REASONS[name]]
        assert AuditLog.objects.filter(action=A.LOGIN_FAILED, user=place.account).count() == 1
        chain = verify_chain(place.facility)
        assert chain.ok, chain.breaks
