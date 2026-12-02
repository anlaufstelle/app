import pytest

from core.models import Case, Event
from core.services.case.time_budget import case_time_budgets

pytestmark = pytest.mark.django_db


def test_demo_time_budgets_show_three_levels_and_repeat_without_drift(facility, staff_user, client_identified):
    from core.seed.cases import seed_time_budget_demo
    from core.seed.doc_types import seed_document_types
    from core.seed.settings_seed import seed_settings

    seed_document_types(facility, package="default")
    seed_settings(facility)
    seed_time_budget_demo(facility, staff_user, client_identified)
    case_rows = Case.objects.for_facility(facility).order_by("pk")
    first_data = list(case_rows.values("pk", "time_budget_minutes"))
    activity = Event.objects.for_facility(facility).filter(case__in=case_rows).order_by("pk")
    first_events = list(activity.values("pk", "is_billable", "case_id", "goal_id", "milestone_id"))
    assert len(first_events) == 15
    assert all(event["is_billable"] and event["goal_id"] and event["milestone_id"] for event in first_events)
    plans = {row["pk"]: row["time_budget_minutes"] for row in first_data}
    budgets = case_time_budgets(facility.pk, staff_user, plans)
    assert {budget.level for budget in budgets.values()} == {"under", "near", "over"}
    assert facility.settings.feature_time_budget
    assert facility.document_types.get(slug="kontakt").default_billable
    for case in case_rows:
        assert case.goals.count() == 1
        assert case.goals.get().milestones.get().time_budget_minutes is not None

    seed_time_budget_demo(facility, staff_user, client_identified)
    assert list(case_rows.values("pk", "time_budget_minutes")) == first_data
    assert list(activity.values("pk", "is_billable", "case_id", "goal_id", "milestone_id")) == first_events
