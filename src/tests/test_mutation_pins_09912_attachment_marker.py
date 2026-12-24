"""Pins for a marker-only change in ``apply_attachment_changes`` (``core.services.attachments.crud``).

Source: historical survivors of the 0.99.12 checkpoint, review group A5
(``apply_attachment_changes`` 99, Refs #3100). A batch without a chain to
remove or replace and without a new upload can still rewrite the marker: a
stored marker of the old singleton form (``__file__``) is written back in the
list form. This write must lock the owner rows and pass the owner check like
every file change. The existing tests cover the remove-only and add-only
batches (``test_closed_case_files.py``), not this marker-only write.

The opposite case belongs to it: an update without any file change (47) writes
nothing and does not ask for the owner state, also for a closed case.
"""

import pytest
from django.core.exceptions import ValidationError

from core.models import Case, DocumentType, LegalHold
from core.services.attachments import apply_attachment_changes
from core.services.case import close_case
from tests._row_lock_helpers import mitschnitt
from tests.test_attachment_purge import _attach, _doc_type, _file_template

pytestmark = pytest.mark.django_db

CLOSED = "Der Fall ist geschlossen. Änderungen sind erst nach dem Wiedereröffnen möglich."
HOLD = "Für diesen Datensatz besteht eine aktive Aufbewahrungssperre."


@pytest.fixture
def legacy_marker_case(facility, client_identified, staff_user, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    file_field = _file_template(facility, "Fall-Datei")
    doc_type = _doc_type(facility, "Falltyp mit Datei", DocumentType.EntityType.CASE, file_field=file_field)
    case = Case.objects.create(
        facility=facility,
        client=client_identified,
        document_type=doc_type,
        title="Fall mit Altmarker",
        data_json={},
        created_by=staff_user,
    )
    attachment = _attach(facility, case, file_field, staff_user, "erste.pdf")
    legacy = {file_field.slug: {"__file__": True, "attachment_id": str(attachment.pk)}}
    Case.objects.filter(pk=case.pk).update(data_json=legacy)
    return Case.objects.get(pk=case.pk), doc_type, file_field, attachment, legacy


def _stored_marker(case):
    return Case.objects.filter(pk=case.pk).values_list("data_json", flat=True).get()


def test_marker_only_rewrite_locks_the_owner_before_saving(legacy_marker_case, staff_user):
    """Mutant 99 skips the owner lock and check for a marker-only change."""
    case, doc_type, file_field, attachment, _legacy = legacy_marker_case

    with mitschnitt() as queries:
        apply_attachment_changes(case, staff_user, {}, {}, {}, doc_type)

    assert _stored_marker(case) == {
        file_field.slug: {"__files__": True, "entries": [{"id": str(attachment.pk), "sort": 0}]}
    }
    case_locks = [i for i, query in enumerate(queries) if query.sperrt("core_case")]
    case_update = next(i for i, query in enumerate(queries) if query.sql.startswith('UPDATE "core_case"'))
    assert case_locks and case_locks[0] < case_update
    assert queries.sperren("core_client")


@pytest.mark.parametrize("state", ["closed", "hold"])
def test_marker_only_rewrite_is_refused_by_the_owner_state(
    legacy_marker_case, facility, staff_user, lead_user, admin_user, state
):
    """Mutant 99 writes the marker of a closed or held case."""
    case, doc_type, _field, attachment, legacy = legacy_marker_case
    if state == "closed":
        close_case(Case.objects.get(pk=case.pk), lead_user)
    else:
        LegalHold.objects.create(
            facility=facility, target_type="Case", target_id=case.pk, reason="Sichern", created_by=admin_user
        )
    case = Case.objects.get(pk=case.pk)

    with pytest.raises(ValidationError) as refused:
        apply_attachment_changes(case, staff_user, {}, {}, {}, doc_type)

    assert refused.value.messages == [CLOSED if state == "closed" else HOLD]
    assert _stored_marker(case) == legacy
    assert list(case.attachments.values_list("pk", "deleted_at", "is_current")) == [(attachment.pk, None, True)]


def test_update_without_a_file_change_writes_no_marker(legacy_marker_case, staff_user, lead_user):
    """Mutant 47 compares with nothing, treats every call as a marker change and refuses the closed case."""
    case, doc_type, file_field, attachment, _legacy = legacy_marker_case
    current = {file_field.slug: {"__files__": True, "entries": [{"id": str(attachment.pk), "sort": 0}]}}
    Case.objects.filter(pk=case.pk).update(data_json=current)
    close_case(Case.objects.get(pk=case.pk), lead_user)
    case = Case.objects.get(pk=case.pk)

    with mitschnitt() as queries:
        apply_attachment_changes(case, staff_user, {}, {}, {}, doc_type)

    assert not [query.sql for query in queries if query.sql.startswith("UPDATE")]
    assert _stored_marker(case) == case.data_json == current
