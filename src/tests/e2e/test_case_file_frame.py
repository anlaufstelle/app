"""E2E: the case file in one column with collapsible regions (Refs #3203)."""

import uuid

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell

pytestmark = pytest.mark.e2e

REGIONS = ("#case-contacts", "#case-episodes", "#case-goals")
VIEWPORTS = {"desktop": {"width": 1280, "height": 900}, "mobile": {"width": 390, "height": 844}}


def _case(e2e_env, request, *, goals=1):
    marker = uuid.uuid4().hex[:8]
    script = (
        "from django.utils import timezone; "
        "from core.models import Case, Client, Episode, OutcomeGoal, User; "
        "u = User.objects.get(username='miriam'); "
        "c = Client.objects.create(facility=u.facility, contact_stage='identified', "
        f"pseudonym='FR-{marker}', created_by=u); "
        f"k = Case.objects.create(facility=u.facility, client=c, title='FR-Fall-{marker}', created_by=u, lead_user=u); "
        "Episode.objects.create(case=k, title='FR-Episode', started_at=timezone.localdate(), created_by=u); "
        f"[OutcomeGoal.objects.create(case=k, title=f'FR-Ziel-{{n}}', created_by=u) for n in range({goals})]; "
        "print('case=' + str(k.pk)); print('person=' + str(c.pk))"
    )
    ids = dict(line.partition("=")[::2] for line in django_shell(e2e_env, script) if "=" in line)
    request.addfinalizer(
        lambda: django_shell(
            e2e_env,
            "from core.models import Case, Client; "
            f"Case.objects.filter(pk={ids['case']!r}).delete(); Client.objects.filter(pk={ids['person']!r}).delete()",
        )
    )
    return ids["case"]


def _box(locator):
    box = locator.bounding_box()
    assert box is not None
    return box


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_regions_stand_in_one_column_and_collapse_by_keyboard(staff_page, base_url, e2e_env, request, viewport):
    page = staff_page
    page.set_viewport_size(VIEWPORTS[viewport])
    case_pk = _case(e2e_env, request)
    detail = f"{base_url}/cases/{case_pk}/"
    page.goto(detail, wait_until="domcontentloaded")

    boxes = [_box(page.locator(selector)) for selector in REGIONS]
    for upper, lower in zip(boxes, boxes[1:], strict=False):
        assert abs(upper["x"] - lower["x"]) < 1 and abs(upper["width"] - lower["width"]) < 1
        assert upper["y"] + upper["height"] <= lower["y"]
    card = _box(page.get_by_role("region", name="Falldaten"))
    assert abs(card["width"] - boxes[0]["width"]) < 1 and card["y"] < boxes[0]["y"]
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    toggle = page.get_by_role("button", name="Episoden ein- oder ausklappen")
    body = page.locator("#case-episodes-body")
    new_episode = page.locator("#case-episodes").get_by_role("link", name="Neue Episode")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(body).to_be_visible()

    toggle.focus()
    page.keyboard.press("Enter")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(body).to_be_hidden()
    expect(new_episode).to_be_visible()
    expect(toggle).to_be_focused()
    page.keyboard.press("Space")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(body).to_be_visible()

    if viewport == "mobile":
        targets = [page.get_by_role("button", name=f"{name} ein- oder ausklappen") for name in ("Kontakte", "Episoden")]
        targets += [
            page.get_by_role("button", name="Wirkungsziele ein- oder ausklappen"),
            new_episode,
            page.get_by_test_id("case-attachments-link"),
        ]
        for target in targets:
            box = _box(target)
            assert box["height"] >= 44, target
        for name in ("Kontakte", "Episoden", "Wirkungsziele"):
            assert _box(page.get_by_role("button", name=f"{name} ein- oder ausklappen"))["width"] >= 44
    else:
        toggle.click()
        expect(body).to_be_hidden()
        new_episode.click()
        page.wait_for_url(f"{detail}episodes/new/")


def test_goal_action_updates_the_head_and_keeps_regions_and_focus(staff_page, base_url, e2e_env, request):
    page = staff_page
    page.set_viewport_size(VIEWPORTS["desktop"])
    case_pk = _case(e2e_env, request, goals=2)
    page.goto(f"{base_url}/cases/{case_pk}/", wait_until="domcontentloaded")
    tally = page.locator("#case-goals-tally")
    contacts_toggle = page.get_by_role("button", name="Kontakte ein- oder ausklappen")
    goals_toggle = page.get_by_role("button", name="Wirkungsziele ein- oder ausklappen")
    expect(tally).to_contain_text("0 von 2 erreicht")
    contacts_toggle.click()
    expect(contacts_toggle).to_have_attribute("aria-expanded", "false")

    # Refs #3204: the goal check keeps its name and carries the state in aria-pressed.
    check = page.get_by_role("button", name="FR-Ziel-0 – Ziel erreicht")
    check.click()

    expect(tally).to_contain_text("1 von 2 erreicht")
    expect(page.locator("#goals-section button[aria-pressed='true'][id^='goal-']")).to_have_count(1)
    expect(page.get_by_role("button", name="FR-Ziel-0 – Ziel erreicht")).to_have_attribute("aria-pressed", "true")
    expect(goals_toggle).to_have_attribute("aria-expanded", "true")
    expect(page.locator("#case-goals-body")).to_be_visible()
    expect(contacts_toggle).to_have_attribute("aria-expanded", "false")
    expect(page.locator("#case-contacts-body")).to_be_hidden()
    expect(page.locator("#case-goals-tally")).to_have_count(1)
    assert page.evaluate("document.activeElement !== document.body")
    assert page.evaluate("document.getElementById('goals-section').contains(document.activeElement)")
