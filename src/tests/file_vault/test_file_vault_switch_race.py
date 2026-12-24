"""The "files" module is switched off while an upload is running (Refs #3356).

The upload compares the switch with the stored settings behind the chain lock
of the facility, which the entry about the changed settings takes as well. So
either the upload is stored before the change, or it is refused.

Real transactions on two PostgreSQL connections (``tests._lock_cycle_helpers``).
"""

from pathlib import Path

import pytest

from core.models import Attachment, AuditLog, Case, Settings
from core.modules import FILE_VAULT_DISABLED
from core.services.audit.chain import verify_chain
from core.services.file_vault import commit_staged_upload, prepare_encrypted_upload
from core.services.system import update_settings
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_account_change_lock_cycles import _is_chain_lock, _is_insert_into
from tests.test_attachment_lock_order import _doc_type
from tests.test_upload_account_change_locks import _no_virus_scanner, _pdf  # noqa: F401 -- autouse fixture

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]


@pytest.fixture(params=[0, 50], ids=["no quota", "quota"])
def stored_settings(request, facility, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    settings.FILE_VAULT_DEFAULT_FACILITY_QUOTA_MB = 0
    return Settings.objects.create(facility=facility, max_storage_mb=request.param, feature_file_vault=True)


@pytest.fixture
def upload(facility, client_identified, staff_user, stored_settings):
    """The file is checked and encrypted, its row is stored by the job."""
    document_type, file_field, _text = _doc_type(facility, entity_type="case", name="Letters")
    case = Case.objects.create(
        facility=facility, client=client_identified, title="Housing search", document_type=document_type, data_json={}
    )
    staged = prepare_encrypted_upload(facility, _pdf(), staff_user, owner=case)
    return lambda: commit_staged_upload(case, file_field, staged, staff_user) and "stored"


@pytest.fixture
def switch_off(stored_settings, admin_user):
    def save():
        update_settings(Settings.objects.get(pk=stored_settings.pk), admin_user, feature_file_vault=False)
        return "off"

    return save


def _stored_files(settings):
    return [path for path in Path(settings.MEDIA_ROOT).rglob("*.enc") if path.is_file()]


def test_an_upload_that_waits_for_the_change_is_refused(facility, settings, upload, switch_off):
    results = run_sessions(
        Session("settings", switch_off, park_after=_is_insert_into("core_auditlog")), Session("upload", upload)
    )

    assert results == {"settings": "off", "upload": f"ValidationError:None:{[str(FILE_VAULT_DISABLED)]}"}
    assert not Attachment.objects.exists()
    assert _stored_files(settings) == []
    assert not AuditLog.objects.filter(action=AuditLog.Action.ATTACHMENT_UPLOAD).exists()
    chain = verify_chain(facility)
    assert chain.ok, chain.breaks


def test_the_change_committed_before_the_chain_lock_refuses_the_upload(facility, settings, upload, switch_off):
    """The upload has locked its rows and holds no chain lock yet."""
    results = run_sessions(
        Session("upload", upload, park_before=_is_chain_lock),
        Session("settings", switch_off),
        release=["settings", "upload"],
    )

    assert results == {"settings": "off", "upload": f"ValidationError:None:{[str(FILE_VAULT_DISABLED)]}"}
    assert not Attachment.objects.exists()
    assert _stored_files(settings) == []


def test_an_upload_recorded_before_the_change_is_stored(facility, settings, upload, switch_off):
    results = run_sessions(
        Session("upload", upload, park_after=_is_insert_into("core_auditlog")), Session("settings", switch_off)
    )

    assert results == {"upload": "stored", "settings": "off"}
    assert Attachment.objects.count() == 1
    assert len(_stored_files(settings)) == 1
    chain = verify_chain(facility)
    assert chain.ok, chain.breaks
