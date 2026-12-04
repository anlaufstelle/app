import re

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


def test_budget_column_selection_is_used_on_desktop_and_mobile(staff_page, base_url, e2e_env):
    user_settings = (
        "from core.models import Case, Client, DocumentType, Event, PersonalListColumns, Settings, User;"
        " user = User.objects.get(username='miriam');"
        " settings = Settings.objects.filter(facility=user.facility);"
        " columns = PersonalListColumns.objects.filter(facility=user.facility, owner=user, list_kind='cases');"
    )
    original = _shell(
        e2e_env,
        user_settings
        + " import json; from django.core.serializers.json import DjangoJSONEncoder; from django.utils import timezone;"
        " print(json.dumps({'module': settings.get().feature_time_budget, 'columns': list(columns.values())},"
        " cls=DjangoJSONEncoder)); columns.delete(); settings.update(feature_time_budget=True);"
        " person = Client.objects.for_facility(user.facility).filter(is_active=True, is_deleted=False).first();"
        " kind = DocumentType.objects.get(facility=user.facility, slug='kontakt');"
        " case = Case.objects.create(facility=user.facility, client=person, title='Spaltenbudgetprüfung',"
        " time_budget_minutes=75); Event.objects.create(facility=user.facility, case=case, client=person,"
        " document_type=kind, occurred_at=timezone.now(), data_json={'dauer': 25}, created_by=user)",
    )[-1]
    try:
        page = staff_page
        page.set_viewport_size({"width": 1280, "height": 850})
        page.goto(f"{base_url}/cases/?no_default=1&q=Spaltenbudgetpr%C3%BCfung", wait_until="domcontentloaded")
        page.get_by_test_id("list-views-menu").click()
        page.get_by_test_id("configure-list-columns").click()
        page.get_by_role("button", name="Ist entfernen", exact=True).click()
        page.get_by_role("button", name="Rest nach oben", exact=True).click()
        page.get_by_role("button", name="Speichern", exact=True).click()
        table = page.get_by_test_id("custom-list-columns")
        expect(table.get_by_role("columnheader", name=re.compile(r"^Soll\b"))).to_be_visible()
        expect(table.get_by_role("columnheader", name=re.compile(r"^Ist\b"))).to_have_count(0)
        headers = table.get_by_role("columnheader", name=re.compile(r"^(Rest|Soll)\b")).all_text_contents()
        assert [header.split()[0] for header in headers] == ["Rest", "Soll"]
        row = table.get_by_test_id("column-row").filter(has_text="Spaltenbudgetprüfung")
        expect(row.locator('[data-label="Rest"] [data-cell-state]')).to_have_text("50 Min.")

        page.set_viewport_size({"width": 390, "height": 844})
        expect(row.locator('[data-label="Soll"] [data-cell-state]')).to_have_text("1 Std. 15 Min.")
        expect(row.locator('[data-label="Ist"]')).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    finally:
        _shell(
            e2e_env,
            user_settings + f" import json; original = json.loads({original!r}); columns.delete();"
            " settings.update(feature_time_budget=original['module']);"
            " [PersonalListColumns.objects.create(**row) for row in original['columns']];"
            " cases = Case.objects.for_facility(user.facility).filter(title='Spaltenbudgetprüfung');"
            " Event.objects.for_facility(user.facility).filter(case__in=cases).delete(); cases.delete()",
        )
