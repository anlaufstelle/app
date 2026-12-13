"""The file services refuse new files at a closed case (Refs #3202).

The case form is refused by ``update_case`` already; these tests call the
file services directly, the way the seed and other callers do. Adding a file
or a new version, and removing one through the edit workflow, are refused on
the locked, fresh rows: a deleted or redacted case or person first, then the
legal hold, then the closed case; an owner instance read before that change is
no write permission. Nothing is written, no file stays on disk. Files of
persons and contacts stay writable, destroying a file stays possible
(``test_closed_case_read_only_views``). The seed fills its cases before it
closes them.
"""

import random
from pathlib import Path
from uuid import UUID

import pytest
from django.core.exceptions import ValidationError

from core.models import Activity, AuditLog, Case, Client, DocumentType, Event, FieldTemplate, LegalHold
from core.models.attachment import Attachment
from core.seed import doc_types
from core.seed.attachments import OWNER_FILE_TEMPLATE_SLUG, attach_files_to_client_and_case
from core.services.attachments import apply_attachment_changes
from core.services.case import anonymize_case_now, close_case, reopen_case, restore_case, soft_delete_case
from core.services.client import approve_client_deletion, create_or_get_client_deletion_request
from core.services.client.main import anonymize_client
from core.services.file_vault import store_encrypted_file
from tests.test_attachment_purge import _attach, _doc_type, _file_template, _upload

pytestmark = pytest.mark.django_db

CLOSED = "Der Fall ist geschlossen. Änderungen sind erst nach dem Wiedereröffnen möglich."
HOLD = "Für diesen Datensatz besteht eine aktive Aufbewahrungssperre."
CASE_REDACTED = "Diese Fallakte wurde gelöscht oder anonymisiert — sie kann nicht mehr geändert werden."
CASE_GONE = "Diese Fallakte hat sich inzwischen geändert — bitte die Seite neu laden."
PERSON_REVOKED = "Diese Person wurde gelöscht oder anonymisiert — es können keine Daten mehr zu ihr gespeichert werden."


@pytest.fixture
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    return Path(tmp_path)


@pytest.fixture
def case_with_file(facility, client_identified, staff_user, media):
    file_field = _file_template(facility, "Fall-Datei")
    doc_type = _doc_type(facility, "Falltyp mit Datei", DocumentType.EntityType.CASE, file_field=file_field)
    case = Case.objects.create(
        facility=facility,
        client=client_identified,
        document_type=doc_type,
        title="Fall mit Datei",
        data_json={},
        created_by=staff_user,
    )
    attachment = _attach(facility, case, file_field, staff_user, "erste.pdf")
    return Case.objects.get(pk=case.pk), file_field, doc_type, attachment


def _set_status(case, user, status):
    (close_case if status == Case.Status.CLOSED else reopen_case)(Case.objects.get(pk=case.pk), user)


def _files(media):
    return sorted(media.rglob("*.enc"))


def _trace(case, media):
    return {
        "case": Case.objects.filter(pk=case.pk).values().get(),
        "attachments": list(Attachment.objects.order_by("pk").values()),
        "files": _files(media),
        "audit": AuditLog.objects.count(),
        "activity": Activity.objects.count(),
    }


def _add(case, file_field, user, facility):
    return store_encrypted_file(facility, _upload("neu.pdf"), file_field, case, user)


def _replace(case, file_field, user, facility, attachment):
    return store_encrypted_file(facility, _upload("ersatz.pdf"), file_field, case, user, supersedes=attachment)


def _form_add(case, file_field, user, doc_type):
    apply_attachment_changes(case, user, {}, {}, {file_field.slug: [_upload("formular.pdf")]}, doc_type)


def _form_remove(case, file_field, user, doc_type, attachment):
    apply_attachment_changes(case, user, {f"{file_field.slug}__remove": str(attachment.entry_id)}, {}, {}, doc_type)


_WRITES = {
    "add": lambda case, ft, dt, att, user, facility: _add(case, ft, user, facility),
    "replace": lambda case, ft, dt, att, user, facility: _replace(case, ft, user, facility, att),
    "form_add": lambda case, ft, dt, att, user, facility: _form_add(case, ft, user, dt),
    "form_remove": lambda case, ft, dt, att, user, facility: _form_remove(case, ft, user, dt, att),
}


@pytest.mark.parametrize("write", list(_WRITES))
def test_file_services_refuse_a_closed_case_without_any_trace(
    case_with_file, facility, staff_user, lead_user, media, write
):
    case, file_field, doc_type, attachment = case_with_file
    _set_status(case, lead_user, Case.Status.CLOSED)
    before = _trace(case, media)

    with pytest.raises(ValidationError) as refused:
        _WRITES[write](case, file_field, doc_type, attachment, staff_user, facility)

    assert refused.value.messages == [CLOSED]
    assert _trace(case, media) == before


@pytest.mark.parametrize("write", list(_WRITES))
def test_file_services_accept_the_write_after_reopening(case_with_file, facility, staff_user, lead_user, write):
    case, file_field, doc_type, attachment = case_with_file
    _set_status(case, lead_user, Case.Status.CLOSED)
    _set_status(case, lead_user, Case.Status.OPEN)
    current = Attachment.objects.filter(case=case, is_current=True, deleted_at__isnull=True)
    assert current.count() == 1

    _WRITES[write](case, file_field, doc_type, attachment, staff_user, facility)

    expected = {"add": 2, "replace": 1, "form_add": 2, "form_remove": 0}[write]
    assert current.count() == expected
    if write == "replace":
        attachment.refresh_from_db()
        assert attachment.is_current is False


@pytest.mark.parametrize("write", list(_WRITES))
def test_hold_message_wins_at_the_file_services(
    case_with_file, facility, staff_user, lead_user, admin_user, media, write
):
    case, file_field, doc_type, attachment = case_with_file
    _set_status(case, lead_user, Case.Status.CLOSED)
    LegalHold.objects.create(
        facility=facility, target_type="Case", target_id=case.pk, reason="Sichern", created_by=admin_user
    )
    before = _trace(case, media)

    with pytest.raises(ValidationError) as refused:
        _WRITES[write](case, file_field, doc_type, attachment, staff_user, facility)

    assert refused.value.messages == [HOLD]
    assert _trace(case, media) == before


def _trash_case(case, staff_user, admin_user):
    soft_delete_case(Case.objects.get(pk=case.pk), staff_user)


def _anonymize_case(case, staff_user, admin_user):
    _trash_case(case, staff_user, admin_user)
    anonymize_case_now(Case.objects.get(pk=case.pk), admin_user)


def _trash_person(case, staff_user, admin_user):
    request = create_or_get_client_deletion_request(case.client, staff_user, reason="Widerruf")[0]
    approve_client_deletion(request, admin_user)


def _anonymize_person(case, staff_user, admin_user):
    anonymize_client(Client.objects.get(pk=case.client_id), admin_user)


#: State change on a fresh row -> the refusal the stale owner instance must get.
_REVOKED_STATES = {
    "case_in_trash": (_trash_case, CASE_REDACTED),
    "case_anonymized": (_anonymize_case, CASE_REDACTED),
    "person_in_trash": (_trash_person, PERSON_REVOKED),
    "person_anonymized": (_anonymize_person, PERSON_REVOKED),
}


class TestStaleOwnerAfterDeletion:
    """The owner instance was read before the case or its person was deleted.

    The file services decide on the locked, fresh rows: deleted or anonymized
    first, then the legal hold, then the closed case. Nothing is written, no
    audit row, no file on disk.
    """

    @pytest.mark.parametrize("write", list(_WRITES))
    @pytest.mark.parametrize("state", list(_REVOKED_STATES))
    def test_open_case_is_refused_after_deletion(
        self, case_with_file, facility, staff_user, admin_user, media, state, write
    ):
        stale, file_field, doc_type, attachment = case_with_file
        revoke, message = _REVOKED_STATES[state]
        revoke(stale, staff_user, admin_user)
        assert stale.is_deleted is False and stale.status == Case.Status.OPEN
        before = _trace(stale, media)

        with pytest.raises(ValidationError) as refused:
            _WRITES[write](stale, file_field, doc_type, attachment, staff_user, facility)

        assert refused.value.messages == [message]
        assert _trace(stale, media) == before

    @pytest.mark.parametrize("write", list(_WRITES))
    @pytest.mark.parametrize("state", list(_REVOKED_STATES))
    def test_deletion_wins_over_hold_and_closed_case(
        self, case_with_file, facility, staff_user, lead_user, admin_user, media, state, write
    ):
        stale, file_field, doc_type, attachment = case_with_file
        _set_status(stale, lead_user, Case.Status.CLOSED)
        revoke, message = _REVOKED_STATES[state]
        revoke(stale, staff_user, admin_user)
        LegalHold.objects.create(
            facility=facility, target_type="Case", target_id=stale.pk, reason="Sichern", created_by=admin_user
        )
        before = _trace(stale, media)

        with pytest.raises(ValidationError) as refused:
            _WRITES[write](stale, file_field, doc_type, attachment, staff_user, facility)

        assert refused.value.messages == [message]
        assert _trace(stale, media) == before

    @pytest.mark.parametrize("write", list(_WRITES))
    def test_restored_case_takes_the_write_again(self, case_with_file, facility, staff_user, admin_user, write):
        stale, file_field, doc_type, attachment = case_with_file
        _trash_case(stale, staff_user, admin_user)
        restore_case(Case.objects.get(pk=stale.pk), admin_user)
        current = Attachment.objects.filter(case=stale, is_current=True, deleted_at__isnull=True)
        assert current.count() == 1

        _WRITES[write](stale, file_field, doc_type, attachment, staff_user, facility)

        assert current.count() == {"add": 2, "replace": 1, "form_add": 2, "form_remove": 0}[write]

    @pytest.mark.parametrize("write", ["add", "form_add"])
    def test_missing_case_row_is_no_write_permission(
        self, case_with_file, facility, client_identified, staff_user, media, write
    ):
        _, file_field, doc_type, attachment = case_with_file
        missing = Case(
            id=UUID(int=7),
            facility=facility,
            client=client_identified,
            document_type=doc_type,
            title="Nie gespeichert",
            data_json={},
            created_by=staff_user,
        )
        before = _trace(attachment.case, media)

        with pytest.raises(ValidationError) as refused:
            _WRITES[write](missing, file_field, doc_type, attachment, staff_user, facility)

        assert refused.value.messages == [CASE_GONE]
        assert _trace(attachment.case, media) == before


def test_contact_and_person_of_a_closed_case_keep_their_files(
    facility, client_identified, staff_user, lead_user, case_closed, doc_type_contact, media
):
    """Contacts document the person; files of contacts and persons stay writable."""
    file_field = _file_template(facility, "Kontakt-Datei")
    contact = Event.objects.create(
        facility=facility,
        client=client_identified,
        case=case_closed,
        document_type=doc_type_contact,
        occurred_at=case_closed.created_at,
        data_json={},
        created_by=staff_user,
    )

    on_contact = store_encrypted_file(facility, _upload("kontakt.pdf"), file_field, contact, staff_user)
    on_person = store_encrypted_file(facility, _upload("person.pdf"), file_field, client_identified, staff_user)

    assert on_contact.event_id == contact.pk
    assert on_person.client_id == client_identified.pk


class TestSeed:
    def test_seed_creates_cases_open_and_closes_them_last(self, facility, staff_user, client_identified):
        from core.seed import cases as seed_case_module

        seed_cases = seed_case_module.seed_cases
        close_seeded_cases = getattr(seed_case_module, "close_seeded_cases", None)
        doc_types.seed_document_types(facility, package="default")
        random.seed(42)

        created, closures = seed_cases(facility, [staff_user], [client_identified], {"cases": 12})

        assert created == 12
        assert closures, "the fixed random stream closes some of the cases"
        assert set(Case.objects.filter(facility=facility).values_list("status", flat=True)) == {Case.Status.OPEN}
        assert close_seeded_cases(closures) == len(closures)
        closed = dict(Case.objects.filter(facility=facility, status=Case.Status.CLOSED).values_list("pk", "closed_at"))
        assert closed == closures
        assert Case.objects.filter(facility=facility, status=Case.Status.OPEN).count() == 12 - len(closures)

    def test_owner_attachment_skips_a_closed_case(self, facility, staff_user, client_identified, case_open, media):
        """The live AuthZ audit runs this after the seed closed cases; the first case by id is closed here."""
        doc_types.seed_document_types(facility, package="default")
        FieldTemplate.objects.get_or_create(
            facility=facility,
            slug=OWNER_FILE_TEMPLATE_SLUG,
            defaults={"name": "Anhang", "field_type": FieldTemplate.FieldType.FILE},
        )
        closed = Case.objects.create(
            id=UUID(int=1),
            facility=facility,
            client=client_identified,
            title="Geschlossen",
            status=Case.Status.CLOSED,
            created_by=staff_user,
        )
        closed_row = Case.objects.filter(pk=closed.pk).values().get()

        assert attach_files_to_client_and_case(facility, [staff_user]) == 2

        assert Attachment.objects.get(facility=facility, case__isnull=False).case_id == case_open.pk
        assert Case.objects.filter(pk=closed.pk).values().get() == closed_row
