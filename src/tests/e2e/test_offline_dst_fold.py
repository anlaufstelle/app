"""E2E-Spec: doppelte Stunde in der Offline-Erfassung (Refs #2187).

Laeuft seriell unter dem globalen E2E-Lock.
"""

from __future__ import annotations

import uuid
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from playwright.sync_api import expect

from ._date_helpers import date_field, fill_date
from ._helpers import SHELL_TIMEOUT_SECONDS, run_child
from ._helpers import do_real_login as _do_real_login
from ._helpers import python_bin as _python
from ._helpers import wait_for_active_service_worker as _wait_for_active_service_worker
from .test_offline_create_shell_journeys import _wait_until

pytestmark = pytest.mark.e2e

AMBIGUOUS_WALL_CLOCK = "2026-10-25T02:30"
UNAMBIGUOUS_WALL_CLOCK = "2026-10-25T03:30"
DST_AMBIGUOUS_MESSAGE = "Diese Uhrzeit gibt es am Rückfalltag zweimal — bitte Sommer- oder Winterzeit wählen."


def _shell(e2e_env, script):
    result = run_child(
        [_python(), "src/manage.py", "shell", "--no-imports", "-c", script],
        env=e2e_env,
        check=True,
        timeout=SHELL_TIMEOUT_SECONDS,
    )
    return [line for line in result.stdout.strip().splitlines() if line.strip()]


def _seed_client(e2e_env):
    suffix = uuid.uuid4().hex[:8]
    script = (
        "from core.models import Client, Facility;"
        " from core.models.user import User;"
        " f = Facility.objects.get(name='Hauptstelle');"
        " u = User.objects.get(username='miriam');"
        " c = Client.objects.create(facility=f, contact_stage='identified',"
        f"  pseudonym='E2E-DST-{suffix}', created_by=u);"
        " print(c.pk)"
    )
    return _shell(e2e_env, script)[-1]


def _cache_facility_bundle(page):
    """Metadaten der Hauptstelle für die pk-lose Shell verschlüsselt cachen."""
    return page.evaluate(
        """async () => {
            const response = await fetch('/api/v1/offline/bundle/facility/', {
                headers: {Accept: 'application/json'},
            });
            if (!response.ok) return {ok: false, status: response.status};
            const bundle = await response.json();
            await window.offlineStore.saveFacilityBundle(bundle);
            return {ok: true, documentTypes: (bundle.document_types || []).length};
        }"""
    )


def _cache_client_bundle(page, client_pk):
    return page.evaluate(
        """async (pk) => {
            const response = await fetch(`/api/v1/offline/bundle/client/${pk}/`, {
                headers: {Accept: 'application/json'},
            });
            if (!response.ok) return {ok: false, status: response.status};
            const bundle = await response.json();
            await window.offlineStore.saveClientBundle(bundle);
            return {ok: true};
        }""",
        client_pk,
    )


def _open_offline_create_shell(page, base_url, *, sign_in=True):
    """Als Seed-Admin der Hauptstelle Bundle cachen und kalt-offline öffnen."""
    if sign_in:
        _do_real_login(page, base_url, username="admin")
    cached = _cache_facility_bundle(page)
    assert cached["ok"], f"Facility-Bundle-Cache fehlgeschlagen: {cached!r}"
    assert cached["documentTypes"] > 0, "Hauptstellen-Bundle trägt keine Dokumentationstypen"
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    _wait_for_active_service_worker(page)
    page.context.set_offline(True)
    page.evaluate("window.dispatchEvent(new Event('offline'))")
    page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")
    expect(page.locator('[data-testid="offline-event-create-form"]')).to_be_visible(timeout=15000)


def _unsynced_event_count(page):
    return page.evaluate("window.offlineStore.countUnsyncedEvents()")


def _fill_and_submit(page, occurred_at):
    page.locator('[data-testid="offline-event-create-doctype"]').select_option(label="Kontakt")
    fill_date(page, '[data-testid="offline-event-create-occurred-at"]', occurred_at)
    page.locator('[data-testid="offline-event-create-save"]').click()


def _purge_offline(page):
    with suppress(Exception):
        page.evaluate("async () => { await window.offlineStore?.purgeAll?.(); }")


@pytest.mark.parametrize("device_timezone", ["UTC", "America/Los_Angeles"])
def test_offline_contact_uses_application_timezone(browser, base_url, e2e_env, device_timezone):
    berlin = ZoneInfo("Europe/Berlin")
    occurred_at = '[data-testid="offline-event-create-occurred-at"]'
    with browser.new_context(locale="de-DE", timezone_id=device_timezone) as context:
        page = context.new_page()
        _do_real_login(page, base_url, username="admin")

        def assert_current_application_time(selector, before):
            transport = date_field(page, selector).locator("xpath=../following-sibling::input[1]")
            value = datetime.fromisoformat(transport.input_value()).replace(tzinfo=berlin)
            assert before.replace(second=0, microsecond=0) <= value <= datetime.now(berlin)

        before = datetime.now(berlin)
        page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")
        assert_current_application_time("#id_occurred_at", before)
        before = datetime.now(berlin)
        _open_offline_create_shell(page, base_url, sign_in=False)
        assert_current_application_time(occurred_at, before)

        assert page.evaluate("window.offlineFormFields.formatTs('2026-08-05T22:04:59Z')") == "06.08.2026 00:04"
        assert page.evaluate("window.offlineFormFields.formatDate('2026-08-06')") == "06.08.2026"
        midnight = (datetime.now(berlin) - timedelta(days=1)).date().isoformat() + "T00:04"
        _fill_and_submit(page, midnight)
        expect(page.get_by_test_id("offline-event-create-saved")).to_be_visible()
        queued = page.evaluate(
            "async () => (await window.offlineStore.listModifiedEvents()).find(row => row.localStatus === 'new').data"
        )
        assert queued["occurredAt"] == midnight
        context.set_offline(False)
        page.goto(f"{base_url}/", wait_until="domcontentloaded")

        utc = datetime.fromisoformat(midnight).replace(tzinfo=berlin).astimezone(UTC)
        key = queued["idempotencyKey"]
        script = (
            "from datetime import datetime; from core.models import Event;"
            f" print(Event.objects.filter(idempotency_key={key!r},"
            f" occurred_at=datetime.fromisoformat({utc.isoformat()!r})).exists())"
        )
        _wait_until(lambda: _shell(e2e_env, script)[-1] == "True", desc="der erwartete UTC-Zeitpunkt wurde gespeichert")


def test_legacy_offline_contact_replays_without_a_device_timezone_conversion(browser, base_url, e2e_env):
    """Replay a v0.99.12 queue entry with a Berlin wall time and no fold (Refs #2982)."""
    berlin = ZoneInfo("Europe/Berlin")
    wall_time = (datetime.now(berlin) - timedelta(days=1)).date().isoformat() + "T00:04"
    expected_utc = datetime.fromisoformat(wall_time).replace(tzinfo=berlin).astimezone(UTC)
    document_type = _shell(
        e2e_env,
        "from core.models import DocumentType;"
        " print(DocumentType.objects.get(facility__name='Hauptstelle', slug='kontakt').pk)",
    )[-1]
    key = str(uuid.uuid4())
    legacy = {
        "pk": str(uuid.uuid4()),
        "clientPk": "",
        "occurredAt": wall_time,
        "localStatus": "new",
        "data": {
            "formData": {"dauer": "4"},
            "documentTypePk": document_type,
            "documentTypeName": "Kontakt",
            "casePk": "",
            "occurredAt": wall_time,
            "createdAt": expected_utc.isoformat(),
            "idempotencyKey": key,
            "lastEditedAt": int(expected_utc.timestamp() * 1000),
        },
    }

    with browser.new_context(locale="de-DE", timezone_id="America/Los_Angeles") as context:
        page = context.new_page()
        _open_offline_create_shell(page, base_url)
        page.evaluate("record => window.offlineStore.saveOfflineEdit(record)", legacy)
        assert _unsynced_event_count(page) == 1

        context.set_offline(False)
        page.goto(f"{base_url}/", wait_until="domcontentloaded")

        script = (
            "from datetime import datetime; from core.models import Event;"
            f" print(Event.objects.filter(idempotency_key={key!r},"
            f" occurred_at=datetime.fromisoformat({expected_utc.isoformat()!r})).exists())"
        )
        _wait_until(lambda: _shell(e2e_env, script)[-1] == "True", desc="alter Warteschlangeneintrag gespeichert")
        _wait_until(lambda: _unsynced_event_count(page) == 0, desc="alter Warteschlangeneintrag bestätigt")


class TestOfflineDoubleHour:
    @pytest.mark.parametrize("fold", ["0", "1"])
    def test_ambiguous_hour_requires_a_choice_and_stores_either_fold(self, browser, base_url, e2e_env, fold):
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _open_offline_create_shell(page, base_url)
            count_before = _unsynced_event_count(page)

            _fill_and_submit(page, AMBIGUOUS_WALL_CLOCK)

            alert = page.locator("#offline-event-occurred-at-error")
            expect(alert).to_be_visible()
            expect(alert).to_have_attribute("role", "alert")
            expect(alert).to_have_text(DST_AMBIGUOUS_MESSAGE)
            choice = page.get_by_label("Welche der beiden Stunden?")
            expect(choice).to_be_focused()
            expect(choice).to_have_attribute("aria-describedby", "offline-event-occurred-at-error")
            expect(choice).to_have_attribute("aria-invalid", "true")
            expect(page.get_by_test_id("offline-event-create-saved")).to_have_count(0)
            assert _unsynced_event_count(page) == count_before

            choice.select_option(fold)
            page.get_by_test_id("offline-event-create-save").click()
            expect(page.get_by_test_id("offline-event-create-saved")).to_be_visible()
            assert _unsynced_event_count(page) == count_before + 1

            queued = page.evaluate(
                """async () => (await window.offlineStore.listModifiedEvents())
                    .find(row => row.localStatus === 'new')?.data"""
            )
            assert queued
            replay_key = queued["idempotencyKey"]
            assert queued["occurredAt"] == AMBIGUOUS_WALL_CLOCK
            assert queued["occurredAtFold"] == fold

            context.set_offline(False)
            page.goto(f"{base_url}/", wait_until="domcontentloaded")
            berlin = ZoneInfo("Europe/Berlin")
            wall_time = datetime.fromisoformat(AMBIGUOUS_WALL_CLOCK)
            utc = wall_time.replace(tzinfo=berlin, fold=int(fold)).astimezone(UTC)
            script = (
                "from datetime import datetime; from core.models import Event; "
                f"events = Event.objects.filter(idempotency_key={replay_key!r}); "
                f"print(events.count(), events.filter(occurred_at=datetime.fromisoformat({utc.isoformat()!r})).count())"
            )
            _wait_until(lambda: _shell(e2e_env, script)[-1] == "1 1", desc="gewählte Stunde einmal in UTC gespeichert")
            _wait_until(lambda: _unsynced_event_count(page) == count_before, desc="Offline-Eintrag bestätigt")
        finally:
            _purge_offline(page)
            context.close()

    def test_unambiguous_hour_stores_normally(self, browser, base_url):
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _open_offline_create_shell(page, base_url)
            count_before = _unsynced_event_count(page)

            _fill_and_submit(page, UNAMBIGUOUS_WALL_CLOCK)

            expect(page.locator('[data-testid="offline-event-create-saved"]')).to_be_visible()
            expect(page.locator("#offline-event-occurred-at-error")).not_to_be_visible()
            assert _unsynced_event_count(page) == count_before + 1
        finally:
            _purge_offline(page)
            context.close()

    def test_ambiguous_hour_offers_a_choice_inside_offline_client_record(self, browser, base_url, e2e_env):
        client_pk = _seed_client(e2e_env)
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url, username="miriam")
            assert _cache_client_bundle(page, client_pk)["ok"], "Klient-Bundle-Cache fehlgeschlagen"
            page.goto(f"{base_url}/", wait_until="domcontentloaded")
            _wait_for_active_service_worker(page)
            page.context.set_offline(True)
            page.evaluate("window.dispatchEvent(new Event('offline'))")
            page.goto(f"{base_url}/clients/{client_pk}/", wait_until="domcontentloaded")
            expect(page.locator('[data-testid="offline-client-view"]')).to_be_visible()

            count_before = _unsynced_event_count(page)
            page.locator('[data-testid="offline-new-event-btn"]').click()
            page.locator('[data-testid="offline-create-doctype"]').select_option(label="Kontakt")
            fill_date(page, '[data-testid="offline-create-occurred-at"]', AMBIGUOUS_WALL_CLOCK)
            page.locator('[data-testid="offline-create-save"]').click()

            alert = page.locator("#offline-create-occurred-at-error")
            expect(alert).to_be_visible()
            expect(alert).to_have_attribute("role", "alert")
            expect(alert).to_have_text(DST_AMBIGUOUS_MESSAGE)
            choice = page.get_by_label("Welche der beiden Stunden?")
            expect(choice).to_be_focused()
            expect(choice).to_have_attribute("aria-describedby", "offline-create-occurred-at-error")
            expect(choice).to_have_attribute("aria-invalid", "true")
            assert _unsynced_event_count(page) == count_before
            choice.select_option("1")
            page.get_by_test_id("offline-create-save").click()
            expect(page.get_by_test_id("offline-create-doctype")).to_be_hidden()
            assert _unsynced_event_count(page) == count_before + 1
        finally:
            _purge_offline(page)
            context.close()
