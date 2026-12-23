"""A person sets the own password next to a renamed facility, and with a link after a reactivation (Refs #3356).

``test_own_password_races.py`` lets the password meet the changes of the
administration, which since #3360 take no lock that needs the facility row
locked in front of the chain lock. Here the other side follows the documented
order in its plain form: the facility row with its key lock, then the chain.
"""

import pytest
from django.db import transaction
from django.test import Client as HttpClient
from django.utils import timezone

from core.models import AuditLog, Facility, User
from core.services.audit import audit_event
from core.services.audit.chain import verify_chain
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_account_change_lock_cycles import (
    CHANGED,
    PASSWORD,
    Place,
    _access_hub,
    _is_insert_into,
    _is_update_of,
)
from tests.test_account_permission_races import DONE, REFUSED
from tests.test_own_password_races import (
    LINKS,
    NEW,
    REASONS,
    SPENT_LINK,
    TOKENS,
    WAYS,
    _each,
    _outcome,
    _path,
    _reasons,
)

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

A = AuditLog.Action


@pytest.fixture
def account(facility):
    return User.objects.create_user(
        username="own-account",
        password=PASSWORD,
        email="own-account@example.invalid",
        facility=facility,
        role=User.Role.FACILITY_ADMIN,
    )


def _renaming(facility):
    """A new name takes the key lock on the row; its entry then asks for the chain lock."""

    def rename():
        with transaction.atomic():
            Facility.objects.filter(pk=facility.pk).update(name="Renamed facility")
            audit_event(
                A.CONFIG_UPDATE, user=None, facility=facility, target_type="Facility", target_id=str(facility.pk)
            )
        return CHANGED

    return rename


@pytest.mark.parametrize("password_first", [True, False], ids=["password first", "new name first"])
@_each(WAYS)
def test_the_facility_is_renamed_meanwhile(facility, super_admin_user, account, name, password_first):
    """The foreign key check of the entry waits for the new name at commit, so the row is locked before the chain."""
    password = Session(
        "password",
        WAYS[name](super_admin_user, account),
        park_after=_is_insert_into("core_auditlog") if password_first else None,
    )
    rename = Session(
        "rename", _renaming(facility), park_after=None if password_first else _is_update_of("core_facility")
    )

    results = run_sessions(*((password, rename) if password_first else (rename, password)))

    assert results == {"password": DONE, "rename": CHANGED}
    assert User.objects.get(pk=account.pk).check_password(NEW)
    assert Facility.objects.get(pk=facility.pk).name == "Renamed facility"
    assert _reasons(account) == [REASONS[name]]
    assert AuditLog.objects.filter(action=A.CONFIG_UPDATE, facility=facility).count() == 1
    chain = verify_chain(facility)
    assert chain.ok, chain.breaks


class TestALinkAfterAReactivation:
    """The account is switched off and on again in the access hub; the link in the mail stays the same."""

    @staticmethod
    def _switch(facility, administrator, account, is_active):
        """Store the value as the access hub does."""
        assert _access_hub(is_active=is_active)(Place(facility, administrator, account, administrator))() == CHANGED
        assert User.objects.get(pk=account.pk).is_active is is_active

    @staticmethod
    def _open(path):
        """Open the link in a new browser and submit the form behind it, if there is one."""
        browser = HttpClient(raise_request_exception=False)
        answer = browser.get(path)
        if answer.status_code == 200:
            return _outcome(answer, SPENT_LINK)
        return _outcome(browser.post(answer["Location"], {"new_password1": NEW, "new_password2": NEW}), SPENT_LINK)

    @_each(LINKS)
    def test_the_same_link_counts_again(self, facility, admin_user, account, name):
        path = _path(*TOKENS[name], account)

        self._switch(facility, admin_user, account, False)

        assert self._open(path) == REFUSED
        assert User.objects.get(pk=account.pk).password == account.password
        assert _reasons(account) == []

        self._switch(facility, admin_user, account, True)

        assert self._open(path) == DONE
        assert User.objects.get(pk=account.pk).check_password(NEW)
        assert _reasons(account) == [REASONS[name]]
        # A link counts once, also after the reactivation.
        assert self._open(path) == REFUSED

    @_each(LINKS)
    def test_a_link_that_was_spent_before_stays_spent(self, facility, admin_user, account, name):
        """The reactivation brings no link back that a sign-in has voided."""
        path = _path(*TOKENS[name], account)
        User.objects.filter(pk=account.pk).update(last_login=timezone.now())

        self._switch(facility, admin_user, account, False)
        self._switch(facility, admin_user, account, True)

        assert self._open(path) == REFUSED
        assert User.objects.get(pk=account.pk).password == account.password
