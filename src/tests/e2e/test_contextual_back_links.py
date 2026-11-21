"""The explicit back link returns to a filtered list and avoids edit loops."""

from uuid import uuid4

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell

pytestmark = pytest.mark.e2e


def test_read_origin_is_used_but_edit_origin_is_ignored(staff_page, base_url, e2e_env):
    pseudonym = f"Ruecklink-{uuid4().hex[:8]}"
    django_shell(
        e2e_env,
        f"""
from core.models import Client, Facility, User
facility = Facility.objects.get(name="Hauptstelle")
author = User.objects.get(username="miriam", facility=facility)
Client.objects.create(facility=facility, contact_stage="identified", pseudonym={pseudonym!r}, created_by=author)
""",
    )
    page = staff_page
    target = f"/clients/?q={pseudonym}"
    page.goto(f"{base_url}{target}")
    row = page.get_by_test_id("client-row").filter(has_text=pseudonym)
    row.get_by_test_id("client-detail-link").click()
    back = page.locator("main").get_by_test_id("back-link")
    expect(back).to_have_attribute("href", target)
    back.click()
    expect(page).to_have_url(f"{base_url}{target}")
    row.get_by_test_id("client-detail-link").click()

    page.get_by_role("link", name="Bearbeiten", exact=True).click()
    new_pseudonym = f"{pseudonym}-neu"
    page.locator('input[name="pseudonym"]').fill(new_pseudonym)
    page.get_by_role("button", name="Speichern", exact=True).click()
    expect(page.get_by_role("heading", name=new_pseudonym)).to_be_visible()
    expect(back).to_have_attribute("href", "/clients/")
