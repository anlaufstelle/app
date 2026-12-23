"""The seed gives a case only to an account that may take cases (Refs #3356)."""

import random

import pytest

from core.models import Case, User
from core.seed import doc_types
from core.seed.cases import seed_cases
from core.seed.users import seed_users
from core.services.case import cases as case_service

pytestmark = pytest.mark.django_db

CASES = 40


@pytest.fixture
def seeded(facility, client_identified):
    doc_types.seed_document_types(facility, package="default")
    users = seed_users(facility, 0)
    random.seed(42)
    created, closures = seed_cases(facility, users, [client_identified], {"cases": CASES})
    assert created == CASES
    return users, closures


def test_every_lead_may_take_cases(facility, seeded):
    eligible = set(case_service.assignable_case_leads(facility))
    leads = {case.lead_user for case in Case.objects.select_related("lead_user")}

    assert leads <= eligible
    assert {lead.role for lead in leads} == {User.Role.STAFF, User.Role.LEAD, User.Role.FACILITY_ADMIN}


def test_the_other_demo_data_stay_as_they_were(seeded):
    """The number of draws and the pool of each draw stay the same, so the rest of the seed does not shift."""
    users, closures = seeded
    after = random.random()

    random.seed(42)
    creators, leads, closed = [], [], 0
    for _ in range(CASES):
        if random.random() >= 0.7:
            random.randint(1, 60)
            closed += 1
        creators.append(random.choice(users))
        leads.append(random.choice(users))
    assert random.random() == after
    assert len(closures) == closed

    stored = list(Case.objects.order_by("created_at", "pk").values_list("created_by", "lead_user"))
    assert sorted(created_by for created_by, _lead in stored) == sorted(user.pk for user in creators)
    # A lead that was eligible before is still the same one.
    before = [user.pk for user in leads if user.role != User.Role.ASSISTANT]
    kept = [lead for _created_by, lead in stored]
    for pk in set(before):
        assert kept.count(pk) >= before.count(pk)


def test_without_an_eligible_account_a_case_has_no_lead(facility, client_identified):
    doc_types.seed_document_types(facility, package="default")
    assistant = User.objects.create_user(username="only-assistant", facility=facility, role=User.Role.ASSISTANT)

    seed_cases(facility, [assistant], [client_identified], {"cases": 3})

    assert set(Case.objects.values_list("lead_user", flat=True)) == {None}
