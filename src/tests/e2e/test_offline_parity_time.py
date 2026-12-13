"""A person's contact times agree in the feed and dossier across device time zones (Refs #2989, #2982)."""

from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pytest
from django.utils.formats import date_format
from django.utils.translation import override
from playwright.sync_api import expect

from ._helpers import django_shell
from ._offline_parity import (
    create_person,
    delete_person,
    describe_dossier,
    expect_offline_shell,
    go_cold_offline,
    parity_context,
    take_offline_from_dossier,
)

pytestmark = pytest.mark.e2e
BERLIN = ZoneInfo("Europe/Berlin")


def _fall_back_day(today):
    # Choose the first autumn transition the 90-day bundle cutoff will admit.
    cutoff = today - timedelta(days=88)
    for year in (today.year - 1, today.year, today.year + 1):
        last_day = date(year, 10, 31)
        sunday = last_day - timedelta(days=(last_day.weekday() + 1) % 7)
        if sunday >= cutoff:
            return sunday
    raise AssertionError("A Berlin autumn transition is expected in the test date range.")


@pytest.fixture
def timed_contacts(e2e_env):
    today = datetime.now(BERLIN).date()
    previous_day = today - timedelta(days=1)
    midnight = datetime.combine(previous_day, time(0, 4), BERLIN)
    autumn = datetime.combine(_fall_back_day(today), time(2, 30), BERLIN)
    local_times = (midnight, autumn, autumn.replace(fold=1))
    person = create_person(e2e_env, contact_hours=(1, 2, 3), distinct_kinds=True)
    try:
        contacts = list(zip(person["contacts"], person["kinds"], local_times, strict=True))
        updates = [(pk, local.astimezone(UTC).isoformat()) for pk, _, local in contacts]
        django_shell(
            e2e_env,
            "from datetime import datetime; from core.models import Event; "
            "[Event.objects.filter(pk=pk).update(occurred_at=datetime.fromisoformat(value)) "
            f"for pk, value in {updates!r}]",
        )
        yield person, contacts
    finally:
        delete_person(e2e_env, person)


def _expect_feed_clocks(page, base_url, contacts, *, offline=False):
    for day in sorted({local.date() for _, _, local in contacts}):
        query = urlencode({"date": day.isoformat(), "time_filter": "all", "view": "feed", "type": "events"})
        page.goto(f"{base_url}/timeline/?{query}", wait_until="domcontentloaded")
        expect_offline_shell(page, offline)
        for pk, _, local in contacts:
            if local.date() == day:
                if offline:
                    row = page.locator(f'[data-testid="offline-zeitstrom-row"][data-pk="{pk}"]')
                    clock = row.locator('[x-text="ev.occurredAtLabel"]')
                    expect(clock).to_have_text(local.strftime("%d.%m.%Y %H:%M"))
                else:
                    clock = page.locator(f'[aria-controls="event-detail-{pk}"] [data-feed-column="time"]')
                    expect(clock).to_have_text(local.strftime("%H:%M"))


def _expect_dossier_clocks(rows, contacts):
    ordered = sorted(contacts, key=lambda contact: contact[2].timestamp(), reverse=True)
    assert [row["type"] for row in rows] == [kind for _, kind, _ in ordered]
    with override("de"):
        for row, (_, _, local) in zip(rows, ordered, strict=True):
            # The chronicle-format test in part 1 covers identical typography.
            visible_dates = {date_format(local, "DATETIME_FORMAT"), local.strftime("%d.%m.%Y %H:%M")}
            assert row["time"] in visible_dates, row


@pytest.mark.parametrize("device_timezone", ["UTC", "America/Los_Angeles", "Pacific/Auckland"])
def test_same_contact_shows_the_same_time_online_and_offline(
    browser, base_url, e2e_env, timed_contacts, device_timezone
):
    person, contacts = timed_contacts
    with parity_context(browser, base_url, e2e_env, width=390, timezone_id=device_timezone) as page:
        _expect_feed_clocks(page, base_url, contacts)
        path = f"/clients/{person['pk']}/"
        page.goto(f"{base_url}{path}", wait_until="domcontentloaded")
        take_offline_from_dossier(page)
        _expect_dossier_clocks(describe_dossier(page)["chronicle"], contacts)

        go_cold_offline(page, base_url, path)
        expect_offline_shell(page)
        expect(page.get_by_test_id("offline-event")).to_have_count(len(contacts))
        _expect_dossier_clocks(describe_dossier(page)["chronicle"], contacts)
        _expect_feed_clocks(page, base_url, contacts, offline=True)
