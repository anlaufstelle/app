"""E2E-Tests fuer Schnellerfassung und Auto-Save.

Testet:
- Event-Erstellung in unter 30 Sekunden (Zeitmessung)
- Tastatur-Navigation im Autocomplete-Dropdown
- Auto-Save: Formulardaten werden in localStorage gesichert und wiederhergestellt
- Nach Submit ist localStorage leer
"""

import os
import re
import time

import pytest
from playwright.sync_api import expect

from ._helpers import (
    SHELL_TIMEOUT_SECONDS,
    django_shell,
    do_real_login,
    run_child,
    tally_tile,
    wait_until,
    wait_until_htmx_bound,
)

pytestmark = pytest.mark.e2e


class TestSchnellerfassung:
    """Event-Erstellung soll in unter 30 Sekunden moeglich sein."""

    def test_event_creation_under_30_seconds(self, authenticated_page, base_url):
        """Typischer Kontakt (Dokumenttyp + Klientel + Speichern) in unter 30 Sekunden."""
        page = authenticated_page

        start = time.monotonic()

        page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")

        # Dokumentationstyp waehlen
        page.select_option("select[name='document_type']", label="Kontakt")
        page.wait_for_load_state("domcontentloaded")

        # Klientel per Autocomplete waehlen
        autocomplete = page.locator("input[placeholder='Pseudonym eingeben...']")
        autocomplete.fill("Stern")
        page.locator("button:has-text('Stern-42')").wait_for(state="visible", timeout=5000)
        page.locator("button:has-text('Stern-42')").click()

        # Absenden
        page.locator("#event-submit-btn").click()
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))

        elapsed = time.monotonic() - start

        assert re.search(r"/events/[0-9a-f-]+/$", page.url), "Sollte zur Event-Detailseite weiterleiten"
        assert elapsed < 30, f"Erfassung dauerte {elapsed:.1f}s — Ziel ist unter 30 Sekunden"

    def test_keyboard_navigation_autocomplete(self, authenticated_page, base_url):
        """Autocomplete-Dropdown laesst sich mit Pfeiltasten und Enter bedienen."""
        page = authenticated_page

        page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")

        autocomplete = page.locator("input[placeholder='Pseudonym eingeben...']")
        autocomplete.fill("Stern")

        # Warten bis Dropdown sichtbar und mindestens ein Ergebnis da ist.
        page.locator("#client-autocomplete-list").wait_for(state="visible", timeout=5000)
        page.locator("#client-autocomplete-list button").first.wait_for(state="visible", timeout=10000)
        # Dokumentierter Ausnahmefall zur „kein wait_for_timeout"-Regel (Refs
        # #598): Alpine refetched intern nach dem 150ms-Debounce und
        # rerendert den Dropdown-Inhalt — ohne UI-Signal dafür ist eine
        # kurze Stabilisierungs-Pause nötig, sonst geht das ArrowDown an
        # ein DOM, das Alpine gleich neu aufbaut.
        page.wait_for_timeout(300)

        # Pfeil-runter + warten bis Alpine highlightet + Enter
        autocomplete.press("ArrowDown")
        page.locator("#client-autocomplete-list button.bg-accent-light").wait_for(state="visible", timeout=10000)
        autocomplete.press("Enter")

        # Dropdown sollte geschlossen sein
        page.locator("#client-autocomplete-list").wait_for(state="hidden", timeout=10000)

        # Hidden input sollte einen Wert haben
        client_value = page.locator("input[name='client']").input_value()
        assert client_value, "Klientel-ID sollte nach Tastatur-Auswahl gesetzt sein"

    def test_ctrl_enter_submits_form(self, authenticated_page, base_url):
        """Strg+Enter sendet das Formular ab."""
        page = authenticated_page

        page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")

        # Dokumentationstyp waehlen
        page.select_option("select[name='document_type']", label="Kontakt")
        page.wait_for_load_state("domcontentloaded")

        # Wait until the type fields have reloaded: saving stays blocked while
        # the reload runs, so Ctrl+Enter before that would be rejected.
        expect(page.locator("#event-submit-btn")).to_be_enabled(timeout=10000)

        # Kein Klientel ausgewaehlt → wird automatisch anonym
        # Fokus ins Formular setzen (noetig fuer Ctrl+Enter keydown Handler)
        page.locator("select[name='document_type']").focus()

        # Strg+Enter
        page.keyboard.press("Control+Enter")
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))

        assert re.search(r"/events/[0-9a-f-]+/$", page.url)

    def test_compact_layout_doctype_and_time_side_by_side(self, authenticated_page, base_url):
        """Dokumentationstyp und Zeitpunkt sind nebeneinander auf Desktop."""
        page = authenticated_page

        page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")
        page.set_viewport_size({"width": 1024, "height": 768})

        # Grid-Container sollte vorhanden sein
        grid = page.locator(".grid.grid-cols-1.sm\\:grid-cols-2")
        assert grid.count() > 0, "Grid-Layout fuer Dokumentationstyp und Zeitpunkt sollte vorhanden sein"


class TestAutoSave:
    """Auto-Save: Formulardaten verschlüsselt in IndexedDB sichern (Refs #573).

    Storage-state-Login skips the login.html bootstrap that derives the
    AES-GCM session key, so each test seeds a key explicitly before
    interacting with the form.
    """

    _JS_SETUP_KEY = """async () => {
        await window.crypto_session.ready();
        if (!window.crypto_session.hasSessionKey()) {
            await window.crypto_session.deriveSessionKey('test-pw', 'YWJjZGVmZ2hpamtsbW5vcA');
        }
    }"""
    _JS_DRAFT_KEY = """() => {
        const uid = document.body.dataset.userId || '';
        return 'autosave_' + uid + '_/events/new/';
    }"""
    _JS_CLEAR = """async () => {
        const uid = document.body.dataset.userId || '';
        const key = 'autosave_' + uid + '_/events/new/';
        if (window.offlineStore) await window.offlineStore.deleteRow('drafts', key);
        try { localStorage.removeItem(key); } catch (e) {}
    }"""
    _JS_GET = """async () => {
        const uid = document.body.dataset.userId || '';
        const key = 'autosave_' + uid + '_/events/new/';
        if (!window.offlineStore) return null;
        const row = await window.offlineStore.getDecrypted('drafts', key);
        return row ? row.data : null;
    }"""

    def _bootstrap(self, page, base_url):
        # First visit: derive a session key, then reload so autosave's init()
        # runs with isOfflineReady() == true (the storage_state login skips
        # login.html's normal key-derivation path).
        page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")
        page.wait_for_function("window.crypto_session && window.offlineStore")
        page.evaluate(self._JS_SETUP_KEY)
        page.evaluate(self._JS_CLEAR)
        page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")
        page.wait_for_function("window.crypto_session && window.offlineStore")

    def test_autosave_restores_data_after_navigation(self, authenticated_page, base_url):
        """Formulardaten werden nach Seitenverlassen wiederhergestellt (encrypted)."""
        page = authenticated_page
        self._bootstrap(page, base_url)

        # Nicht-Default-DocType waehlen (Seed setzt "Kontakt" als Default —
        # bei Restore waere der Wert identisch und das Banner erschiene nicht)
        page.select_option("select[name='document_type']", label="Krisengespräch")
        page.locator("input[name='dauer']").wait_for(state="attached", timeout=5000)

        # Feld mit abweichendem Wert fuellen (noetig damit Restore einen Unterschied erkennt)
        page.fill("input[name='dauer']", "42")

        # Auto-Save: 5s-Intervall + AES-GCM + IndexedDB. Polling-Predikate
        # auf den verschluesselten Row sind hier unzuverlaessig: ``getDecrypted``
        # diskardet bei transient-decrypt-Fail, ``db.drafts.get`` ist nicht
        # aussagekraeftig genug. #662 wurde geprueft —
        # eine fixe Pause bleibt der pragmatisch stabilste Pfad.
        page.wait_for_timeout(7000)
        stored = page.evaluate(self._JS_GET)
        assert stored is not None, "Auto-Save sollte vor Navigation Daten gespeichert haben"

        # Seite verlassen und zurueckkehren — Key ist persistent in eigener crypto-DB
        page.goto(f"{base_url}/", wait_until="domcontentloaded")
        page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")

        banner = page.locator("#autosave-restored-banner")
        banner.wait_for(state="visible", timeout=10000)
        assert banner.is_visible(), "Wiederherstellungs-Banner sollte sichtbar sein"
        assert "Entwurf wiederhergestellt" in banner.text_content()

        page.evaluate(self._JS_CLEAR)

    def test_autosave_cleared_after_submit(self, authenticated_page, base_url):
        """Nach erfolgreichem Submit ist der IndexedDB-Eintrag geloescht."""
        page = authenticated_page
        self._bootstrap(page, base_url)

        page.select_option("select[name='document_type']", label="Kontakt")
        page.wait_for_load_state("domcontentloaded")
        # "Kontakt" is preselected, so the selection alone leaves the form
        # unchanged, and an unchanged form is not stored as a draft. A typed
        # note is the input the draft has to protect until the save is confirmed.
        page.fill("textarea[name='notiz']", "Auto-Save vor Submit")

        # #662 geprueft — Polling auf encrypted IndexedDB
        # ist unzuverlaessig (siehe oben). Fixe Pause bleibt.
        page.wait_for_timeout(6000)
        stored = page.evaluate(self._JS_GET)
        assert stored is not None, "Auto-Save sollte vor Submit Daten gespeichert haben"
        assert stored["notiz"] == "Auto-Save vor Submit"

        page.locator("#event-submit-btn").click()
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))

        # IndexedDB-Draft sollte nach Submit geloescht sein. The confirming
        # detail page removes it in the asynchronous autosave start, so poll.
        assert wait_until(page, lambda: page.evaluate(self._JS_GET) is None, timeout_ms=15000), (
            "Draft sollte nach Submit geloescht sein"
        )

    def test_autosave_banner_dismissable(self, authenticated_page, base_url):
        """Wiederherstellungs-Banner laesst sich schliessen."""
        page = authenticated_page
        self._bootstrap(page, base_url)

        # Daten mit abweichendem (Nicht-Default) Dokumenttyp eingeben
        page.select_option("select[name='document_type']", label="Krisengespräch")
        page.locator("input[name='dauer']").wait_for(state="attached", timeout=5000)
        page.fill("input[name='dauer']", "17")

        # Auto-Save triggern
        page.wait_for_function(
            """async () => {
                const uid = document.body.dataset.userId || '';
                const key = 'autosave_' + uid + '_/events/new/';
                const row = await window.offlineStore.db.drafts.get(key);
                return row !== undefined;
            }""",
            timeout=15000,
        )

        # Seite neu laden um Wiederherstellung auszuloesen
        page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")

        banner = page.locator("#autosave-restored-banner")
        if banner.count() > 0 and banner.is_visible():
            # Banner has two buttons after #625 (Verwerfen/Schließen) — hit
            # „Schließen" explicitly so the dismiss path is tested, not discard.
            page.locator('#autosave-restored-banner button:has-text("Schließen")').click()
            page.locator("#autosave-restored-banner").wait_for(state="hidden", timeout=10000)

        page.evaluate(self._JS_CLEAR)

    def test_autosave_discard_deletes_draft(self, authenticated_page, base_url):
        """„Verwerfen"-Button entfernt den Entwurf aus IndexedDB (Refs #625)."""
        page = authenticated_page
        self._bootstrap(page, base_url)

        # Abweichenden Dokumenttyp waehlen + Feld fuellen, damit ein Draft entsteht
        page.select_option("select[name='document_type']", label="Krisengespräch")
        page.locator("input[name='dauer']").wait_for(state="attached", timeout=5000)
        page.fill("input[name='dauer']", "23")

        # #662 geprueft — Polling auf encrypted IndexedDB
        # ist unzuverlaessig (siehe Predikat-Diskussion oben). Fixe Pause.
        page.wait_for_timeout(7000)
        assert page.evaluate(self._JS_GET) is not None, "Draft sollte vor Navigation gespeichert sein"

        # Navigate away + zurueck, damit autosave.init() frisch laeuft und das Banner zeigt
        page.goto(f"{base_url}/", wait_until="domcontentloaded")
        page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")

        banner = page.locator("#autosave-restored-banner")
        banner.wait_for(state="visible", timeout=10000)

        # Discard-Handler in autosave.js setzt window.location.href = pathname,
        # also Page-Reload zur SELBEN URL. ``wait_for_url(target_url)`` erkennt
        # das nicht als Navigation (Target = aktuelle URL) und kehrt sofort
        # zurück; nachfolgende ``page.evaluate`` läuft dann während der noch
        # laufenden Reload-Navigation und scheitert mit
        # "Execution context was destroyed". ``expect_navigation`` hingegen
        # synchronisiert auf das ``framenavigated``-Event auch bei Same-URL.
        with page.expect_navigation(wait_until="domcontentloaded"):
            page.locator('[data-testid="autosave-discard"]').click()

        # Nach dem Discard darf kein Draft mehr existieren
        stored = page.evaluate(self._JS_GET)
        assert stored is None, "Draft sollte nach Verwerfen geloescht sein"

        # Und es darf kein Banner mehr erscheinen
        assert page.locator("#autosave-restored-banner").count() == 0, (
            "Banner darf nach Verwerfen + Reload nicht wieder erscheinen"
        )

    def test_template_remove_link_clears_draft(self, authenticated_page, base_url, e2e_env):
        """„Vorlage entfernen" löscht den Draft, sodass kein Restore passiert (Refs #625).

        Ohne Draft-Clear würde autosave.js nach dem Sprung zurück auf
        /events/new/ (ohne ?template=) den alten Draft wieder laden und so
        den „leeren" Zustand verfälschen.
        """
        import sys

        python = ".venv/bin/python" if os.path.exists(".venv/bin/python") else sys.executable

        tpl_id_proc = run_child(
            [
                python,
                "src/manage.py",
                "shell",
                "--no-imports",
                "-c",
                (
                    "from core.models import DocumentType, Facility, QuickTemplate;"
                    " f = Facility.objects.get(name='Hauptstelle');"
                    " dt = DocumentType.objects.get(facility=f, name='Kontakt');"
                    " tpl, _ = QuickTemplate.objects.get_or_create("
                    "  facility=f, document_type=dt, name='E2E Remove-Link',"
                    "  defaults={'prefilled_data': {'dauer': 55}, 'is_active': True},"
                    " );"
                    " tpl.prefilled_data = {'dauer': 55};"
                    " tpl.is_active = True;"
                    " tpl.save();"
                    " print(tpl.pk)"
                ),
            ],
            env=e2e_env,
            check=False,
            timeout=SHELL_TIMEOUT_SECONDS,
        )
        tpl_id = tpl_id_proc.stdout.strip().splitlines()[-1]
        assert tpl_id, f"Template-PK konnte nicht erzeugt werden: {tpl_id_proc.stderr}"

        self._bootstrap(page=authenticated_page, base_url=base_url)
        page = authenticated_page

        # 1) Alten Draft auf /events/new/ anlegen (abweichend vom Template)
        page.select_option("select[name='document_type']", label="Kontakt")
        page.locator("input[name='dauer']").wait_for(state="attached", timeout=5000)
        page.fill("input[name='dauer']", "13")
        # #662 geprueft — fixe Pause bleibt.
        page.wait_for_timeout(7000)
        assert page.evaluate(self._JS_GET) is not None, "Draft sollte vor Template-Anwendung gespeichert sein"

        # 2) Template anwenden: dauer=55, data-autosave-server-prefilled aktiv
        page.goto(f"{base_url}/events/new/?template={tpl_id}", wait_until="domcontentloaded")
        assert page.locator("input[name='dauer']").input_value() == "55"

        # 3) „Vorlage entfernen"-Link klicken → navigiert zu /events/new/
        page.locator('[data-testid="template-remove-link"]').click()
        page.wait_for_url(f"{base_url}/events/new/", timeout=5000)

        # 4) Draft muss weg sein — kein Banner, dauer-Feld leer
        stored = page.evaluate(self._JS_GET)
        assert stored is None, "Draft sollte nach Vorlage-Entfernen geloescht sein"
        assert page.locator("#autosave-restored-banner").count() == 0, (
            "Banner darf nach Vorlage-Entfernen nicht erscheinen"
        )

    def test_server_prefill_overrides_existing_draft(self, authenticated_page, base_url, e2e_env):
        """Quick-Template-Prefill ueberschreibt einen bestehenden Draft (Refs #625).

        Reproduziert den Bug aus #625: Ohne den Server-Prefill-Vorrang
        wuerde ``autosave.js`` den alten Draft nach dem Server-Render
        restauren und die Template-Werte kippen.
        """
        import sys

        python = ".venv/bin/python" if os.path.exists(".venv/bin/python") else sys.executable

        # QuickTemplate programmatisch anlegen (Hauptstelle, DocType „Kontakt")
        tpl_id_proc = run_child(
            [
                python,
                "src/manage.py",
                "shell",
                "--no-imports",
                "-c",
                (
                    "from core.models import DocumentType, Facility, QuickTemplate;"
                    " f = Facility.objects.get(name='Hauptstelle');"
                    " dt = DocumentType.objects.get(facility=f, name='Kontakt');"
                    " tpl, _ = QuickTemplate.objects.get_or_create("
                    "  facility=f, document_type=dt, name='E2E Prefill-Test',"
                    "  defaults={'prefilled_data': {'dauer': 77}, 'is_active': True},"
                    " );"
                    " tpl.prefilled_data = {'dauer': 77};"
                    " tpl.is_active = True;"
                    " tpl.save();"
                    " print(tpl.pk)"
                ),
            ],
            env=e2e_env,
            check=False,
            timeout=SHELL_TIMEOUT_SECONDS,
        )
        tpl_id = tpl_id_proc.stdout.strip().splitlines()[-1]
        assert tpl_id, f"Template-PK konnte nicht erzeugt werden: {tpl_id_proc.stderr}"

        self._bootstrap(page=authenticated_page, base_url=base_url)
        page = authenticated_page

        # 1) Alten Draft auf /events/new/ erzeugen (abweichend vom Template)
        page.select_option("select[name='document_type']", label="Kontakt")
        page.locator("input[name='dauer']").wait_for(state="attached", timeout=5000)
        page.fill("input[name='dauer']", "11")

        # #662 geprueft — fixe Pause bleibt.
        page.wait_for_timeout(7000)
        assert page.evaluate(self._JS_GET) is not None, "Draft sollte vor Template-Anwendung gespeichert sein"

        # 2) Template anwenden → Server rendert mit dauer=77 und data-autosave-server-prefilled
        page.goto(f"{base_url}/events/new/?template={tpl_id}", wait_until="domcontentloaded")

        dauer_value = page.locator("input[name='dauer']").input_value()
        assert dauer_value == "77", f"Server-Prefill (77) sollte den Draft (11) ueberschreiben, ist: {dauer_value!r}"

        # 3) The draft must be removed from IndexedDB. Removal runs in the
        # asynchronous autosave start (after the sync-orchestrator boot run),
        # so poll instead of reading once right after domcontentloaded.
        assert wait_until(page, lambda: page.evaluate(self._JS_GET) is None, timeout_ms=15000), (
            "Draft sollte beim Server-Prefill geloescht sein"
        )

        page.evaluate(self._JS_CLEAR)


class TestSerienerfassung:
    """Serienerfassung „Speichern & nächster Kontakt" (Refs #1349, Stufe 1).

    Für anonyme Massenkontakte (Strichlisten-Situation): der zweite Submit-Button
    speichert und öffnet direkt das nächste leere Formular mit vorgewähltem
    Dokumentationstyp — ohne Umweg über die Detailseite.
    """

    def test_save_and_new_reopens_empty_form_with_preselected_type(self, authenticated_page, base_url):
        """„Speichern & nächster Kontakt" landet wieder auf /events/new/ mit vorgewähltem Typ."""
        page = authenticated_page

        page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")

        # „Kontakt" ist anonymfähig → der Save-and-new-Button ist sichtbar.
        page.select_option("select[name='document_type']", label="Kontakt")
        page.locator("#dynamic-fields input[name='dauer']").wait_for(state="attached", timeout=5000)

        save_next = page.locator('[data-testid="event-submit-next"]')
        save_next.wait_for(state="visible", timeout=5000)
        save_next.click()

        # Redirect zurück aufs leere Formular mit ?document_type=<uuid> (nicht Detail).
        page.wait_for_url(re.compile(r"/events/new/\?document_type=[0-9a-f-]+"))
        assert "document_type=" in page.url
        assert "/events/new/" in page.url

        # Der Typ ist im neuen Formular vorgewählt.
        selected_label = page.locator("select[name='document_type'] option:checked").inner_text()
        assert selected_label.strip() == "Kontakt"

        # Das erste dynamische Feld erhält den Fokus (autofocus, CSP-konform).
        assert page.get_attribute("[autofocus]", "name") == "dauer"

    def test_save_and_new_twice_in_a_row(self, authenticated_page, base_url):
        """Zwei Kontakte hintereinander per Button — der Zähler auf der Startseite steigt um zwei."""
        page = authenticated_page

        page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")
        page.select_option("select[name='document_type']", label="Kontakt")
        page.locator("#dynamic-fields input[name='dauer']").wait_for(state="attached", timeout=5000)

        # Erster Kontakt.
        save_next = page.locator('[data-testid="event-submit-next"]')
        save_next.wait_for(state="visible", timeout=5000)
        save_next.click()
        page.wait_for_url(re.compile(r"/events/new/\?document_type=[0-9a-f-]+"))

        # Zweiter Kontakt direkt hinterher — Typ ist bereits vorgewählt.
        save_next = page.locator('[data-testid="event-submit-next"]')
        save_next.wait_for(state="visible", timeout=5000)
        save_next.click()
        page.wait_for_url(re.compile(r"/events/new/\?document_type=[0-9a-f-]+"))
        assert "document_type=" in page.url


@pytest.mark.usefixtures("steady_shift")
class TestTallyPanel:
    """Strichlisten-/Tally-Panel auf der Zeitstrom-Startseite (Refs #1349/#1906)."""

    def test_direct_increment_raises_counter(self, staff_page, base_url):
        """„+1" legt über den regulären Erfassungspfad einen anonymen Kontakt an
        und rendert den erhöhten Zählerstand als HTMX-Partial zurück."""
        page = staff_page

        page.goto(f"{base_url}/timeline/", wait_until="domcontentloaded")

        panel = page.locator('[data-testid="tally-panel"]')
        panel.wait_for(state="visible", timeout=5000)

        row = tally_tile(panel, "Kontakt")
        expect(row).to_have_count(1)
        button = row.locator('[data-testid^="tally-increment-"]')
        button.wait_for(state="visible", timeout=5000)
        dt_id = button.get_attribute("data-testid").replace("tally-increment-", "")

        count = row.locator(f'[data-testid="tally-count-{dt_id}"]')
        before = int(count.inner_text().strip())

        with page.expect_response(
            lambda response: response.request.method == "POST" and "/partials/tally/increment/" in response.url
        ) as response_info:
            button.click()
        assert response_info.value.status == 200

        # Nach dem HTMX-outerHTML-Swap zeigt derselbe Zähler einen mehr.
        expect(row.locator(f'[data-testid="tally-count-{dt_id}"]')).to_have_text(str(before + 1), timeout=5000)

    def test_number_increment_validates_then_raises_counter(self, staff_page, base_url):
        """Spritzentausch erfasst Pflichtzahlen inline und zählt erst nach gültigem POST."""
        page = staff_page
        page.goto(f"{base_url}/timeline/", wait_until="domcontentloaded")

        panel = page.locator('[data-testid="tally-panel"]')
        row = tally_tile(panel, "Spritzentausch")
        expect(row).to_have_count(1)
        button = row.locator('[data-testid^="tally-increment-"]')
        dt_id = button.get_attribute("data-testid").replace("tally-increment-", "")
        count = row.locator(f'[data-testid="tally-count-{dt_id}"]')
        before = int(count.inner_text().strip())

        with page.expect_response(
            lambda response: response.request.method == "GET" and "/partials/tally/increment/" in response.url
        ) as response_info:
            button.click()
        assert response_info.value.status == 200

        # Since #2653 the form opens as a dialog in the panel slot, outside the tile.
        form = page.locator(f'#tally-number-form-slot [data-testid="tally-inline-form-{dt_id}"]')
        expect(form).to_be_visible()
        expect(row.locator('[data-testid^="tally-inline-form-"]')).to_have_count(0)
        wait_until_htmx_bound(page, form)
        assert form.locator('input[type="number"]').evaluate_all("els => els.map(el => el.name)") == [
            "ausgabe",
            "rueckgabe",
        ]
        expect(count).to_have_text(str(before))

        form.locator('input[name="ausgabe"]').fill("1.5")
        form.locator('input[name="rueckgabe"]').fill("4")
        with page.expect_response(
            lambda response: response.request.method == "POST" and "/partials/tally/increment/" in response.url
        ) as response_info:
            form.locator(f'[data-testid="tally-submit-{dt_id}"]').click()
        assert response_info.value.status == 200

        expect(form).to_be_visible()
        expect(form.locator('input[name="ausgabe"] + p[role="alert"]')).to_be_visible()
        expect(count).to_have_text(str(before))
        wait_until_htmx_bound(page, form)

        form.locator('input[name="ausgabe"]').fill("10")
        form.locator('input[name="rueckgabe"]').fill("4")
        with page.expect_response(
            lambda response: response.request.method == "POST" and "/partials/tally/increment/" in response.url
        ) as response_info:
            form.locator(f'[data-testid="tally-submit-{dt_id}"]').click()
        assert response_info.value.status == 200

        expect(row.locator(f'[data-testid="tally-count-{dt_id}"]')).to_have_text(str(before + 1), timeout=5000)
        expect(page.locator(f'[data-testid="tally-inline-form-{dt_id}"]')).to_have_count(0)


class TestStopwatch:
    """Stopwatch at the duration field of a new contact (Refs #2783)."""

    # A measurement is a start time in localStorage; moving it back stands in for
    # the minutes that pass in a real conversation.
    _JS_MOVE_START_BACK = """(minutes) => {
        const measurement = window.stopwatch.load('dauer');
        measurement.start -= minutes * 60000;
        window.stopwatch.store('dauer', measurement);
    }"""

    def _open_contact_form(self, page, base_url):
        page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")
        page.evaluate("window.stopwatch.store('dauer', null)")
        page.select_option("select[name='document_type']", label="Kontakt")
        expect(page.locator("[data-testid='stopwatch-start']")).to_be_visible()

    def _saved_duration(self, page, e2e_env):
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))
        event_id = page.url.rstrip("/").rsplit("/", 1)[-1]
        script = (
            f"from core.models import Event; print('DAUER|', Event.objects.get(pk={event_id!r}).data_json.get('dauer'))"
        )
        line = next(ln for ln in django_shell(e2e_env, script) if ln.startswith("DAUER|"))
        return event_id, line.removeprefix("DAUER|").strip()

    def test_measurement_survives_a_reload_and_the_result_can_be_corrected(self, authenticated_page, base_url, e2e_env):
        page = authenticated_page
        self._open_contact_form(page, base_url)
        duration = page.locator("input[name='dauer']")
        expect(duration).to_have_value("15")

        page.locator("[data-testid='stopwatch-start']").click()
        page.locator("[data-testid='stopwatch-pause']").click()
        page.evaluate(self._JS_MOVE_START_BACK, 23)
        page.reload(wait_until="domcontentloaded")

        expect(page.locator("[data-stopwatch-time]")).to_have_text(re.compile(r"^23:0\d$"))
        page.locator("[data-testid='stopwatch-resume']").click()
        expect(page.locator("[data-stopwatch-since]")).to_contain_text("läuft seit")
        page.locator("[data-testid='stopwatch-stop']").click()
        expect(duration).to_have_value("23")
        expect(duration).to_be_focused()
        assert page.evaluate("window.stopwatch.load('dauer')") is None

        duration.fill("25")
        page.locator("#event-submit-btn").click()

        assert self._saved_duration(page, e2e_env)[1] == "25"

    def test_measurement_survives_session_expiry_only_for_the_same_account(self, page, base_url):
        do_real_login(page, base_url, username="miriam")
        self._open_contact_form(page, base_url)
        page.get_by_test_id("stopwatch-start").click()
        page.get_by_test_id("stopwatch-pause").click()

        page.context.clear_cookies()
        do_real_login(page, base_url, username="miriam")
        page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")
        page.select_option("select[name='document_type']", label="Kontakt")
        expect(page.get_by_test_id("stopwatch-resume")).to_be_visible()

        page.context.clear_cookies()
        do_real_login(page, base_url, username="emma")
        page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")
        page.select_option("select[name='document_type']", label="Kontakt")
        expect(page.get_by_test_id("stopwatch-start")).to_be_visible()
        assert page.evaluate("window.stopwatch.load('dauer')") is None

    def test_saving_stops_a_running_measurement_and_editing_offers_no_stopwatch(
        self, authenticated_page, base_url, e2e_env
    ):
        page = authenticated_page
        self._open_contact_form(page, base_url)

        page.locator("[data-testid='stopwatch-start']").click()
        page.evaluate(self._JS_MOVE_START_BACK, 47)
        expect(page.locator("[data-stopwatch-time]")).to_have_text(re.compile(r"^47:\d\d$"))
        page.locator("#event-submit-btn").click()

        event_id, saved = self._saved_duration(page, e2e_env)
        assert saved == "47"
        assert page.evaluate("window.stopwatch.load('dauer')") is None

        page.goto(f"{base_url}/events/{event_id}/edit/", wait_until="domcontentloaded")
        expect(page.locator("input[name='dauer']")).to_have_value("47")
        expect(page.locator("[data-stopwatch]")).to_have_count(0)

    def test_number_typed_during_the_measurement_is_kept_on_saving(self, authenticated_page, base_url, e2e_env):
        page = authenticated_page
        self._open_contact_form(page, base_url)

        page.locator("[data-testid='stopwatch-start']").click()
        page.evaluate(self._JS_MOVE_START_BACK, 47)
        page.locator("input[name='dauer']").fill("30")
        page.locator("#event-submit-btn").click()

        assert self._saved_duration(page, e2e_env)[1] == "30"
        assert page.evaluate("window.stopwatch.load('dauer')") is None

    @pytest.mark.parametrize("paused", [False, True])
    def test_save_required_duration_after_correcting_another_field(self, authenticated_page, base_url, e2e_env, paused):
        page = authenticated_page
        self._open_contact_form(page, base_url)
        duration = page.locator("input[name='dauer']")
        # The demo type makes duration optional; this case exercises a required duration field.
        duration.evaluate("(field) => { field.required = true; }")
        duration.fill("")
        occurred_at = page.locator("#id_occurred_at")
        valid_date = occurred_at.input_value()
        occurred_at.fill("kein Datum")

        page.locator("[data-testid='stopwatch-start']").click()
        page.evaluate(self._JS_MOVE_START_BACK, 23)
        if paused:
            page.locator("[data-testid='stopwatch-pause']").click()
        page.locator("#event-submit-btn").click()

        expect(duration).to_have_value("23")
        assert page.evaluate("window.stopwatch.load('dauer')") is not None
        occurred_at.fill(valid_date)
        page.locator("#event-submit-btn").click()

        assert self._saved_duration(page, e2e_env)[1] == "23"
        assert page.evaluate("window.stopwatch.load('dauer')") is None
