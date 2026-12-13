"""Display of a task's optional due time next to the due date (Refs #3179).

German shows ``09:05 Uhr``, English ``09:05`` — the application's time-of-day
format in both languages. A task without a time renders exactly as before.
"""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from unittest import mock

import pytest
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import translation

from core.models import WorkItem
from core.utils.dates import describe_due_date, format_due_time

AFTERNOON = datetime(2026, 12, 10, 15, 0, tzinfo=UTC)
TODAY = date(2026, 12, 10)
PK = uuid.UUID("00000000-0000-0000-0000-000000000001")

# Rendered before the due time existed (base 8c56e7e10), for a task due today.
CARD_WITHOUT_TIME = {
    "de": '\n\n    <span class="inline-flex items-center px-2 py-0.5 rounded-full text-[12px] font-semibold'
    ' text-red-600" title="Zu erledigen bis"><span class="text-ink-muted font-normal mr-1">'
    "Fällig:</span>Heute</span>\n\n",
    "en": '\n\n    <span class="inline-flex items-center px-2 py-0.5 rounded-full text-[12px] font-semibold'
    ' text-red-600" title="Due by"><span class="text-ink-muted font-normal mr-1">Due:</span>Today</span>\n\n',
}
# The Hold markup adds two indented lines to the unheld row before due time is rendered.
COMPACT_ROW_WITHOUT_TIME = (
    '\n\n\n\n<a href="/workitems/00000000-0000-0000-0000-000000000001/"\n'
    '   class="block bg-surface border border-subtle rounded-[10px] px-3 py-2.5 hover:shadow-xs transition-shadow"\n'
    '   id="workitem-00000000-0000-0000-0000-000000000001">\n'
    '    <div class="text-[12px] font-semibold text-ink leading-snug mb-1">T</div>\n'
    '    <div class="flex flex-wrap items-center gap-1">\n'
    "        \n        \n"
    '        <span class="inline-flex items-center px-1.5 py-px rounded-full text-[12px] leading-tight font-semibold'
    ' text-red-600">{today}</span>\n'
    "        \n        \n        \n        \n        \n"
    '        <span class="inline-flex items-center px-1.5 py-px rounded-full text-[12px] leading-tight font-semibold'
    ' bg-canvas border border-subtle text-ink-muted">{task}</span>\n'
    "        \n        \n"
    "    </div>\n</a>\n\n"
)


@pytest.fixture
def afternoon():
    with mock.patch("django.utils.timezone.now", return_value=AFTERNOON):
        yield


def _unsaved(due_time=None):
    return WorkItem(
        pk=PK, title="T", status="open", priority="normal", item_type="task", due_date=TODAY, due_time=due_time
    )


@pytest.mark.parametrize(("language", "expected"), [("de", "09:05 Uhr"), ("en", "09:05"), ("de", "00:00 Uhr")])
def test_time_follows_the_language(language, expected):
    value = time(0, 0) if expected.startswith("00") else time(9, 5)
    with translation.override(language):
        assert format_due_time(value) == expected


def test_no_time_has_no_text():
    assert format_due_time(None) == ""
    presentation = describe_due_date(TODAY, today=TODAY)
    assert presentation.time_text == ""


def test_presentation_carries_the_time_next_to_the_day():
    with translation.override("de"):
        presentation = describe_due_date(TODAY, due_time=time(15, 14), today=TODAY)
    assert (presentation.text, presentation.time_text) == ("Heute", "15:14 Uhr")


@pytest.mark.parametrize("language", ["de", "en"])
def test_list_column_without_time_is_unchanged(language, afternoon):
    with translation.override(language):
        html = render_to_string(
            "core/workitems/partials/_card_column.html", {"column": {"base": "due_date"}, "wi": _unsaved()}
        )
    assert html == CARD_WITHOUT_TIME[language]


@pytest.mark.parametrize(("language", "today", "task"), [("de", "Heute", "Aufgabe"), ("en", "Today", "Task")])
def test_compact_row_without_time_is_unchanged(language, today, task, afternoon):
    with translation.override(language):
        html = render_to_string("components/_workitem_row.html", {"compact": True, "wi": _unsaved()})
    assert html == COMPACT_ROW_WITHOUT_TIME.format(today=today, task=task)


@pytest.mark.parametrize(("language", "text"), [("de", "Heute · 09:05 Uhr"), ("en", "Today · 09:05")])
def test_list_column_and_compact_row_show_the_time(language, text, afternoon):
    with translation.override(language):
        card = render_to_string(
            "core/workitems/partials/_card_column.html",
            {"column": {"base": "due_date"}, "wi": _unsaved(time(9, 5))},
        )
        row = render_to_string("components/_workitem_row.html", {"compact": True, "wi": _unsaved(time(9, 5))})
    assert f"</span>{text}</span>" in card
    assert f">{text}</span>" in row


@pytest.mark.django_db
class TestPages:
    def _task(self, facility, user, **kwargs):
        return WorkItem.objects.create(
            facility=facility, created_by=user, assigned_to=user, title="Termin", status="open", **kwargs
        )

    @pytest.mark.parametrize(("language", "text"), [("de", "Heute · 15:14 Uhr"), ("en", "Today · 15:14")])
    def test_inbox_and_detail_show_the_time(self, client, staff_user, facility, afternoon, language, text):
        staff_user.preferred_language = language
        staff_user.save(update_fields=["preferred_language"])
        task = self._task(facility, staff_user, due_date=TODAY, due_time=time(15, 14))
        client.force_login(staff_user)
        inbox = client.get(reverse("core:workitem_inbox")).content.decode()
        detail = client.get(reverse("core:workitem_detail", kwargs={"pk": task.pk})).content.decode()
        assert f"{text}</span>" in inbox
        assert f"{text}</p>" in detail

    def test_detail_without_time_shows_no_time(self, client, staff_user, facility, afternoon):
        task = self._task(facility, staff_user, due_date=TODAY)
        client.force_login(staff_user)
        detail = client.get(reverse("core:workitem_detail", kwargs={"pk": task.pk})).content.decode()
        assert "Heute</p>" in detail
        assert "Heute ·" not in detail

    def test_edit_form_prefills_the_time_in_minutes(self, client, staff_user, facility, afternoon):
        task = self._task(facility, staff_user, due_date=TODAY + timedelta(days=1), due_time=time(7, 30))
        client.force_login(staff_user)
        html = client.get(reverse("core:workitem_update", kwargs={"pk": task.pk})).content.decode()
        assert 'name="due_time" value="07:30"' in html
        assert "Optional. Ohne Uhrzeit gilt die Aufgabe für den ganzen Tag." in html
