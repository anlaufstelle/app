"""E2E: Touch-Zielgrößen der Offline-Personenansicht (Refs #2383).

Handtest-Befund ``ZUSATZ-OFF-TOUCH`` (Meilenstein handtest #38, P3): in
``core/clients/offline_detail.html`` sind bei 390×844 und 375×812
(iPhone-UA, Touch) drei Textknöpfe zu niedrig für eine Trefferfläche —
„Bearbeiten“ je Ereignis (``offline-edit-btn-<pk>``, 62×16 px), „Aufgabe
erstellen“ (``offline-new-workitem-btn``, 133×20 px) und „Bearbeiten“ an
Aufgaben (``offline-wi-edit-btn-<pk>``, dieselbe Klasse
``text-xs text-accent hover:underline`` ohne Mindesthöhe). Projektkonvention
(WCAG 2.5.5, ``min-h-[44px] md:min-h-0`` u. a. in ``clients/list.html``,
``clients/detail.html``, ``src/tests/e2e/test_layout.py:128``): Touch-Ziele
mobil ≥ 44 px Höhe, Desktop-Layout unverändert.

Test-Technik: echtes Login (kein ``storage_state``, Muster
``test_offline_workitem_ui.py`` — ``crypto_session`` braucht den
In-Memory-Schlüssel für ``offlineStore.saveClientBundle``), Bundle-Cache
gegen die neu gesäte Person, Offline-Ansicht ONLINE öffnen (die Seite ist
ein per JS aus IndexedDB gefüllter Scaffold, kein SW-Precache-Ziel), axe-
Smoke dort ONLINE laufen lassen (``add_script_tag`` braucht das Netz),
danach ``context.set_offline(True)`` und die Einstiege zum Erfassen und Bearbeiten per
``getBoundingClientRect`` (``bounding_box()``) vermessen — deckungsgleich
mit dem Ticket-Repro „Netz trennen, Ansicht öffnen“, nur dass hier zuerst
online navigiert wird (Muster ``_open_offline_detail``/``_go_offline`` aus
``test_offline_workitem_ui.py``).

WICHTIG: E2E seriell ausführen (RAM-Limit der Container) — nicht
parallelisieren.
"""

from __future__ import annotations

import uuid
from contextlib import suppress

import pytest
from playwright.sync_api import expect

from ._axe import AXE_TAGS, run_axe
from ._helpers import SHELL_TIMEOUT_SECONDS, run_child, wait_for_active_service_worker
from ._helpers import do_real_login as _do_real_login
from ._helpers import python_bin as _python

pytestmark = pytest.mark.e2e

_IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)

_MIN_HIT_AREA_PX = 44
_DESKTOP_WIDTH = 1280
_DESKTOP_HEIGHT = 900


# ---------------------------------------------------------------------------
# Server-seitiges Seed über manage.py shell (Muster test_offline_workitem_ui.py)


def _shell(e2e_env, script):
    out = run_child(
        [_python(), "src/manage.py", "shell", "--no-imports", "-c", script],
        env=e2e_env,
        check=True,
        timeout=SHELL_TIMEOUT_SECONDS,
    )
    return [ln for ln in out.stdout.strip().splitlines() if ln.strip()]


def _seed_client_with_event_and_workitem(e2e_env):
    """Person mit einem Ereignis + einer offenen, unzugewiesenen Aufgabe —
    alle drei Touch-Ziele der Offline-Personenansicht brauchen echte
    Datensätze (Ereignis-Bearbeiten, Aufgabe-erstellen-Knopf, Aufgabe-
    Bearbeiten)."""
    marker = uuid.uuid4().hex[:8]
    script = (
        "from core.models import Client, DocumentType, Event, Facility, WorkItem;"
        " from core.models.user import User;"
        " from django.utils import timezone;"
        " f = Facility.objects.get(name='Hauptstelle');"
        " u = User.objects.get(username='miriam');"
        " dt = DocumentType.objects.get(facility=f, name='Kontakt');"
        f" c = Client.objects.create(facility=f, contact_stage='identified',"
        f"  pseudonym='E2E-Touch-{marker}', created_by=u);"
        " e = Event.objects.create(facility=f, client=c, document_type=dt,"
        "  occurred_at=timezone.now(), data_json={'notiz': 'E2E-Touch', 'dauer': 10}, created_by=u);"
        f" w = WorkItem.objects.create(facility=f, client=c, created_by=u,"
        f"  title='E2E-Touch-Aufgabe-{marker}', item_type='task', priority='normal', status='open');"
        " print(c.pk); print(e.pk); print(w.pk)"
    )
    lines = _shell(e2e_env, script)
    return lines[-3].strip(), lines[-2].strip(), lines[-1].strip()


# ---------------------------------------------------------------------------
# Browser-Helfer (Muster aus test_offline_workitem_ui.py)


def _cache_bundle(page, client_pk):
    return page.evaluate(
        """async (pk) => {
            const resp = await fetch(`/api/v1/offline/bundle/client/${pk}/`, {
                headers: {Accept: 'application/json'},
            });
            if (!resp.ok) return {ok: false, status: resp.status};
            const bundle = await resp.json();
            await window.offlineStore.saveClientBundle(bundle);
            return {ok: true};
        }""",
        client_pk,
    )


def _open_offline_detail(page, base_url, client_pk):
    page.goto(f"{base_url}/offline/clients/{client_pk}/", wait_until="domcontentloaded")
    page.locator("[data-testid='offline-client-view']").wait_for(state="visible", timeout=15000)


def _go_offline(page):
    page.context.set_offline(True)
    page.evaluate("window.dispatchEvent(new Event('offline'))")


def test_offline_case_card_identifies_the_held_case(browser, base_url, e2e_env):
    suffix = uuid.uuid4().hex[:8]
    held_title, free_title = f"Gesperrter Fall {suffix}", f"Freier Fall {suffix}"
    reason = "Interner synthetischer Prüfgrund"
    person_id = _shell(
        e2e_env,
        "from core.models import Case, Client, LegalHold, User;"
        " user = User.objects.get(username='miriam');"
        " person = Client.objects.create(facility=user.facility, created_by=user, contact_stage='identified',"
        f" pseudonym='E2E-Hold-{suffix}');"
        f" held = Case.objects.create(facility=user.facility, client=person, title={held_title!r});"
        f" Case.objects.create(facility=user.facility, client=person, title={free_title!r});"
        " LegalHold.objects.create(facility=user.facility, target_type='Case', target_id=held.pk,"
        f" created_by=User.objects.get(username='emma'), reason={reason!r});"
        " print(person.pk)",
    )[-1]

    with browser.new_context(locale="de-DE", viewport={"width": 390, "height": 844}) as context:
        page = context.new_page()
        page.set_default_timeout(15000)
        _do_real_login(page, base_url)
        wait_for_active_service_worker(page)
        assert _cache_bundle(page, person_id)["ok"]
        _go_offline(page)
        page.goto(f"{base_url}/clients/{person_id}/", wait_until="domcontentloaded")

        cases = page.get_by_test_id("offline-case-section")
        expect(cases.get_by_text(held_title, exact=True)).to_be_visible()
        expect(cases.get_by_text(free_title, exact=True)).to_be_visible()
        rows = cases.get_by_test_id("offline-case-row")
        status = rows.filter(has_text=held_title).get_by_test_id("offline-case-hold-status")
        expect(status.get_by_text("Aufbewahrungssperre (Legal Hold)", exact=True)).to_be_visible()
        expect(status.get_by_text("Schreibgeschützt", exact=True)).to_be_visible()
        expect(rows.filter(has_text=free_title).get_by_test_id("offline-case-hold-status")).to_have_count(0)
        expect(cases.get_by_text(reason, exact=True)).to_have_count(0)


class TestOfflineDetailTouchTargets:
    """Refs #2383: die Textknöpfe der Offline-Personenansicht ≥ 44 px mobil."""

    @pytest.fixture
    def mobile_context(self, browser):
        """Context mit iPhone-UA + Touch, Viewport erst je Test gesetzt (Muster
        ``test_client_detail_mobile_art18.py``). Kein ``storage_state`` — die
        Ziele leben unter ``/offline/``, das echte Login braucht den
        ``crypto_session``-Schlüssel."""
        context = browser.new_context(
            locale="de-DE",
            viewport={"width": 390, "height": 844},
            is_mobile=True,
            has_touch=True,
            device_scale_factor=2,
            user_agent=_IPHONE_UA,
        )
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            yield page
        finally:
            context.close()

    @pytest.mark.parametrize("width,height", [(390, 844), (375, 812)])
    def test_touch_targets_reach_44px_offline(self, mobile_context, base_url, e2e_env, width, height):
        page = mobile_context
        page.set_viewport_size({"width": width, "height": height})
        client_pk, event_pk, wi_pk = _seed_client_with_event_and_workitem(e2e_env)
        try:
            _do_real_login(page, base_url)
            cached = _cache_bundle(page, client_pk)
            assert cached["ok"], f"Bundle-Cache fehlgeschlagen: {cached!r}"
            _open_offline_detail(page, base_url, client_pk)

            edit_event = page.locator(f"[data-testid='offline-edit-btn-{event_pk}']")
            new_event = page.get_by_test_id("offline-new-event-btn")
            new_workitem = page.locator("[data-testid='offline-new-workitem-btn']")
            edit_workitem = page.locator(f"[data-testid='offline-wi-edit-btn-{wi_pk}']")
            edit_event.wait_for(state="visible", timeout=15000)
            new_event.wait_for(state="visible", timeout=15000)
            new_workitem.wait_for(state="visible", timeout=15000)
            edit_workitem.wait_for(state="visible", timeout=15000)

            # axe-Smoke ONLINE (add_script_tag lädt axe.min.js übers Netz;
            # a11y_baseline.json ist für diese Seite leer — jeder
            # critical/serious-Fund wäre bereits ein Fehlschlag).
            result = run_axe(page, base_url, tags=AXE_TAGS)
            blocking = result.blocking()
            assert not blocking, f"axe critical/serious auf {page.url} ({width}x{height}): {blocking}"

            _go_offline(page)
            for locator, label in (
                (edit_event, "Bearbeiten (Ereignis)"),
                (new_event, "Kontakt dokumentieren"),
                (new_workitem, "Aufgabe erstellen"),
                (edit_workitem, "Bearbeiten (Aufgabe)"),
            ):
                box = locator.bounding_box()
                assert box is not None, f"Ziel '{label}' nicht im DOM gefunden."
                assert box["height"] >= _MIN_HIT_AREA_PX, (
                    f"Trefferfläche '{label}' zu niedrig: {box['height']}px < {_MIN_HIT_AREA_PX}px "
                    f"bei {width}x{height} (WCAG 2.5.5-Zielgröße)."
                )
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")

    def test_desktop_layout_unchanged(self, browser, base_url, e2e_env):
        """Desktop-Gegenprobe: ``md:min-h-0`` setzt die Mindesthöhe ab dem
        md-Breakpoint zurück — die Ziele bleiben so kompakt wie vor dem Fix."""
        client_pk, event_pk, wi_pk = _seed_client_with_event_and_workitem(e2e_env)
        context = browser.new_context(
            locale="de-DE",
            viewport={"width": _DESKTOP_WIDTH, "height": _DESKTOP_HEIGHT},
        )
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url)
            cached = _cache_bundle(page, client_pk)
            assert cached["ok"], f"Bundle-Cache fehlgeschlagen: {cached!r}"
            _open_offline_detail(page, base_url, client_pk)

            edit_event = page.locator(f"[data-testid='offline-edit-btn-{event_pk}']")
            new_event = page.get_by_test_id("offline-new-event-btn")
            new_workitem = page.locator("[data-testid='offline-new-workitem-btn']")
            edit_workitem = page.locator(f"[data-testid='offline-wi-edit-btn-{wi_pk}']")
            edit_event.wait_for(state="visible", timeout=15000)
            new_event.wait_for(state="visible", timeout=15000)
            new_workitem.wait_for(state="visible", timeout=15000)
            edit_workitem.wait_for(state="visible", timeout=15000)

            _go_offline(page)
            for locator, label in (
                (edit_event, "Bearbeiten (Ereignis)"),
                (new_event, "Kontakt dokumentieren"),
                (new_workitem, "Aufgabe erstellen"),
                (edit_workitem, "Bearbeiten (Aufgabe)"),
            ):
                box = locator.bounding_box()
                assert box is not None, f"Ziel '{label}' nicht im DOM gefunden."
                assert box["height"] < _MIN_HIT_AREA_PX, (
                    f"Ziel '{label}' bei {_DESKTOP_WIDTH}px faelschlich auf {box['height']}px "
                    f"angehoben — md:min-h-0 muss die 44px-Mindesthoehe am Desktop zuruecksetzen."
                )
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()


@pytest.mark.parametrize("width", [390, 1280])
def test_offline_hold_after_opening_keeps_the_draft_and_marks_the_person(browser, base_url, e2e_env, width):
    """The device learns about a hold on reconnect, after a real offline edit."""
    person, event, task = _seed_client_with_event_and_workitem(e2e_env)
    note = "Local draft " + uuid.uuid4().hex[:8]
    reason = "Private reference " + uuid.uuid4().hex[:8]
    with browser.new_context(locale="de-DE", viewport={"width": width, "height": 844}) as context:
        page = context.new_page()
        page.set_default_timeout(20000)
        _do_real_login(page, base_url)
        wait_for_active_service_worker(page)
        assert _cache_bundle(page, person)["ok"]
        _go_offline(page)
        url = f"{base_url}/clients/{person}/"
        page.goto(url, wait_until="domcontentloaded")
        expect(page.get_by_test_id("offline-new-workitem-btn")).to_be_visible()
        expect(page.get_by_test_id(f"offline-wi-edit-btn-{task}")).to_be_visible()
        page.get_by_test_id(f"offline-edit-btn-{event}").click()
        page.get_by_test_id("offline-edit-input-notiz").fill(note)

        _shell(
            e2e_env,
            "from core.models import Client, LegalHold, User;"
            f" person = Client.objects.get(pk='{person}');"
            " LegalHold.objects.create(facility=person.facility, target_type='Client', target_id=person.pk,"
            f" created_by=User.objects.get(username='emma'), reason={reason!r})",
        )
        page.get_by_test_id("offline-edit-save").click()
        expect(page.get_by_test_id("event-unsynced-badge")).to_be_visible()

        with page.expect_response(
            lambda response: f"/events/{event}/edit/" in response.url and response.request.method == "POST"
        ) as sent:
            context.set_offline(False)
            page.evaluate("window.dispatchEvent(new Event('online'))")
        assert sent.value.status == 422
        event_card = page.get_by_test_id("offline-event")
        expect(event_card.get_by_test_id("event-dead-badge")).to_be_visible()
        expect(event_card.get_by_text("Ihr Entwurf bleibt auf diesem Gerät.", exact=False)).to_be_visible()
        expect(event_card.get_by_text(note, exact=True)).to_be_visible()
        assert _cache_bundle(page, person)["ok"]
        _go_offline(page)
        page.reload(wait_until="domcontentloaded")

        for area in ("offline-client-header", "offline-event", "offline-workitem"):
            badge = page.get_by_test_id(area).get_by_test_id("legal-hold-status")
            expect(badge).to_be_visible()
            expect(badge).to_contain_text("Aufbewahrungssperre (Legal Hold)")
            expect(badge).to_contain_text("Schreibgeschützt")
        expect(page.get_by_test_id(f"offline-edit-btn-{event}")).to_have_count(0)
        expect(page.get_by_test_id(f"offline-wi-edit-btn-{task}")).to_have_count(0)
        expect(page.get_by_test_id("offline-new-workitem-btn")).to_be_hidden()
        expect(page.get_by_test_id("offline-new-event-btn")).to_be_visible()
        expect(event_card.get_by_text(note, exact=True)).to_be_visible()
        expect(page.get_by_text(reason, exact=False)).to_have_count(0)
        assert page.evaluate(
            """async (pk) => {
                const entry = await window.offlineStore.getOfflineEvent(pk);
                return [entry.localStatus, entry.data.formData.notiz];
            }""",
            event,
        ) == ["dead", note]
        assert (
            _shell(
                e2e_env,
                f"from core.models import Event; print(Event.objects.get(pk='{event}').data_json['notiz'])",
            )[-1]
            == "E2E-Touch"
        )


@pytest.mark.parametrize(("kind", "width"), [("event", 390), ("workitem", 1280)])
def test_hold_during_reconnect_preserves_the_open_form_before_save(browser, base_url, e2e_env, kind, width):
    """A new snapshot can protect the record while the draft is still only in the open form."""
    person, event, task = _seed_client_with_event_and_workitem(e2e_env)
    text = "Typed locally " + uuid.uuid4().hex[:8]
    item = kind == "workitem"
    trigger = f"offline-wi-edit-btn-{task}" if item else f"offline-edit-btn-{event}"
    field = "offline-wi-input-title" if item else "offline-edit-input-notiz"
    save = "offline-wi-edit-save" if item else "offline-edit-save"
    with browser.new_context(locale="de-DE", viewport={"width": width, "height": 844}) as context:
        page = context.new_page()
        page.set_default_timeout(20000)
        _do_real_login(page, base_url)
        wait_for_active_service_worker(page)
        assert _cache_bundle(page, person)["ok"]
        _go_offline(page)
        page.goto(f"{base_url}/clients/{person}/", wait_until="domcontentloaded")
        page.get_by_test_id(trigger).click()
        entry = page.get_by_test_id(field)
        original = entry.input_value()
        entry.fill(text)
        expect(page.get_by_test_id(save)).to_be_visible()

        hold = _shell(
            e2e_env,
            "from core.models import Client, LegalHold, User;"
            f" person = Client.objects.get(pk='{person}');"
            " hold = LegalHold.objects.create(facility=person.facility, target_type='Client', target_id=person.pk,"
            " created_by=User.objects.get(username='emma'), reason='Temporary protection'); print(hold.pk)",
        )[-1]
        context.set_offline(False)
        assert _cache_bundle(page, person)["ok"]
        page.evaluate("window.dispatchEvent(new Event('offline-sync-finished'))")
        expect(page.get_by_test_id("offline-client-header").get_by_test_id("legal-hold-status")).to_be_visible()
        expect(entry).to_be_visible()
        expect(entry).to_have_value(text)
        expect(entry).to_be_disabled()
        expect(page.get_by_test_id("offline-held-draft")).to_be_visible()
        expect(page.get_by_test_id(save)).to_be_hidden()
        expect(page.get_by_test_id(trigger)).to_have_count(0)
        assert page.evaluate("async () => (await window.offlineStore.listModifiedEvents()).length") == 0

        server_value = (
            f"WorkItem.objects.get(pk='{task}').title"
            if item
            else f"Event.objects.get(pk='{event}').data_json['notiz']"
        )
        result = _shell(
            e2e_env,
            "from django.utils import timezone; from core.models import Event, LegalHold, WorkItem;"
            f" hold = LegalHold.objects.get(pk='{hold}');"
            " LegalHold.objects.filter(pk=hold.pk).update(dismissed_at=timezone.now(), dismissed_by=hold.created_by);"
            f" print({server_value})",
        )
        assert result[-1] == original
        assert _cache_bundle(page, person)["ok"]
        page.evaluate("window.dispatchEvent(new Event('offline-sync-finished'))")
        expect(page.get_by_test_id("offline-client-header").get_by_test_id("legal-hold-status")).to_have_count(0)
        expect(entry).to_have_value(text)
        expect(entry).to_be_enabled()
        expect(page.get_by_test_id(save)).to_be_visible()
        expect(page.get_by_test_id("offline-held-draft")).to_have_count(0)
