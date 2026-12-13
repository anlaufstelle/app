"""E2E: optional due time of a task, online at 390 px and offline (Refs #3179).

Online, a task is created with a time through the form; the inbox lists the
all-day task of that day first, then the tasks by time, and shows the time
next to the deadline. Offline, the cached task list keeps the same order, and
a task created in the offline dossier carries its time to the server.

Run serially, like every browser test.
"""

from __future__ import annotations

import re
import time
import uuid
from contextlib import suppress

import pytest
from playwright.sync_api import expect

from ._date_helpers import fill_date
from ._helpers import SHELL_TIMEOUT_SECONDS, run_child
from ._helpers import do_real_login as _do_real_login
from ._helpers import python_bin as _python
from ._helpers import wait_for_active_service_worker as _wait_for_active_service_worker

pytestmark = pytest.mark.e2e

MOBILE = {"width": 390, "height": 844}


def _shell(e2e_env, script):
    out = run_child(
        [_python(), "src/manage.py", "shell", "--no-imports", "-c", script],
        env=e2e_env,
        check=True,
        timeout=SHELL_TIMEOUT_SECONDS,
    )
    return [line for line in out.stdout.strip().splitlines() if line.strip()]


def _seed_tasks(e2e_env, tag, specs, *, with_client=False):
    """Create open tasks for miriam due tomorrow; return (tomorrow ISO, client pk)."""
    rows = ", ".join(f"({title!r}, {due_time!r}, {priority!r})" for title, due_time, priority in specs)
    script = (
        "import datetime;"
        " from django.utils import timezone;"
        " from core.models import Client, Facility, WorkItem;"
        " from core.models.user import User;"
        " f = Facility.objects.get(name='Hauptstelle');"
        " u = User.objects.get(username='miriam');"
        " day = timezone.localdate() + datetime.timedelta(days=1);"
        f" c = Client.objects.create(facility=f, contact_stage='identified', pseudonym='E2E-Zeit-{tag}',"
        f"  created_by=u) if {with_client!r} else None;"
        f" rows = [{rows}];"
        " [WorkItem.objects.create(facility=f, client=c, created_by=u, assigned_to=u, title=title,"
        "  item_type='task', status='open', priority=priority, due_date=day,"
        "  due_time=datetime.time.fromisoformat(t) if t else None) for title, t, priority in rows];"
        " print(day.isoformat()); print(c.pk if c else '-')"
    )
    lines = _shell(e2e_env, script)
    return lines[-2], (lines[-1] if with_client else "")


def _server_due(e2e_env, title):
    return _shell(
        e2e_env,
        "from core.models import WorkItem;"
        f" w = WorkItem.objects.filter(title={title!r}).first();"
        " print(f'{w.due_date}|{w.due_time}' if w else 'MISSING')",
    )[-1]


def test_create_with_time_and_list_order_at_390px(staff_page, base_url, e2e_env):
    page = staff_page
    page.set_viewport_size(MOBILE)
    tag = uuid.uuid4().hex[:6]
    tomorrow, _ = _seed_tasks(
        e2e_env, tag, [(f"Zeit {tag} 16:45", "16:45", "urgent"), (f"Zeit {tag} ganztägig", None, "normal")]
    )
    title = f"Zeit {tag} 09:30"

    page.goto(f"{base_url}/workitems/new/")
    page.wait_for_load_state("domcontentloaded")
    expect(page.locator("label[for='id_due_time']")).to_contain_text("Uhrzeit")
    expect(page.get_by_text("Optional. Ohne Uhrzeit gilt die Aufgabe für den ganzen Tag.")).to_be_visible()
    page.select_option("select[name='item_type']", value="task")
    page.fill("input[name='title']", title)
    page.select_option("select[name='priority']", value="normal")
    fill_date(page, "input[name='due_date']", tomorrow)
    fill_date(page, "input[name='due_time']", "09:30")
    page.get_by_role("button", name="Speichern").click()
    page.wait_for_url(re.compile(r"/workitems/$"))
    assert _server_due(e2e_env, title) == f"{tomorrow}|09:30:00"

    page.goto(f"{base_url}/workitems/?due=next7")
    rows = page.locator("[id^='workitem-']", has_text=f"Zeit {tag}")
    expect(rows).to_have_count(3)
    texts = rows.all_inner_texts()
    assert [next(t for t in ("ganztägig", "09:30", "16:45") if f"{tag} {t}" in text) for text in texts] == [
        "ganztägig",
        "09:30",
        "16:45",
    ]
    assert "Morgen · 09:30 Uhr" in texts[1]
    assert "Morgen ·" not in texts[0]
    assert page.evaluate("document.documentElement.scrollWidth") <= MOBILE["width"]

    rows.filter(has_text=title).get_by_role("link", name=title, exact=True).click()
    expect(page.locator("main")).to_contain_text("Morgen · 09:30 Uhr")


def test_offline_list_order_and_create_with_time(browser, base_url, e2e_env):
    tag = uuid.uuid4().hex[:6]
    tomorrow, client_pk = _seed_tasks(
        e2e_env,
        tag,
        [
            (f"Zeit {tag} 14:30", "14:30", "urgent"),
            (f"Zeit {tag} ganztägig", None, "normal"),
            (f"Zeit {tag} 08:05", "08:05", "normal"),
        ],
        with_client=True,
    )
    title = f"Zeit {tag} offline 07:15"
    context = browser.new_context(locale="de-DE", viewport=MOBILE)
    page = context.new_page()
    page.set_default_timeout(30000)
    try:
        _do_real_login(page, base_url)
        _wait_for_active_service_worker(page)
        cached = page.evaluate(
            """async (pk) => {
                const resp = await fetch(`/api/v1/offline/bundle/client/${pk}/`, {
                    headers: {Accept: 'application/json'},
                });
                if (!resp.ok) return false;
                await window.offlineStore.saveClientBundle(await resp.json());
                return true;
            }""",
            client_pk,
        )
        assert cached
        page.context.set_offline(True)
        page.evaluate("window.dispatchEvent(new Event('offline'))")

        page.goto(f"{base_url}/workitems/?assigned_to=all&due=next7", wait_until="domcontentloaded")
        rows = page.locator("[data-testid='offline-workitem-row']", has_text=f"Zeit {tag}")
        expect(rows).to_have_count(3)
        texts = rows.all_inner_texts()
        assert [next(t for t in ("ganztägig", "08:05", "14:30") if f"{tag} {t}" in text) for text in texts] == [
            "ganztägig",
            "08:05",
            "14:30",
        ]
        assert "· 08:05 Uhr" in texts[1]

        page.goto(f"{base_url}/offline/clients/{client_pk}/", wait_until="domcontentloaded")
        page.get_by_test_id("offline-client-view").wait_for(state="visible", timeout=15000)
        page.get_by_test_id("offline-new-workitem-btn").click()
        page.get_by_test_id("offline-wi-create-form").wait_for(state="visible", timeout=10000)
        page.get_by_test_id("offline-wi-input-title").fill(title)
        fill_date(page, "[data-testid='offline-wi-create-form'] [data-testid='offline-wi-input-due_time']", "07:15")
        page.get_by_test_id("offline-wi-create-save").click()
        time_error = page.locator("#wi-error-offline-wi-create-due-time")
        expect(time_error).to_be_visible()
        expect(page.get_by_test_id("workitem-unsynced-badge")).to_have_count(0)

        fill_date(page, "[data-testid='offline-wi-create-form'] [data-testid='offline-wi-input-due_date']", tomorrow)
        page.get_by_test_id("offline-wi-create-save").click()
        card = page.get_by_test_id("offline-workitem").filter(has_text=title)
        expect(card).to_contain_text("· 07:15 Uhr")

        page.context.set_offline(False)
        page.evaluate("window.dispatchEvent(new Event('online'))")
        deadline = time.time() + 20
        value = "MISSING"
        while time.time() < deadline and value != f"{tomorrow}|07:15:00":
            value = _server_due(e2e_env, title)
            time.sleep(1)
        assert value == f"{tomorrow}|07:15:00"
    finally:
        with suppress(Exception):
            page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
        context.close()
