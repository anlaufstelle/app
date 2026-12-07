import re

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Case, DocumentType, Event, LegalHold
from core.services.case.goals import create_goal, create_milestone, goal_contact_context
from core.services.case.time_budget import case_time_budget
from core.services.form_state import FormStateConflictError

pytestmark = pytest.mark.django_db


def test_budgets_sum_contacts_in_their_own_scope(settings_obj, case_open, staff_user, admin_user, doc_type_contact):
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    case_open.time_budget_minutes = 100
    case_open.save(update_fields=["time_budget_minutes"])
    goal = create_goal(case_open, staff_user, "Beratung", time_budget_minutes=110)
    milestone = create_milestone(goal, staff_user, "Erstgespräch", time_budget_minutes=120)
    high = DocumentType.objects.create(
        facility=case_open.facility, name="Geschützt", sensitivity=DocumentType.Sensitivity.HIGH
    )
    for duration, kind, link_goal, link_milestone in (
        (25, doc_type_contact, goal, milestone),
        (10, doc_type_contact, goal, None),
        (None, doc_type_contact, goal, milestone),
        (5, doc_type_contact, None, None),
        (90, high, goal, milestone),
    ):
        Event.objects.create(
            facility=case_open.facility,
            client=case_open.client,
            case=case_open,
            goal=link_goal,
            milestone=link_milestone,
            document_type=kind,
            occurred_at=timezone.now(),
            is_billable=duration in {25, 5, 90},
            data_json={"dauer": duration} if duration is not None else {},
        )

    context = goal_contact_context(case_open, staff_user, show_time_budget=True)
    tracked = context["goals"][0]
    tracked_milestone = tracked.milestones.all()[0]
    assert (tracked.time_budget.used, tracked.time_budget.remaining, tracked.time_budget.missing) == (35, 75, 1)
    assert (tracked_milestone.time_budget.used, tracked_milestone.time_budget.missing) == (25, 1)
    assert tracked.time_budget.billable == 25
    assert tracked_milestone.time_budget.billable == 25
    assert tracked.milestone_budgets_exceed_plan
    assert context["goal_budgets_exceed_case_plan"]
    assert case_time_budget(case_open, staff_user).used == 40
    assert case_time_budget(case_open, staff_user).billable == 30
    assert all(contact.document_type_id != high.pk for contact in context["goal_candidate_contacts"])
    admin_context = goal_contact_context(case_open, admin_user)
    admin_milestone = admin_context["goals"][0].milestones.all()[0]
    assert any(contact.document_type_id == high.pk for contact in admin_milestone.contacts)
    assert "goal_budgets_exceed_case_plan" not in goal_contact_context(case_open, staff_user)


def test_milestone_budget_edit_is_versioned_and_audited(case_open, staff_user, settings_obj):
    from core.services.case.goals import milestone_form_state_token, update_milestone

    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    goal = create_goal(case_open, staff_user, "Beratung")
    milestone = create_milestone(goal, staff_user, "Erstgespräch", time_budget_minutes=55)
    token = milestone_form_state_token(milestone)
    update_milestone(milestone, staff_user, title="Folgegespräch", time_budget_minutes=None, basis_token=token)
    with pytest.raises(FormStateConflictError):
        update_milestone(milestone, staff_user, title="Alter Stand", basis_token=token)
    milestone.refresh_from_db()
    assert (milestone.title, milestone.time_budget_minutes) == ("Folgegespräch", None)
    assert AuditLog.objects.get(action=AuditLog.Action.MILESTONE_UPDATE, target_id=milestone.pk).detail == {
        "case_id": str(case_open.pk),
        "changed_fields": ["title", "time_budget_minutes"],
    }


def test_goal_and_milestone_budgets_are_exported_and_anonymized(case_open, staff_user, admin_user, settings_obj):
    from core.services.case.deletion import redact_case_goals
    from core.services.case.goals import update_goal
    from core.services.client.export import export_client_data, render_client_export_html
    from core.services.system.facility_export import build_facility_export

    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    goal = create_goal(case_open, staff_user, "Beratung", time_budget_minutes=140)
    milestone = create_milestone(goal, staff_user, "Termin", time_budget_minutes=75)
    update_goal(goal, staff_user, time_budget_minutes=120)

    person = case_open.client
    facility = case_open.facility
    personal = export_client_data(person, facility, admin_user)["outcome_goals"][0]
    assert (personal["time_budget_minutes"], personal["milestones"][0]["time_budget_minutes"]) == (120, 75)
    pdf = render_client_export_html(person, facility, admin_user)
    # Refs #2799: the access report shows budgets in hours and minutes like the case file.
    assert "2 Std. 0 Min." in pdf and "1 Std. 15 Min." in pdf
    assert "120 Min." not in pdf and "75 Min." not in pdf
    exported = build_facility_export(facility, with_file_hashes=False)["entities"]["goals"][0]
    assert (exported["time_budget_minutes"], exported["milestones"][0]["time_budget_minutes"]) == (120, 75)

    redact_case_goals([case_open.pk])
    goal.refresh_from_db()
    milestone.refresh_from_db()
    assert (goal.time_budget_minutes, milestone.time_budget_minutes) == (None, None)


@pytest.mark.parametrize("blocker", ["closed", "hold"])
def test_case_state_blocks_budget_changes_at_all_levels(
    case_open, staff_user, admin_user, settings_obj, blocker, client
):
    from core.services.case.cases import update_case
    from core.services.case.goals import milestone_form_state_token, update_goal, update_milestone

    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    update_case(case_open, staff_user, time_budget_minutes=120)
    goal = create_goal(case_open, staff_user, "Beratung", time_budget_minutes=100)
    milestone = create_milestone(goal, staff_user, "Erstgespräch", time_budget_minutes=80)
    token = milestone_form_state_token(milestone)
    if blocker == "closed":
        case_open.status = Case.Status.CLOSED
        case_open.save(update_fields=["status"])
    else:
        LegalHold.objects.create(
            facility=case_open.facility,
            target_type="Case",
            target_id=case_open.pk,
            reason="Ermittlungsverfahren",
            created_by=admin_user,
        )

    with pytest.raises(ValidationError):
        update_case(case_open, staff_user, time_budget_minutes=60)
    goal_level_writes = [
        lambda: update_goal(goal, staff_user, time_budget_minutes=60),
        lambda: update_milestone(
            milestone, staff_user, title=milestone.title, basis_token=token, time_budget_minutes=60
        ),
        lambda: create_goal(case_open, staff_user, "Weiteres Ziel", time_budget_minutes=60),
        lambda: create_milestone(goal, staff_user, "Weiterer Meilenstein", time_budget_minutes=60),
    ]
    for write in goal_level_writes:
        with pytest.raises(ValidationError) as refused:
            write()
        if blocker == "closed":
            # The refusal is shown as a toast; it must name the reason and stay renderable.
            assert refused.value.messages == ["Änderungen am Zeitbudget sind nur bei offenen Fällen möglich."]

    for row, expected in [(case_open, 120), (goal, 100), (milestone, 80)]:
        row.refresh_from_db()
        assert row.time_budget_minutes == expected

    client.force_login(staff_user)
    response = client.get(reverse("core:case_update", args=[case_open.pk]))
    if blocker == "closed":
        # A closed case still displays its budget with disabled controls (Refs #3144).
        assert response.status_code == 200
        fields = response.context["form"].fields
        assert fields["time_budget_hours"].widget.attrs["disabled"] is True
        assert fields["time_budget_remainder"].widget.attrs["disabled"] is True
    else:
        # A hold sends the user back to the read-only case (Refs #3139).
        assert response.status_code == 302
        assert response["Location"] == reverse("core:case_detail", args=[case_open.pk])
    detail = client.get(reverse("core:case_detail", args=[case_open.pk]))
    assert "new_time_budget_form" not in detail.context


def test_goal_section_shows_budgets_in_hours_and_minutes(client, case_open, staff_user, settings_obj, doc_type_contact):
    """Goal and milestone use the case-file format for planned, used and remaining time (Refs #2802)."""
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    goal = create_goal(case_open, staff_user, "Beratung", time_budget_minutes=110)
    milestone = create_milestone(goal, staff_user, "Erstgespräch", time_budget_minutes=45)
    for duration, link_milestone in ((75, milestone), (20, None)):
        Event.objects.create(
            facility=case_open.facility,
            client=case_open.client,
            case=case_open,
            goal=goal,
            milestone=link_milestone,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={"dauer": duration},
        )
    client.force_login(staff_user)

    html = client.get(reverse("core:case_detail", args=[case_open.pk])).content.decode()
    blocks = [
        re.sub(r"\s+", " ", block)
        for block in re.findall(r'<div[^>]*data-testid="goal-time-budget".*?</dl>', html, re.S)
    ]

    assert len(blocks) == 2
    goal_block, milestone_block = blocks
    assert "<dd>1 Std. 50 Min.</dd>" in goal_block
    assert "<dd>1 Std. 35 Min.</dd>" in goal_block
    assert "<dd>15 Min.</dd>" in goal_block
    assert "<dd>45 Min.</dd>" in milestone_block
    assert "<dd>1 Std. 15 Min.</dd>" in milestone_block
    assert "<dd>-30 Min.</dd>" in milestone_block
    assert "110 Min." not in html and "95 Min." not in html
    assert "· 1 Std. 15 Min." in re.sub(r"\s+", " ", html)


def _post_budget_at_all_goal_levels(client, case_open, goal, milestone, budget):
    from core.services.case.goals import milestone_form_state_token

    htmx = {"HTTP_HX_REQUEST": "true"}
    return [
        client.post(
            reverse("core:goal_create", kwargs={"case_pk": case_open.pk}), {"title": "Neues Ziel", **budget}, **htmx
        ),
        client.post(
            reverse("core:goal_update", kwargs={"case_pk": case_open.pk, "pk": goal.pk}),
            {"title": goal.title, **budget},
            **htmx,
        ),
        client.post(
            reverse("core:milestone_create", kwargs={"case_pk": case_open.pk, "goal_pk": goal.pk}),
            {"title": "Neuer Meilenstein", **budget},
            **htmx,
        ),
        client.post(
            reverse("core:milestone_update", kwargs={"case_pk": case_open.pk, "pk": milestone.pk}),
            {"title": milestone.title, "expected_form_state": milestone_form_state_token(milestone), **budget},
            **htmx,
        ),
    ]


@pytest.mark.parametrize(
    ("hours", "minutes", "message"),
    [
        ("10001", "", "Das Zeitbudget darf höchstens 10.000 Stunden betragen."),
        ("10000", "1", "Das Zeitbudget darf höchstens 10.000 Stunden betragen."),
        ("0", "0", "Das Zeitbudget muss mindestens eine Minute betragen."),
    ],
)
def test_goal_and_milestone_budgets_keep_the_limits_of_the_case_budget(
    client, case_open, staff_user, settings_obj, hours, minutes, message
):
    from core.models import Milestone, OutcomeGoal

    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    goal = create_goal(case_open, staff_user, "Beratung", time_budget_minutes=60)
    milestone = create_milestone(goal, staff_user, "Erstgespräch", time_budget_minutes=30)
    client.force_login(staff_user)

    responses = _post_budget_at_all_goal_levels(
        client, case_open, goal, milestone, {"time_budget_hours": hours, "time_budget_remainder": minutes}
    )

    assert [(response.status_code, response.content.decode()) for response in responses] == [(409, message)] * 4
    assert list(OutcomeGoal.objects.filter(case=case_open).values_list("time_budget_minutes", flat=True)) == [60]
    assert list(Milestone.objects.filter(goal__case=case_open).values_list("time_budget_minutes", flat=True)) == [30]


def test_goal_and_milestone_accept_the_maximum_and_empty_fields_remove_the_budget(
    client, case_open, staff_user, settings_obj
):
    from core.models import Milestone, OutcomeGoal

    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    goal = create_goal(case_open, staff_user, "Beratung", time_budget_minutes=60)
    milestone = create_milestone(goal, staff_user, "Erstgespräch", time_budget_minutes=30)
    client.force_login(staff_user)

    maximum = {"time_budget_hours": "10000", "time_budget_remainder": "0"}
    responses = _post_budget_at_all_goal_levels(client, case_open, goal, milestone, maximum)

    assert [response.status_code for response in responses] == [200] * 4
    assert set(OutcomeGoal.objects.filter(case=case_open).values_list("time_budget_minutes", flat=True)) == {600_000}
    assert set(Milestone.objects.filter(goal__case=case_open).values_list("time_budget_minutes", flat=True)) == {
        600_000
    }

    milestone.refresh_from_db()
    empty = {"time_budget_hours": "", "time_budget_remainder": ""}
    responses = _post_budget_at_all_goal_levels(client, case_open, goal, milestone, empty)[1::2]

    assert [response.status_code for response in responses] == [200] * 2
    goal.refresh_from_db()
    milestone.refresh_from_db()
    assert (goal.time_budget_minutes, milestone.time_budget_minutes) == (None, None)
