"""Account changes next to an audit entry that names the same account (Refs #3359).

An audit writer takes the chain lock of its facility, inserts its row and
commits. The foreign key check of that row runs at COMMIT and needs ``FOR KEY
SHARE`` on the account. An account change that holds the account ``FOR
UPDATE`` and then asks for the same chain lock closes a cycle, which
PostgreSQL resolves with ``40P01``: the entry or the change is lost.

Two statements take the conflicting lock:

* ``SELECT ... FOR UPDATE`` on the account;
* an ``UPDATE`` that changes a column with a unique index, which is the
  sign-in name. It conflicts even if the account was locked with ``FOR NO KEY
  UPDATE`` before, so the changes of the sign-in name are cases of their own.

The order every side has to share: accounts, then facility rows, then every
chain lock in key order, and only then the first audit row.

The facility rows are part of it because of the quick-exit trigger: an account
that changes its facility locks the old and the new facility row, and saving a
facility or its settings locks that row before it asks for the chain lock.

The second half of the file holds what a weaker row lock must not give up: two
changes of one account exclude each other, and an unlock link or a backup code
works once.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.core import mail
from django.db import connection, transaction
from django.test import Client as HttpClient
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django_otp.oath import totp

from core.admin_site import anlaufstelle_admin_site
from core.models import (
    AuditLog,
    DocumentType,
    EncryptedTOTPDevice,
    Facility,
    FieldTemplate,
    Organization,
    Settings,
    TimeFilter,
    User,
)
from core.services.audit import audit_event
from core.services.audit.chain import advisory_lock_id, advisory_lock_name, verify_chain
from core.services.compliance.breach_detection import run_all_detections, run_system_detections
from core.services.fk_locks import lock_fk_targets
from core.services.security import LOCKOUT_THRESHOLD, generate_backup_codes, is_locked
from core.services.security.lockout_recovery import build_recovery_token, consume_recovery_token
from core.services.security.mfa import _hash_code, disable_mfa
from core.services.system import update_settings
from core.services.user_access import reset_user_mfa, update_user_access, user_access_basis_token
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_admin_audit_completeness import form_data
from tests.test_admin_deletion_lock_cycles import _is_row_lock_on, _is_update_of

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

A = AuditLog.Action
CHANGED = "changed"
PASSWORD = "testpass123"
NEW_PASSWORD = "Another-Passphrase-3359"

_account_is_locked = _is_row_lock_on("core_user")
_account_is_updated = _is_update_of("core_user")


def _is_insert_into(table):
    return lambda sql, params: sql.startswith(f'INSERT INTO "{table}"')


def _is_delete_from(table):
    return lambda sql, params: sql.startswith(f'DELETE FROM "{table}"')


def _is_chain_lock(sql, params):
    return "pg_advisory_xact_lock(hashtext(" in sql


def _is_chain_lock_of(facility):
    name = advisory_lock_name(facility and facility.pk)
    return lambda sql, params: _is_chain_lock(sql, params) and list(params) == [name]


@dataclass
class Place:
    """One facility with the account that changes and the administrator who may change it."""

    facility: Facility
    administrator: User
    account: User
    system_admin: User


def _place(facility, name, system_admin):
    account = User.objects.create_user(
        username=f"{name}-account",
        password=PASSWORD,
        email=f"{name}@example.invalid",
        facility=facility,
        role=User.Role.STAFF,
    )
    EncryptedTOTPDevice.objects.create(user=account, name="Authenticator", confirmed=True)
    administrator = User.objects.create_user(
        username=f"{name}-administrator", password=PASSWORD, facility=facility, role=User.Role.FACILITY_ADMIN
    )
    return Place(facility, administrator, account, system_admin)


@pytest.fixture
def places(facility, second_facility, super_admin_user):
    return [_place(facility, "first", super_admin_user), _place(second_facility, "second", super_admin_user)]


def _browser(user):
    browser = HttpClient(raise_request_exception=False)
    browser.force_login(user)
    session = browser.session
    session["mfa_verified"] = True
    session.save()
    return browser


def _status(response):
    """Raise what ended this request.

    The test client notes the exception of every request that fails meanwhile,
    also in another thread; only an answer 500 belongs to this one.
    """
    if response.status_code == 500 and response.exc_info:
        raise response.exc_info[1]
    return response.status_code


def _submission(browser, path, data):
    """The submission of a form as a job for another session."""

    def submit():
        status = _status(browser.post(path, data))
        assert status == 302, status
        return CHANGED

    return submit


def _password_in_the_admin(place):
    data = {"password1": NEW_PASSWORD, "password2": NEW_PASSWORD, "usable_password": "true"}
    path = reverse("admin:auth_user_password_change", args=[place.account.pk])
    return _submission(_browser(place.system_admin), path, data)


def _admin_form(**changes):
    def prepare(place):
        browser = _browser(place.system_admin)
        path = reverse("admin:core_user_change", args=[place.account.pk])
        values = {name: value.format(place.account.username) for name, value in changes.items()}
        return _submission(browser, path, form_data(browser.get(path)) | values)

    return prepare


def _access_hub(**changes):
    def prepare(place):
        account = User.objects.get(pk=place.account.pk)
        fields = ("username", "email", "display_name", "role", "is_active", "mfa_required", "can_confirm_deletion")
        values = {name: getattr(account, name) for name in fields}
        values |= {
            name: value.format(account.username) if isinstance(value, str) else value for name, value in changes.items()
        }
        basis = user_access_basis_token(account)

        def save():
            update_user_access(account, facility=place.facility, actor=place.administrator, basis_token=basis, **values)
            return CHANGED

        return save

    return prepare


def _second_factor_reset(place):
    return lambda: reset_user_mfa(place.account, actor=place.administrator).removed_anything and CHANGED


def _second_factor_disabled(place):
    return lambda: disable_mfa(place.account) is not None and CHANGED


def _backup_codes_renewed(place):
    device = EncryptedTOTPDevice.objects.get(user=place.account)
    data = {"password": PASSWORD, "confirm_regeneration": "on", "token": f"{totp(device.bin_key):06d}"}
    return _submission(_browser(place.account), reverse("mfa_backup_codes_regenerate"), data)


def _device_replaced(place):
    """Acknowledge the new codes, which replaces the device and the codes."""
    browser = _browser(place.account)
    change = reverse("mfa_device_change")
    assert browser.get(change).status_code == 200
    pending = EncryptedTOTPDevice.objects.get(user=place.account, confirmed=False)
    assert browser.post(change, {"token": f"{totp(pending.bin_key):06d}"}).status_code == 302
    return _submission(browser, reverse("mfa_backup_codes"), {"confirm_saved": "on"})


def _lock_out(account):
    for _ in range(LOCKOUT_THRESHOLD):
        audit_event(A.LOGIN_FAILED, user=account, facility=account.facility)


def _unlock_link(place):
    _lock_out(place.account)
    token = build_recovery_token(place.account)
    return lambda: consume_recovery_token(token, ip_address=None) is not None and CHANGED


def _unlock_by_code(account, code):
    data = {"username": account.username, "backup_code": code}
    return lambda: HttpClient().post(reverse("core:lockout_recovery_backup_code"), data).status_code


def _has_no_factor(account):
    return not EncryptedTOTPDevice.objects.filter(user=account).exists()


@dataclass(frozen=True)
class Change:
    prepare: Callable[[Place], Callable[[], object]]
    action: str
    applied: Callable[[User], bool]
    # The change holds the account with the lock in question and has not asked for the chain lock yet.
    # A new sign-in name takes that lock with the UPDATE itself, so those cases park after it.
    park_after: Callable[[str, object], bool] = _account_is_locked


def _case(case_id, *args, **kwargs):
    return pytest.param(Change(*args, **kwargs), id=case_id)


def _failed_sign_in(account):
    """Somebody mistypes the password of the account; the entry names the account."""

    def sign_in():
        browser = HttpClient(raise_request_exception=False)
        return _status(browser.post(reverse("login"), {"username": account.username, "password": "wrong"}))

    return sign_in


class TestAnEntryThatNamesTheAccount:
    """The change and the entry of another session both commit, in two facilities at once."""

    @pytest.mark.parametrize(
        "change",
        [
            _case(
                "password in the admin",
                _password_in_the_admin,
                A.CREDENTIALS_REVOKED,
                lambda account: account.check_password(NEW_PASSWORD),
            ),
            _case(
                "role in the admin",
                _admin_form(role="lead"),
                A.USER_ROLE_CHANGED,
                lambda account: account.role == User.Role.LEAD,
            ),
            _case(
                "sign-in name in the admin",
                _admin_form(username="renamed-{}"),
                A.CONFIG_UPDATE,
                lambda account: account.username.startswith("renamed-"),
                park_after=_account_is_updated,
            ),
            _case(
                "role in the access hub",
                _access_hub(role="lead"),
                A.USER_ROLE_CHANGED,
                lambda account: account.role == User.Role.LEAD,
            ),
            _case(
                "sign-in name in the access hub",
                _access_hub(username="renamed-{}"),
                A.USER_ACCESS_UPDATED,
                lambda account: account.username.startswith("renamed-"),
                park_after=_account_is_updated,
            ),
            _case("second factor reset", _second_factor_reset, A.MFA_RESET_BY_ADMIN, _has_no_factor),
            _case("second factor disabled", _second_factor_disabled, A.MFA_DISABLED, _has_no_factor),
            _case(
                "backup codes renewed",
                _backup_codes_renewed,
                A.BACKUP_CODES_REGENERATED,
                lambda account: account.staticdevice_set.get().token_set.count() == 10,
                # The first transaction of the view only checks the factor; this is the second one.
                park_after=_is_insert_into("otp_static_statictoken"),
            ),
            _case(
                "device replaced",
                _device_replaced,
                A.BACKUP_CODES_GENERATED,
                lambda account: account.staticdevice_set.get().token_set.count() == 10,
            ),
            _case(
                "device replaced, codes stored",
                _device_replaced,
                A.MFA_ENABLED,
                lambda account: account.staticdevice_set.get().token_set.count() == 10,
                park_after=_is_insert_into("otp_static_statictoken"),
            ),
            _case("unlock link", _unlock_link, A.LOGIN_UNLOCK, lambda account: not is_locked(account)),
        ],
    )
    def test_the_change_and_a_failed_sign_in_both_commit(self, places, change):
        changes = [
            Session(f"change {number}", change.prepare(place), park_after=change.park_after)
            for number, place in enumerate(places)
        ]
        sign_ins = [Session(f"sign-in {number}", _failed_sign_in(place.account)) for number, place in enumerate(places)]
        failures = AuditLog.objects.filter(action=A.LOGIN_FAILED)
        before = {place.account.pk: failures.filter(user=place.account).count() for place in places}

        results = run_sessions(*changes, *sign_ins)

        assert results == {
            **{session.name: CHANGED for session in changes},
            **{session.name: 200 for session in sign_ins},
        }
        for place in places:
            account = User.objects.get(pk=place.account.pk)
            assert change.applied(account)
            entries = AuditLog.objects.filter(facility=place.facility)
            assert entries.filter(action=change.action, target_id=str(account.pk)).count() == 1
            assert entries.filter(action=A.LOGIN_FAILED, user=account).count() == before[account.pk] + 1
            chain = verify_chain(place.facility)
            assert chain.ok, chain.breaks

    def test_the_administrator_changes_the_own_password_meanwhile(self, places):
        """The entry of the one change names the account of the other change as the acting person."""
        place = places[0]
        own = Place(place.facility, place.administrator, place.administrator, place.system_admin)

        results = run_sessions(
            Session("own password", _password_in_the_admin(own), park_after=_account_is_locked),
            Session("role of a colleague", _access_hub(role="lead")(place)),
        )

        assert results == {"own password": CHANGED, "role of a colleague": CHANGED}
        assert User.objects.get(pk=place.administrator.pk).check_password(NEW_PASSWORD)
        assert User.objects.get(pk=place.account.pk).role == User.Role.LEAD
        chain = verify_chain(place.facility)
        assert chain.ok, chain.breaks

    def test_a_system_account_is_moved_into_the_facility_it_is_working_in(
        self, facility, second_facility, super_admin_user
    ):
        """Both entries go to the chain of the second facility; before, the account had none."""
        system_account = User.objects.create_user(
            username="second-system-account", password=PASSWORD, role=User.Role.SUPER_ADMIN, facility=None
        )
        shift = TimeFilter.objects.create(
            facility=second_facility, label="Early", start_time="08:00", end_time="12:00", sort_order=1
        )
        browser = _browser(system_account)
        path = reverse("admin:core_timefilter_change", args=[shift.pk])
        save = _submission(browser, path, form_data(browser.get(path)) | {"label": "Morning"})
        move = _admin_form(role="facility_admin", facility=str(second_facility.pk))

        results = run_sessions(
            # The read entry of the admin page is committed, the entry of the change is next.
            Session("shift", save, park_after=_is_update_of("core_timefilter")),
            Session("move", move(Place(facility, None, system_account, super_admin_user)), _account_is_locked),
        )

        assert results == {"shift": CHANGED, "move": CHANGED}
        shift.refresh_from_db()
        system_account.refresh_from_db()
        assert shift.label == "Morning"
        assert (system_account.role, system_account.facility) == (User.Role.FACILITY_ADMIN, second_facility)
        entries = AuditLog.objects.filter(facility=second_facility, user=system_account)
        assert entries.filter(action=A.CONFIG_UPDATE, target_type="TimeFilter").count() == 1
        assert entries.filter(action=A.USER_ROLE_CHANGED).count() == 1
        chain = verify_chain(second_facility)
        assert chain.ok, chain.breaks


def test_the_sign_in_check_does_not_wait_for_an_upload_of_the_same_person(facility, staff_user):
    """The foreign key check of an upload takes ``FOR KEY SHARE`` on the person at its commit."""
    finished = []

    def upload():
        with transaction.atomic():
            lock_fk_targets([(User._meta.db_table, "id", staff_user.pk)])
        finished.append("upload")

    def check():
        locked = is_locked(staff_user)
        finished.append("sign-in check")
        return locked

    results = run_sessions(
        Session(
            "upload",
            upload,
            park_after=lambda sql, params: 'FROM "core_user"' in sql and sql.endswith("FOR KEY SHARE"),
        ),
        Session("sign-in check", check),
    )

    assert results == {"upload": None, "sign-in check": False}
    assert finished == ["sign-in check", "upload"]


class TestTheAlarmScan:
    """The scan locks the accounts it found and then the chains it may write to, in key order."""

    @staticmethod
    def _facility(organization, *, before_the_system_chain):
        """A facility whose chain lock sorts before, or after, the lock of the system chain."""
        system = advisory_lock_id(None)
        for number in range(1, 200):
            key = UUID(int=number, version=4)
            if (advisory_lock_id(key) < system) is before_the_system_chain:
                return Facility.objects.create(pk=key, name="Scanned facility", organization=organization)
        raise AssertionError("no facility key on the requested side of the system chain")

    @pytest.mark.parametrize("before_the_system_chain", [True, False], ids=["facility first", "system first"])
    @pytest.mark.parametrize(
        ("model", "route"),
        [(DocumentType, "change"), (DocumentType, "add"), (FieldTemplate, "change")],
        ids=["change a document type", "add a document type", "change a field template"],
    )
    def test_saving_a_configuration(
        self, organization, super_admin_user, settings, model, route, before_the_system_chain
    ):
        facility = self._facility(organization, before_the_system_chain=before_the_system_chain)
        account = User.objects.create_user(username="scanned-account", role=User.Role.STAFF, facility=facility)
        for _ in range(settings.BREACH_FAILED_LOGIN_THRESHOLD):
            audit_event(A.LOGIN_FAILED, user=account, facility=facility)
        name = model._meta.model_name
        kind = {"field_type": FieldTemplate.FieldType.TEXT} if model is FieldTemplate else {}
        target = [model.objects.create(facility=facility, name="Contact", **kind).pk] if route == "change" else []
        path = reverse(f"admin:core_{name}_{route}", args=target)
        browser = _browser(super_admin_user)
        data = form_data(browser.get(path)) | {"facility": str(facility.pk), "name": "Conversation"}
        if model is DocumentType:
            data |= {"fields-TOTAL_FORMS": 0, "fields-INITIAL_FORMS": 0}

        results = run_sessions(
            # The entry for opening the page in the system chain is written, the saved row is next.
            Session("save", _submission(browser, path, data), park_after=_is_insert_into("core_auditlog")),
            Session(
                "scan",
                lambda: [
                    (alarm.facility_id, alarm.user_id, alarm.detail["kind"]) for alarm in run_all_detections(facility)
                ],
            ),
        )

        assert results == {"save": CHANGED, "scan": [(facility.pk, account.pk, "failed_login_burst")]}
        saved = model.objects.get(facility=facility, name="Conversation")
        entries = AuditLog.objects.filter(facility=facility, target_type=model.__name__, target_id=str(saved.pk))
        assert list(entries.values_list("action", flat=True)) == [
            A.CONFIG_UPDATE if route == "change" else A.CONFIG_CREATE
        ]
        for scope in (facility, None):
            chain = verify_chain(scope)
            assert chain.ok, chain.breaks

    @pytest.mark.parametrize("route", ["facility", "selected facilities", "organization"])
    def test_deleting_the_facility_of_a_system_account(self, rf, super_admin_user, route):
        """Deleting the facility clears it on its accounts, after the entry in the system chain.

        The admin refuses to delete a facility that has audit rows. The sign-ins
        of a system account are in the system chain, so its facility has none.
        """
        organization = Organization.objects.create(name="Closed organization")
        closed = Facility.objects.create(organization=organization, name="Closed facility")
        account = User.objects.create_user(username="system-account", role=User.Role.SUPER_ADMIN, facility=closed)
        for _ in range(LOCKOUT_THRESHOLD):
            audit_event(A.LOGIN_FAILED, user=account, facility=None)
        assert not AuditLog.objects.filter(facility=closed).exists()
        request = rf.post("/admin/")
        request.user = super_admin_user
        request.current_facility = None

        target = organization if route == "organization" else closed
        model = type(target)
        model_admin = anlaufstelle_admin_site.get_model_admin(model)

        def delete():
            if route == "selected facilities":
                model_admin.delete_queryset(request, model.objects.filter(pk=target.pk))
            else:
                model_admin.delete_model(request, model.objects.get(pk=target.pk))
            return "deleted"

        results = run_sessions(
            Session("deletion", delete, park_after=_is_chain_lock),
            Session(
                "scan",
                lambda: [(alarm.facility_id, alarm.user_id, alarm.detail["kind"]) for alarm in run_system_detections()],
            ),
        )

        assert results == {"deletion": "deleted", "scan": [(None, account.pk, "super_admin_bruteforce")]}
        account.refresh_from_db()
        assert account.facility_id is None
        assert not Facility.objects.filter(pk=closed.pk).exists()
        assert AuditLog.objects.filter(action=A.CONFIG_DELETE, target_id=str(target.pk)).count() == 1
        assert AuditLog.objects.filter(action=A.SECURITY_VIOLATION, user=account).count() == 1
        chain = verify_chain(None)
        assert chain.ok, chain.breaks


def _clears_the_facility_of_accounts(sql):
    return sql.startswith('UPDATE "core_user" SET "facility_id" = NULL')


class TestTheDeletionOfAFacilityWithAccounts:
    """The deletion clears the facility of its accounts; it locks them before the facility rows.

    Changing the facility of an account locks the account and then, in the
    quick-exit trigger, the old and the new facility row.
    """

    @staticmethod
    def _closed_facility():
        organization = Organization.objects.create(name="Closed organization")
        return Facility.objects.create(organization=organization, name="Closed facility")

    @staticmethod
    def _deletion(rf, super_admin_user, target, statements):
        request = rf.post("/admin/")
        request.user = super_admin_user
        request.current_facility = None

        def delete():
            with CaptureQueriesContext(connection) as queries:
                model_admin = anlaufstelle_admin_site.get_model_admin(type(target))
                model_admin.delete_model(request, type(target).objects.get(pk=target.pk))
            statements.extend(query["sql"] for query in queries.captured_queries)
            return "deleted"

        return delete

    def test_an_account_is_moved_out_of_the_facility_meanwhile(self, rf, facility, super_admin_user):
        closed = self._closed_facility()
        account = User.objects.create_user(username="leaving", password=PASSWORD, role=User.Role.STAFF, facility=closed)
        move = _admin_form(facility=str(facility.pk))(Place(closed, None, account, super_admin_user))

        results = run_sessions(
            Session("move", move, park_after=_account_is_locked),
            Session("deletion", self._deletion(rf, super_admin_user, closed, [])),
        )

        assert results == {"move": CHANGED, "deletion": "deleted"}
        account.refresh_from_db()
        assert account.facility == facility
        assert not Facility.objects.filter(pk=closed.pk).exists()

    def test_an_account_is_moved_into_the_facility_meanwhile(self, rf, super_admin_user):
        """The deletion locks the accounts again with the new one; it clears no account it has not locked."""
        closed = self._closed_facility()
        staying = User.objects.create_user(username="staying", role=User.Role.SUPER_ADMIN, facility=closed)
        arriving = User.objects.create_user(username="arriving", role=User.Role.SUPER_ADMIN, facility=None)
        statements = []
        delete = self._deletion(rf, super_admin_user, closed, statements)

        results = run_sessions(
            # The accounts of the facility are locked, the one that arrives is not among them.
            Session("deletion", delete, park_after=_account_is_locked),
            Session("move", lambda: User.objects.filter(pk=arriving.pk).update(facility=closed)),
        )

        assert results == {"deletion": "deleted", "move": 1}
        assert not Facility.objects.filter(pk=closed.pk).exists()
        assert set(User.objects.filter(pk__in=[staying.pk, arriving.pk]).values_list("facility", flat=True)) == {None}
        clearing = next(index for index, sql in enumerate(statements) if _clears_the_facility_of_accounts(sql))
        # The first attempt missed the arriving account and was rolled back. The
        # one that deletes locks the accounts after the move committed, so with it.
        attempt = max(
            index for index, sql in enumerate(statements[:clearing]) if sql.startswith("ROLLBACK TO SAVEPOINT")
        )
        later = list(enumerate(statements[:clearing]))[attempt:]
        account_lock = next(index for index, sql in later if _account_is_locked(sql, None))
        first_chain = next(index for index, sql in later if _is_chain_lock(sql, None))
        assert account_lock < first_chain

    @staticmethod
    def _assignment(system_admin, account, closed):
        """Move *account* to *closed*, or add an account there; the job tells status and whether the form refused."""
        browser = _browser(system_admin)
        if account is not None:
            path = reverse("admin:core_user_change", args=[account.pk])
            data = form_data(browser.get(path)) | {"facility": str(closed.pk)}
        else:
            path = reverse("admin:core_user_add")
            data = {"username": "assigned", "email": "assigned@example.invalid", "role": User.Role.STAFF}
            data |= {"facility": str(closed.pk), "display_name": "Assigned"}
        mail.outbox.clear()

        def assign():
            response = browser.post(path, data)
            return _status(response), "Die Einrichtung ist nicht mehr vorhanden." in response.content.decode()

        return assign

    @pytest.fixture(params=["move", "add"])
    def assigned(self, request, facility):
        """The account that is moved, or ``None`` for one that is added."""
        if request.param == "add":
            return None
        return User.objects.create_user(username="assigned", role=User.Role.STAFF, facility=facility)

    def test_an_account_is_not_assigned_to_a_facility_whose_deletion_has_begun(
        self, rf, facility, super_admin_user, assigned
    ):
        """The form waits for the deletion and refuses; the foreign key would only fail at commit (Refs #3356)."""
        closed = self._closed_facility()

        def facility_is_locked(sql, params):
            # Not the lock on its accounts, which selects them by a subquery on the facility.
            return sql.startswith('SELECT "core_facility"') and "FOR NO KEY UPDATE" in sql

        results = run_sessions(
            Session("deletion", self._deletion(rf, super_admin_user, closed, []), park_after=facility_is_locked),
            Session("assignment", self._assignment(super_admin_user, assigned, closed)),
        )

        assert results == {"deletion": "deleted", "assignment": (200, True)}
        assert list(User.objects.filter(username="assigned").values_list("facility", flat=True)) == (
            [facility.pk] if assigned else []
        )
        assert mail.outbox == []
        changes = [A.CONFIG_CREATE, A.CONFIG_UPDATE, A.USER_CREATED, A.USER_INVITE_SENT]
        assert not AuditLog.objects.filter(action__in=changes, target_type="User", actor=super_admin_user).exists()

    def test_a_facility_is_not_deleted_once_an_account_is_assigned_to_it(self, rf, super_admin_user, assigned):
        """The deletion begins between the check of the form and the write, and the assignment holds the facility."""
        closed = self._closed_facility()

        def writes_the_account(sql, params):
            return _account_is_updated(sql, params) or _is_insert_into("core_user")(sql, params)

        results = run_sessions(
            Session(
                "assignment",
                self._assignment(super_admin_user, assigned, closed),
                park_before=writes_the_account,
            ),
            Session(
                "deletion",
                self._deletion(rf, super_admin_user, closed, []),
                park_after=_is_delete_from("core_facility"),
            ),
        )

        assert results["assignment"] == (302, False), results
        # The assignment is recorded in the facility, and its audit entries are append-only.
        assert "AuditLog entries are immutable" in results["deletion"]
        assert User.objects.get(username="assigned").facility == closed

    @pytest.mark.parametrize("route", ["facility", "organization"])
    def test_an_account_arrives_after_the_last_check(self, rf, super_admin_user, route):
        """The deletion holds the facility row behind its locks, so the late account waits for it and stays out."""
        closed = self._closed_facility()
        arriving = User.objects.create_user(username="arriving", role=User.Role.SUPER_ADMIN, facility=None)
        target = closed.organization if route == "organization" else closed

        def move():
            with transaction.atomic():
                return User.objects.filter(pk=arriving.pk).update(facility=closed)

        results = run_sessions(
            # Every lock is taken and the entry is written; the rows are deleted next.
            Session(
                "deletion",
                self._deletion(rf, super_admin_user, target, []),
                park_after=_is_insert_into("core_auditlog"),
            ),
            Session("move", move, park_after=_account_is_updated),
        )

        assert results["deletion"] == "deleted", results
        assert results["move"].startswith("IntegrityError:23503"), results
        arriving.refresh_from_db()
        assert arriving.facility_id is None
        assert not type(target).objects.filter(pk=target.pk).exists()


def _saving_the_facility(place):
    browser = _browser(place.system_admin)
    path = reverse("admin:core_facility_change", args=[place.facility.pk])
    return _submission(browser, path, form_data(browser.get(path)) | {"description": "Edited"})


def _saving_the_settings_in_the_admin(place):
    row, _created = Settings.objects.get_or_create(facility=place.facility)
    browser = _browser(place.system_admin)
    path = reverse("admin:core_settings_change", args=[row.pk])
    return _submission(
        browser, path, form_data(browser.get(path)) | {"privacy_screen_on_blur": str(not row.privacy_screen_on_blur)}
    )


def _saving_the_settings(place):
    row, _created = Settings.objects.get_or_create(facility=place.facility)

    def save():
        update_settings(row, place.administrator, privacy_screen_on_blur=not row.privacy_screen_on_blur)
        return CHANGED

    return save


@dataclass(frozen=True)
class FacilityChange:
    """A change that holds the facility row, by itself or through the trigger, when it asks for the chain lock."""

    prepare: Callable[[Place], Callable[[], object]]
    table: str
    action: str
    target_type: str


facility_changes = pytest.mark.parametrize(
    "change",
    [
        pytest.param(FacilityChange(_saving_the_facility, "core_facility", A.CONFIG_UPDATE, "Facility"), id="facility"),
        pytest.param(
            FacilityChange(_saving_the_settings_in_the_admin, "core_settings", A.SETTINGS_CHANGE, "Settings"),
            id="settings in the admin",
        ),
        pytest.param(
            FacilityChange(_saving_the_settings, "core_settings", A.SETTINGS_CHANGE, "Settings"), id="settings"
        ),
    ],
)
move_first = pytest.mark.parametrize("move_first", [False, True], ids=["facility first", "move first"])


class TestAnAccountChangesItsFacility:
    """The move locks the facility rows before the chain lock, as every change of a facility does.

    The quick-exit trigger locks the old and the new facility row with the
    ``UPDATE`` of the account. Behind the chain lock of the new facility that
    closed a cycle with a change of this facility, which holds the row and
    waits for the chain lock.
    """

    @staticmethod
    def _meet(place, changed, change, move_first, *, target, **values):
        """Move the account of *place* to *target* while *changed* is saved; both commit with their entries."""
        move = _admin_form(facility=str(target.pk) if target else "", **values)(place)
        save = change.prepare(changed)
        account = place.account
        moves = AuditLog.objects.filter(action=A.CONFIG_UPDATE, target_type="User", target_id=str(account.pk))
        saves = AuditLog.objects.filter(
            action=change.action, target_type=change.target_type, target_id=str(changed.facility.pk)
        )
        assert not moves.exists() and not saves.exists()

        sessions = [
            Session("save", save, park_after=None if move_first else _is_update_of(change.table)),
            Session("move", move, park_after=_is_chain_lock_of(target) if move_first else None),
        ]
        results = run_sessions(*(reversed(sessions) if move_first else sessions))

        assert results == {"save": CHANGED, "move": CHANGED}
        account.refresh_from_db()
        assert account.facility == target
        assert list(moves.values_list("facility", flat=True)) == [target and target.pk]
        assert list(saves.values_list("facility", flat=True)) == [changed.facility.pk]
        for scope in (place.facility, changed.facility, target, None):
            chain = verify_chain(scope)
            assert chain.ok, chain.breaks

    @pytest.mark.parametrize("new_name", [False, True], ids=["same name", "new name"])
    @move_first
    @pytest.mark.parametrize("side", ["new", "old"])
    @facility_changes
    def test_while_one_of_the_two_facilities_is_changed(self, places, change, side, move_first, new_name):
        """A new sign-in name makes the ``UPDATE`` of the account take the key lock as well."""
        old, new = places
        values = {"username": "renamed-{}"} if new_name else {}

        self._meet(old, new if side == "new" else old, change, move_first, target=new.facility, **values)

        assert old.account.username == ("renamed-first-account" if new_name else "first-account")

    @move_first
    @facility_changes
    def test_from_no_facility(self, places, super_admin_user, change, move_first):
        account = User.objects.create_user(username="system-account", password=PASSWORD, role=User.Role.SUPER_ADMIN)
        place = Place(None, None, account, super_admin_user)
        self._meet(place, places[1], change, move_first, target=places[1].facility, role="facility_admin")

    @move_first
    @facility_changes
    def test_to_no_facility(self, places, change, move_first):
        self._meet(places[0], places[0], change, move_first, target=None, role="super_admin")

    @pytest.mark.parametrize("saved", [None, "first", "last"])
    def test_two_accounts_change_places(self, places, saved):
        """Both moves lock the two rows in primary-key order, also while one of the rows is held."""
        moves = [
            _admin_form(facility=str(other.facility.pk))(place)
            for place, other in zip(places, reversed(places), strict=True)
        ]
        if saved is None:
            held = []
            first = Session("move 0", moves[0], park_after=_is_chain_lock_of(places[1].facility))
        else:
            by_key = sorted(places, key=lambda place: place.facility.pk)
            save = _saving_the_facility(by_key[0 if saved == "first" else 1])
            held = [Session("facility", save, park_after=_is_update_of("core_facility"))]
            first = Session("move 0", moves[0])

        results = run_sessions(*held, first, Session("move 1", moves[1]))

        assert results == {session.name: CHANGED for session in held} | {"move 0": CHANGED, "move 1": CHANGED}
        for place, other in zip(places, reversed(places), strict=True):
            place.account.refresh_from_db()
            assert place.account.facility == other.facility
            entries = AuditLog.objects.filter(action=A.CONFIG_UPDATE, target_type="User")
            assert entries.get(target_id=str(place.account.pk)).facility == other.facility
            chain = verify_chain(place.facility)
            assert chain.ok, chain.breaks

    @move_first
    def test_under_a_new_name_while_somebody_mistypes_the_password(self, places, move_first):
        """The entry about the sign-in is in the chain of the old facility and names the account."""
        old, new = places
        move = _admin_form(facility=str(new.facility.pk), username="renamed-{}")(old)
        sessions = [
            Session("move", move, park_after=_account_is_updated if move_first else None),
            Session(
                "sign-in",
                _failed_sign_in(old.account),
                park_after=None if move_first else _is_insert_into("core_auditlog"),
            ),
        ]

        results = run_sessions(*(sessions if move_first else reversed(sessions)))

        assert results == {"move": CHANGED, "sign-in": 200}
        old.account.refresh_from_db()
        assert (old.account.username, old.account.facility) == ("renamed-first-account", new.facility)
        entries = AuditLog.objects.filter(user=old.account)
        assert entries.get(action=A.LOGIN_FAILED).facility == old.facility
        moves = AuditLog.objects.filter(action=A.CONFIG_UPDATE, target_id=str(old.account.pk))
        assert moves.get().facility == new.facility
        for place in places:
            chain = verify_chain(place.facility)
            assert chain.ok, chain.breaks

    def test_from_the_stored_facility_after_another_move(self, rf, places):
        """Another move committed since the account was read, so saving it moves it back without a changed field."""
        old, new = places
        read_before = User.objects.get(pk=old.account.pk)
        read_before.display_name = "Edited"
        User.objects.filter(pk=old.account.pk).update(facility=new.facility)
        request = rf.post("/admin/")
        request.user = old.system_admin
        request.current_facility = None

        def save():
            form = SimpleNamespace(changed_data=["display_name"])
            anlaufstelle_admin_site.get_model_admin(User).save_model(request, read_before, form, change=True)
            return CHANGED

        results = run_sessions(
            Session("settings", _saving_the_settings(old), park_after=_is_update_of("core_settings")),
            Session("save", save),
        )

        assert results == {"settings": CHANGED, "save": CHANGED}
        old.account.refresh_from_db()
        assert (old.account.display_name, old.account.facility) == ("Edited", old.facility)
        entries = AuditLog.objects.filter(facility=old.facility, action__in=[A.CONFIG_UPDATE, A.SETTINGS_CHANGE])
        assert sorted(entries.values_list("target_type", flat=True)) == ["Settings", "User"]
        chain = verify_chain(old.facility)
        assert chain.ok, chain.breaks

    def test_the_quick_exit_button_is_switched_off_before_the_form_is_saved(self, places):
        """The form does not show this switch of the person and must not put the old value back.

        Writing the old value also makes the trigger lock the facility row
        behind the chain lock, without a change of the facility.
        """
        place = places[0]
        switch = _submission(
            _browser(place.account), reverse("core:account_profile"), {"show_quick_exit_button": "off"}
        )

        results = run_sessions(
            # The request has read the account and locks it next.
            Session("form", _admin_form(display_name="Edited")(place), park_before=_account_is_locked),
            Session("switch", switch),
            Session("settings", _saving_the_settings(place), park_after=_is_update_of("core_settings")),
        )

        assert results == {"form": CHANGED, "switch": CHANGED, "settings": CHANGED}
        place.account.refresh_from_db()
        assert (place.account.display_name, place.account.show_quick_exit_button) == ("Edited", False)
        entries = AuditLog.objects.filter(facility=place.facility, action__in=[A.CONFIG_UPDATE, A.SETTINGS_CHANGE])
        assert sorted(entries.values_list("target_type", flat=True)) == ["Settings", "User"]
        chain = verify_chain(place.facility)
        assert chain.ok, chain.breaks


class TestChangesOfOneAccountExcludeEachOther:
    """Green before and after: the weaker row lock still conflicts with itself."""

    @staticmethod
    def _run(first, second, park_after=_account_is_locked):
        """Hold *first* at its account lock while *second* starts; return the results and the order of the ends."""
        finished = []

        def noting(name, job):
            def run():
                try:
                    return job()
                finally:
                    finished.append(name)

            return run

        results = run_sessions(
            Session("first", noting("first", first), park_after=park_after), Session("second", noting("second", second))
        )
        return results, finished

    def test_two_saves_from_the_same_form_state(self, places):
        place = places[0]
        results, finished = self._run(_access_hub(role="lead")(place), _access_hub(is_active=False)(place))

        assert results["first"] == CHANGED
        assert results["second"].startswith("FormStateConflictError")
        assert finished == ["first", "second"]
        account = User.objects.get(pk=place.account.pk)
        assert (account.role, account.is_active) == (User.Role.LEAD, True)

    @pytest.mark.parametrize("password_first", [True, False])
    @pytest.mark.parametrize(
        ("other", "action"),
        [(_second_factor_reset, A.MFA_RESET_BY_ADMIN), (_admin_form(display_name="Edited"), A.CONFIG_UPDATE)],
        ids=["second factor reset", "admin form opened before"],
    )
    def test_a_new_password_and_another_change(self, places, other, action, password_first):
        """Neither change writes back the password hash it read before the other one."""
        place = places[0]
        jobs = [_password_in_the_admin(place), other(place)]
        results, finished = self._run(*(jobs if password_first else reversed(jobs)))

        assert results == {"first": CHANGED, "second": CHANGED}
        assert finished == ["first", "second"]
        assert User.objects.get(pk=place.account.pk).check_password(NEW_PASSWORD)
        entries = AuditLog.objects.filter(user=place.account, facility=place.facility)
        assert entries.filter(action=A.CREDENTIALS_REVOKED).count() == 1
        target = AuditLog.objects.filter(action=action, target_type="User", target_id=str(place.account.pk))
        assert target.count() == 1

    def test_an_unlock_link_is_used_twice(self, places):
        place = places[0]
        _lock_out(place.account)
        token = build_recovery_token(place.account)

        def use():
            return consume_recovery_token(token, ip_address=None) is not None

        results, finished = self._run(use, use)

        assert results == {"first": True, "second": False}
        assert finished == ["first", "second"]
        assert AuditLog.objects.filter(action=A.LOGIN_UNLOCK, user=place.account).count() == 1

    def test_a_backup_code_is_used_twice(self, places):
        account = places[0].account
        code = generate_backup_codes(account)[0]
        verify = reverse("mfa_verify")
        data = {"mode": "backup", "token": code}
        browsers = [_browser(account), _browser(account)]

        results, finished = self._run(
            lambda: browsers[0].post(verify, data).status_code, lambda: browsers[1].post(verify, data).status_code
        )

        assert results == {"first": 302, "second": 200}
        assert finished == ["first", "second"]
        assert AuditLog.objects.filter(action=A.BACKUP_CODES_USED, user=account).count() == 1
        assert account.staticdevice_set.get().token_set.count() == 9

    def test_an_old_backup_code_is_used_while_the_codes_are_renewed(self, places):
        place = places[0]
        code = generate_backup_codes(place.account)[0]
        browser = _browser(place.account)

        results, finished = self._run(
            _backup_codes_renewed(place),
            lambda: browser.post(reverse("mfa_verify"), {"mode": "backup", "token": code}).status_code,
            park_after=_is_delete_from("otp_static_statictoken"),
        )

        assert results == {"first": CHANGED, "second": 200}
        assert finished == ["first", "second"]
        assert not AuditLog.objects.filter(action=A.BACKUP_CODES_USED, user=place.account).exists()
        assert place.account.staticdevice_set.get().token_set.count() == 10

    def test_a_device_change_is_acknowledged_twice(self, places):
        """Two submissions of one ceremony: the second one finds a revoked session and stores nothing."""
        place = places[0]
        generate_backup_codes(place.account)
        browser = _browser(place.account)
        change, acknowledge = reverse("mfa_device_change"), reverse("mfa_backup_codes")
        browser.get(change)
        pending = EncryptedTOTPDevice.objects.get(user=place.account, confirmed=False)
        browser.post(change, {"token": f"{totp(pending.bin_key):06d}"})
        shown = browser.get(acknowledge).context["codes"]
        twin = HttpClient(raise_request_exception=False)
        twin.cookies = browser.cookies.copy()

        def submit(client):
            return lambda: client.post(acknowledge, {"confirm_saved": "on"}).headers.get("Location")

        # The first one still writes its session after the commit, so the order of the ends says nothing here.
        results, _finished = self._run(submit(browser), submit(twin))

        assert results == {"first": reverse("mfa_settings"), "second": acknowledge}
        assert set(place.account.staticdevice_set.get().token_set.values_list("token", flat=True)) == {
            _hash_code(code) for code in shown
        }
        assert EncryptedTOTPDevice.objects.get(user=place.account).pk == pending.pk
        for action in (A.BACKUP_CODES_GENERATED, A.MFA_ENABLED):
            assert AuditLog.objects.filter(action=action, user=place.account).count() == 1

    @pytest.mark.parametrize("change_first", [True, False], ids=["change first", "code first"])
    @pytest.mark.parametrize("route", ["sign-in", "sudo"])
    def test_an_old_backup_code_is_used_while_the_device_is_replaced(self, places, settings, route, change_first):
        settings.SUDO_MODE_ENABLED = False
        account = places[0].account
        old_codes = generate_backup_codes(account)
        browser = _browser(account)
        url, data = {
            "sign-in": (reverse("mfa_verify"), {"mode": "backup", "token": old_codes[0]}),
            "sudo": (reverse("sudo_mode"), {"password": PASSWORD, "otp_token": old_codes[0], "next": "/"}),
        }[route]
        change = _device_replaced(places[0])

        def use_code():
            return browser.post(url, data).status_code

        jobs = (change, use_code) if change_first else (use_code, change)
        # The sudo page writes its entry after the code is used; either side may end first.
        results, _finished = self._run(*jobs, park_after=_is_delete_from("otp_static_statictoken"))

        # Used before the change, or refused after it; the old set is gone either way.
        if change_first:
            assert results == {"first": CHANGED, "second": 403}
        else:
            assert results == {"first": 302, "second": CHANGED}
        stored = set(account.staticdevice_set.get().token_set.values_list("token", flat=True))
        assert len(stored) == 10
        assert stored.isdisjoint(_hash_code(code) for code in old_codes)
        assert AuditLog.objects.filter(action=A.BACKUP_CODES_GENERATED, user=account).count() == 1
        uses = AuditLog.objects.filter(action=A.BACKUP_CODES_USED, user=account)
        assert uses.count() == (0 if change_first else 1)

    @pytest.mark.parametrize(
        "park_after",
        [_is_delete_from("otp_static_statictoken"), _is_insert_into("core_auditlog")],
        ids=["codes held", "chain held"],
    )
    @pytest.mark.parametrize("removal_first", [True, False], ids=["removal first", "unlock first"])
    @pytest.mark.parametrize(
        ("removal", "action"),
        [(_second_factor_disabled, A.MFA_DISABLED), (_second_factor_reset, A.MFA_RESET_BY_ADMIN)],
        ids=["disabled by the person", "reset by the administration"],
    )
    def test_an_old_backup_code_unlocks_while_the_second_factor_is_removed(
        self, places, removal, action, removal_first, park_after
    ):
        """Used before the codes are gone, or refused after it; a used code is not counted as removed."""
        account = places[0].account
        code = generate_backup_codes(account)[0]
        _lock_out(account)
        remove, unlock = removal(places[0]), _unlock_by_code(account, code)
        jobs = (remove, unlock) if removal_first else (unlock, remove)
        results, _finished = self._run(*jobs, park_after=park_after)

        assert results == ({"first": CHANGED, "second": 200} if removal_first else {"first": 302, "second": CHANGED})
        assert _has_no_factor(account)
        assert not account.staticdevice_set.exists()
        assert is_locked(account) is removal_first
        entry = AuditLog.objects.get(action=action, user=account)
        assert entry.detail["backup_codes_removed"] == (10 if removal_first else 9)
        for used in (A.BACKUP_CODES_USED, A.LOGIN_UNLOCK):
            assert AuditLog.objects.filter(action=used, user=account).count() == (0 if removal_first else 1)

    @pytest.mark.parametrize(
        ("first", "park_after"),
        [
            ("unlock", _is_delete_from("otp_static_statictoken")),
            ("unlock", _is_insert_into("core_auditlog")),
            ("sign-in", _account_is_locked),
            ("sign-in", _is_insert_into("core_auditlog")),
        ],
        ids=[
            "unlock holds the codes",
            "unlock holds the chain",
            "sign-in holds the account",
            "sign-in holds the chain",
        ],
    )
    @pytest.mark.parametrize("route", ["wrong password", "password", "backup code"])
    def test_a_backup_code_unlocks_while_the_person_signs_in(self, places, route, first, park_after):
        """The unlock holds the codes until its entries are written, and a sign-in needs the same locks (Refs #3365)."""
        account = places[0].account
        codes = generate_backup_codes(account)
        _lock_out(account)
        browser = _browser(account) if route == "backup code" else HttpClient(raise_request_exception=False)
        path, data = {
            "wrong password": (reverse("login"), {"username": account.username, "password": "wrong"}),
            "password": (reverse("login"), {"username": account.username, "password": PASSWORD}),
            "backup code": (reverse("mfa_verify"), {"mode": "backup", "token": codes[1]}),
        }[route]
        jobs = {
            "unlock": _unlock_by_code(account, codes[0]),
            "sign-in": lambda: _status(browser.post(path, data)),
        }
        second = next(name for name in jobs if name != first)

        results = run_sessions(Session(first, jobs[first], park_after=park_after), Session(second, jobs[second]))

        assert results == {"unlock": 302, "sign-in": 200 if route == "wrong password" else 302}
        used = 2 if route == "backup code" else 1
        assert account.staticdevice_set.get().token_set.count() == 10 - used
        entries = AuditLog.objects.filter(user=account)
        assert entries.filter(action=A.BACKUP_CODES_USED).count() == used
        assert entries.filter(action=A.LOGIN_UNLOCK).count() == 1
        # With the backup code this is the sign-in before the second factor.
        assert entries.filter(action=A.LOGIN).count() == (0 if route == "wrong password" else 1)
        chain = verify_chain(account.facility)
        assert chain.ok, chain.breaks

    @pytest.mark.parametrize("deletion_first", [True, False], ids=["deletion first", "unlock first"])
    def test_a_backup_code_is_used_while_the_account_is_deleted(self, rf, places, deletion_first):
        """The deletion locks the codes before the chain lock too, although it removes them behind it (Refs #3365)."""
        account = places[0].account
        code = generate_backup_codes(account)[0]
        assert not AuditLog.objects.filter(user=account).exists()
        request = rf.post("/admin/")
        request.user = places[0].system_admin
        request.current_facility = None

        def delete():
            anlaufstelle_admin_site.get_model_admin(User).delete_model(request, User.objects.get(pk=account.pk))
            return "deleted"

        unlock = _unlock_by_code(account, code)
        jobs = (delete, unlock) if deletion_first else (unlock, delete)
        park_after = _is_insert_into("core_auditlog") if deletion_first else _is_delete_from("otp_static_statictoken")
        results, _finished = self._run(*jobs, park_after=park_after)

        if deletion_first:
            assert results == {"first": "deleted", "second": 200}
            assert not User.objects.filter(pk=account.pk).exists()
        else:
            # The entries of the unlock name the account, so the admin keeps it.
            assert results["first"] == 302, results
            assert results["second"].startswith("DeletionRefusedError"), results
            assert AuditLog.objects.filter(user=account, action=A.LOGIN_UNLOCK).count() == 1

    def test_the_last_factor_goes_while_an_old_backup_code_waits_for_its_lock(self, places):
        """The factor is looked up under the lock of the codes, not before it (Refs #3365)."""
        account = places[0].account
        code = generate_backup_codes(account)[0]
        _lock_out(account)

        def remove_only_the_factor():
            with transaction.atomic():
                account.staticdevice_set.select_for_update().get()
                EncryptedTOTPDevice.objects.filter(user=account).delete()
            return CHANGED

        results, finished = self._run(
            remove_only_the_factor,
            _unlock_by_code(account, code),
            park_after=_is_row_lock_on("otp_static_staticdevice"),
        )

        assert results == {"first": CHANGED, "second": 200}
        assert finished == ["first", "second"]
        assert is_locked(account)
        assert account.staticdevice_set.get().token_set.count() == 10


def test_the_sign_in_name_is_the_only_changeable_key_of_an_account():
    """Only these columns turn an ``UPDATE`` into the key lock; a further one needs the chain lock first as well."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT DISTINCT a.attname FROM pg_index i JOIN pg_attribute a "
            "ON a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey) "
            "WHERE i.indrelid = 'core_user'::regclass AND i.indisunique AND i.indpred IS NULL AND i.indexprs IS NULL"
        )
        assert {name for (name,) in cursor.fetchall()} == {"id", "username"}


def test_only_these_columns_make_an_update_lock_the_facility_row():
    """A further column or trigger needs the facility rows before the chain lock at its writers as well."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tgname, pg_get_triggerdef(oid) FROM pg_trigger WHERE NOT tgisinternal "
            "AND tgrelid IN ('core_user'::regclass, 'core_settings'::regclass, 'core_facility'::regclass)"
        )
        columns = {name: set(re.findall(r"\bold\.(\w+)", text)) for name, text in cursor.fetchall()}
    assert columns == {
        "core_quick_exit_facility_revision": set(),
        "core_quick_exit_settings_created": set(),
        "core_quick_exit_settings_changed": {
            "facility_id",
            "privacy_screen_on_blur",
            "quick_exit_url",
            "shoulder_surfing_protection_enabled",
        },
        "core_quick_exit_user_changed": {"facility_id", "show_quick_exit_button"},
    }
