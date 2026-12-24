"""Handover notes of a shift that is switched off or deleted meanwhile (Refs #3344).

The shift choice offers active shifts only, but a form can be open while the
shift is deactivated. A new note is refused with a reason and the text stays on
the page; a note that exists already keeps its stored deadline. The check reads
the shifts under the configuration lock, so a change that runs at the same time
is seen before or after it, never halfway.
"""

import re
from datetime import date, datetime, time, timedelta
from html import unescape

import pytest
from django.contrib import messages as message_levels
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, ShiftHandoverNote, TimeFilter
from core.services.case.handover_note import (
    HandoverNoteConflictError,
    Shift,
    build_handover_note_context,
    decrypt_note,
    is_shift_editable,
    save_note,
)
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_config_deletion_race import _answer, _signed_in
from tests.test_time_filter_deletion_with_notes import ROUTES, _prepare

DAY = date(2026, 6, 15)
REASON = "ist nicht mehr aktiv"
TEXT = "Bitte <nachfassen> & anrufen\nzweite Zeile"


def _at(hour, minute=0, *, day=DAY):
    return timezone.make_aware(datetime.combine(day, time(hour, minute)))


def _shift(facility, label="Early", start=time(6), end=time(14), **fields):
    return TimeFilter.objects.create(facility=facility, label=label, start_time=start, end_time=end, **fields)


def _switch_off(window):
    TimeFilter.objects.filter(pk=window.pk).update(is_active=False)


def _rejected_text(html):
    found = re.search(r'<textarea id="handover-note-rejected-text"[^>]*>(.*?)</textarea>', html, re.DOTALL)
    return unescape(found[1]) if found else None


@pytest.fixture
def running(facility):
    """A shift that runs at every time of day but the last minute."""
    return _shift(facility, "Day", time(0), time(23, 59))


def _post(client, window, *, shown=None, headers=None, **data):
    today = timezone.localdate()
    data = {
        "shift_date": today.isoformat(),
        "time_filter": str(window.pk),
        "display_date": (today if shown is None else today - timedelta(days=1)).isoformat(),
        "display_time_filter": str((shown or window).pk),
        "note": TEXT,
        **data,
    }
    return client.post(reverse("core:handover_note"), data, headers=headers or {"HX-Request": "true"})


@pytest.mark.django_db
class TestService:
    def test_new_note_for_a_deactivated_shift_is_refused_with_the_reason(self, facility, staff_user):
        window = _shift(facility)
        _switch_off(window)

        # The caller still holds the shift as it was when the form was opened.
        assert window.is_active
        with pytest.raises(ValidationError, match=REASON) as refused:
            save_note(facility, Shift(DAY, window), staff_user, TEXT, now=_at(8))

        assert "Early" in refused.value.messages[0]
        assert TEXT not in refused.value.messages[0]
        assert not ShiftHandoverNote.objects.exists()
        assert not AuditLog.objects.filter(action=AuditLog.Action.HANDOVER_NOTE_CREATED).exists()

    def test_another_active_shift_does_not_help(self, facility, staff_user):
        window = _shift(facility)
        _shift(facility, "Late", time(14), time(22))
        _switch_off(window)

        with pytest.raises(ValidationError, match=REASON):
            save_note(facility, Shift(DAY, window), staff_user, TEXT, now=_at(8))

    def test_new_note_for_a_deleted_shift_is_refused_with_the_reason(self, facility, staff_user):
        window = _shift(facility)
        TimeFilter.objects.filter(pk=window.pk).delete()

        with pytest.raises(ValidationError, match=REASON):
            save_note(facility, Shift(DAY, window), staff_user, TEXT, now=_at(8))

    def test_new_note_keeps_the_times_the_shift_has_now(self, facility, staff_user):
        window = _shift(facility)
        TimeFilter.objects.filter(pk=window.pk).update(end_time=time(12))

        note = save_note(facility, Shift(DAY, window), staff_user, TEXT, now=_at(8))

        assert timezone.localtime(note.window_end) == _at(12)

    def test_existing_note_stays_editable_until_its_stored_deadline(self, facility, staff_user, lead_user):
        window = _shift(facility)
        _shift(facility, "Late", time(14), time(22))
        shift = Shift(DAY, window)
        note = save_note(facility, shift, staff_user, "First", now=_at(8))
        assert timezone.localtime(note.editable_until) == _at(22)
        _switch_off(window)

        last_moment = _at(22) - timedelta(microseconds=1)
        assert is_shift_editable(facility, shift, now=last_moment)
        save_note(facility, shift, lead_user, "Second", now=last_moment)
        note.refresh_from_db()
        assert decrypt_note(note) == "Second"
        assert timezone.localtime(note.editable_until) == _at(22)

        assert not is_shift_editable(facility, shift, now=_at(22))
        with pytest.raises(ValidationError, match="abgeschlossen"):
            save_note(facility, shift, lead_user, "Third", now=_at(22))
        note.refresh_from_db()
        assert decrypt_note(note) == "Second"

    def test_existing_note_can_be_removed_but_not_written_again(self, facility, staff_user):
        window = _shift(facility)
        shift = Shift(DAY, window)
        save_note(facility, shift, staff_user, "First", now=_at(8))
        _switch_off(window)

        assert save_note(facility, shift, staff_user, "", now=_at(9)) is None
        with pytest.raises(ValidationError, match=REASON):
            save_note(facility, shift, staff_user, "Again", now=_at(9))

    def test_no_form_is_offered_for_a_deactivated_shift_without_a_note(self, facility, staff_user):
        window = _shift(facility)
        shift = Shift(DAY, window)
        assert is_shift_editable(facility, shift, now=_at(8))
        _switch_off(window)

        assert not is_shift_editable(facility, shift, now=_at(8))
        context = build_handover_note_context(facility, staff_user, shift, now=_at(8))
        assert [(block.shift, block.editable) for block in context["blocks"]][0] == (shift, False)


@pytest.mark.django_db
class TestPage:
    def test_reason_and_text_stay_on_the_page(self, client, facility, staff_user, running):
        previous = _shift(facility, "Previous", time(0), time(23, 58))
        client.force_login(staff_user)
        _switch_off(running)

        response = _post(client, running, shown=previous)

        # 200, so that the page swaps the answer in (see ``HandoverNoteUpdateView._render``).
        assert response.status_code == 200
        html = response.content.decode()
        assert REASON in html
        assert _rejected_text(html) == TEXT
        assert "Übergabenotiz gespeichert." not in html
        assert not ShiftHandoverNote.objects.exists()

    def test_text_stays_without_javascript(self, client, facility, staff_user, running):
        client.force_login(staff_user)
        _switch_off(running)

        response = _post(client, running, headers={"Accept": "text/html"})

        assert _rejected_text(response.content.decode()) == TEXT
        assert response.context["handover_return_url"]

    def test_text_stays_when_the_shift_was_deleted(self, client, facility, staff_user, running):
        client.force_login(staff_user)
        TimeFilter.objects.filter(pk=running.pk).delete()

        response = _post(client, running)

        assert response.status_code == 400
        assert _rejected_text(response.content.decode()) == TEXT

    @pytest.mark.parametrize("note", ["", "  \n "])
    def test_no_empty_field_for_an_empty_input(self, client, staff_user, running, note):
        client.force_login(staff_user)
        _switch_off(running)

        html = _post(client, running, note=note).content.decode()

        assert REASON in html
        assert _rejected_text(html) is None

    def test_saved_note_shows_no_rejected_text(self, client, staff_user, running):
        client.force_login(staff_user)

        html = _post(client, running).content.decode()

        assert "Übergabenotiz gespeichert." in html
        assert _rejected_text(html) is None

    def test_existing_note_of_a_deactivated_shift_is_saved(self, client, facility, staff_user, running):
        shift = Shift(timezone.localdate(), running)
        save_note(facility, shift, staff_user, "First")
        client.force_login(staff_user)
        _switch_off(running)

        html = _post(client, running, note="Second").content.decode()

        assert "Übergabenotiz gespeichert." in html
        assert decrypt_note(ShiftHandoverNote.objects.get()) == "Second"

    @pytest.mark.parametrize("on_page", [True, False], ids=["shift on the page", "shift gone from the page"])
    def test_text_of_a_conflict_is_shown_once(self, client, facility, staff_user, running, on_page):
        """The comparison carries the text, also when the page no longer shows a block of its shift (Refs #3355)."""
        previous = _shift(facility, "Previous", time(0), time(23, 58))
        shift = Shift(timezone.localdate(), running)
        save_note(facility, shift, staff_user, "Stored")
        with pytest.raises(HandoverNoteConflictError):
            save_note(facility, shift, staff_user, TEXT, base_revision="outdated")
        client.force_login(staff_user)
        _switch_off(running)

        response = _post(client, running, shown=None if on_page else previous, base_revision="outdated")

        html = response.content.decode()
        assert "handover-note-conflict-overwrite" in html
        assert unescape(html).count(TEXT) == 1
        assert _rejected_text(html) is None


def _deactivate_in_the_configuration(admin_user, window):
    path = reverse("core:config_time_filter_toggle", args=[window.pk])
    return path, {"active": "0"}


def _deactivate_in_the_admin(admin_user, window):
    path = reverse("admin:core_timefilter_change", args=[window.pk])
    data = {
        "facility": str(window.facility_id),
        "label": window.label,
        "start_time": window.start_time.isoformat(),
        "end_time": window.end_time.isoformat(),
        "sort_order": window.sort_order,
    }
    return path, data


def _writes_the_shift(sql, params):
    return sql.startswith(('UPDATE "core_timefilter"', 'DELETE FROM "core_timefilter"'))


def _wrote_the_note(sql, params):
    return sql.startswith('INSERT INTO "core_shifthandovernote"')


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
class TestAtTheSameTime:
    @pytest.mark.parametrize("change", [_deactivate_in_the_configuration, _deactivate_in_the_admin])
    def test_note_waits_for_a_running_deactivation_and_is_refused(self, facility, admin_user, staff_user, change):
        window = _shift(facility)
        browser = _signed_in(admin_user)
        path, data = change(admin_user, window)

        results = run_sessions(
            Session("change", lambda: browser.post(path, data).status_code, park_after=_writes_the_shift),
            Session("note", lambda: save_note(facility, Shift(DAY, window), staff_user, TEXT, now=_at(8)) and "saved"),
        )

        assert results["change"] == 302
        assert REASON in results["note"]
        window.refresh_from_db()
        assert not window.is_active
        assert not ShiftHandoverNote.objects.exists()

    @pytest.mark.parametrize("change", [_deactivate_in_the_configuration, _deactivate_in_the_admin])
    def test_deactivation_waits_for_a_note_that_is_being_saved(self, facility, admin_user, staff_user, change):
        window = _shift(facility)
        browser = _signed_in(admin_user)
        path, data = change(admin_user, window)

        results = run_sessions(
            Session(
                "note",
                lambda: save_note(facility, Shift(DAY, window), staff_user, TEXT, now=_at(8)) and "saved",
                park_after=_wrote_the_note,
            ),
            Session("change", lambda: browser.post(path, data).status_code),
        )

        assert results == {"note": "saved", "change": 302}
        window.refresh_from_db()
        assert not window.is_active
        assert ShiftHandoverNote.objects.filter(time_filter=window).count() == 1

    @pytest.mark.parametrize("route", ROUTES)
    def test_deletion_waits_for_a_note_that_is_being_saved(self, facility, admin_user, staff_user, route):
        """The database checks the reference only at the end of a transaction, so nothing else stops the deletion."""
        window = _shift(facility)
        browser = _signed_in(admin_user)
        path, data = _prepare(browser, route, window)

        results = run_sessions(
            Session(
                "note",
                lambda: save_note(facility, Shift(DAY, window), staff_user, TEXT, now=_at(8)) and "saved",
                park_after=_wrote_the_note,
            ),
            Session("deletion", lambda: _answer(browser.post(path, data))),
        )

        assert results["note"] == "saved"
        status, _location, notices = results["deletion"]
        assert (status, [level for level, _text in notices]) == (302, [message_levels.ERROR])
        assert ShiftHandoverNote.objects.filter(time_filter=window).count() == 1
        assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE).exists()

    @pytest.mark.parametrize("route", ROUTES)
    def test_note_waits_for_a_running_deletion_and_is_refused(self, facility, admin_user, staff_user, route):
        window = _shift(facility)
        browser = _signed_in(admin_user)
        path, data = _prepare(browser, route, window)

        results = run_sessions(
            Session("deletion", lambda: browser.post(path, data).status_code, park_after=_writes_the_shift),
            Session("note", lambda: save_note(facility, Shift(DAY, window), staff_user, TEXT, now=_at(8)) and "saved"),
        )

        assert results["deletion"] == 302
        assert REASON in results["note"]
        assert not TimeFilter.objects.filter(pk=window.pk).exists()
