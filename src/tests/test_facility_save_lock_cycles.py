"""Saving a facility in the admin next to a writer in its audit chain (Refs #3360).

The name of a facility has a unique index, and since the quick-exit trigger an
``UPDATE`` that lists the name takes the key lock on the row even if the name
stays the same. Two kinds of writers need ``FOR KEY SHARE`` on that row:

* an audit entry holds the chain lock and checks its foreign key at COMMIT;
* an upload locks the rows its new row refers to first and then asks for the
  chain lock.

So neither "row, then chain" nor "chain, then row" avoids a cycle with both as
long as the save needs the key lock. PostgreSQL resolved it with ``40P01``: the
save failed, or the entry about the sign-in was lost.
"""

import pytest
from django.contrib import messages as message_levels
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.urls import reverse

from core.models import AuditLog, Facility, ImportJob, User
from core.services.audit.chain import verify_chain
from core.services.fk_locks import lock_fk_targets
from core.services.import_engine import store_import_upload
from tests._field_deletion_helpers import response_notices as _notices
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_account_change_lock_cycles import (
    CHANGED,
    PASSWORD,
    _browser,
    _failed_sign_in,
    _is_delete_from,
    _is_insert_into,
    _status,
    _submission,
)
from tests.test_admin_audit_completeness import form_data
from tests.test_admin_deletion_lock_cycles import _is_row_lock_on, _is_update_of

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

A = AuditLog.Action

changes = pytest.mark.parametrize(
    "change",
    [{"description": "Edited"}, {"name": "Renamed facility"}, {"is_active": ""}],
    ids=["description", "name", "switched off"],
)


@pytest.fixture
def account(second_facility):
    return User.objects.create_user(
        username="signing-in", password=PASSWORD, role=User.Role.STAFF, facility=second_facility
    )


def _save(facility, administrator, change):
    browser = _browser(administrator)
    path = reverse("admin:core_facility_change", args=[facility.pk])
    return _submission(browser, path, form_data(browser.get(path)) | change)


def _assert_saved(facility, change):
    stored = Facility.objects.get(pk=facility.pk)
    assert {field: getattr(stored, field) or "" for field in change} == change
    entry = AuditLog.objects.get(action=A.CONFIG_UPDATE, target_type="Facility", target_id=str(facility.pk))
    assert (entry.facility, entry.detail["changed_fields"]) == (stored, list(change))
    chain = verify_chain(stored)
    assert chain.ok, chain.breaks


@pytest.mark.parametrize("first", ["save", "sign-in"])
@changes
def test_next_to_a_failed_sign_in(second_facility, super_admin_user, account, change, first):
    sessions = [
        Session(
            "save",
            _save(second_facility, super_admin_user, change),
            park_after=_is_update_of("core_facility") if first == "save" else None,
        ),
        Session(
            "sign-in",
            _failed_sign_in(account),
            park_after=_is_insert_into("core_auditlog") if first == "sign-in" else None,
        ),
    ]

    results = run_sessions(*(sessions if first == "save" else reversed(sessions)))

    assert results == {"save": CHANGED, "sign-in": 200}
    assert AuditLog.objects.filter(action=A.LOGIN_FAILED, user=account, facility=second_facility).count() == 1
    _assert_saved(second_facility, change)


@changes
def test_next_to_an_upload_that_holds_the_facility_and_then_needs_its_chain(
    second_facility, super_admin_user, account, change, settings, tmp_path
):
    settings.MEDIA_ROOT = tmp_path

    def upload():
        source = SimpleUploadedFile("people.csv", b"Name;Note\nA;B\n", content_type="text/csv")
        store_import_upload(second_facility, account, source, target_type=ImportJob.TargetType.CLIENT)
        return "stored"

    results = run_sessions(
        Session(
            "upload",
            upload,
            park_after=lambda sql, params: 'FROM "core_facility"' in sql and sql.endswith("FOR KEY SHARE"),
        ),
        Session("save", _save(second_facility, super_admin_user, change)),
    )

    assert results == {"upload": "stored", "save": CHANGED}
    assert ImportJob.objects.get().facility == second_facility
    _assert_saved(second_facility, change)


class TestTheFacilityIsDeletedMeanwhile:
    """The save answers as for any object that is gone, and creates no facility in its place."""

    @staticmethod
    def _rename(closed, administrator):
        browser = _browser(administrator)
        path = reverse("admin:core_facility_change", args=[closed.pk])
        data = form_data(browser.get(path)) | {"name": "Renamed facility"}

        def save():
            response = browser.post(path, data, HTTP_ACCEPT_LANGUAGE="de")
            return _status(response), response.get("Location"), _notices(response)

        return save

    @staticmethod
    def _waits_for_the_references(sql, params):
        """The new name gave its locks back and waits for the transactions that refer to the facility."""
        return _is_row_lock_on("core_facility")(sql, params) and sql.endswith("FOR UPDATE")

    @pytest.mark.parametrize("moment", ["before its lock", "while it waits for its lock", "between its attempts"])
    def test_the_save_answers_as_for_a_missing_object(self, organization, super_admin_user, moment):
        # Without audit entries, which would keep the facility.
        closed = Facility.objects.create(organization=organization, name="Closed facility")
        save, save_later = (self._rename(closed, super_admin_user) for _ in range(2))

        def refer():
            with transaction.atomic():
                lock_fk_targets([("core_facility", "id", closed.pk)])
            return "referred"

        def delete():
            Facility.objects.get(pk=closed.pk).delete()
            return "deleted"

        if moment == "before its lock":
            save_session = Session("save", save, park_before=_is_row_lock_on("core_facility"))
            results = run_sessions(save_session, Session("deletion", delete))
        elif moment == "while it waits for its lock":
            deletion = Session("deletion", delete, park_after=_is_delete_from("core_facility"))
            results = run_sessions(deletion, Session("save", save))
        else:
            results = run_sessions(
                Session("reference", refer, park_after=lambda sql, params: sql.endswith("FOR KEY SHARE")),
                Session("save", save, park_before=self._waits_for_the_references),
                Session("deletion", delete),
                release=["reference", "deletion", "save"],
            )

        # The facility is gone now, so the same request gets the answer for a missing object.
        missing = save_later()
        assert (missing[0], [level for level, _text in missing[2]]) == (302, [message_levels.WARNING])
        assert (results["deletion"], results["save"]) == ("deleted", missing)
        assert not Facility.objects.filter(organization=organization).exists()
        assert not AuditLog.objects.filter(action__in=[A.CONFIG_CREATE, A.CONFIG_UPDATE]).exists()
