"""System area: acknowledge a known break of an audit chain (Refs #3035).

The break is made in the system chain through the shell, because no page can
delete an audit row. The test acknowledges it right away, so the chain is
green again for every later spec.
"""

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell, enter_sudo_mode

pytestmark = pytest.mark.e2e

_BREAK_SYSTEM_CHAIN = """
from django.db import transaction
from core.models import AuditLog
from core.services.audit import audit_event
from core.services.system import bypass_replication_triggers
rows = [
    audit_event(AuditLog.Action.SYSTEM_VIEW, user=None, facility=None, target_type="E2EChainBreak")
    for _ in range(3)
]
with transaction.atomic(), bypass_replication_triggers():
    AuditLog.objects.filter(pk=rows[1].pk).delete()
print("ROW|" + str(rows[2].pk))
"""


def _break_system_chain(e2e_env):
    lines = django_shell(e2e_env, _BREAK_SYSTEM_CHAIN)
    return next(line.removeprefix("ROW|") for line in lines if line.startswith("ROW|"))


def test_chain_tab_checks_a_chain(super_admin_page, base_url):
    page = super_admin_page
    page.goto(f"{base_url}/system/", wait_until="domcontentloaded")
    page.get_by_test_id("subnav-system").get_by_role("link", name="Kettenprüfung").click()
    page.wait_for_url(f"{base_url}/system/audit/chain/")

    page.locator("#chain-select").select_option("system")
    page.get_by_test_id("system-audit-chain-check").click()
    page.wait_for_url(f"{base_url}/system/audit/chain/?chain=system")

    expect(page.get_by_test_id("system-audit-chain-status")).to_be_visible(timeout=30000)


def test_acknowledging_a_break_needs_a_reason_and_turns_it_acknowledged(super_admin_page, base_url, e2e_env):
    page = super_admin_page
    row_id = _break_system_chain(e2e_env)
    enter_sudo_mode(page, base_url)
    page.goto(f"{base_url}/system/audit/chain/?chain=system", wait_until="domcontentloaded")

    item = page.get_by_test_id("system-audit-chain-break").filter(has_text=row_id)
    expect(item).to_be_visible(timeout=30000)
    expect(page.get_by_test_id("system-audit-chain-status")).to_contain_text("Kette gebrochen")

    page.once("dialog", lambda dialog: dialog.accept())
    item.get_by_role("textbox", name="Begründung").fill("Wiederherstellung aus der Sicherung vom Vortag")
    item.get_by_test_id("system-audit-chain-acknowledge").click()
    page.wait_for_url(f"{base_url}/system/audit/chain/?chain=system")

    acknowledged = page.get_by_test_id("system-audit-chain-acknowledged-break").filter(has_text=row_id)
    expect(acknowledged).to_be_visible(timeout=30000)
    expect(acknowledged).to_contain_text("Wiederherstellung aus der Sicherung vom Vortag")
    expect(page.get_by_test_id("system-audit-chain-break").filter(has_text=row_id)).to_have_count(0)


def test_other_roles_do_not_reach_the_page(lead_page, base_url):
    response = lead_page.goto(f"{base_url}/system/audit/chain/", wait_until="domcontentloaded")

    assert response is not None
    assert response.status == 403
