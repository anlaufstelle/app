"""Privater Notizblock — Seite ``/notizen/`` (Refs #2935)."""

from django.core.exceptions import ValidationError
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils.decorators import method_decorator
from django.views import View
from django_ratelimit.decorators import ratelimit

from core.constants import RATELIMIT_MUTATION
from core.services.personal_notes import (
    MAX_NOTE_LENGTH,
    NoteConflictError,
    NoteUnreadableError,
    load_note,
    render_markdown,
    save_note,
)
from core.views.mixins import StaffRequiredMixin


class PersonalNoteView(StaffRequiredMixin, View):
    """Ansehen, Bearbeiten und Speichern des eigenen Blocks.

    Rolle und Einrichtungsgrenze prueft der Dienst ein zweites Mal
    (``PermissionDenied`` → 403), damit kein zweiter Aufrufer am Guard
    vorbeikommt. Der Notiztext geht nie in Logs, Meldungen oder Audit.
    """

    template_name = "core/personal_notes/note.html"

    def _render(self, request, *, status=200, **context):
        return render(request, self.template_name, {"max_length": MAX_NOTE_LENGTH, **context}, status=status)

    def get(self, request):
        try:
            text, revision = load_note(request.current_facility, request.user)
        except NoteUnreadableError as exc:
            return self._render(request, mode="unreadable", revision=exc.args[0])
        if revision and "edit" not in request.GET:
            return self._render(request, mode="view", html=render_markdown(text))
        return self._render(request, mode="edit", text=text, revision=revision)

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request):
        text = request.POST.get("text", "")
        raw = request.POST.get("revision", "")
        # Kann die eigene Oberflaeche nicht erzeugen; nie stillschweigend als 0 lesen.
        if not (raw.isascii() and raw.isdigit() and len(raw) <= 9):
            return HttpResponseBadRequest()
        revision = int(raw)
        try:
            save_note(request.current_facility, request.user, text, revision=revision)
            return self._saved()
        except NoteConflictError as exc:
            error = exc.message
        except ValidationError as exc:
            return self._render(request, status=400, mode="edit", text=text, revision=revision, error=exc.message)
        except NoteUnreadableError as exc:
            return self._render(request, status=409, mode="unreadable", revision=exc.args[0])
        try:
            stored, current = load_note(request.current_facility, request.user)
        except NoteUnreadableError as exc:
            return self._render(request, status=409, mode="unreadable", revision=exc.args[0])
        return self._render(
            request, status=409, mode="edit", text=text, revision=current, stored=stored, conflict=True, error=error
        )

    @staticmethod
    def _saved():
        response = redirect("core:personal_note")
        response.status_code = 303
        return response
