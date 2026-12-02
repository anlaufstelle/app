import pytest
from playwright.sync_api import expect

from .test_offline_create_shell_journeys import _shell

pytestmark = pytest.mark.e2e


def test_budget_status_and_over_budget_filter_on_mobile(staff_page, base_url, e2e_env):
    original = _shell(
        e2e_env,
        "from core.models import Case, Client, DocumentType, Event, Settings, User;"
        " from django.utils import timezone;"
        " user = User.objects.get(username='miriam');"
        " config = Settings.objects.get(facility=user.facility);"
        " print(int(config.feature_time_budget));"
        " Settings.objects.filter(pk=config.pk).update(feature_time_budget=True);"
        " person = Client.objects.filter(facility=user.facility, is_active=True, is_deleted=False).first();"
        " kind = DocumentType.objects.get(facility=user.facility, slug='kontakt');"
        " cases = [(Case.objects.create(facility=user.facility, client=person, title=f'Ampelprüfung {duration}',"
        " time_budget_minutes=100), duration) for duration in [55, 90, 120]];"
        " [Event.objects.create(facility=user.facility, client=person, case=case, document_type=kind,"
        " occurred_at=timezone.now(), data_json={'dauer': duration}, created_by=user) for case, duration in cases]",
    )[-1]
    try:
        page = staff_page
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{base_url}/cases/?q=Ampelpr%C3%BCfung", wait_until="domcontentloaded")
        for state in ("under", "near", "over"):
            expect(page.locator(f'[data-budget-level="{state}"]:visible')).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

        page.get_by_role("combobox", name="Zeitbudget", exact=True).select_option(value="over")
        expect(page.locator('[data-budget-level="over"]:visible')).to_be_visible()
        expect(page.locator('[data-budget-level="near"]:visible')).to_have_count(0)
        expect(page.locator('[data-budget-level="under"]:visible')).to_have_count(0)
        expect(page.get_by_test_id("case-list-status")).to_have_text("1 Fall gefunden.")
    finally:
        _shell(
            e2e_env,
            "from core.models import Settings, User;"
            " Settings.objects.filter(facility=User.objects.get(username='miriam').facility)"
            f".update(feature_time_budget=bool({int(original)}))",
        )
