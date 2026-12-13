"""Optional time of day next to a task's due date (Refs #3179).

The time is a wall-clock time of the facility without a time zone, like the
due date. It is only allowed together with a due date (database, service and
form), sorts within a day after the all-day tasks, and leaves overdue status,
due filters, reminders and dashboard counters day-based.
"""

from datetime import date, time

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from core.forms.workitems import WorkItemForm
from core.models import AuditLog, WorkItem
from core.services.case import (
    create_workitem,
    duplicate_recurring_workitem,
    update_workitem,
)

pytestmark = pytest.mark.django_db


def _task(facility, user, **kwargs):
    kwargs.setdefault("title", "Aufgabe")
    kwargs.setdefault("status", WorkItem.Status.OPEN)
    return WorkItem.objects.create(facility=facility, created_by=user, **kwargs)


class TestModel:
    def test_existing_and_new_tasks_have_no_time(self, facility, staff_user):
        task = _task(facility, staff_user, due_date=date(2026, 12, 20))
        task.refresh_from_db()
        assert task.due_time is None

    def test_time_is_stored_with_a_due_date(self, facility, staff_user):
        task = _task(facility, staff_user, due_date=date(2026, 12, 20), due_time=time(9, 23))
        task.refresh_from_db()
        assert (task.due_date, task.due_time) == (date(2026, 12, 20), time(9, 23))

    def test_database_refuses_a_time_without_due_date(self, facility, staff_user):
        with pytest.raises(IntegrityError), transaction.atomic():
            _task(facility, staff_user, due_time=time(9, 23))

    def test_database_refuses_removing_the_date_under_a_time(self, facility, staff_user):
        task = _task(facility, staff_user, due_date=date(2026, 12, 20), due_time=time(9, 23))
        with pytest.raises(IntegrityError), transaction.atomic():
            WorkItem.objects.filter(pk=task.pk).update(due_date=None)


class TestService:
    def test_create_stores_date_and_time(self, facility, staff_user):
        task = create_workitem(facility, staff_user, title="Termin", due_date=date(2026, 12, 20), due_time=time(15, 14))
        task.refresh_from_db()
        assert task.due_time == time(15, 14)

    def test_create_without_time_stays_all_day(self, facility, staff_user):
        task = create_workitem(facility, staff_user, title="Termin", due_date=date(2026, 12, 20))
        task.refresh_from_db()
        assert task.due_time is None

    def test_create_refuses_time_without_date_at_the_field(self, facility, staff_user):
        with pytest.raises(ValidationError) as exc:
            create_workitem(facility, staff_user, title="Termin", due_time=time(15, 14))
        assert set(exc.value.message_dict) == {"due_time"}
        assert not WorkItem.objects.filter(title="Termin").exists()

    def test_update_adds_a_time_and_audits_it(self, facility, staff_user):
        task = _task(facility, staff_user, due_date=date(2026, 12, 20))
        update_workitem(task, staff_user, due_date=date(2026, 12, 20), due_time=time(8, 0))
        task.refresh_from_db()
        assert task.due_time == time(8, 0)
        entry = AuditLog.objects.filter(action=AuditLog.Action.WORKITEM_UPDATE, target_id=str(task.pk)).get()
        assert entry.detail["changed_fields"] == ["due_time"]

    def test_update_removes_date_and_time_together(self, facility, staff_user):
        task = _task(facility, staff_user, due_date=date(2026, 12, 20), due_time=time(8, 0))
        update_workitem(task, staff_user, due_date=None, due_time=None)
        task.refresh_from_db()
        assert (task.due_date, task.due_time) == (None, None)

    def test_update_refuses_a_time_on_a_task_without_date(self, facility, staff_user):
        task = _task(facility, staff_user)
        with pytest.raises(ValidationError) as exc:
            update_workitem(task, staff_user, due_time=time(8, 0))
        assert set(exc.value.message_dict) == {"due_time"}
        task.refresh_from_db()
        assert task.due_time is None

    def test_update_refuses_removing_the_date_under_a_stored_time(self, facility, staff_user):
        task = _task(facility, staff_user, due_date=date(2026, 12, 20), due_time=time(8, 0))
        with pytest.raises(ValidationError) as exc:
            update_workitem(task, staff_user, due_date=None)
        assert set(exc.value.message_dict) == {"due_time"}
        task.refresh_from_db()
        assert (task.due_date, task.due_time) == (date(2026, 12, 20), time(8, 0))

    def test_update_of_other_fields_keeps_the_stored_time(self, facility, staff_user):
        task = _task(facility, staff_user, due_date=date(2026, 12, 20), due_time=time(8, 0))
        update_workitem(task, staff_user, title="Neu")
        task.refresh_from_db()
        assert (task.title, task.due_time) == ("Neu", time(8, 0))

    def test_recurring_follow_up_keeps_the_time(self, facility, staff_user):
        task = _task(
            facility,
            staff_user,
            due_date=date(2026, 12, 20),
            due_time=time(15, 14),
            recurrence=WorkItem.Recurrence.WEEKLY,
        )
        follow_up = duplicate_recurring_workitem(task, staff_user)
        assert (follow_up.due_date, follow_up.due_time) == (date(2026, 12, 27), time(15, 14))


class TestForm:
    def _form(self, facility, data, instance=None):
        payload = {"item_type": "task", "title": "Termin", "priority": "normal", **data}
        return WorkItemForm(data=payload, facility=facility, instance=instance)

    def test_time_field_follows_the_due_date(self, facility):
        form = WorkItemForm(facility=facility)
        names = list(form.fields)
        assert names.index("due_time") == names.index("due_date") + 1
        field = form["due_time"]
        assert str(field.label) == "Uhrzeit"
        assert str(field.help_text) == "Optional. Ohne Uhrzeit gilt die Aufgabe für den ganzen Tag."
        assert field.field.required is False
        html = str(field)
        assert 'type="time"' in html
        assert 'step="60"' in html

    def test_time_with_date_is_valid(self, facility):
        today = timezone.localdate()
        form = self._form(facility, {"due_date": today.isoformat(), "due_time": "09:23"})
        assert form.is_valid(), form.errors
        assert form.cleaned_data["due_time"] == time(9, 23)

    def test_time_without_date_is_an_error_at_the_time_field(self, facility):
        form = self._form(facility, {"due_date": "", "due_time": "09:23"})
        assert not form.is_valid()
        assert list(form.errors) == ["due_time"]

    def test_removing_the_date_keeps_the_time_and_reports_it(self, facility, staff_user):
        task = _task(facility, staff_user, due_date=timezone.localdate(), due_time=time(9, 23))
        form = self._form(facility, {"due_date": "", "due_time": "09:23"}, instance=task)
        assert not form.is_valid()
        assert list(form.errors) == ["due_time"]

    def test_minute_resolution(self, facility):
        today = timezone.localdate().isoformat()
        assert self._form(facility, {"due_date": today, "due_time": "23:59"}).is_valid()
        form = self._form(facility, {"due_date": today, "due_time": "23:59:01"})
        assert not form.is_valid()
        assert list(form.errors) == ["due_time"]

    @pytest.mark.parametrize("text", ["9.30 Uhr", "9:30 Uhr", "25:00", "09:60", "halb zehn"])
    def test_free_text_is_refused_at_the_time_field(self, facility, text):
        """Browsers without ``type="time"`` submit whatever was typed."""
        form = self._form(facility, {"due_date": timezone.localdate().isoformat(), "due_time": text})
        assert not form.is_valid()
        assert list(form.errors) == ["due_time"]

    def test_create_view_saves_the_time(self, client, staff_user, facility):
        client.force_login(staff_user)
        today = timezone.localdate()
        response = client.post(
            reverse("core:workitem_create"),
            {
                "item_type": "task",
                "title": "Termin begleiten",
                "priority": "normal",
                "due_date": today.isoformat(),
                "due_time": "15:14",
            },
        )
        assert response.status_code == 302
        task = WorkItem.objects.get(title="Termin begleiten")
        assert (task.due_date, task.due_time) == (today, time(15, 14))

    def test_edit_view_shows_the_error_at_the_time_field(self, client, staff_user, facility):
        client.force_login(staff_user)
        task = _task(facility, staff_user, due_date=timezone.localdate(), due_time=time(9, 0), assigned_to=staff_user)
        response = client.post(
            reverse("core:workitem_update", kwargs={"pk": task.pk}),
            {
                "item_type": "task",
                "title": "Aufgabe",
                "priority": "normal",
                "due_date": "",
                "due_time": "09:00",
                "expected_updated_at": task.updated_at.isoformat(),
            },
        )
        assert response.status_code == 200
        assert list(response.context["form"].errors) == ["due_time"]
        task.refresh_from_db()
        assert task.due_time == time(9, 0)


class TestOmittedTimeField:
    """A request without the field keeps the stored time; an empty field clears it.

    An older offline client replays edits without ``due_time``; its absence
    must never clear a stored time silently.
    """

    def _timed(self, facility, staff_user):
        return _task(
            facility,
            staff_user,
            assigned_to=staff_user,
            due_date=timezone.localdate(),
            due_time=time(15, 14),
        )

    def _post(self, client, task, due_date, *, as_json, extra=None):
        from core.services.case.workitems import workitem_form_state_token

        payload = {
            "item_type": "task",
            "title": "Termin neu",
            "priority": "normal",
            "due_date": due_date,
            "remind_at": "",
            "recurrence": "none",
            "assigned_to": str(task.assigned_to_id),
            "expected_updated_at": task.updated_at.isoformat(),
            **(extra or {}),
        }
        headers = {"HTTP_ACCEPT": "application/json"} if as_json else {}
        if not as_json:
            payload["expected_form_state"] = workitem_form_state_token(task)
        return client.post(reverse("core:workitem_update", kwargs={"pk": task.pk}), payload, **headers)

    @pytest.mark.parametrize("as_json", [False, True], ids=["html", "json-replay"])
    def test_edit_without_the_field_keeps_the_time(self, client, staff_user, facility, as_json):
        task = self._timed(facility, staff_user)
        client.force_login(staff_user)
        response = self._post(client, task, task.due_date.isoformat(), as_json=as_json)
        assert response.status_code == 302
        task.refresh_from_db()
        assert (task.title, task.due_date, task.due_time) == ("Termin neu", timezone.localdate(), time(15, 14))

    @pytest.mark.parametrize("as_json", [False, True], ids=["html", "json-replay"])
    def test_edit_without_the_field_refuses_clearing_the_date(self, client, staff_user, facility, as_json):
        task = self._timed(facility, staff_user)
        before = task.updated_at
        client.force_login(staff_user)
        response = self._post(client, task, "", as_json=as_json)
        if as_json:
            assert response.status_code == 422
            assert list(response.json()["errors"]) == ["due_time"]
        else:
            assert response.status_code == 200
            assert list(response.context["form"].errors) == ["due_time"]
        task.refresh_from_db()
        assert (task.title, task.due_date, task.due_time) == ("Aufgabe", timezone.localdate(), time(15, 14))
        assert task.updated_at == before

    @pytest.mark.parametrize("as_json", [False, True], ids=["html", "json-replay"])
    def test_edit_with_an_empty_field_clears_the_time(self, client, staff_user, facility, as_json):
        task = self._timed(facility, staff_user)
        client.force_login(staff_user)
        response = self._post(client, task, task.due_date.isoformat(), as_json=as_json, extra={"due_time": ""})
        assert response.status_code == 302
        task.refresh_from_db()
        assert (task.title, task.due_date, task.due_time) == ("Termin neu", timezone.localdate(), None)

    def test_create_without_the_field_stays_all_day(self, client, staff_user, facility):
        client.force_login(staff_user)
        response = client.post(
            reverse("core:workitem_create"),
            {
                "item_type": "task",
                "title": "Ohne Feld",
                "priority": "normal",
                "due_date": timezone.localdate().isoformat(),
            },
        )
        assert response.status_code == 302
        assert WorkItem.objects.get(title="Ohne Feld").due_time is None
