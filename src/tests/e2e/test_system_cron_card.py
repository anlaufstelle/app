"""The system dashboard summarizes active background jobs (Refs #977).

Derived from manual verification: super admins see a status row per job
(backup, retention, audit verification, snapshots and breach scans), a summary
indicator and a link to the compliance dashboard. Access requires no sudo.
"""

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell

pytestmark = pytest.mark.e2e

# Reads or sets the installation time, which the compliance card takes from the
# first applied migration. Setting shifts every migration row by the same amount,
# so the order of the rows and their distances stay as they were.
_INSTALLED_AT = """
from datetime import datetime, timedelta
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import F, Min
from django.utils import timezone
rows = MigrationRecorder.Migration.objects
first = rows.aggregate(first=Min("applied"))["first"]
target = {target}
if target is None:
    print(first.isoformat())
else:
    rows.update(applied=F("applied") + (target - first))
"""


class TestSystemCronCard:
    def test_cron_card_visible(self, super_admin_page, base_url):
        page = super_admin_page
        page.goto(f"{base_url}/system/")
        page.wait_for_load_state("domcontentloaded")
        card = page.locator("[data-testid='system-cron-card']")
        expect(card).to_be_visible()
        expect(card).to_contain_text("Hintergrundjobs")

    def test_five_job_rows_present(self, super_admin_page, base_url):
        page = super_admin_page
        page.goto(f"{base_url}/system/")
        page.wait_for_load_state("domcontentloaded")
        for key in (
            "backup_age",
            "retention_last_run",
            "snapshot_last_run",
            "breach_scan_last_run",
        ):
            expect(page.locator(f"[data-testid='cron-check-{key}']")).to_be_visible()

    def test_overall_indicator_and_compliance_link(self, super_admin_page, base_url):
        page = super_admin_page
        page.goto(f"{base_url}/system/")
        page.wait_for_load_state("domcontentloaded")
        expect(page.locator("[data-testid='cron-overall']")).to_be_visible()
        link = page.locator("[data-testid='cron-compliance-link']")
        expect(link).to_be_visible()
        expect(link).to_have_attribute("href", "/system/compliance/")

    def test_snapshot_card_explains_the_missing_first_run(self, super_admin_page, base_url, e2e_env):
        """The card derives the first scheduled run from the installation (#2922).

        The installation time is the first applied migration of the shared E2E
        database, so the card text depended on the calendar: from the first run
        after the database was created the card reported it as overdue. The test
        sets that time itself (just now, then 40 days ago) and restores it.
        """
        page = super_admin_page
        page.goto(f"{base_url}/system/compliance/")
        snapshot = page.get_by_test_id("compliance-check-snapshot_last_run")
        if "Letzter Lauf" in snapshot.inner_text():
            pytest.skip("The shared E2E database already has a successful snapshot run.")
        original = django_shell(e2e_env, _INSTALLED_AT.format(target="None"))[-1]
        try:
            django_shell(e2e_env, _INSTALLED_AT.format(target="timezone.now()"))
            page.reload()
            expect(snapshot).to_contain_text("Noch kein erfolgreicher Snapshot-Lauf.")
            expect(snapshot).to_contain_text("Erster geplanter Lauf nach der Installation")
            expect(snapshot).to_contain_text("monatlich am 1. um 04:00 Uhr (Europe/Berlin)")
            expect(snapshot).to_contain_text("create_statistics_snapshots --initial")

            django_shell(e2e_env, _INSTALLED_AT.format(target="timezone.now() - timedelta(days=40)"))
            page.reload()
            expect(snapshot).to_contain_text(
                "Erster geplanter Termin überschritten. Es gibt noch keinen erfolgreichen Snapshot-Lauf."
            )
            expect(snapshot).not_to_contain_text("create_statistics_snapshots --initial")
        finally:
            django_shell(e2e_env, _INSTALLED_AT.format(target=f"datetime.fromisoformat({original!r})"))
