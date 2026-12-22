"""Account administration while somebody else promotes or moves the account (Refs #3356).

The races run real transactions on two PostgreSQL connections. The action is
held after its last look at the account and before its first lock or write;
the other session then makes the account a system account or moves it to
another facility and commits. The action has to decide by the account as it is
when it writes: no change, no invitation and no unlock entry for an account
the person may no longer manage.

The observation does not depend on one particular correction. An action that
locks the account before it looks at it is held right before that lock.

:class:`TestRights` records who reaches which account without any race.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

import pytest
from django.contrib.messages import SUCCESS, get_messages
from django.core import mail
from django.core.management import call_command
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, User, WorkItem
from core.services.audit import audit_event
from core.services.security import LOCKOUT_THRESHOLD, is_locked
from core.services.user_access import resend_invitation_for_any_user, resend_user_invitation
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_account_change_lock_cycles import (
    CHANGED,
    PASSWORD,
    _account_is_locked,
    _browser,
    _is_update_of,
    _status,
)
from tests.test_admin_audit_completeness import form_data

pytestmark = pytest.mark.postgres
parallel = pytest.mark.django_db(transaction=True)

A = AuditLog.Action
DONE = "done"
REFUSED = "refused"


@pytest.fixture(autouse=True)
def _mail_in_memory(settings):
    settings.MAILERS = {"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}}


@pytest.fixture
def account(facility):
    """A regular account of the facility that has not been set up yet."""
    return _pending(facility, "changed-account")


@pytest.fixture
def system_admin(super_admin_user):
    return super_admin_user


def _pending(facility, name, role=User.Role.STAFF, password=None):
    return User.objects.create_user(
        username=name,
        password=password,
        email=f"{name}@example.invalid",
        facility=facility,
        role=role,
        must_change_password=True,
    )


# --- the other session ---------------------------------------------------------------------------


def _meanwhile(account, **values):
    """Another administrator stores *values* on the account and commits."""

    def change():
        current = User.objects.get(pk=account.pk)
        for name, value in values.items():
            setattr(current, name, value)
        current.save(update_fields=list(values))
        return CHANGED

    return change


def _promoted(account, second_facility):
    """A system account keeps its facility, so a check of the facility alone does not notice it."""
    return {"role": User.Role.SUPER_ADMIN}


def _moved(account, second_facility):
    return {"facility": second_facility}


both_changes = pytest.mark.parametrize("change", [_promoted, _moved], ids=["promoted", "moved"])


# --- the action ----------------------------------------------------------------------------------


def _names(account, params):
    values = params.values() if isinstance(params, dict) else params or ()
    return account.pk in values or account.username in values


def _held(name, job, account, *, look=None):
    """Hold *job* after its plain read number *look* of the account, at the latest before it locks or writes it."""
    seen = []

    def last_look(sql, params):
        if sql.startswith("SELECT") and ' FROM "core_user"' in sql and " FOR " not in sql and _names(account, params):
            seen.append(sql)
            return len(seen) == look
        return False

    def first_write(sql, params):
        return (_account_is_locked(sql, params) or _is_update_of("core_user")(sql, params)) and _names(account, params)

    return Session(name, job, park_after=last_look if look else None, park_before=first_write)


def _outcome(response):
    """Read the answer of a page: a success message means the action was carried out."""
    assert _status(response) in (200, 302, 403, 404, 409, 422), response.status_code
    shown = list(get_messages(response.wsgi_request))
    # A neutral answer: neither the new facility nor the new role of the account.
    assert not any(word in str(message) for word in ("Zweite Stelle", "Systemadministration") for message in shown)
    return DONE if any(message.level == SUCCESS for message in shown) else REFUSED


def _post(browser, path, data=None):
    return lambda: _outcome(browser.post(path, data or {}))


def _admin_action(action):
    def prepare(user, *accounts):
        data = {"action": action, "_selected_action": [str(account.pk) for account in accounts]}
        return _post(_browser(user), reverse("admin:core_user_changelist"), data)

    return prepare


def _access_hub(route):
    return lambda user, account: _post(_browser(user), reverse(f"core:user_access_{route}", args=[account.pk]))


def _access_hub_form(user, account, **changes):
    browser = _browser(user)
    path = reverse("core:user_access_update", args=[account.pk])
    page = browser.get(path)
    form = page.context["form"]
    data = {name: "" if form[name].value() is None else form[name].value() for name in form.fields}
    return _post(browser, path, {name: value for name, value in data.items() if value is not False} | changes)


def _admin_form(user, account, **changes):
    browser = _browser(user)
    path = reverse("admin:core_user_change", args=[account.pk])
    data = form_data(browser.get(path)) | changes
    return _post(browser, path, {name: value for name, value in data.items() if value is not False})


def _lockout_page(user, account):
    return _post(_browser(user), reverse("core:system_unlock"), {"username": account.username})


def _command(user, account):
    return lambda: call_command("unlock", account.username)


@dataclass(frozen=True)
class Way:
    """One way to act on an account; *looks* is the number of plain reads before it acts."""

    prepare: Callable
    looks: int


invite = _admin_action("resend_invitation_for_selected_users")
unlock = _admin_action("unlock_selected_users")

facility_invitations = pytest.mark.parametrize(
    "way", [Way(_access_hub("invite"), 2), Way(invite, 2)], ids=["access hub", "admin action"]
)
facility_unlocks = pytest.mark.parametrize(
    "way", [Way(_access_hub("unlock"), 2), Way(unlock, 1)], ids=["access hub", "admin action"]
)
system_unlocks = pytest.mark.parametrize(
    "way", [Way(unlock, 1), Way(_lockout_page, 1), Way(_command, 1)], ids=["admin action", "lockout page", "command"]
)


def _race(way, user, account, **values):
    """Run the action of *user*, with *values* stored by somebody else in between."""
    results = run_sessions(
        _held("action", way.prepare(user, account), account, look=way.looks),
        Session("other change", _meanwhile(account, **values)),
    )
    assert results["other change"] == CHANGED
    return results["action"]


def _race_behind_the_lock(way, user, account, **values):
    """Run the action while somebody else has stored *values* but not committed them yet.

    The action has to wait for the row lock. PostgreSQL then reads the locked
    row again, but no row that was joined to it.
    """
    results = run_sessions(
        Session(
            "other change", transaction.atomic(_meanwhile(account, **values)), park_after=_is_update_of("core_user")
        ),
        Session("action", way.prepare(user, account)),
    )
    assert results["other change"] == CHANGED
    return results["action"]


both_races = pytest.mark.parametrize("race", [_race, _race_behind_the_lock], ids=["committed", "waiting"])


def _fail_to_sign_in(account):
    for _ in range(LOCKOUT_THRESHOLD):
        audit_event(A.LOGIN_FAILED, user=account, facility=account.audit_facility)


def _entries(account, action):
    """The facilities whose chains hold an entry of *action* about the account."""
    entries = AuditLog.objects.filter(action=action, target_type="User", target_id=str(account.pk))
    return [entry.facility for entry in entries.select_related("facility").order_by("timestamp")]


# --- change --------------------------------------------------------------------------------------


@parallel
class TestChangingAnAccount:
    @both_races
    @both_changes
    def test_the_facility_no_longer_manages_the_account(self, admin_user, account, second_facility, change, race):
        """The form was loaded in time; the saved row must not bring back the old role or facility."""
        values = change(account, second_facility)
        edit = Way(partial(_admin_form, display_name="Edited"), None)

        assert race(edit, admin_user, account, **values) == REFUSED

        account.refresh_from_db()
        assert {name: getattr(account, name) for name in values} == values
        assert account.display_name == ""
        assert _entries(account, A.CONFIG_UPDATE) == []

    @both_changes
    def test_the_system_administration_edits_another_field(self, system_admin, account, second_facility, change):
        """Both changes are allowed. Saved or refused, the edit does not take back the other one."""
        values = change(account, second_facility)
        edit = Way(partial(_admin_form, display_name="Edited"), None)

        outcome = _race(edit, system_admin, account, **values)

        account.refresh_from_db()
        assert {name: getattr(account, name) for name in values} == values
        assert (outcome, account.display_name) in {(DONE, "Edited"), (REFUSED, "")}

    @pytest.mark.parametrize(
        ("actor", "values"),
        [
            ("super_admin_user", {"role": User.Role.SUPER_ADMIN}),
            ("super_admin_user", {"facility": None}),
            ("admin_user", {"role": User.Role.LEAD}),
            ("admin_user", {"is_active": False}),
        ],
        ids=["promoted", "taken out of the facility", "other role by a colleague", "deactivated by a colleague"],
    )
    def test_a_form_opened_before_the_other_change(self, request, account, actor, values):
        """The form still holds the old role, facility and state and sends them along."""
        save = _admin_form(request.getfixturevalue(actor), account, display_name="Edited")
        _meanwhile(account, **values)()

        outcome = save()

        account.refresh_from_db()
        assert {name: getattr(account, name) for name in values} == values
        assert (outcome, account.display_name) in {(DONE, "Edited"), (REFUSED, "")}

    def test_a_sign_in_meanwhile_neither_stops_the_change_nor_is_taken_back(self, admin_user, account):
        save = _admin_form(admin_user, account, display_name="Edited")
        signed_in = timezone.now()
        _meanwhile(account, last_login=signed_in)()

        assert save() == DONE

        account.refresh_from_db()
        assert (account.display_name, account.last_login) == ("Edited", signed_in)

    def test_a_refused_form_has_to_be_opened_again(self, admin_user, account):
        """The page carries the state it was opened with; sending it once more changes nothing."""
        browser = _browser(admin_user)
        path = reverse("admin:core_user_change", args=[account.pk])

        def opened():
            page = browser.get(path)
            field = re.search(r'<input type="hidden" name="basis_token" value="([^"]+)"', page.content.decode())
            data = form_data(page) | {"basis_token": field.group(1), "display_name": "Edited"}
            return {name: value for name, value in data.items() if value is not False}

        outdated = opened()
        _meanwhile(account, phone="030 0000000")()
        for data in (outdated, outdated, outdated | {"basis_token": ""}):
            refused = browser.post(path, data)
            assert refused.status_code == 200
            assert "Laden Sie die Seite neu, indem Sie das Konto erneut öffnen" in refused.content.decode()
            account.refresh_from_db()
            assert (account.display_name, account.phone) == ("", "030 0000000")

        assert browser.post(path, opened()).status_code == 302

        account.refresh_from_db()
        assert (account.display_name, account.phone) == ("Edited", "030 0000000")

    @both_changes
    def test_the_access_hub_checks_again_under_its_lock(self, admin_user, account, second_facility, change):
        values = change(account, second_facility)
        edit = Way(partial(_access_hub_form, display_name="Edited"), None)

        assert _race(edit, admin_user, account, **values) == REFUSED

        account.refresh_from_db()
        assert {name: getattr(account, name) for name in values} == values
        assert account.display_name == ""
        assert _entries(account, A.USER_ACCESS_UPDATED) == []


# --- invite again --------------------------------------------------------------------------------


@parallel
class TestInvitingAgain:
    @both_races
    @pytest.mark.parametrize("password", [None, PASSWORD], ids=["no password", "initial password"])
    @both_changes
    @facility_invitations
    def test_the_facility_no_longer_manages_the_account(
        self, facility, admin_user, second_facility, way, change, password, race
    ):
        account = _pending(facility, "changed-account", password=password)

        assert race(way, admin_user, account, **change(account, second_facility)) == REFUSED

        assert mail.outbox == []
        assert _entries(account, A.USER_INVITE_SENT) == []
        stored = account.password
        account.refresh_from_db()
        assert account.password == stored

    @both_changes
    def test_the_other_selected_account_is_invited(self, facility, admin_user, account, second_facility, change):
        other = _pending(facility, "other-account")
        both = Way(lambda user, changed: invite(user, changed, other), 2)

        assert _race(both, admin_user, account, **change(account, second_facility)) == DONE

        assert [message.to for message in mail.outbox] == [[other.email]]
        assert _entries(account, A.USER_INVITE_SENT) == []
        assert _entries(other, A.USER_INVITE_SENT) == [facility]

    @pytest.mark.parametrize(
        ("actor", "way"),
        [
            ("admin_user", Way(_access_hub("invite"), 2)),
            ("admin_user", Way(invite, 2)),
            ("super_admin_user", Way(invite, 1)),
        ],
        ids=["access hub", "admin action of the facility", "admin action of the system administration"],
    )
    def test_the_person_has_set_up_the_account(self, request, facility, actor, way):
        """The person signs in with the initial password and chooses an own one, which has to stay valid."""
        account = _pending(facility, "changed-account", password=PASSWORD)
        own = User(username=account.username)
        own.set_password("Own-Passphrase-3356")

        outcome = _race(way, request.getfixturevalue(actor), account, password=own.password, must_change_password=False)

        assert outcome == REFUSED
        account.refresh_from_db()
        assert account.check_password("Own-Passphrase-3356")
        assert mail.outbox == []
        assert _entries(account, A.USER_INVITE_SENT) == []

    def test_the_address_was_corrected(self, admin_user, account):
        outcome = _race(Way(_access_hub("invite"), 2), admin_user, account, email="corrected@example.invalid")

        assert outcome == DONE
        assert [message.to for message in mail.outbox] == [["corrected@example.invalid"]]

    @pytest.mark.parametrize("actor", ["admin_user", "super_admin_user"])
    def test_the_admin_action_names_the_address_it_used(self, request, account, actor):
        browser = _browser(request.getfixturevalue(actor))
        data = {"action": "resend_invitation_for_selected_users", "_selected_action": [str(account.pk)]}

        def submit():
            response = browser.post(reverse("admin:core_user_changelist"), data)
            assert _status(response) == 302
            return [str(message) for message in get_messages(response.wsgi_request)]

        results = run_sessions(
            _held("action", submit, account, look=1),
            Session("other change", _meanwhile(account, email="corrected@example.invalid")),
        )

        assert results["action"] == ["Einladungslink an corrected@example.invalid gesendet"]
        assert [message.to for message in mail.outbox] == [["corrected@example.invalid"]]

    @both_races
    def test_the_system_administration_invites_a_moved_account(self, system_admin, account, second_facility, race):
        """Still allowed; the entry belongs to the facility the account is in now."""
        assert race(Way(invite, 1), system_admin, account, facility=second_facility) == DONE

        assert [message.to for message in mail.outbox] == [[account.email]]
        assert _entries(account, A.USER_INVITE_SENT) == [second_facility]


def _invite_for_the_facility(account, administrator, system_admin):
    return resend_user_invitation(account, facility=account.facility, actor=administrator)


def _invite_for_the_installation(account, administrator, system_admin):
    return resend_invitation_for_any_user(account, actor=system_admin)


@parallel
@pytest.mark.parametrize(
    "resend", [_invite_for_the_facility, _invite_for_the_installation], ids=["facility", "installation"]
)
class TestAnInterruptedInvitation:
    """Inviting again first revokes the initial password, in a transaction of its own."""

    @pytest.mark.parametrize("failure", [OSError, SystemExit], ids=["mail server fails", "worker is stopped"])
    def test_the_revoked_password_is_recorded(self, facility, admin_user, system_admin, monkeypatch, resend, failure):
        account = _pending(facility, "changed-account", password=PASSWORD)
        started = timezone.now()

        def fail(user):
            raise failure("interrupted")

        monkeypatch.setattr("core.services.user_access.send_invite_email", fail)
        try:
            assert resend(account, admin_user, system_admin) is False
        except SystemExit:
            assert failure is SystemExit

        account.refresh_from_db()
        assert _entries(account, A.USER_INVITE_SENT) == []
        recorded = AuditLog.objects.filter(user=account, timestamp__gte=started).exists()
        assert account.check_password(PASSWORD) or recorded, "password revoked without an entry"

    def test_the_entry_of_the_revoked_password_names_who_and_why(self, facility, admin_user, system_admin, resend):
        account = _pending(facility, "changed-account", password=PASSWORD)

        assert resend(account, admin_user, system_admin) is True
        assert resend(account, admin_user, system_admin) is True

        account.refresh_from_db()
        assert not account.has_usable_password()
        # The second invitation finds no password to revoke.
        entry = AuditLog.objects.get(action=A.CREDENTIALS_REVOKED, user=account)
        actor = entry.actor
        assert actor == (admin_user if resend is _invite_for_the_facility else system_admin)
        assert (entry.facility, entry.target_id) == (facility, str(account.pk))
        assert entry.detail == {
            "reason": "invite_resend",
            "username": account.username,
            "actor_id": actor.pk,
            "actor_username": actor.username,
        }

    def test_nothing_happens_if_the_entry_cannot_be_written(
        self, facility, admin_user, system_admin, monkeypatch, resend
    ):
        account = _pending(facility, "changed-account", password=PASSWORD)

        def fail(*args, **kwargs):
            raise OSError("no entry")

        monkeypatch.setattr(AuditLog, "save", fail)
        with pytest.raises(OSError, match="no entry"):
            resend(account, admin_user, system_admin)

        account.refresh_from_db()
        assert account.check_password(PASSWORD)
        assert mail.outbox == []


# --- unlock --------------------------------------------------------------------------------------


@parallel
class TestUnlocking:
    @both_races
    @both_changes
    @facility_unlocks
    def test_the_facility_no_longer_manages_the_account(self, admin_user, account, second_facility, way, change, race):
        _fail_to_sign_in(account)

        assert race(way, admin_user, account, **change(account, second_facility)) == REFUSED

        assert _entries(account, A.LOGIN_UNLOCK) == []

    @both_changes
    def test_the_other_selected_account_is_unlocked(self, facility, admin_user, account, second_facility, change):
        other = _pending(facility, "other-account")
        for locked in (account, other):
            _fail_to_sign_in(locked)
        both = Way(lambda user, changed: unlock(user, changed, other), 1)

        assert _race(both, admin_user, account, **change(account, second_facility)) == DONE

        assert _entries(account, A.LOGIN_UNLOCK) == []
        assert _entries(other, A.LOGIN_UNLOCK) == [facility]
        assert not is_locked(other)

    @both_races
    @system_unlocks
    def test_the_system_administration_unlocks_a_moved_account(self, system_admin, account, second_facility, way, race):
        """Still allowed; the entry belongs to the facility the account is in now."""
        _fail_to_sign_in(account)

        assert race(way, system_admin, account, facility=second_facility) in (DONE, None)

        assert _entries(account, A.LOGIN_UNLOCK) == [second_facility]
        assert not is_locked(account)

    @system_unlocks
    def test_a_system_account_gets_no_unlock_entry(self, system_admin, account, way):
        """System accounts are never locked."""
        _fail_to_sign_in(account)

        assert _race(way, system_admin, account, role=User.Role.SUPER_ADMIN) in (REFUSED, None)

        assert _entries(account, A.LOGIN_UNLOCK) == []


@parallel
@pytest.mark.parametrize(
    ("way", "action"),
    [
        (Way(_access_hub("invite"), 2), A.USER_INVITE_SENT),
        (Way(invite, 2), A.USER_INVITE_SENT),
        (Way(_access_hub("unlock"), 2), A.LOGIN_UNLOCK),
        (Way(unlock, 1), A.LOGIN_UNLOCK),
    ],
    ids=["invite in the access hub", "invite in the admin", "unlock in the access hub", "unlock in the admin"],
)
def test_an_unrelated_change_does_not_stop_the_action(facility, admin_user, account, way, action):
    """Somebody else corrects the display name; the account is still managed by the same facility."""
    _fail_to_sign_in(account)

    assert _race(way, admin_user, account, display_name="Corrected") == DONE

    account.refresh_from_db()
    assert account.display_name == "Corrected"
    assert _entries(account, action) == [facility]


# --- lock state ----------------------------------------------------------------------------------


@parallel
@both_changes
@pytest.mark.parametrize("view", ["list", "detail"])
def test_the_lock_state_after_the_change_is_not_shown(admin_user, account, second_facility, change, view):
    """The account is locked only after it left; its former facility must not learn that."""
    browser = _browser(admin_user)

    def look():
        if view == "list":
            rows = browser.get(reverse("core:user_access_list")).context["access_rows"]
            return [row.user.username for row in rows if row.is_locked]
        response = browser.get(reverse("core:user_access_update", args=[account.pk]))
        return response.status_code != 404 and response.context["account_is_locked"]

    def leave_and_get_locked():
        _meanwhile(account, **change(account, second_facility))()
        _fail_to_sign_in(User.objects.get(pk=account.pk))
        return CHANGED

    def accounts_are_read(sql, params):
        names = account.pk in params if view == "detail" else "ORDER BY" in sql
        return sql.startswith("SELECT") and ' FROM "core_user"' in sql and " FOR " not in sql and names

    results = run_sessions(
        Session("page", look, park_after=accounts_are_read), Session("other change", leave_and_get_locked)
    )

    assert results == {"page": [] if view == "list" else False, "other change": CHANGED}


# --- new task ------------------------------------------------------------------------------------


@parallel
@pytest.mark.parametrize("offline", [False, True], ids=["page", "offline sync"])
@pytest.mark.parametrize(
    "change",
    [_promoted, _moved, lambda account, second_facility: {"is_active": False}],
    ids=["promoted", "moved", "deactivated"],
)
def test_a_new_task_for_an_account_that_is_gone(staff_user, account, second_facility, change, offline):
    """The form accepted the account; changing and bulk-assigning a task check it again under a lock."""
    data = {"item_type": "task", "title": "Return a call", "priority": "normal", "assigned_to": str(account.pk)}
    create = _browser(staff_user)
    # The offline sync keeps a refused entry only if the answer is no success.
    headers = {"accept": "application/json"} if offline else {}
    refusal = 422 if offline else 200

    def submit():
        response = create.post(reverse("core:workitem_create"), data, headers=headers)
        if _status(response) == refusal and "Die Zielperson muss aktiv" in response.content.decode():
            return REFUSED
        return response.status_code

    results = run_sessions(
        _held("task", submit, account, look=1),
        Session("other change", _meanwhile(account, **change(account, second_facility))),
    )

    assert results == {"task": REFUSED, "other change": CHANGED}
    assert not WorkItem.objects.exists()


# --- rights without a race -----------------------------------------------------------------------


CHANGE = "change in the admin"
INVITE = "invite in the admin"
UNLOCK = "unlock in the admin"
HUB = "page in the access hub"
HUB_INVITE = "invite in the access hub"
HUB_UNLOCK = "unlock in the access hub"
LOCKOUT_PAGE = "unlock on the lockout page"


def _has_changed(user, account):
    if user.is_super_admin or account.facility == user.facility:
        path = reverse("admin:core_user_change", args=[account.pk])
        if _browser(user).get(path).status_code == 200:
            _admin_form(user, account, display_name="Edited")()
    account.refresh_from_db()
    return account.display_name == "Edited"


def _has_invited(prepare):
    def act(user, account):
        mail.outbox.clear()
        prepare(user, account)()
        return [message.to for message in mail.outbox] == [[account.email]]

    return act


def _has_unlocked(prepare):
    def act(user, account):
        _fail_to_sign_in(account)
        prepare(user, account)()
        return bool(_entries(account, A.LOGIN_UNLOCK))

    return act


_WAYS = {
    CHANGE: _has_changed,
    INVITE: _has_invited(invite),
    UNLOCK: _has_unlocked(unlock),
    HUB: lambda user, account: (
        _browser(user).get(reverse("core:user_access_update", args=[account.pk])).status_code == 200
    ),
    HUB_INVITE: _has_invited(_access_hub("invite")),
    HUB_UNLOCK: _has_unlocked(_access_hub("unlock")),
    LOCKOUT_PAGE: _has_unlocked(_lockout_page),
}

_SYSTEM_ADMINISTRATION = {
    "system account without facility": {CHANGE, INVITE},
    "system account with facility": {CHANGE, INVITE},
    "regular account": {CHANGE, INVITE, UNLOCK, LOCKOUT_PAGE},
    "regular account of another facility": {CHANGE, INVITE, UNLOCK, LOCKOUT_PAGE},
    "regular account without facility": {CHANGE, INVITE, UNLOCK, LOCKOUT_PAGE},
}


@pytest.mark.django_db
class TestRights:
    """Who reaches which account; the checks under the lock must not change this table."""

    @pytest.mark.parametrize(
        ("role", "has_facility", "expected"),
        [
            (User.Role.SUPER_ADMIN, False, _SYSTEM_ADMINISTRATION),
            (User.Role.SUPER_ADMIN, True, _SYSTEM_ADMINISTRATION),
            (
                User.Role.FACILITY_ADMIN,
                True,
                {"regular account": {CHANGE, INVITE, UNLOCK, HUB, HUB_INVITE, HUB_UNLOCK}},
            ),
            (User.Role.LEAD, True, {}),
        ],
        ids=["system administration", "system administration with facility", "facility administration", "lead"],
    )
    def test_reachable_accounts(self, facility, second_facility, settings, role, has_facility, expected):
        settings.RATELIMIT_ENABLE = False
        user = User.objects.create_user(
            username="acting-person", password=PASSWORD, role=role, facility=facility if has_facility else None
        )
        accounts = {
            "system account without facility": (None, User.Role.SUPER_ADMIN),
            "system account with facility": (facility, User.Role.SUPER_ADMIN),
            "regular account": (facility, User.Role.STAFF),
            "regular account of another facility": (second_facility, User.Role.STAFF),
            "regular account without facility": (None, User.Role.STAFF),
        }

        reached = {
            kind: {
                way
                for number, (way, act) in enumerate(_WAYS.items())
                if act(user, _pending(place, f"{kind.replace(' ', '-')}-{number}", role=target_role))
            }
            for kind, (place, target_role) in accounts.items()
        }

        assert {kind: ways for kind, ways in reached.items() if ways} == expected
