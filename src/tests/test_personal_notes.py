"""Privater Notizblock — Rendering und Service (Refs #2935)."""

import json
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection
from django.utils import timezone

from core.models import AuditLog, PersonalNote, Settings
from core.retention import enforcement
from core.services import personal_notes
from core.services.personal_notes import (
    MAX_NOTE_LENGTH,
    NoteConflictError,
    NoteUnreadableError,
    load_note,
    render_markdown,
    save_note,
)


def _save(facility, user, text, revision):
    """Speichert wie ein Formular, das auf dem vorhandenen Datensatz beruht (ohne: Erstanlage)."""
    note = PersonalNote.objects.filter(facility=facility, owner=user).first()
    return save_note(facility, user, text, revision=revision, note_id=note.pk if note and revision else None)


def test_markdown_renders_structure():
    html = render_markdown("# Titel\n\n- a\n- b\n\n**fett** `code`")
    assert "<h1>Titel</h1>" in html
    assert "<li>a</li>" in html
    assert "<strong>fett</strong>" in html
    assert "<code>code</code>" in html


@pytest.mark.parametrize(
    "source",
    [
        "<script>alert(1)</script>",
        "<img src=x onerror=alert(1)>",
        "[x](javascript:alert(1))",
        "![x](https://example.org/a.png)",
    ],
)
def test_markdown_never_emits_active_or_remote_content(source):
    html = render_markdown(source)
    assert "<script" not in html
    assert "<img" not in html
    assert 'href="javascript:' not in html


def test_markdown_links_carry_rel():
    assert 'rel="noopener noreferrer"' in render_markdown("[x](https://example.org)")


def test_note_is_private_per_account(facility, staff_user, lead_user):
    assert _save(facility, staff_user, "geheim", 0) == 1
    assert load_note(facility, staff_user)[:2] == ("geheim", 1)
    assert load_note(facility, lead_user)[:2] == ("", 0)


def test_retention_is_scoped_to_facility_and_respects_deadline(facility, other_facility, staff_user, lead_user):
    period, _ = Settings.objects.update_or_create(facility=facility, defaults={"retention_personal_notes_days": 30})
    now = timezone.now()
    cutoff = now - timedelta(days=30)
    oldest = PersonalNote.objects.create(facility=facility, owner=staff_user, body={})
    boundary = PersonalNote.objects.create(facility=facility, owner=lead_user, body={})
    other = PersonalNote.objects.create(facility=other_facility, owner=staff_user, body={})
    PersonalNote.objects.filter(pk__in=[oldest.pk, other.pk]).update(updated_at=cutoff - timedelta(seconds=1))
    PersonalNote.objects.filter(pk=boundary.pk).update(updated_at=cutoff)

    assert enforcement.enforce_personal_notes(facility, period, now, dry_run=True) == {"count": 1}
    assert PersonalNote.objects.count() == 3
    assert enforcement.enforce_personal_notes(facility, period, now, dry_run=False) == {"count": 1}
    assert set(PersonalNote.objects.values_list("pk", flat=True)) == {boundary.pk, other.pk}
    entry = AuditLog.objects.get(target_type="PersonalNote", action=AuditLog.Action.DELETE)
    assert entry.detail["count"] == 1
    assert entry.detail["retention_days"] == 30
    assert entry.target_id == ""


def test_retention_deadline_can_be_longer_than_representable_date_range(facility, staff_user):
    period, _ = Settings.objects.update_or_create(
        facility=facility, defaults={"retention_personal_notes_days": 1_000_000_000}
    )
    note = PersonalNote.objects.create(facility=facility, owner=staff_user, body={})

    assert enforcement.enforce_personal_notes(facility, period, timezone.now(), dry_run=False) == {"count": 0}
    assert PersonalNote.objects.filter(pk=note.pk).exists()


def test_note_is_stored_encrypted_and_never_in_repr(facility, staff_user):
    _save(facility, staff_user, "Klartext-Marker", 0)
    note = PersonalNote.objects.get()
    assert note.body["__encrypted__"] is True
    assert "Klartext-Marker" not in json.dumps(note.body)
    assert "Klartext-Marker" not in str(note)
    assert "Klartext-Marker" not in repr(note)


def test_stale_revision_does_not_overwrite(facility, staff_user):
    _save(facility, staff_user, "eins", 0)
    assert _save(facility, staff_user, "zwei", 1) == 2
    with pytest.raises(NoteConflictError):
        _save(facility, staff_user, "alt", 1)
    assert load_note(facility, staff_user)[:2] == ("zwei", 2)


def test_creating_over_an_existing_note_is_a_conflict(facility, staff_user):
    _save(facility, staff_user, "eins", 0)
    with pytest.raises(NoteConflictError):
        _save(facility, staff_user, "zwei", 0)
    assert load_note(facility, staff_user)[:2] == ("eins", 1)


def test_saving_against_a_deleted_note_is_a_conflict(facility, staff_user):
    with pytest.raises(NoteConflictError):
        _save(facility, staff_user, "x", 3)
    assert not PersonalNote.objects.exists()


@pytest.mark.parametrize("text", ["", "  \r\n\t "])
def test_blank_text_deletes_the_row(facility, staff_user, text):
    _save(facility, staff_user, "x", 0)
    assert _save(facility, staff_user, text, 1) == 0
    assert not PersonalNote.objects.exists()


def test_blank_text_without_a_note_stores_nothing(facility, staff_user):
    assert _save(facility, staff_user, "", 0) == 0
    assert not PersonalNote.objects.exists()


def test_length_limit_counts_normalised_text(facility, staff_user):
    assert _save(facility, staff_user, "a\r\n" * (MAX_NOTE_LENGTH // 2), 0) == 1
    with pytest.raises(ValidationError):
        _save(facility, staff_user, "a" * (MAX_NOTE_LENGTH + 1), 1)
    assert load_note(facility, staff_user)[1] == 1


def test_crlf_is_normalised(facility, staff_user):
    _save(facility, staff_user, "a\r\nb\rc", 0)
    assert load_note(facility, staff_user)[0] == "a\nb\nc"


def test_foreign_facility_is_refused(facility, other_facility, staff_user):
    with pytest.raises(PermissionDenied):
        _save(other_facility, staff_user, "A", 0)
    with pytest.raises(PermissionDenied):
        load_note(other_facility, staff_user)
    assert not PersonalNote.objects.exists()


def test_unreadable_ciphertext_is_never_overwritten(facility, staff_user):
    _save(facility, staff_user, "x", 0)
    PersonalNote.objects.update(body={"__encrypted__": True, "value": "kaputt"})
    with pytest.raises(NoteUnreadableError):
        load_note(facility, staff_user)
    with pytest.raises(NoteUnreadableError):
        _save(facility, staff_user, "neu", 1)
    assert PersonalNote.objects.get().body["value"] == "kaputt"


def test_unreadable_note_can_still_be_discarded(facility, staff_user):
    _save(facility, staff_user, "x", 0)
    PersonalNote.objects.update(body={"__encrypted__": True, "value": "kaputt"})
    with pytest.raises(NoteConflictError):
        _save(facility, staff_user, "", 7)
    assert _save(facility, staff_user, "", 1) == 0
    assert not PersonalNote.objects.exists()


def test_losing_the_first_save_race_is_a_conflict(facility, staff_user, monkeypatch):
    _save(facility, staff_user, "erster", 0)
    # Die Naht des Erstanlage-Rennens: die Zeile des anderen Fensters ist noch nicht sichtbar.
    monkeypatch.setattr(personal_notes, "_locked_note", lambda facility, user: None)
    with pytest.raises(NoteConflictError):
        _save(facility, staff_user, "zweiter", 0)
    monkeypatch.undo()
    assert load_note(facility, staff_user)[:2] == ("erster", 1)


def test_other_integrity_errors_are_not_reported_as_conflict(facility, staff_user, monkeypatch):
    def broken_create(**kwargs):
        raise IntegrityError("some_other_constraint")

    monkeypatch.setattr(PersonalNote.objects, "create", broken_create)
    with pytest.raises(IntegrityError):
        _save(facility, staff_user, "x", 0)


def test_assistant_can_neither_read_nor_write(facility, assistant_user):
    with pytest.raises(PermissionDenied):
        _save(facility, assistant_user, "x", 0)
    with pytest.raises(PermissionDenied):
        load_note(facility, assistant_user)


def test_table_has_forced_rls_and_cascades_with_owner(facility, staff_user):
    _save(facility, staff_user, "x", 0)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = %s", ["core_personalnote"]
        )
        assert cursor.fetchone() == (True, True)
        cursor.execute("SELECT qual FROM pg_policies WHERE tablename = %s", ["core_personalnote"])
        policy = cursor.fetchone()[0]
        assert "app.current_facility_id" in policy
        assert "app.is_super_admin" in policy
    staff_user.delete()
    assert not PersonalNote.objects.exists()


def test_stale_form_does_not_overwrite_a_recreated_note(facility, staff_user):
    save_note(facility, staff_user, "alt", revision=0)
    tab_a = load_note(facility, staff_user)  # Tab A oeffnet das Formular: Revision 1 des ersten Datensatzes
    save_note(facility, staff_user, "", revision=1, note_id=tab_a[2])  # Tab B leert ...
    save_note(facility, staff_user, "ganz neu", revision=0)  # ... und legt neu an: wieder Revision 1
    with pytest.raises(NoteConflictError):
        save_note(facility, staff_user, "aus Tab A", revision=tab_a[1], note_id=tab_a[2])
    assert load_note(facility, staff_user)[0] == "ganz neu"
