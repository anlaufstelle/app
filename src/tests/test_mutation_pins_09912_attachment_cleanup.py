"""Pin for the strict mode of ``delete_attachments_for`` (``core.services.file_vault.cleanup``).

Source: historical survivor 15 of the 0.99.12 checkpoint (Refs #3100). The
strict mode promises that a file which cannot be removed leaves its row in
place, so the deletion can be repeated. Without the promise the row disappears
and the encrypted file stays behind without a reference.
"""

import pytest
from django.db import transaction

from core.models import DocumentType
from core.models.attachment import Attachment
from core.services.file_vault import delete_attachments_for, get_attachment_path
from core.services.file_vault.storage import AttachmentFileDeletionError
from tests.test_attachment_purge import _attach, _doc_type, _file_template

pytestmark = pytest.mark.django_db


def test_strict_cleanup_keeps_the_row_of_a_file_it_cannot_remove(facility, case_open, staff_user, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    file_field = _file_template(facility, "Fall-Datei")
    case_open.document_type = _doc_type(
        facility, "Falltyp mit Datei", DocumentType.EntityType.CASE, file_field=file_field
    )
    case_open.save()
    attachment = _attach(facility, case_open, file_field, staff_user, "erste.pdf")
    path = get_attachment_path(attachment)
    path.unlink()
    path.mkdir()  # A directory in its place makes the removal fail for every account.

    with pytest.raises(AttachmentFileDeletionError), transaction.atomic():
        delete_attachments_for(case_open, raise_on_file_error=True)
    assert Attachment.objects.filter(pk=attachment.pk).exists()

    path.rmdir()
    delete_attachments_for(case_open, raise_on_file_error=True)
    assert not Attachment.objects.filter(pk=attachment.pk).exists()
