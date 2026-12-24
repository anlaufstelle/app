"""Pin for the person check of ``_move_case_to_trash`` on the direct deletion path.

Source: historical survivors of the 0.99.12 checkpoint, review group C1
(``_move_case_to_trash`` 10–14, Refs #3100). The existing pins replay a person
change during the locks for the deletion request, the approval and the
restore. Those paths refuse at their own guard before ``_move_case_to_trash``.
The direct path (``soft_delete_case``) reads the person of the case without a
lock, locks that person and then reaches the check in ``_move_case_to_trash``.
The race is replayed right after the person lock (``nach_sperre``): a merge
moves the case to another person. The refusal must carry its complete message,
and nothing is written.

The caller keeps working with its own instance after the move, so that
instance must carry the stored search text as well (31).
"""

import pytest
from django.core.exceptions import ValidationError

from core.models import AuditLog, Case, Client
from core.services.case.deletion import soft_delete_case
from tests._row_lock_helpers import mitschnitt

pytestmark = pytest.mark.django_db

CASE_CHANGED_TEXT = "Der Fall wurde zwischenzeitlich geändert — bitte die Ansicht neu laden."


def test_direct_trash_refuses_a_case_moved_after_the_person_lock(facility, case_open, staff_user):
    """x__move_case_to_trash__mutmut_10 to _14: the refusal loses or alters its message."""
    other_person = Client.objects.create(facility=facility, pseudonym="Merge target", created_by=staff_user)
    trash_rows = AuditLog.objects.filter(action=AuditLog.Action.CASE_SOFT_DELETED)

    with mitschnitt() as queries, pytest.raises(ValidationError) as refused:
        queries.nach_sperre(
            "core_client", lambda: Case.objects.filter(pk=case_open.pk).update(client_id=other_person.pk)
        )
        soft_delete_case(case_open, staff_user)

    assert queries.offene_schranken() == []
    assert refused.value.messages == [CASE_CHANGED_TEXT]
    # The replayed merge ran inside the refused transaction and is rolled back with it.
    stored = Case.objects.get(pk=case_open.pk)
    assert (stored.client_id, stored.is_deleted, stored.deleted_at) == (case_open.client_id, False, None)
    assert (case_open.is_deleted, case_open.deleted_at) == (False, None)
    assert not trash_rows.exists()


def test_trashed_case_hands_the_stored_search_text_back(case_open, staff_user):
    """x__move_case_to_trash__mutmut_31: the instance of the caller loses its search text."""
    trashed = soft_delete_case(case_open, staff_user)

    stored = Case.objects.get(pk=case_open.pk)
    assert trashed is case_open
    assert stored.is_deleted
    assert isinstance(stored.search_text, str)
    assert trashed.search_text == stored.search_text
