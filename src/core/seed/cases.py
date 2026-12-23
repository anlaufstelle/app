"""Case, Episode, OutcomeGoal, Milestone seeding + Event→Case assignment."""

import random
from datetime import date, datetime, timedelta
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from core.models import Case, Client, DocumentType, Episode, Event, Facility, Milestone, OutcomeGoal, User
from core.reporting.field_values import DURATION_REPORT_KEY
from core.seed.constants import (
    CASE_DESCRIPTIONS,
    CASE_TITLES,
    EPISODE_DESCRIPTIONS,
    EPISODE_TITLES,
    GOAL_DESCRIPTIONS,
    GOAL_TITLES,
    MILESTONE_TITLES,
)
from core.seed.standard_fields import standard_field
from core.services.case.cases import assignable_case_leads

DEMO_TIME_BUDGETS = {
    "Zeitbudget · Erstberatung": 50,
    "Zeitbudget · Antrag begleiten": 85,
    "Zeitbudget · Wohnperspektive": 110,
}


@transaction.atomic
def seed_time_budget_demo(facility: Facility, user: User, client: Client) -> None:
    """Create stable linked examples for the three case budget levels."""
    case_type, _ = standard_field(facility, "case")
    episode_type, _ = standard_field(facility, "episode")
    contact = DocumentType.objects.for_facility(facility).get(slug="kontakt")
    contact.default_billable = True
    contact.save(update_fields=["default_billable"])
    duration = contact.fields.get(field_template__report_key=DURATION_REPORT_KEY).field_template.slug
    settings = facility.settings
    settings.feature_time_budget = True
    settings.save(update_fields=["feature_time_budget"])

    for title, used in DEMO_TIME_BUDGETS.items():
        case, _ = Case.objects.get_or_create(
            facility=facility,
            title=title,
            defaults={
                "client": client,
                "document_type": case_type,
                "created_by": user,
                "lead_user": user,
                "time_budget_minutes": 100,
            },
        )
        goal, _ = OutcomeGoal.objects.get_or_create(
            case=case, title="Nächsten Schritt erreichen", defaults={"created_by": user, "time_budget_minutes": 100}
        )
        milestone, _ = Milestone.objects.get_or_create(
            goal=goal, title="Erste Begleitung abgeschlossen", defaults={"time_budget_minutes": 60}
        )
        episode, _ = Episode.objects.get_or_create(
            case=case,
            title="Erstphase",
            defaults={
                "created_by": user,
                "document_type": episode_type,
                "started_at": timezone.localdate(case.created_at),
            },
        )
        for index in range(5):
            Event.objects.get_or_create(
                facility=facility,
                case=case,
                document_type=contact,
                occurred_at=case.created_at - timedelta(minutes=index),
                defaults={
                    "client": case.client,
                    "goal": goal,
                    "milestone": milestone,
                    "episode": episode,
                    "created_by": user,
                    "data_json": {duration: used // 5},
                    "is_billable": True,
                },
            )


def seed_cases(
    facility: Facility, users: list[User], clients: list[Client], cfg: dict
) -> tuple[int, dict[UUID, datetime]]:
    """Create open cases until the configured total is reached.

    Returns the number of new cases and, for those the seed closes, their
    closing time. A closed case file is read-only (Refs #3202), so the seed
    fills every case first and closes it last (:func:`close_seeded_cases`).
    The random draws are the same as before, the demo data stay unchanged.
    """
    count = cfg["cases"]
    if count == 0:
        return 0, {}
    existing = Case.objects.filter(facility=facility).count()
    if existing >= count:
        return 0, {}

    qualified_clients = [c for c in clients if c.contact_stage == Client.ContactStage.QUALIFIED]
    if not qualified_clients:
        qualified_clients = clients

    document_type, field = standard_field(facility, "case")
    eligible = set(assignable_case_leads(facility).values_list("pk", flat=True))
    leads = [user for user in users if user.pk in eligible]
    to_create = []
    closures: dict[UUID, datetime] = {}
    for i in range(count - existing):
        client = qualified_clients[i % len(qualified_clients)]
        title = CASE_TITLES[i % len(CASE_TITLES)]
        closes = random.random() >= 0.7
        closed_at = timezone.now() - timedelta(days=random.randint(1, 60)) if closes else None
        created_by = random.choice(users)
        # Draw from all accounts, so the random numbers of the rest of the seed stay as they were (Refs #3356).
        drawn = random.choice(users)
        spare = leads[i % len(leads)] if leads else None
        case = Case(
            facility=facility,
            client=client,
            title=f"{title} ({facility.name})" if count > len(CASE_TITLES) else title,
            document_type=document_type,
            data_json={field.slug: CASE_DESCRIPTIONS.get(title, f"Case work: {title}")},
            status=Case.Status.OPEN,
            created_by=created_by,
            lead_user=drawn if drawn in leads else spare,
        )
        if closed_at is not None:
            closures[case.pk] = closed_at
        to_create.append(case)

    if to_create:
        Case.objects.bulk_create(to_create, batch_size=1000)
    return len(to_create), closures


def close_seeded_cases(closures: dict[UUID, datetime]) -> int:
    """Close the seeded cases after their content is in place (Refs #3202). Returns the closed count."""
    rows = list(Case.objects.filter(pk__in=list(closures), status=Case.Status.OPEN))
    for case in rows:
        case.status = Case.Status.CLOSED
        case.closed_at = closures[case.pk]
    if rows:
        Case.objects.bulk_update(rows, ["status", "closed_at"], batch_size=1000)
    return len(rows)


def seed_episodes(facility: Facility, users: list[User], cases: list[Case], cfg: dict) -> int:
    """Create a fixed number of episodes, randomly attached to open cases.

    The caller leaves out the cases it closes later (:func:`close_seeded_cases`).
    """
    count = cfg.get("episodes", 0)
    if count == 0:
        return 0

    open_cases = [c for c in cases if c.status == Case.Status.OPEN]
    if not open_cases:
        return 0

    document_type, field = standard_field(facility, "episode")
    to_create = []
    for _ in range(count):
        case = random.choice(open_cases)
        title = random.choice(EPISODE_TITLES)
        days_ago = random.randint(1, 180)
        started_at = date.today() - timedelta(days=days_ago)
        ended_at = None
        if random.random() < 0.3:
            max_duration = max(7, (date.today() - started_at).days)
            ended_at = started_at + timedelta(days=random.randint(7, max_duration))
        to_create.append(
            Episode(
                case=case,
                title=title,
                document_type=document_type,
                data_json={field.slug: EPISODE_DESCRIPTIONS.get(title, "Demo episode description.")},
                started_at=started_at,
                ended_at=ended_at,
                created_by=random.choice(users),
            )
        )

    if to_create:
        Episode.objects.bulk_create(to_create, batch_size=1000)
    return len(to_create)


def seed_goals(facility: Facility, users: list[User], cases: list[Case], cfg: dict) -> tuple[int, int]:
    """Create OutcomeGoals + associated Milestones. Returns (goals, milestones)."""
    count = cfg.get("goals", 0)
    if count == 0:
        return (0, 0)
    if not cases:
        return (0, 0)

    milestones_per_goal = cfg.get("milestones_per_goal", 3)
    goals_to_create: list[OutcomeGoal] = []
    milestones_to_create: list[Milestone] = []

    for _ in range(count):
        case = random.choice(cases)
        title = random.choice(GOAL_TITLES)
        is_achieved = random.random() < 0.3
        achieved_at = date.today() - timedelta(days=random.randint(1, 90)) if is_achieved else None
        goal = OutcomeGoal(
            case=case,
            title=title,
            description=GOAL_DESCRIPTIONS.get(title, ""),
            is_achieved=is_achieved,
            achieved_at=achieved_at,
            created_by=random.choice(users),
        )
        goals_to_create.append(goal)

    if not goals_to_create:
        return (0, 0)

    OutcomeGoal.objects.bulk_create(goals_to_create, batch_size=1000)
    # Refresh from DB to get IDs assigned by bulk_create
    created_goals = list(
        OutcomeGoal.objects.filter(
            case__facility=facility,
        ).order_by("-created_at")[:count]
    )
    for goal in created_goals:
        for i in range(milestones_per_goal):
            title = random.choice(MILESTONE_TITLES)
            is_completed = random.random() < 0.5
            completed_at = date.today() - timedelta(days=random.randint(1, 60)) if is_completed else None
            milestones_to_create.append(
                Milestone(
                    goal=goal,
                    title=title,
                    is_completed=is_completed,
                    completed_at=completed_at,
                    sort_order=i,
                )
            )

    if milestones_to_create:
        Milestone.objects.bulk_create(milestones_to_create, batch_size=1000)

    return (len(created_goals), len(milestones_to_create))


def assign_events_to_cases(facility: Facility, cases: list[Case], cfg: dict) -> int:
    """Link some unassigned events to the cases sharing their client."""
    if cfg["cases"] <= 3:
        return 0
    if not cases:
        return 0

    cases_with_clients = [c for c in cases if c.client_id is not None]
    first_episode_by_case: dict[UUID, Episode] = {}
    for episode in Episode.objects.filter(case__facility=facility, case__in=cases_with_clients).order_by("started_at"):
        first_episode_by_case.setdefault(episode.case_id, episode)
    first_goal_by_case: dict[UUID, OutcomeGoal] = {}
    for goal in (
        OutcomeGoal.objects.filter(case__facility=facility, case__in=cases_with_clients)
        .prefetch_related("milestones")
        .order_by("pk")
    ):
        first_goal_by_case.setdefault(goal.case_id, goal)
    assigned_count = 0
    for case in cases_with_clients:
        unassigned = list(
            Event.objects.filter(
                facility=facility,
                client_id=case.client_id,
                case__isnull=True,
            )[:5]
        )
        if not unassigned:
            continue
        k = min(random.randint(3, 5), len(unassigned))
        for event in unassigned[:k]:
            event.case = case
        if (linked_goal := first_goal_by_case.get(case.pk)) is not None:
            unassigned[0].goal = linked_goal
            unassigned[0].milestone = next(iter(linked_goal.milestones.all()), None)
        if (linked_episode := first_episode_by_case.get(case.pk)) is not None:
            unassigned[0].episode = linked_episode
        Event.objects.bulk_update(unassigned[:k], ["case", "goal", "milestone", "episode"], batch_size=500)
        assigned_count += k

    return assigned_count
