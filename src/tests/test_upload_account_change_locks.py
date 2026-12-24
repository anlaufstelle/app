"""A file upload while the account of the uploading person changes or is deleted (Refs #3356, #3359).

A new sign-in name makes the ``UPDATE`` of the account take the key lock. The
account change takes it behind the chain lock of its audit entry. An upload
that holds ``FOR KEY SHARE`` on the account of the uploading person before it
asks for the same chain lock closes a cycle, which PostgreSQL resolves with
``40P01``: the account change is lost.

Real transactions on two PostgreSQL connections (``tests._lock_cycle_helpers``).
"""

from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest
from django.contrib import messages as message_levels
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError
from django.urls import reverse
from django.utils import timezone

from core.models import Attachment, AuditLog, Case, Client, DocumentType, Event, EventHistory, ImportJob, User, WorkItem
from core.services.attachments.crud import replace_upload_key
from core.services.audit.chain import verify_chain
from core.services.system import bypass_replication_triggers
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_account_change_lock_cycles import (
    CHANGED,
    Place,
    _access_hub,
    _account_is_locked,
    _account_is_updated,
    _admin_form,
    _browser,
    _is_chain_lock,
    _is_delete_from,
    _is_insert_into,
    _status,
)
from tests.test_admin_audit_completeness import form_data
from tests.test_attachment_lock_order import PDF_MINIMAL, _attach, _doc_type

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

A = AuditLog.Action
SAVED = 302
FORBIDDEN = 403


@pytest.fixture
def account(facility):
    """The person who uploads the file and whose account changes meanwhile; only this role may also import."""
    return User.objects.create_user(
        username="uploading-person",
        facility=facility,
        role=User.Role.FACILITY_ADMIN,
        email="uploading-person@example.invalid",
    )


@pytest.fixture
def place(facility, admin_user, account, super_admin_user):
    return Place(facility, admin_user, account, super_admin_user)


@pytest.fixture(autouse=True)
def _no_virus_scanner():
    with patch("core.services.file_vault.storage.run_virus_scan", lambda *args, **kwargs: None):
        yield


# --- the ways to write files ---------------------------------------------------------------------


def _pdf():
    return SimpleUploadedFile("letter.pdf", PDF_MINIMAL, content_type="application/pdf")


def _values(kind, document_type, text):
    """The fields every form of this kind of record needs besides the file."""
    values = {"document_type": str(document_type.pk), text.slug: "Changed text"}
    if kind == "case":
        return values | {"title": "Housing search", "lead_user": ""}
    if kind == "client":
        return values | {
            "pseudonym": "With-A-File",
            "contact_stage": Client.ContactStage.IDENTIFIED,
            "age_cluster": Client.AgeCluster.UNKNOWN,
        }
    return values | {"occurred_at": timezone.localtime().strftime("%Y-%m-%dT%H:%M")}


def _record(kind, facility, person, document_type):
    fields = {"facility": facility, "document_type": document_type, "data_json": {}}
    if kind == "case":
        return Case.objects.create(client=person, title="Housing search", **fields)
    if kind == "client":
        return Client.objects.create(pseudonym="With-A-File", contact_stage=Client.ContactStage.IDENTIFIED, **fields)
    return Event.objects.create(client=person, occurred_at=timezone.now(), **fields)


def _submission(user, path, data) -> Callable:
    browser = _browser(user)
    browser.defaults["HTTP_ACCEPT_LANGUAGE"] = "de"

    def submit():
        response = browser.post(path, data)
        status = _status(response)
        assert (status == FORBIDDEN) is ("Sie haben keine Berechtigung" in response.content.decode())
        return status

    return submit


def _type_with_file(kind, facility):
    return _doc_type(facility, entity_type=DocumentType.EntityType(kind), name=f"Letters {kind}")


def _create(kind):
    def prepare(user, person):
        document_type, file_field, text = _type_with_file(kind, user.facility)
        data = _values(kind, document_type, text) | {"client": str(person.pk), file_field.slug: _pdf()}
        return _submission(user, reverse(f"core:{kind}_create"), data)

    return prepare


def _add(kind, **changes):
    def prepare(user, person):
        document_type, file_field, text = _type_with_file(kind, user.facility)
        record = _record(kind, user.facility, person, document_type)
        chosen = {name: str(user.pk) for name in changes}
        data = _values(kind, document_type, text) | chosen | {file_field.slug: _pdf()}
        return _submission(user, reverse(f"core:{kind}_update", args=[record.pk]), data)

    return prepare


def _change_stored(kind, key_and_value):
    def prepare(user, person):
        document_type, file_field, text = _type_with_file(kind, user.facility)
        record = _record(kind, user.facility, person, document_type)
        stored = _attach(user.facility, record, file_field, user)
        key, value = key_and_value(file_field.slug, stored)
        data = _values(kind, document_type, text) | {key: value}
        return _submission(user, reverse(f"core:{kind}_update", args=[record.pk]), data)

    return prepare


def _replaced(slug, stored):
    return replace_upload_key(slug, stored.entry_id), _pdf()


def _removed(slug, stored):
    return f"{slug}__remove", str(stored.entry_id)


def _delete_for_good(user, person):
    document_type, file_field, _text = _type_with_file("event", user.facility)
    stored = _attach(user.facility, _record("event", user.facility, person, document_type), file_field, user)
    return _submission(user, reverse("core:attachment_delete", args=[stored.pk]), {})


def _upload_for_the_import(user, person):
    rows = SimpleUploadedFile("people.csv", b"Pseudonym;Note\nImported-01;Text\n", content_type="text/csv")
    data = {"target_type": ImportJob.TargetType.CLIENT, "source_file": rows, "delimiter": "", "encoding": ""}
    return _submission(user, reverse("core:import_create"), data)


WAYS = {
    "add to a case": _add("case"),
    "add to a case and take it over": _add("case", lead_user=True),
    "add to a person": _add("client"),
    "add to a contact": _add("event"),
    "replace at a case": _change_stored("case", _replaced),
    "replace at a person": _change_stored("client", _replaced),
    "replace at a contact": _change_stored("event", _replaced),
    "remove from a contact": _change_stored("event", _removed),
    "delete for good": _delete_for_good,
    "new case": _create("case"),
    "new person": _create("client"),
    "new contact": _create("event"),
    "csv for the import": _upload_for_the_import,
}

all_ways = pytest.mark.parametrize("way", WAYS.values(), ids=WAYS)

all_renames = pytest.mark.parametrize(
    "rename",
    [_access_hub(username="renamed-{}"), _admin_form(username="renamed-{}")],
    ids=["access hub", "admin"],
)


# --- next to a new sign-in name ------------------------------------------------------------------


def _check_both_arrived(facility, account):
    account.refresh_from_db()
    assert account.username == "renamed-uploading-person"
    assert AuditLog.objects.filter(facility=facility, target_type="User", target_id=str(account.pk)).count() == 1
    chain = verify_chain(facility)
    assert chain.ok, chain.breaks


@all_ways
@all_renames
def test_the_upload_holds_its_rows_first(facility, client_identified, account, place, way, rename):
    upload = way(account, client_identified)

    # The rows the upload locks before the chain lock are locked, the chain lock is not.
    uploading = Session("upload", upload, park_before=_is_chain_lock)

    results = run_sessions(uploading, Session("account", rename(place)))

    assert uploading.parked.is_set()
    assert results == {"upload": SAVED, "account": CHANGED}
    _check_both_arrived(facility, account)


@all_ways
@all_renames
@pytest.mark.parametrize(
    "position",
    [{"park_after": _account_is_locked}, {"park_before": _account_is_updated}],
    ids=["account locked", "chain locked"],
)
def test_the_account_change_holds_its_locks_first(facility, client_identified, account, place, way, rename, position):
    upload = way(account, client_identified)

    results = run_sessions(Session("account", rename(place), **position), Session("upload", upload))

    assert results == {"upload": SAVED, "account": CHANGED}
    _check_both_arrived(facility, account)


def test_the_file_names_the_uploading_person(facility, client_identified, account, place):
    upload = _add("case")(account, client_identified)
    rename = _access_hub(username="renamed-{}")(place)

    run_sessions(
        Session("upload", upload, park_before=_is_chain_lock),
        Session("account", rename),
    )

    assert Attachment.objects.get().created_by == account
    entry = AuditLog.objects.get(facility=facility, action=A.ATTACHMENT_UPLOAD)
    assert entry.user == account


# --- next to the deletion of the account ---------------------------------------------------------


def _stored_files(settings):
    return {path for path in Path(settings.MEDIA_ROOT).rglob("*") if path.is_file()}


def _deletion(system_admin, account):
    """The confirmed deletion of the account in the admin; it returns the level of the message."""
    browser = _browser(system_admin)
    # The entry of the sign-in keeps the account; only the audit prune removes it.
    with bypass_replication_triggers(["core_auditlog"]):
        AuditLog.objects.all().delete()

    def delete():
        response = browser.post(reverse("admin:core_user_delete", args=[account.pk]), {"post": "yes"})
        assert _status(response) == 302
        return [message.level for message in get_messages(response.wsgi_request)]

    return delete


def _save_without_a_file(kind):
    def prepare(user, person):
        document_type, _file_field, text = _type_with_file(kind, user.facility)
        record = _record(kind, user.facility, person, document_type)
        return _submission(user, reverse(f"core:{kind}_update", args=[record.pk]), _values(kind, document_type, text))

    return prepare


def _create_without_a_file(kind):
    def prepare(user, person):
        document_type, _file_field, text = _type_with_file(kind, user.facility)
        data = _values(kind, document_type, text) | {"client": str(person.pk)}
        return _submission(user, reverse(f"core:{kind}_create"), data)

    return prepare


def _change_in_the_admin(user, person):
    document_type, _file_field, _text = _type_with_file("event", user.facility)
    path = reverse("admin:core_documenttype_change", args=[document_type.pk])
    return _submission(user, path, form_data(_browser(user).get(path)) | {"name": "Renamed letters"})


WITHOUT_A_FILE = {
    "text of a case": _save_without_a_file("case"),
    "text of a person": _save_without_a_file("client"),
    "text of a contact": _save_without_a_file("event"),
    "new case, no file": _create_without_a_file("case"),
    "new person, no file": _create_without_a_file("client"),
    "new contact, no file": _create_without_a_file("event"),
    "new task": lambda user, person: _submission(
        user, reverse("core:workitem_create"), {"title": "Call back", "item_type": "task", "priority": "normal"}
    ),
    "configuration in the admin": _change_in_the_admin,
}

# Taking a case over looks at the account before it writes and refuses at the field.
ANSWERS = dict.fromkeys(WAYS | WITHOUT_A_FILE, FORBIDDEN) | {"add to a case and take it over": 200}
SAVES_A_FILE = [way for way in WAYS if way not in ("remove from a contact", "delete for good", "csv for the import")]


def _records():
    """Everything the ways write, as it is stored."""
    return {
        model: list(model.objects.order_by("pk").values())
        for model in (Attachment, Case, Client, DocumentType, Event, EventHistory, ImportJob, WorkItem)
    }


@pytest.mark.parametrize("way", ANSWERS)
def test_the_account_is_deleted_first(facility, client_identified, account, super_admin_user, settings, way):
    """The foreign keys would only notice the missing account at commit, as a server error."""
    upload = (WAYS | WITHOUT_A_FILE)[way](account, client_identified)
    # The deletion clears the references to the account; without any, only a write of the request changes a row.
    Attachment.objects.update(created_by=None)
    delete = _deletion(super_admin_user, account)
    files, records = _stored_files(settings), _records()

    results = run_sessions(
        Session("deletion", delete, park_after=_is_delete_from("core_user")), Session("upload", upload)
    )

    assert results == {"deletion": [message_levels.SUCCESS], "upload": ANSWERS[way]}
    assert _stored_files(settings) == files
    assert _records() == records
    assert not AuditLog.objects.filter(facility=facility).exclude(action=A.CONFIG_DELETE).exists()
    for scope in (facility, None):
        chain = verify_chain(scope)
        assert chain.ok, chain.breaks


@pytest.mark.parametrize("way", SAVES_A_FILE)
def test_the_upload_keeps_the_account(facility, client_identified, account, super_admin_user, settings, way):
    """Its entries name the account, so the deletion that waits for them is refused."""
    upload = WAYS[way](account, client_identified)
    delete = _deletion(super_admin_user, account)
    files = _stored_files(settings)

    results = run_sessions(
        Session("upload", upload, park_after=_is_insert_into("core_auditlog")), Session("deletion", delete)
    )

    assert results == {"upload": SAVED, "deletion": [message_levels.ERROR]}
    assert len(_stored_files(settings) - files) == 1
    assert Attachment.objects.get(is_current=True).created_by == account
    chain = verify_chain(facility)
    assert chain.ok, chain.breaks


def test_only_a_deleted_account_explains_a_failed_import(facility, account, client_identified, settings):
    """Every other violated constraint surfaces, and the file goes as well."""
    upload = _upload_for_the_import(account, client_identified)
    files = _stored_files(settings)

    with patch.object(ImportJob, "save", side_effect=IntegrityError("another constraint")):
        with pytest.raises(IntegrityError, match="another constraint"):
            upload()

    assert _stored_files(settings) == files


@pytest.mark.parametrize(
    ("quota", "answers"),
    [
        # Without a quota, the chain lock is only taken for the entry.
        (0, {"upload": FORBIDDEN, "deletion": [message_levels.SUCCESS]}),
        (50, {"upload": SAVED, "deletion": [message_levels.ERROR]}),
    ],
    ids=["no quota", "quota"],
)
def test_an_import_is_stored_together_with_its_entry(
    facility, client_identified, account, super_admin_user, settings, quota, answers
):
    """The account is deleted after the row of the import was written and before its entry."""
    settings.FILE_VAULT_DEFAULT_FACILITY_QUOTA_MB = quota
    upload = _upload_for_the_import(account, client_identified)
    delete = _deletion(super_admin_user, account)
    files = _stored_files(settings)
    stored = []

    def entry_is_next(sql, params):
        if _is_insert_into("core_importjob")(sql, params):
            stored.append(sql)
        return bool(stored) and _is_chain_lock(sql, params)

    results = run_sessions(
        Session("upload", upload, park_before=entry_is_next),
        Session("deletion", delete),
        release=["deletion", "upload"],
    )

    assert results == answers
    saved = int(answers["upload"] == SAVED)
    assert ImportJob.objects.count() == saved
    assert AuditLog.objects.filter(action=A.IMPORT_UPLOADED).count() == saved
    assert len(_stored_files(settings) - files) == saved
    chain = verify_chain(facility)
    assert chain.ok, chain.breaks
