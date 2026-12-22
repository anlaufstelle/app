"""Tests for recurring WorkItems (Refs #266)."""

from datetime import date, timedelta

import pytest

from core.models import User, WorkItem
from core.retention.legal_holds import ActiveLegalHoldError, create_hold_for_target
from core.services.case import (
    _add_months,
    _next_due_date,
    duplicate_recurring_workitem,
    update_workitem_status,
)
from core.services.case.workitems import assignable_workitem_users
from tests._dynamic_test_data import entity_details, read_details


@pytest.fixture
def recurring_monthly_workitem(facility, client_identified, staff_user):
    return WorkItem.objects.create(
        facility=facility,
        client=client_identified,
        created_by=staff_user,
        assigned_to=staff_user,
        item_type=WorkItem.ItemType.TASK,
        title="Monatliche Statistik",
        **entity_details(facility, "workitem", "Statistik zum Monatsende erstellen"),
        priority=WorkItem.Priority.IMPORTANT,
        status=WorkItem.Status.IN_PROGRESS,
        due_date=date(2026, 4, 30),
        recurrence=WorkItem.Recurrence.MONTHLY,
    )


@pytest.fixture
def recurring_weekly_workitem(facility, staff_user):
    return WorkItem.objects.create(
        facility=facility,
        created_by=staff_user,
        item_type=WorkItem.ItemType.TASK,
        title="Teambesprechung",
        priority=WorkItem.Priority.NORMAL,
        status=WorkItem.Status.IN_PROGRESS,
        due_date=date(2026, 4, 17),
        recurrence=WorkItem.Recurrence.WEEKLY,
    )


@pytest.fixture
def non_recurring_workitem(facility, staff_user):
    return WorkItem.objects.create(
        facility=facility,
        created_by=staff_user,
        item_type=WorkItem.ItemType.TASK,
        title="Einmalige Aufgabe",
        priority=WorkItem.Priority.NORMAL,
        status=WorkItem.Status.IN_PROGRESS,
        due_date=date(2026, 4, 17),
        recurrence=WorkItem.Recurrence.NONE,
    )


@pytest.mark.django_db
class TestWorkItemRecurrence:
    """Behaviour for the recurrence field and auto-duplicate-on-done hook."""

    def test_monthly_recurrence_creates_new_workitem_on_done(self, staff_user, recurring_monthly_workitem):
        update_workitem_status(recurring_monthly_workitem, WorkItem.Status.DONE, staff_user)

        follow_ups = WorkItem.objects.filter(
            title=recurring_monthly_workitem.title,
            status=WorkItem.Status.OPEN,
        )
        assert follow_ups.count() == 1
        follow_up = follow_ups.first()
        # 30.04. + 1 month = 30.05.
        assert follow_up.due_date == date(2026, 5, 30)
        assert follow_up.recurrence == WorkItem.Recurrence.MONTHLY

    def test_none_recurrence_does_not_duplicate(self, staff_user, non_recurring_workitem):
        before = WorkItem.objects.count()
        update_workitem_status(non_recurring_workitem, WorkItem.Status.DONE, staff_user)
        after = WorkItem.objects.count()
        assert after == before, "Non-recurring tasks must not spawn duplicates."

    def test_duplicate_copies_all_relevant_fields(self, staff_user, recurring_monthly_workitem):
        new_wi = duplicate_recurring_workitem(recurring_monthly_workitem, staff_user)

        assert new_wi is not None
        assert new_wi.pk != recurring_monthly_workitem.pk
        assert new_wi.title == recurring_monthly_workitem.title
        assert read_details(new_wi) == read_details(recurring_monthly_workitem)
        assert new_wi.priority == recurring_monthly_workitem.priority
        assert new_wi.assigned_to_id == recurring_monthly_workitem.assigned_to_id
        assert new_wi.client_id == recurring_monthly_workitem.client_id
        assert new_wi.item_type == recurring_monthly_workitem.item_type
        assert new_wi.facility_id == recurring_monthly_workitem.facility_id
        assert new_wi.recurrence == recurring_monthly_workitem.recurrence
        # Initial state of the duplicate: open, not completed.
        assert new_wi.status == WorkItem.Status.OPEN
        assert new_wi.completed_at is None
        # Due date advanced by one interval.
        assert new_wi.due_date == date(2026, 5, 30)

    def test_completion_does_not_copy_a_disabled_assignee(self, staff_user, lead_user, recurring_monthly_workitem):
        staff_user.is_active = False
        staff_user.save(update_fields=["is_active"])

        update_workitem_status(recurring_monthly_workitem, WorkItem.Status.DONE, lead_user)

        follow_up = WorkItem.objects.get(title=recurring_monthly_workitem.title, status=WorkItem.Status.OPEN)
        assert follow_up.assigned_to_id is None
        recurring_monthly_workitem.refresh_from_db()
        assert recurring_monthly_workitem.assigned_to_id == staff_user.pk

    def test_a_direct_follow_up_keeps_exactly_the_assignee(self, facility, lead_user, client_identified):
        """Refs #3345: without ``copy_assignee`` and with another eligible account that sorts first."""
        earlier, assignee = (
            User.objects.create_user(username=name, role=User.Role.STAFF, facility=facility) for name in ("a", "b")
        )
        assert assignable_workitem_users(facility).first() == earlier
        task = self._recurring_task(facility, client_identified, lead_user, assignee)

        assert duplicate_recurring_workitem(task, lead_user).assigned_to == assignee

    @pytest.mark.parametrize("change", ["deactivated", "moved"])
    def test_a_direct_follow_up_does_not_keep_an_assignee_who_is_gone(
        self, facility, second_facility, lead_user, staff_user, client_identified, change
    ):
        """Refs #3345."""
        task = self._recurring_task(facility, client_identified, lead_user, staff_user)
        values = {"is_active": False} if change == "deactivated" else {"facility": second_facility}
        User.objects.filter(pk=staff_user.pk).update(**values)

        assert duplicate_recurring_workitem(task, lead_user).assigned_to is None

    def test_no_follow_up_for_a_person_under_a_legal_hold(self, facility, admin_user, lead_user, client_identified):
        """Refs #3345: refused as a whole; a follow-up stays possible once the hold is lifted."""
        task = self._recurring_task(facility, client_identified, lead_user, lead_user)
        create_hold_for_target(
            facility, target_type="Client", target_id=client_identified.pk, user=admin_user, reason="Case file"
        )

        with pytest.raises(ActiveLegalHoldError):
            duplicate_recurring_workitem(task, lead_user)

        assert list(WorkItem.objects.all()) == [task]
        task.refresh_from_db()
        assert task.recurrence_duplicated_at is None

    @staticmethod
    def _recurring_task(facility, person, creator, assignee):
        return WorkItem.objects.create(
            facility=facility,
            client=person,
            created_by=creator,
            assigned_to=assignee,
            title="Weekly call",
            recurrence=WorkItem.Recurrence.WEEKLY,
        )

    def test_weekly_adds_7_days_to_due_date(self, staff_user, recurring_weekly_workitem):
        update_workitem_status(recurring_weekly_workitem, WorkItem.Status.DONE, staff_user)

        follow_up = WorkItem.objects.filter(
            title=recurring_weekly_workitem.title,
            status=WorkItem.Status.OPEN,
        ).first()
        assert follow_up is not None
        assert follow_up.due_date == recurring_weekly_workitem.due_date + timedelta(days=7)


@pytest.mark.django_db
class TestRecurrenceHelpers:
    """Unit tests for the date-math helpers."""

    def test_add_months_clamps_end_of_month(self):
        # 31.01. + 1 month -> 28.02. (non-leap year 2026).
        assert _add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)

    def test_add_months_leap_year(self):
        # 31.01.2024 + 1 month -> 29.02.2024 (leap year).
        assert _add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)

    def test_add_months_rolls_over_year(self):
        assert _add_months(date(2026, 11, 15), 3) == date(2027, 2, 15)

    def test_next_due_date_quarterly(self):
        assert _next_due_date(date(2026, 1, 15), WorkItem.Recurrence.QUARTERLY) == date(2026, 4, 15)

    def test_next_due_date_yearly(self):
        assert _next_due_date(date(2026, 4, 17), WorkItem.Recurrence.YEARLY) == date(2027, 4, 17)

    def test_next_due_date_none_returns_none(self):
        assert _next_due_date(date(2026, 4, 17), WorkItem.Recurrence.NONE) is None


@pytest.mark.django_db
class TestRecurrenceRemindAtAdvancement:
    """Refs #591 WP3: remind_at-Fortschreibung bei Auto-Duplizierung."""

    def test_remind_at_offset_preserved_on_monthly_duplicate(self, facility, client_identified, staff_user):
        """remind_at behält denselben Offset zum neuen due_date.

        Quelle des Verhaltens: core/services/workitems.py::duplicate_recurring_workitem —
        offset = due_date - remind_at, new_remind_at = new_due_date - offset.
        """
        wi = WorkItem.objects.create(
            facility=facility,
            client=client_identified,
            created_by=staff_user,
            assigned_to=staff_user,
            item_type=WorkItem.ItemType.TASK,
            title="Monatliche Wiedervorlage",
            priority=WorkItem.Priority.NORMAL,
            status=WorkItem.Status.IN_PROGRESS,
            due_date=date(2026, 5, 15),
            remind_at=date(2026, 5, 10),
            recurrence=WorkItem.Recurrence.MONTHLY,
        )

        update_workitem_status(wi, WorkItem.Status.DONE, staff_user)

        follow_up = WorkItem.objects.filter(
            title=wi.title,
            status=WorkItem.Status.OPEN,
        ).first()
        assert follow_up is not None
        assert follow_up.due_date == date(2026, 6, 15)
        # Offset: 5 Tage vor due_date, siehe duplicate_recurring_workitem().
        assert follow_up.remind_at == date(2026, 6, 10)

    def test_remind_at_none_stays_none_on_duplicate(self, facility, staff_user):
        """Wenn remind_at auf dem Quell-Item None ist, bleibt es im Duplikat None."""
        wi = WorkItem.objects.create(
            facility=facility,
            created_by=staff_user,
            item_type=WorkItem.ItemType.TASK,
            title="Ohne WV",
            priority=WorkItem.Priority.NORMAL,
            status=WorkItem.Status.IN_PROGRESS,
            due_date=date(2026, 5, 15),
            remind_at=None,
            recurrence=WorkItem.Recurrence.MONTHLY,
        )
        update_workitem_status(wi, WorkItem.Status.DONE, staff_user)
        follow_up = WorkItem.objects.filter(
            title=wi.title,
            status=WorkItem.Status.OPEN,
        ).first()
        assert follow_up is not None
        assert follow_up.due_date == date(2026, 6, 15)
        assert follow_up.remind_at is None


@pytest.mark.django_db
class TestLeapYearRecurrence:
    """Refs #591 WP3: Schaltjahr-Basis 29.02.2024 + monatlich."""

    def test_next_due_date_leap_day_to_march_via_helper(self):
        """29.02.2024 + 1 Monat = 29.03.2024 (Tag existiert in März)."""
        assert _next_due_date(date(2024, 2, 29), WorkItem.Recurrence.MONTHLY) == date(2024, 3, 29)

    def test_next_due_date_leap_chain_march_to_april(self):
        """Folgesprung: 29.03.2024 + 1 Monat = 29.04.2024."""
        assert _next_due_date(date(2024, 3, 29), WorkItem.Recurrence.MONTHLY) == date(2024, 4, 29)

    def test_leap_day_duplicate_via_status_update(self, facility, staff_user):
        """Leap-Day-Basis: 29.02.2024 → Folgeaufgabe mit 29.03.2024, danach 29.04.2024."""
        wi = WorkItem.objects.create(
            facility=facility,
            created_by=staff_user,
            item_type=WorkItem.ItemType.TASK,
            title="Schaltjahr-Aufgabe",
            priority=WorkItem.Priority.NORMAL,
            status=WorkItem.Status.IN_PROGRESS,
            due_date=date(2024, 2, 29),
            recurrence=WorkItem.Recurrence.MONTHLY,
        )

        update_workitem_status(wi, WorkItem.Status.DONE, staff_user)
        follow_up_1 = WorkItem.objects.filter(
            title=wi.title,
            status=WorkItem.Status.OPEN,
        ).first()
        assert follow_up_1 is not None
        assert follow_up_1.due_date == date(2024, 3, 29)

        # Zweiter Schritt: Folgeaufgabe ebenfalls auf DONE setzen.
        update_workitem_status(follow_up_1, WorkItem.Status.DONE, staff_user)
        follow_up_2 = (
            WorkItem.objects.filter(
                title=wi.title,
                status=WorkItem.Status.OPEN,
            )
            .exclude(pk=follow_up_1.pk)
            .first()
        )
        assert follow_up_2 is not None
        assert follow_up_2.due_date == date(2024, 4, 29)


@pytest.mark.django_db
class TestRecurrenceIdempotency:
    """Refs #596: Status-Toggle Done→Open→Done darf nicht doppelt duplizieren."""

    def test_toggle_done_open_done_does_not_duplicate_twice(self, facility, staff_user):
        wi = WorkItem.objects.create(
            facility=facility,
            created_by=staff_user,
            item_type=WorkItem.ItemType.TASK,
            title="Toggle-Aufgabe",
            priority=WorkItem.Priority.NORMAL,
            status=WorkItem.Status.OPEN,
            due_date=date(2026, 5, 15),
            recurrence=WorkItem.Recurrence.MONTHLY,
        )

        # 1) OPEN → DONE: ein Follow-up entsteht.
        update_workitem_status(wi, WorkItem.Status.DONE, staff_user)
        follow_ups_after_first_done = WorkItem.objects.filter(
            title=wi.title,
            recurrence=WorkItem.Recurrence.MONTHLY,
        ).exclude(pk=wi.pk)
        assert follow_ups_after_first_done.count() == 1

        # 2) DONE → OPEN: kein neues Follow-up.
        update_workitem_status(wi, WorkItem.Status.OPEN, staff_user)
        follow_ups_after_reopen = WorkItem.objects.filter(
            title=wi.title,
            recurrence=WorkItem.Recurrence.MONTHLY,
        ).exclude(pk=wi.pk)
        assert follow_ups_after_reopen.count() == 1

        # 3) OPEN → DONE erneut: KEIN zweites Follow-up (Idempotenz).
        update_workitem_status(wi, WorkItem.Status.DONE, staff_user)
        follow_ups_after_second_done = WorkItem.objects.filter(
            title=wi.title,
            recurrence=WorkItem.Recurrence.MONTHLY,
        ).exclude(pk=wi.pk)
        assert follow_ups_after_second_done.count() == 1, (
            "Idempotenz: zweiter DONE-Übergang darf keinen weiteren Follow-up erzeugen."
        )
