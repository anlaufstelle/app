"""Order and day-based status of tasks with a due time (Refs #3179).

Within a day all-day tasks come first, then tasks by time, across day
boundaries (maintainer decision 2). Overdue status, due filters, reminders and
dashboard counters stay day-based (maintainer decisions 1 and 3).
"""

import json
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from unittest import mock

import pytest
from django.http import QueryDict
from django.test import RequestFactory
from django.utils import timezone

from core.context_processors import workitem_counts
from core.models import WorkItem
from core.services.case import build_inbox_sections
from core.services.case.workitems import apply_workitem_filters
from core.services.dashboard import build_focus_box
from core.services.dashboard.focus_box import dashboard_my_reminders, dashboard_my_tasks
from core.services.dashboard.main import zeitstrom_workitem_counts
from core.utils.dates import describe_due_date, describe_remind_at

pytestmark = pytest.mark.django_db

# 2026-12-10 16:00 Europe/Berlin (CET, +01:00): a task due today at 09:00 has a
# time that already passed, but the day has not.
AFTERNOON = datetime(2026, 12, 10, 15, 0, tzinfo=UTC)
TODAY = date(2026, 12, 10)


def _task(facility, user, **kwargs):
    kwargs.setdefault("title", "Aufgabe")
    kwargs.setdefault("status", WorkItem.Status.OPEN)
    return WorkItem.objects.create(facility=facility, created_by=user, **kwargs)


@pytest.fixture
def afternoon():
    with mock.patch("django.utils.timezone.now", return_value=AFTERNOON):
        assert timezone.localdate() == TODAY
        yield


class TestOrder:
    def _create_order_set(self, facility, user):
        data_path = Path(__file__).parent / "data" / "workitem_due_order.json"
        order_data = json.loads(data_path.read_text(encoding="utf-8"))
        today = timezone.localdate()
        for spec in order_data["tasks"]:
            _task(
                facility,
                user,
                title=spec["title"],
                assigned_to=user,
                priority=spec["priority"],
                due_date=None if spec["day"] is None else today + timedelta(days=spec["day"]),
                due_time=None if spec["time"] is None else time.fromisoformat(spec["time"]),
            )
        return order_data["expected"]

    def test_inbox_lists_all_day_tasks_first_then_by_time_across_days(self, facility, staff_user):
        expected = self._create_order_set(facility, staff_user)
        sections = build_inbox_sections(facility, staff_user, QueryDict("assigned_to=all"))
        assert [task.title for task in sections["open_items"]] == expected

    def test_dashboard_tasks_use_the_same_order(self, facility, staff_user):
        expected = self._create_order_set(facility, staff_user)
        assert [task.title for task in dashboard_my_tasks(facility, staff_user)] == expected[:3]

    def test_focus_box_uses_the_same_order_within_its_groups(self, facility, staff_user):
        self._create_order_set(facility, staff_user)
        box = build_focus_box(facility, limit=20)
        assert {group["key"]: [task.title for task in group["items"]] for group in box["groups"]} == {
            "overdue": ["overdue-none", "overdue-14:00"],
            "today": ["today-none", "today-07:45", "today-09:00", "today-09:01", "today-10:00-urgent"],
            "priority": ["tomorrow-07:00-urgent", "no-due-urgent"],
        }

    def test_reminders_break_ties_by_due_date_then_time(self, facility, staff_user):
        today = timezone.localdate()
        for title, due_time in (("later", time(11, 0)), ("all-day", None), ("earlier", time(8, 0))):
            _task(
                facility,
                staff_user,
                title=title,
                assigned_to=staff_user,
                remind_at=today,
                due_date=today + timedelta(days=1),
                due_time=due_time,
            )
        assert [task.title for task in dashboard_my_reminders(facility, staff_user)] == ["all-day", "earlier", "later"]


class TestDayBasedStatus:
    """A task due today whose time has passed is not overdue (maintainer decision 1)."""

    def _today_with_past_time(self, facility, user):
        return _task(facility, user, title="heute 9 Uhr", assigned_to=user, due_date=TODAY, due_time=time(9, 0))

    def test_presentation_is_not_overdue(self, facility, staff_user, afternoon):
        task = self._today_with_past_time(facility, staff_user)
        presentation = describe_due_date(task.due_date, due_time=task.due_time)
        assert presentation.is_overdue is False
        assert presentation.text == "Heute"
        yesterday = describe_due_date(TODAY - timedelta(days=1), due_time=time(23, 59))
        assert yesterday.is_overdue is True

    def test_due_filters_stay_day_based(self, facility, staff_user, afternoon):
        task = self._today_with_past_time(facility, staff_user)
        past = _task(facility, staff_user, title="gestern", due_date=TODAY - timedelta(days=1), due_time=time(23, 59))
        qs = WorkItem.objects.filter(facility=facility)
        assert list(apply_workitem_filters(qs, due="overdue")) == [past]
        assert list(apply_workitem_filters(qs, due="today")) == [task]

    def test_reminder_stays_day_based(self, facility, staff_user, afternoon):
        task = self._today_with_past_time(facility, staff_user)
        task.remind_at = TODAY
        task.save(update_fields=["remind_at"])
        assert describe_remind_at(task.remind_at).text == "Heute fällig"
        assert list(dashboard_my_reminders(facility, staff_user)) == [task]

    def test_dashboard_and_navigation_do_not_count_it_as_overdue(self, facility, staff_user, afternoon):
        self._today_with_past_time(facility, staff_user)
        assert zeitstrom_workitem_counts(staff_user, facility)["my_overdue"] == 0
        request = RequestFactory().get("/")
        request.user = staff_user
        request.current_facility = facility
        assert workitem_counts(request)["overdue_workitems_count"] == 0
        _task(facility, staff_user, assigned_to=staff_user, due_date=TODAY - timedelta(days=1), due_time=time(23, 59))
        assert zeitstrom_workitem_counts(staff_user, facility)["my_overdue"] == 1
        assert workitem_counts(request)["overdue_workitems_count"] == 1

    def test_focus_box_groups_it_as_due_today(self, facility, staff_user, afternoon):
        self._today_with_past_time(facility, staff_user)
        assert [group["key"] for group in build_focus_box(facility)["groups"]] == ["today"]
