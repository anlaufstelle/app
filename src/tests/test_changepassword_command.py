"""``manage.py changepassword`` while somebody else changes the account (Refs #3356).

Django's command reads the account, waits for the operator to type and then
saves the whole row. The wait has no limit, so a deactivation, a new role or a
mandatory second factor stored meanwhile was taken back, and nothing recorded
that the old password had been replaced.

The races run real transactions on two PostgreSQL connections. The other change
is committed while the operator types, right before the command locks the
account, or it is still uncommitted when the command wants the account.
"""

from io import StringIO
from unittest.mock import patch

import pytest
from django.contrib.auth.hashers import make_password
from django.contrib.sessions.models import Session as StoredSession
from django.core.management import CommandError, call_command, get_commands
from django.db import connection
from django.test import Client as HttpClient
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import AuditLog, User
from core.services.audit.chain import verify_chain
from core.services.security import is_locked
from tests._lock_cycle_helpers import Session, run_in_another_session, run_sessions
from tests.test_account_change_lock_cycles import (
    CHANGED,
    PASSWORD,
    Place,
    _account_is_locked,
    _admin_form,
    _browser,
    _failed_sign_in,
    _is_insert_into,
    _is_update_of,
    _lock_out,
    _saving_the_facility,
    _saving_the_settings,
    _saving_the_settings_in_the_admin,
)
from tests.test_account_permission_races import DONE, Way, _entries, _held, _meanwhile, both_races
from tests.test_own_password_races import COLUMNS
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401 - fixture

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

A = AuditLog.Action
NEW = "Typed-Passphrase-3356"
REASON = "cli_password_reset"


class Terminal:
    """The operator: types *answers* one after another; *meanwhile* happens before the last one."""

    def __init__(self):
        self.answers = [NEW, NEW]
        self.prompts = []
        self.meanwhile = None

    def getpass(self, prompt="Password: ", **options):
        self.prompts.append(prompt)
        if self.meanwhile and len(self.prompts) == len(self.answers):
            assert run_in_another_session(self.meanwhile) == CHANGED
        return self.answers[len(self.prompts) - 1]


@pytest.fixture(autouse=True)
def terminal(monkeypatch):
    operator = Terminal()
    monkeypatch.setattr("getpass.getpass", operator.getpass)
    return operator


@pytest.fixture
def account(facility):
    return User.objects.create_user(
        username="typed-account",
        password=PASSWORD,
        email="typed-account@example.invalid",
        facility=facility,
        role=User.Role.LEAD,
        offline_key_salt="salt-before",
    )


def _command(user, account):
    def run():
        call_command("changepassword", account.username, stdout=StringIO(), stderr=StringIO())
        return DONE

    return run


def _reasons(account):
    entries = AuditLog.objects.filter(action=A.CREDENTIALS_REVOKED, target_id=str(account.pk))
    return [entry.detail["reason"] for entry in entries.order_by("timestamp")]


def _while_typing(terminal):
    """The third kind of race: the change is committed between the two prompts."""

    def race(way, user, account, **values):
        terminal.meanwhile = _meanwhile(account, **values)
        return way.prepare(user, account)()

    return race


# --- nothing else falls back ---------------------------------------------------------------------


class TestNothingElseFallsBack:
    @pytest.mark.parametrize("column", ["is_active", "role", "mfa_required", "facility", "every other column"])
    @pytest.mark.parametrize("moment", ["typing", "committed", "waiting"])
    def test_a_change_meanwhile_stays(
        self, request, terminal, second_facility, super_admin_user, account, column, moment
    ):
        columns = COLUMNS | {"is_active": False, "role": User.Role.STAFF}
        values = {name: value for name, value in columns.items() if column in (name, "every other column")}
        if "facility" in values:
            values["facility"] = second_facility
        if moment != "typing":
            # Both are parametrized over the two moments of ``both_races``.
            race = dict(zip(("committed", "waiting"), both_races.args[1], strict=True))[moment]
        else:
            race = _while_typing(terminal)
        if moment != "typing" and "username" in values:
            values["username"] = "renamed-later"

        assert race(Way(_command, None), super_admin_user, account, **values) == DONE

        account.refresh_from_db()
        assert account.check_password(NEW)
        # The new role or the deactivation empties the salt, the command does not touch it.
        if column in ("is_active", "role", "every other column"):
            values["offline_key_salt"] = ""
        assert {name: getattr(account, name) for name in values} == values
        # The entry is in the chain of the account as it is now.
        assert _entries(account, A.CREDENTIALS_REVOKED) == [account.audit_facility]
        assert _reasons(account) == [REASON]

    def test_only_the_password_is_written(self, account):
        with CaptureQueriesContext(connection) as queries:
            assert _command(None, account)() == DONE

        writes = [query["sql"] for query in queries if query["sql"].startswith('UPDATE "core_user" SET ')]
        assert len(writes) == 1
        assert writes[0].split(" WHERE ")[0].count('" = ') == 1
        assert writes[0].startswith('UPDATE "core_user" SET "password" = ')

    def test_a_password_set_meanwhile_is_replaced(self, terminal, super_admin_user, account):
        """The operator decides, as on the password page of the administration: the last one counts."""
        race = _while_typing(terminal)

        values = {"password": make_password("Second-Passphrase-3356", hasher="md5"), "must_change_password": True}
        assert race(Way(_command, None), super_admin_user, account, **values) == DONE

        account.refresh_from_db()
        assert account.check_password(NEW)
        # Somebody else chose this password, so a forced change stays in force.
        assert account.must_change_password is True


# --- a deactivated account -----------------------------------------------------------------------


class TestADeactivatedAccount:
    """Django sets the password of such an account as well, and so does the administration.

    It opens nothing: the account stays deactivated, and signing in needs an
    active one. Whoever activates it again decides about the access.
    """

    @pytest.mark.parametrize("role", [User.Role.LEAD, User.Role.SUPER_ADMIN])
    def test_gets_the_password_but_stays_deactivated(self, account, role):
        User.objects.filter(pk=account.pk).update(is_active=False, role=role)

        assert _command(None, account)() == DONE

        account.refresh_from_db()
        assert (account.is_active, account.check_password(NEW)) == (False, True)
        assert _reasons(account) == [REASON]
        browser = HttpClient()
        browser.post(reverse("login"), {"username": account.username, "password": NEW})
        assert "_auth_user_id" not in browser.session

    def test_the_password_counts_once_somebody_activates_the_account(self, account):
        User.objects.filter(pk=account.pk).update(is_active=False)
        assert _command(None, account)() == DONE
        User.objects.filter(pk=account.pk).update(is_active=True)

        browser = HttpClient()
        browser.post(reverse("login"), {"username": account.username, "password": NEW})

        assert browser.session["_auth_user_id"] == str(account.pk)


# --- what the old password gave ------------------------------------------------------------------


class TestTheOldPasswordIsRevoked:
    def test_every_session_ends_and_the_entry_names_the_command_line(self, facility, account):
        browser = _browser(account)
        profile = reverse("core:account_profile")
        assert browser.get(profile).status_code == 200

        assert _command(None, account)() == DONE

        assert browser.get(profile)["Location"].startswith(reverse("login"))
        assert not StoredSession.objects.filter(session_key=browser.session.session_key or "-").exists()
        entry = AuditLog.objects.get(action=A.CREDENTIALS_REVOKED)
        assert (entry.facility, entry.user, entry.actor, entry.ip_address) == (facility, account, None, None)
        assert (entry.target_type, entry.target_id) == ("User", str(account.pk))
        assert entry.detail == {"reason": REASON}
        chain = verify_chain(facility)
        assert chain.ok, chain.breaks

    def test_lock_forced_change_and_offline_key_stay(self, account):
        """``manage.py unlock`` lifts the lock; the key derived from the old password opens nothing any more."""
        _lock_out(account)
        User.objects.filter(pk=account.pk).update(must_change_password=True)

        assert _command(None, account)() == DONE

        account.refresh_from_db()
        assert is_locked(account)
        assert (account.must_change_password, account.offline_key_salt) == (True, "salt-before")

    def test_without_the_entry_the_password_stays(self, account):
        with patch("core.services.security.credentials.audit_event", side_effect=RuntimeError("no entry")):
            with pytest.raises(RuntimeError, match="no entry"):
                _command(None, account)()

        assert User.objects.get(pk=account.pk).password == account.password


# --- the terminal --------------------------------------------------------------------------------


class TestTheTerminal:
    """Name, arguments, questions and answers are those of Django's command."""

    @staticmethod
    def _run(*args, **options):
        out, err = StringIO(), StringIO()
        try:
            call_command("changepassword", *args, stdout=out, stderr=err, **options)
            outcome = None
        except CommandError as exc:
            outcome = str(exc)
        return outcome, out.getvalue(), err.getvalue()

    def test_the_command_of_the_project_answers(self):
        assert get_commands()["changepassword"] != "django.contrib.auth"

    def test_a_new_password(self, terminal, account):
        account.display_name = "Typed Account"
        account.save(update_fields=["display_name"])

        outcome, out, err = self._run(account.username, database="default")

        assert (outcome, err) == (None, "")
        assert out == (
            "Changing password for user 'Typed Account'\nPassword changed successfully for user 'Typed Account'\n"
        )
        assert terminal.prompts == ["Password: ", "Password (again): "]

    def test_the_own_name_is_the_default(self, monkeypatch, account):
        monkeypatch.setattr("getpass.getuser", lambda: account.username)

        assert self._run()[0] is None

        assert User.objects.get(pk=account.pk).check_password(NEW)

    def test_two_different_passwords_and_a_refused_one_can_be_typed_again(self, terminal, account):
        terminal.answers = [NEW, "Mistyped-Passphrase-3356", "short", "short", NEW, NEW]

        outcome, out, err = self._run(account.username)

        assert outcome is None
        assert "Passwords do not match. Please try again.\n" in out
        assert "zu kurz" in err
        assert User.objects.get(pk=account.pk).check_password(NEW)

    def test_the_password_is_compared_with_the_account(self, terminal, account):
        terminal.answers = [account.username] * 6

        outcome, _out, err = self._run(account.username)

        assert outcome == "Aborting password change for user 'typed-account' after 3 attempts"
        assert err.count("zu ähnlich") == 3
        assert User.objects.get(pk=account.pk).password == account.password
        assert _reasons(account) == []

    def test_nothing_typed(self, terminal, account):
        terminal.answers = [""]

        assert self._run(account.username)[0] == "aborted"
        assert User.objects.get(pk=account.pk).password == account.password

    def test_an_unknown_account(self, terminal):
        assert self._run("nobody")[0] == "user 'nobody' does not exist"
        assert terminal.prompts == []

    def test_an_account_deleted_meanwhile(self, terminal, account):
        def delete():
            User.objects.filter(pk=account.pk).delete()
            return CHANGED

        terminal.meanwhile = delete

        assert self._run(account.username)[0] == "user 'typed-account' does not exist"
        assert not AuditLog.objects.filter(action=A.CREDENTIALS_REVOKED).exists()

    @pytest.mark.parametrize("answers", [[NEW, NEW], [NEW, "Mistyped-Passphrase-3356", NEW, NEW], ["3356", "3356"] * 3])
    def test_no_password_is_shown(self, caplog, terminal, account, answers):
        terminal.answers = answers

        shown = " ".join(str(part) for part in self._run(account.username)) + caplog.text

        assert not any(answer in shown for answer in answers)
        details = AuditLog.objects.filter(action=A.CREDENTIALS_REVOKED).values_list("detail", flat=True)
        assert not any(answer in str(detail) for answer in answers for detail in details)


# --- the database role of the application --------------------------------------------------------


class TestUnderTheRoleOfTheApplication:
    """The manual runs the command in the container of the application, so row level security applies."""

    @pytest.mark.parametrize(
        "values",
        [
            {},
            {"facility": "second"},
            {"facility": None},
            {"role": User.Role.SUPER_ADMIN},
            {"role": User.Role.SUPER_ADMIN, "facility": None},
            {"is_active": False},
        ],
        ids=["unchanged", "moved", "taken out", "promoted", "system account", "deactivated"],
    )
    def test_the_account_is_found_and_the_entry_accepted(
        self,
        rls_test_role,  # noqa: F811
        second_facility,
        super_admin_user,
        account,
        values,
    ):
        if values.get("facility") == "second":
            values = values | {"facility": second_facility}
        command = _command(None, account)

        def restricted():
            with as_rls_role(rls_test_role, facility_id="") as cursor:
                result = command()
                cursor.execute("SELECT current_user, row_security_active('core_auditlog')")
                assert cursor.fetchone() == (rls_test_role, True)
            return result

        results = run_sessions(
            _held("command", restricted, account),
            Session("administration", _meanwhile(account, **values) if values else lambda: CHANGED),
        )

        assert results == {"command": DONE, "administration": CHANGED}
        stored = User.objects.get(pk=account.pk)
        assert stored.check_password(NEW)
        assert {column: getattr(stored, column) for column in values} == values
        assert _entries(account, A.CREDENTIALS_REVOKED) == [stored.audit_facility]
        for scope in (account.facility, second_facility, None):
            chain = verify_chain(scope)
            assert chain.ok, chain.breaks


# --- lock order ----------------------------------------------------------------------------------


@pytest.fixture
def place(facility, super_admin_user, account):
    return Place(facility, account, account, super_admin_user)


command_first = pytest.mark.parametrize("command_first", [True, False], ids=["command first", "other change first"])


class TestLockOrder:
    """Account, facility row, chain lock: neither side is aborted, whoever comes first."""

    @staticmethod
    def _meet(place, other, *, command_first, command_holds, other_holds):
        sessions = [
            Session("command", _command(None, place.account), park_after=command_holds if command_first else None),
            Session("other", other, park_after=None if command_first else other_holds),
        ]
        return run_sessions(*(sessions if command_first else reversed(sessions)))

    @staticmethod
    def _assert_stored(place):
        assert User.objects.get(pk=place.account.pk).check_password(NEW)
        assert _reasons(place.account) == [REASON]
        chain = verify_chain(place.facility)
        assert chain.ok, chain.breaks

    @command_first
    @pytest.mark.parametrize(
        ("changes", "holds"),
        [
            ({"display_name": "Edited"}, _account_is_locked),
            ({"role": "staff"}, _account_is_locked),
            ({"username": "renamed-{}"}, _is_update_of("core_user")),
        ],
        ids=["another field", "role", "sign-in name"],
    )
    def test_the_account_is_saved_meanwhile(self, place, changes, holds, command_first):
        results = self._meet(
            place,
            _admin_form(**changes)(place),
            command_first=command_first,
            command_holds=_account_is_locked,
            other_holds=holds,
        )

        assert results == {"command": DONE, "other": CHANGED}
        self._assert_stored(place)
        stored = User.objects.get(pk=place.account.pk)
        expected = {column: value.format("typed-account") for column, value in changes.items()}
        assert {column: getattr(stored, column) for column in changes} == expected

    @command_first
    @pytest.mark.parametrize(
        "command_holds", [_account_is_locked, _is_insert_into("core_auditlog")], ids=["account held", "chain held"]
    )
    @pytest.mark.parametrize(
        ("save", "table"),
        [
            (_saving_the_facility, "core_facility"),
            (_saving_the_settings_in_the_admin, "core_settings"),
            (_saving_the_settings, "core_settings"),
        ],
        ids=["facility", "settings in the admin", "settings"],
    )
    def test_the_facility_is_saved_meanwhile(self, place, save, table, command_holds, command_first):
        results = self._meet(
            place,
            save(place),
            command_first=command_first,
            command_holds=command_holds,
            other_holds=_is_update_of(table),
        )

        assert results == {"command": DONE, "other": CHANGED}
        self._assert_stored(place)

    @command_first
    def test_somebody_mistypes_the_password_meanwhile(self, place, command_first):
        """That entry holds the chain lock and needs a key share lock on the account at commit."""
        results = self._meet(
            place,
            _failed_sign_in(place.account),
            command_first=command_first,
            command_holds=_account_is_locked,
            other_holds=_is_insert_into("core_auditlog"),
        )

        assert results == {"command": DONE, "other": 200}
        self._assert_stored(place)
        assert AuditLog.objects.filter(action=A.LOGIN_FAILED, user=place.account).count() == 1
