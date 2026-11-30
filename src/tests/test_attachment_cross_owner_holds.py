"""Deleting a file version cannot unlink a protected predecessor."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest
from django.core.exceptions import ValidationError
from django.db import connections, transaction
from django.utils import timezone

from core.models import Attachment, Case, Client
from core.retention.legal_holds import create_hold_for_target, dismiss_legal_hold
from core.services.attachments import purge_attachment_chain
from core.services.client.main import anonymize_eligible_soft_deleted_clients
from core.services.file_vault import get_attachment_path
from tests.conftest import _make_attachment

pytestmark = pytest.mark.django_db


@pytest.fixture
def split_versions(facility, admin_user, authz_client_attachment, doc_type_client_profile):
    previous = authz_client_attachment
    target = Client.objects.create(
        facility=facility, pseudonym="Target", document_type=doc_type_client_profile, created_by=admin_user
    )
    replacement = _make_attachment(facility, target, admin_user, ft_name="Replacement")
    # This is the persisted shape after undoing a merge followed by a replacement.
    Attachment.objects.filter(pk=previous.pk).update(
        superseded_by=replacement, is_current=False, entry_id=replacement.entry_id
    )
    return previous, replacement


@pytest.mark.parametrize("via_retention", [False, True])
def test_delete_skips_protected_cross_owner_reference(
    facility, admin_user, split_versions, settings_obj, via_retention
):
    previous, replacement = split_versions
    source, target = previous.client, replacement.client
    hold = create_hold_for_target(facility, target_type="Client", target_id=source.pk, user=admin_user, reason="AZ 12")
    path = get_attachment_path(replacement)
    initial_bytes = path.read_bytes()

    if via_retention:
        Client.objects.filter(pk=target.pk).update(
            is_deleted=True, deleted_at=timezone.now() - timedelta(days=settings_obj.client_trash_days + 1)
        )
        assert anonymize_eligible_soft_deleted_clients(facility, settings_obj) == 0
        target.refresh_from_db()
        assert target.anonymized_at is None
    else:
        with pytest.raises(ValidationError, match="Aufbewahrungssperre"):
            purge_attachment_chain(target, replacement.entry_id)

    previous.refresh_from_db()
    assert previous.superseded_by_id == replacement.pk
    assert Attachment.objects.filter(pk=replacement.pk).exists()
    assert path.read_bytes() == initial_bytes

    dismiss_legal_hold(hold, admin_user)
    if via_retention:
        assert anonymize_eligible_soft_deleted_clients(facility, settings_obj) == 1
    else:
        assert purge_attachment_chain(target, replacement.entry_id) == 1
    previous.refresh_from_db()
    assert previous.superseded_by_id is None


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
def test_foreign_hold_can_commit_while_purge_defers(facility, admin_user, split_versions, settings_obj):
    previous, replacement = split_versions
    source, target = previous.client, replacement.client
    hold_inserted, commit_hold = Event(), Event()

    def place_hold():
        try:
            with transaction.atomic():
                create_hold_for_target(
                    facility, target_type="Client", target_id=source.pk, user=admin_user, reason="AZ 13"
                )
                hold_inserted.set()
                assert commit_hold.wait(timeout=5)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        holding = executor.submit(place_hold)
        try:
            assert hold_inserted.wait(timeout=5)
            with pytest.raises(ValidationError, match="Bitte erneut prüfen"):
                purge_attachment_chain(target, replacement.entry_id)
        finally:
            commit_hold.set()
        holding.result(timeout=5)

    with pytest.raises(ValidationError, match="Aufbewahrungssperre"):
        purge_attachment_chain(target, replacement.entry_id)

    previous.refresh_from_db()
    assert previous.superseded_by_id == replacement.pk
    assert Attachment.objects.filter(pk=replacement.pk).exists()


def test_purge_from_a_stale_case_does_not_use_the_former_person_lock(facility, authz_case_attachment):
    attachment = authz_case_attachment
    old_case = attachment.case
    new_client = Client.objects.create(facility=facility, pseudonym="New owner")
    Case.objects.filter(pk=old_case.pk).update(client=new_client)

    with pytest.raises(ValidationError, match="Fallakte hat sich inzwischen geändert"):
        purge_attachment_chain(old_case, attachment.entry_id)

    assert Attachment.objects.filter(pk=attachment.pk).exists()
    assert get_attachment_path(attachment).exists()
