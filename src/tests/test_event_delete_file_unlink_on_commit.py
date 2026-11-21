"""Deleting a contact removes its attachment files only after the commit (Refs #3029)."""

import pytest

from core.models import Attachment
from core.services.events import crud
from core.services.events.crud import soft_delete_event
from core.services.file_vault.storage import get_attachment_path
from tests.conftest import _make_attachment

pytestmark = pytest.mark.django_db


def test_rollback_after_the_attachment_cleanup_keeps_the_file(facility, sample_event, staff_user, monkeypatch):
    attachment = _make_attachment(facility, sample_event, staff_user)
    path = get_attachment_path(attachment)
    assert path.exists()

    def fail(**kwargs):
        raise RuntimeError("late step failed")

    monkeypatch.setattr(crud, "log_activity", fail)
    with pytest.raises(RuntimeError):
        soft_delete_event(sample_event, staff_user)

    sample_event.refresh_from_db()
    assert sample_event.is_deleted is False
    assert Attachment.objects.filter(pk=attachment.pk).exists()
    assert path.exists(), "the rollback restored the row, its file must still be there"


def test_file_is_removed_once_the_deletion_is_committed(
    facility, sample_event, staff_user, django_capture_on_commit_callbacks
):
    attachment = _make_attachment(facility, sample_event, staff_user)
    path = get_attachment_path(attachment)

    with django_capture_on_commit_callbacks(execute=True):
        soft_delete_event(sample_event, staff_user)
        assert not Attachment.objects.filter(pk=attachment.pk).exists()
        assert path.exists()

    assert not path.exists()
