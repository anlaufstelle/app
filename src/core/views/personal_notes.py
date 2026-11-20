"""Privater Notizblock — Seite ``/notizen/`` (Refs #2935)."""

from uuid import UUID

from django.core.exceptions import ValidationError
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils.cache import add_never_cache_headers
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views import View
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from core.constants import RATELIMIT_MUTATION
from core.services.personal_notes import (
    MAX_NOTE_LENGTH,
    NoteConflictError,
    NoteUnreadableError,
    load_note,
    render_markdown,
    save_note,
)
from core.utils.ratelimit import ratelimit
from core.views.mixins import StaffRequiredMixin
from core.views.utils import object_back_link


class PersonalNoteView(StaffRequiredMixin, View):
    """Ansehen, Bearbeiten und Speichern des eigenen Blocks.

    Rolle und Einrichtungsgrenze prueft der Dienst ein zweites Mal
    (``PermissionDenied`` → 403), damit kein zweiter Aufrufer am Guard
    vorbeikommt. Der Notiztext geht nie in Logs, Meldungen oder Audit.
    """

    template_name = "core/personal_notes/note.html"

    @sensitive_variables("context")
    def _render(self, request, *, status=200, **context):
        context["max_length"] = MAX_NOTE_LENGTH
        context["back_link"] = object_back_link("core:account_profile", _("Profil"))
        response = render(request, self.template_name, context, status=status)
        add_never_cache_headers(response)
        return response

    def _unreadable(self, request, exc, status):
        revision, note_id = exc.args
        return self._render(request, status=status, mode="unreadable", revision=revision, note_id=note_id)

    @sensitive_variables("text")
    def get(self, request):
        try:
            text, revision, note_id = load_note(request.current_facility, request.user)
        except NoteUnreadableError as exc:
            return self._unreadable(request, exc, 200)
        if revision and "edit" not in request.GET:
            return self._render(request, mode="view", html=render_markdown(text))
        return self._render(request, mode="edit", text=text, revision=revision, note_id=note_id)

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    @method_decorator(sensitive_post_parameters("text"))
    @sensitive_variables("text", "stored")
    def post(self, request):
        text = request.POST.get("text", "")
        raw = request.POST.get("revision", "")
        raw_id = request.POST.get("note", "")
        # Kann die eigene Oberflaeche nicht erzeugen; nie stillschweigend als "kein Stand" lesen.
        if not (raw.isascii() and raw.isdigit() and len(raw) <= 9):
            return HttpResponseBadRequest()
        try:
            note_id = UUID(raw_id) if raw_id else None
        except ValueError:
            return HttpResponseBadRequest()
        revision = int(raw)
        try:
            save_note(request.current_facility, request.user, text, revision=revision, note_id=note_id)
            return self._saved()
        except NoteConflictError as exc:
            error = exc.message
        except ValidationError as exc:
            return self._render(
                request, status=400, mode="edit", text=text, revision=revision, note_id=note_id, error=exc.message
            )
        except NoteUnreadableError as exc:
            return self._unreadable(request, exc, 409)
        try:
            stored, current, current_id = load_note(request.current_facility, request.user)
        except NoteUnreadableError as exc:
            return self._unreadable(request, exc, 409)
        return self._render(
            request,
            status=409,
            mode="edit",
            text=text,
            revision=current,
            note_id=current_id,
            stored=stored,
            conflict=True,
            error=error,
        )

    @staticmethod
    def _saved():
        response = redirect("core:personal_note")
        response.status_code = 303
        return response
