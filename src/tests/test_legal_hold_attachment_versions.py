"""Legal hold on a file chain whose prior version belongs to another record (Refs #3169).

After merging, replacing and undoing the merge, a prior version of a person's
file can belong to the other person. The purge service then also refuses the
permanent deletion while that other record is protected
(``test_attachment_cross_owner_holds.py``). The file list, the confirmation
and the person record follow the same rule: they show the neutral status
instead of the purge entry and never name the other record, the origin, the
kind or the reason of the hold.
"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import Attachment, Client, DocumentType, Event, LegalHold
from core.retention.legal_holds import dismiss_legal_hold
from tests.test_attachment_overview import _attach, _doc_type, _file_template
from tests.test_legal_hold_list_marking import EXPECTED, get, hold, markers

pytestmark = pytest.mark.django_db

LIST_PURGE = 'data-testid="attachment-delete-link"'
RECORD_PURGE = 'data-testid="owner-attachment-purge-link"'
CONFIRM_BLOCKER = 'data-testid="attachment-purge-blocker-hold"'
SOURCE = "Abgebend-3169"


def compact(content):
    return [text for text in markers(content) if text == EXPECTED]


@pytest.fixture
def person_file(facility):
    ft = _file_template(facility, "Personen-Datei")
    return ft, _doc_type(facility, "Personentyp mit Datei", DocumentType.EntityType.CLIENT, file_field=ft)


def _person(facility, user, document_type, pseudonym):
    return Client.objects.create(
        facility=facility,
        contact_stage=Client.ContactStage.IDENTIFIED,
        pseudonym=pseudonym,
        document_type=document_type,
        created_by=user,
    )


def _split(facility, user, person_file, index=""):
    """The persisted shape after merging, replacing and undoing the merge."""
    ft, document_type = person_file
    source = _person(facility, user, document_type, f"{SOURCE}{index}")
    target = _person(facility, user, document_type, f"Behaltend-3169{index}")
    previous = _attach(facility, source, ft, user, "alt.pdf")
    replacement = _attach(facility, target, ft, user, "neu.pdf")
    Attachment.objects.filter(pk=previous.pk).update(
        superseded_by=replacement, is_current=False, entry_id=replacement.entry_id
    )
    return source, target, replacement


@pytest.fixture
def split(facility, staff_user, person_file):
    return _split(facility, staff_user, person_file)


def _hold_target(facility, admin_user, second_facility, source, target, held):
    if held == "other_facility":
        # The same key under another facility protects nothing here.
        return LegalHold.objects.create(
            facility=second_facility, target_type="Client", target_id=source.pk, created_by=admin_user
        )
    if held == "source_event":
        contact = DocumentType.objects.create(facility=facility, name="Kontakt-3169")
        event = Event.objects.create(
            facility=facility, client=source, document_type=contact, occurred_at=timezone.now()
        )
        return hold(facility, admin_user, event)
    return hold(facility, admin_user, {"source": source, "target": target}[held])


# Refused: the prior version's person or one of its contacts is held (the
# person rule), or the chain's own person. Allowed: no hold, a hold of another
# facility on the same key.
BLOCKED = {"source": True, "source_event": True, "target": True, "other_facility": False, None: False}


@pytest.mark.parametrize("held", list(BLOCKED))
@pytest.mark.parametrize("role", ["lead_user", "staff_user"])
def test_file_list_follows_the_prior_version_rule(
    client, request, facility, second_facility, admin_user, split, held, role
):
    user = request.getfixturevalue(role)
    source, target, replacement = split
    url = reverse("core:attachment_list")
    before = get(client, user, url)
    assert compact(before) == []
    assert (LIST_PURGE in before) is (role == "lead_user")

    if held is not None:
        _hold_target(facility, admin_user, second_facility, source, target, held)
    content = get(client, user, url)
    assert compact(content) == ([EXPECTED] if BLOCKED[held] else [])
    assert (LIST_PURGE in content) is (not BLOCKED[held] and role == "lead_user")
    if held != "target":
        assert source.pseudonym not in content


@pytest.mark.parametrize("held", list(BLOCKED))
def test_purge_confirmation_follows_the_prior_version_rule(
    client, facility, second_facility, admin_user, lead_user, split, held
):
    source, target, replacement = split
    url = reverse("core:attachment_delete", kwargs={"pk": replacement.pk})
    before = get(client, lead_user, url)
    assert CONFIRM_BLOCKER not in before
    assert 'data-testid="attachment-purge-warning"' in before

    if held is not None:
        _hold_target(facility, admin_user, second_facility, source, target, held)
    content = get(client, lead_user, url)
    assert (CONFIRM_BLOCKER in content) is BLOCKED[held]
    assert ('data-testid="attachment-purge-warning"' in content) is not BLOCKED[held]
    assert (content.count('data-testid="legal-hold-status"') == 1) is BLOCKED[held]
    assert ("Aufbewahrungssperre (Legal Hold)" in content) is BLOCKED[held]
    assert source.pseudonym not in content


@pytest.mark.parametrize("held", list(BLOCKED))
def test_person_record_file_follows_the_prior_version_rule(
    client, facility, second_facility, admin_user, lead_user, split, held
):
    source, target, replacement = split
    url = reverse("core:client_detail", kwargs={"pk": target.pk})
    before = get(client, lead_user, url)
    assert compact(before) == []
    assert RECORD_PURGE in before

    if held is not None:
        _hold_target(facility, admin_user, second_facility, source, target, held)
    content = get(client, lead_user, url)
    assert (RECORD_PURGE in content) is not BLOCKED[held]
    assert source.pseudonym not in content
    if held != "target":
        # Only the file chain carries the status, the kept person is not held.
        assert compact(content) == ([EXPECTED] if BLOCKED[held] else [])


def test_the_purge_entry_returns_when_the_prior_version_hold_ends(client, facility, admin_user, lead_user, split):
    source, target, replacement = split
    held = hold(facility, admin_user, source)
    confirm = reverse("core:attachment_delete", kwargs={"pk": replacement.pk})
    assert CONFIRM_BLOCKER in get(client, lead_user, confirm)
    # The service still refuses the direct POST.
    client.post(confirm)
    assert Attachment.objects.filter(pk=replacement.pk).exists()

    dismiss_legal_hold(held, admin_user)
    assert CONFIRM_BLOCKER not in get(client, lead_user, confirm)
    assert LIST_PURGE in get(client, lead_user, reverse("core:attachment_list"))
    assert RECORD_PURGE in get(client, lead_user, reverse("core:client_detail", kwargs={"pk": target.pk}))


def test_file_list_needs_no_query_per_prior_version_hold(client, facility, admin_user, lead_user, person_file):
    def add_chain(index):
        source, _target, _replacement = _split(facility, lead_user, person_file, index)
        hold(facility, admin_user, source)

    add_chain(0)
    client.force_login(lead_user)
    url = reverse("core:attachment_list")
    client.get(url)  # warm caches (content types, settings)
    with CaptureQueriesContext(connection) as one:
        assert compact(client.get(url).content.decode()) == [EXPECTED]
    for index in range(1, 4):
        add_chain(index)
    with CaptureQueriesContext(connection) as four:
        assert compact(client.get(url).content.decode()) == [EXPECTED] * 4
    assert len(four.captured_queries) == len(one.captured_queries)
