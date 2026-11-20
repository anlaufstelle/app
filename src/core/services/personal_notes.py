"""Privater Notizblock je Konto — Rendering und Speicherpfad (Refs #2935)."""

from __future__ import annotations

from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils.safestring import SafeString, mark_safe
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables
from markdown_it import MarkdownIt

from core.models import PersonalNote
from core.services.file_vault import encrypt_field, safe_decrypt

MAX_NOTE_LENGTH = 100_000

_UNREADABLE = object()
_OWNER_CONSTRAINT = "unique_personal_note_owner"


class NoteConflictError(ValidationError):
    """Der gespeicherte Stand ist nicht mehr der, auf dem das Formular beruht."""


class NoteUnreadableError(Exception):
    """Der Chiffretext laesst sich nicht entschluesseln — nie ueberschreiben.

    ``args`` sind Revision und Id des unlesbaren Stands, damit die Seite das
    Verwerfen anbieten kann.
    """


def _link_open(self, tokens, idx, options, env):
    tokens[idx].attrSet("rel", "noopener noreferrer")
    return self.renderToken(tokens, idx, options, env)


# html=False escapt rohes HTML; ohne die image-Regel loest das Ansehen nie
# einen Abruf bei einem fremden Server aus.
_MARKDOWN = MarkdownIt("commonmark", {"html": False}).disable("image")
_MARKDOWN.add_render_rule("link_open", _link_open)


@sensitive_variables("text")
def render_markdown(text: str) -> SafeString:
    """Notiztext als HTML; sicher, weil der Renderer selbst alles Rohe escapt."""
    return mark_safe(_MARKDOWN.render(text))  # noqa: S308


def _assert_owner(facility, user) -> None:
    # Rolle wie die Uebergabenotiz (staff+); die Einrichtungsgrenze zieht der Dienst selbst.
    if not getattr(user, "is_staff_or_above", False) or facility is None or user.facility_id != facility.pk:
        raise PermissionDenied


def _decrypt(note: PersonalNote) -> str:
    text = safe_decrypt(note.body, default=_UNREADABLE)
    if not isinstance(text, str):
        raise NoteUnreadableError(note.revision, note.pk)
    return text


def load_note(facility, user) -> tuple[str, int, UUID | None]:
    """Text, Revision und Id des eigenen Blocks — ``("", 0, None)``, wenn keiner da ist."""
    _assert_owner(facility, user)
    note = PersonalNote.objects.for_facility(facility).filter(owner=user).first()
    if note is None:
        return "", 0, None
    return _decrypt(note), note.revision, note.pk


def _locked_note(facility, user) -> PersonalNote | None:
    """Die eigene Zeile unter Zeilensperre — eine noch fehlende laesst sich nicht sperren."""
    return PersonalNote.objects.for_facility(facility).select_for_update().filter(owner=user).first()


def _is_owner_conflict(exc: IntegrityError) -> bool:
    # Wie ``_ist_schichtkonflikt`` der Uebergabenotiz: nur der eigene UniqueConstraint zaehlt.
    name = getattr(getattr(getattr(exc, "__cause__", None), "diag", None), "constraint_name", None)
    return name == _OWNER_CONSTRAINT if name else _OWNER_CONSTRAINT in str(exc)


@sensitive_variables("text")
def save_note(facility, user, text: str, *, revision: int, note_id: UUID | None = None) -> int:
    """Speichert gegen den Stand (``note_id``, ``revision``); liefert die neue Revision, ``0`` nach dem Leeren.

    Die Id gehoert zum Abgleich wie bei ``save_columns``: ein geleerter und neu
    angelegter Block beginnt wieder bei Revision 1 und waere fuer ein altes
    Formular sonst nicht vom alten Stand zu unterscheiden.
    """
    _assert_owner(facility, user)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if len(text) > MAX_NOTE_LENGTH:
        raise ValidationError(_("Die Notiz ist zu lang (höchstens %(limit)s Zeichen).") % {"limit": MAX_NOTE_LENGTH})
    conflict = NoteConflictError(_("Die Notiz wurde inzwischen an anderer Stelle geändert."))
    blank = not text.strip()
    try:
        with transaction.atomic():
            note = _locked_note(facility, user)
            if note is None:
                if (note_id, revision) != (None, 0):
                    raise conflict
                if blank:
                    return 0
                PersonalNote.objects.create(facility=facility, owner=user, body=encrypt_field(text))
                return 1
            if (note.pk, note.revision) != (note_id, revision):
                raise conflict
            if blank:
                # Auch ein unlesbarer Stand laesst sich verwerfen, sonst bliebe der Block fuer immer gesperrt.
                note.delete()
                return 0
            _decrypt(note)  # ein unlesbarer Stand wird nie blind ersetzt
            note.body = encrypt_field(text)
            note.revision += 1
            note.save(update_fields=["body", "revision", "updated_at"])
            return note.revision
    except IntegrityError as exc:
        # Zwei Erstanlagen gleichzeitig: die zweite verliert am UniqueConstraint.
        if _is_owner_conflict(exc):
            raise conflict from None
        raise
