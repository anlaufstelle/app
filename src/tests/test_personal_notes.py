"""Privater Notizblock — Rendering und Service (Refs #2935)."""

import json

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection

from core.models import PersonalNote
from core.services import personal_notes
from core.services.personal_notes import (
    MAX_NOTE_LENGTH,
    NoteConflictError,
    NoteUnreadableError,
    load_note,
    render_markdown,
    save_note,
)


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
    assert save_note(facility, staff_user, "geheim", revision=0) == 1
    assert load_note(facility, staff_user) == ("geheim", 1)
    assert load_note(facility, lead_user) == ("", 0)


def test_note_is_stored_encrypted_and_never_in_repr(facility, staff_user):
    save_note(facility, staff_user, "Klartext-Marker", revision=0)
    note = PersonalNote.objects.get()
    assert note.body["__encrypted__"] is True
    assert "Klartext-Marker" not in json.dumps(note.body)
    assert "Klartext-Marker" not in str(note)
    assert "Klartext-Marker" not in repr(note)


def test_stale_revision_does_not_overwrite(facility, staff_user):
    save_note(facility, staff_user, "eins", revision=0)
    assert save_note(facility, staff_user, "zwei", revision=1) == 2
    with pytest.raises(NoteConflictError):
        save_note(facility, staff_user, "alt", revision=1)
    assert load_note(facility, staff_user) == ("zwei", 2)


def test_creating_over_an_existing_note_is_a_conflict(facility, staff_user):
    save_note(facility, staff_user, "eins", revision=0)
    with pytest.raises(NoteConflictError):
        save_note(facility, staff_user, "zwei", revision=0)
    assert load_note(facility, staff_user) == ("eins", 1)


def test_saving_against_a_deleted_note_is_a_conflict(facility, staff_user):
    with pytest.raises(NoteConflictError):
        save_note(facility, staff_user, "x", revision=3)
    assert not PersonalNote.objects.exists()


@pytest.mark.parametrize("text", ["", "  \r\n\t "])
def test_blank_text_deletes_the_row(facility, staff_user, text):
    save_note(facility, staff_user, "x", revision=0)
    assert save_note(facility, staff_user, text, revision=1) == 0
    assert not PersonalNote.objects.exists()


def test_blank_text_without_a_note_stores_nothing(facility, staff_user):
    assert save_note(facility, staff_user, "", revision=0) == 0
    assert not PersonalNote.objects.exists()


def test_length_limit_counts_normalised_text(facility, staff_user):
    assert save_note(facility, staff_user, "a\r\n" * (MAX_NOTE_LENGTH // 2), revision=0) == 1
    with pytest.raises(ValidationError):
        save_note(facility, staff_user, "a" * (MAX_NOTE_LENGTH + 1), revision=1)
    assert load_note(facility, staff_user)[1] == 1


def test_crlf_is_normalised(facility, staff_user):
    save_note(facility, staff_user, "a\r\nb\rc", revision=0)
    assert load_note(facility, staff_user)[0] == "a\nb\nc"


def test_foreign_facility_is_refused(facility, other_facility, staff_user):
    with pytest.raises(PermissionDenied):
        save_note(other_facility, staff_user, "A", revision=0)
    with pytest.raises(PermissionDenied):
        load_note(other_facility, staff_user)
    assert not PersonalNote.objects.exists()


def test_unreadable_ciphertext_is_never_overwritten(facility, staff_user):
    save_note(facility, staff_user, "x", revision=0)
    PersonalNote.objects.update(body={"__encrypted__": True, "value": "kaputt"})
    with pytest.raises(NoteUnreadableError):
        load_note(facility, staff_user)
    with pytest.raises(NoteUnreadableError):
        save_note(facility, staff_user, "neu", revision=1)
    assert PersonalNote.objects.get().body["value"] == "kaputt"


def test_unreadable_note_can_still_be_discarded(facility, staff_user):
    save_note(facility, staff_user, "x", revision=0)
    PersonalNote.objects.update(body={"__encrypted__": True, "value": "kaputt"})
    with pytest.raises(NoteConflictError):
        save_note(facility, staff_user, "", revision=7)
    assert save_note(facility, staff_user, "", revision=1) == 0
    assert not PersonalNote.objects.exists()


def test_losing_the_first_save_race_is_a_conflict(facility, staff_user, monkeypatch):
    save_note(facility, staff_user, "erster", revision=0)
    # Die Naht des Erstanlage-Rennens: die Zeile des anderen Fensters ist noch nicht sichtbar.
    monkeypatch.setattr(personal_notes, "_locked_note", lambda facility, user: None)
    with pytest.raises(NoteConflictError):
        save_note(facility, staff_user, "zweiter", revision=0)
    monkeypatch.undo()
    assert load_note(facility, staff_user) == ("erster", 1)


def test_other_integrity_errors_are_not_reported_as_conflict(facility, staff_user, monkeypatch):
    def broken_create(**kwargs):
        raise IntegrityError("some_other_constraint")

    monkeypatch.setattr(PersonalNote.objects, "create", broken_create)
    with pytest.raises(IntegrityError):
        save_note(facility, staff_user, "x", revision=0)


def test_assistant_can_neither_read_nor_write(facility, assistant_user):
    with pytest.raises(PermissionDenied):
        save_note(facility, assistant_user, "x", revision=0)
    with pytest.raises(PermissionDenied):
        load_note(facility, assistant_user)


def test_table_has_forced_rls_and_cascades_with_owner(facility, staff_user):
    save_note(facility, staff_user, "x", revision=0)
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
