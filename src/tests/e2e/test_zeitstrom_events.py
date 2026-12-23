"""E2E-Tests: Zeitstrom, Events, Schicht-Zuordnung, Löschung.

Tests:
- Aktivitätslog-Startseite, TimeFilter, Event-Erstellung, -Bearbeitung, -Löschung
- Event erscheint im korrekten Schicht-Tab
- Event-Löschung für qualifizierte Klientel (4-Augen-Prinzip)
"""

import os
import re
from datetime import timedelta
from urllib.parse import parse_qsl, urlsplit

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from ._date_helpers import fill_date
from ._helpers import (
    SHELL_TIMEOUT_SECONDS,
    run_child,
    track_console_errors,
    wait_for_active_service_worker,
    wait_until_htmx_bound,
)
from ._selectors import open_desktop_overflow

pytestmark = pytest.mark.e2e

SUBMIT = "#main-content button[type='submit']"


def _select_doc_type_and_await_swap(page, label):
    """Dokumenttyp waehlen und den FRISCH eingeswappten Feldblock abwarten.

    Der ``document_type``-Wechsel laedt die FieldTemplate-Felder per HTMX nach
    (``hx-target=#dynamic-fields``). Die Server-Antwort allein ist noch KEIN
    Swap — deshalb erst die Alt-Knoten stempeln (das Ziel ist bereits
    server-seitig gerendert, ein nacktes Warten traefe sonst den VOR-Swap-Knoten,
    Muster ``test_file_vault.select_doc_type_and_wait``, Refs #1797), dann auf
    die Antwort warten und zuletzt darauf, dass kein gestempelter Knoten mehr
    haengt. Erst danach ist ein ``fill`` gegen einen ausstehenden Swap sicher
    (Review, Refs #1855).
    """
    page.evaluate(
        "() => document.querySelectorAll('#dynamic-fields > *').forEach((el) => el.setAttribute('data-pre-swap', '1'))"
    )
    with page.expect_response(
        lambda r: "fields" in r.url and r.request.method == "GET",
        timeout=15_000,
    ):
        page.select_option("select[name='document_type']", label=label)
    page.wait_for_selector("#dynamic-fields > [data-pre-swap]", state="detached", timeout=10_000)


def _fill_after_htmx_swap(page, selector, value):
    """Ein HTMX-nachgeladenes Feld befuellen — EINMAL, nach synchronisiertem Swap.

    Review (Refs #1855): Hier stand eine Poll-Schleife, deren
    Praedikat selbst ``fill`` aufrief und den Wert sofort danach las — sie war
    schon beim ersten Durchlauf wahr und damit gar keine Barriere gegen einen
    noch ausstehenden Swap. Die Synchronisation gehoert an den Typ-Wechsel
    (:func:`_select_doc_type_and_await_swap`); hier bleibt nur das Fuellen plus
    eine auto-wartende Wert-Assertion.
    """
    field = page.locator(selector)
    field.wait_for(state="visible", timeout=10_000)
    field.fill(value)
    expect(field).to_have_value(value, timeout=5_000)


class TestAktivitaetslogStartseite:
    """Zeitstrom mit Schichtauswahl und Schnellaktionen."""

    def test_zeitstrom_route_is_available(self, authenticated_page):
        page = authenticated_page
        assert page.url.endswith("/timeline/")
        assert page.locator("h1").inner_text() == "Zeitstrom"

    def test_shift_select_offers_every_shift(self, authenticated_page, base_url):
        page = authenticated_page
        page.goto(f"{base_url}/timeline/")
        page.wait_for_load_state("domcontentloaded")
        shift = page.get_by_test_id("zeitstrom-shift-select")
        expect(shift).to_be_visible()
        for label in ("Frühdienst", "Spätdienst", "Nachtdienst"):
            expect(shift.locator("option").filter(has_text=label)).to_have_count(1)

    def test_navigation_links(self, authenticated_page):
        page = authenticated_page
        nav = page.locator("nav[aria-label='Hauptnavigation']")
        assert nav.get_by_role("link", name="Zeitstrom", exact=True).is_visible()
        assert nav.locator("a[href='/clients/']").is_visible()


@pytest.mark.usefixtures("steady_shift")
class TestZeitstromLiveWatchCsp:
    def test_initial_watch_and_service_worker_activation_have_no_csp_errors(
        self, browser, base_url, _staff_storage_state
    ):
        """Observe the staff page from its first navigation through SW activation."""
        violations = []
        with browser.new_context(storage_state=_staff_storage_state, locale="de-DE") as context:
            context.expose_binding(
                "__recordZeitstromCspViolation",
                lambda _source, violation: violations.append(violation),
            )
            context.add_init_script("""
                document.addEventListener("securitypolicyviolation", (event) => {
                    window.__recordZeitstromCspViolation({
                        directive: event.effectiveDirective,
                        blockedURI: event.blockedURI,
                    });
                });
            """)
            # The staff_page fixture already navigates before returning, so
            # create this page here and attach both listeners before navigation.
            staff_page = context.new_page()
            errors = track_console_errors(staff_page)
            with staff_page.expect_response(
                lambda response: (
                    response.request.headers.get("x-zeitstrom-watch") == "1" and "feed_only=1" in response.url
                )
            ):
                staff_page.goto(f"{base_url}/timeline/", wait_until="domcontentloaded")
            staff_page.evaluate("() => window.zeitstromWatch.checkNow()")
            expect(staff_page.locator("#feed-list")).to_be_visible()

            # Keep collecting across any reload needed to gain SW control.
            wait_for_active_service_worker(staff_page)
            staff_page.evaluate("() => window.zeitstromWatch.checkNow()")
            staff_page.evaluate("""() => new Promise((resolve) => {
                requestAnimationFrame(() => requestAnimationFrame(resolve));
            })""")
            assert violations == [], f"CSP violations during Zeitstrom startup: {violations}"
            assert errors == [], f"Browser errors during Zeitstrom startup: {errors}"


class TestTimeFilterHTMX:
    """TimeFilter wechseln → Event-Liste aktualisiert sich (HTMX)."""

    def test_time_filter_switch_updates_event_list(self, authenticated_page, base_url):
        page = authenticated_page
        page.goto(f"{base_url}/timeline/")
        page.wait_for_load_state("domcontentloaded")
        event_list = page.locator("#feed-list")
        assert event_list.is_visible()

        shift = page.get_by_test_id("zeitstrom-shift-select")
        target = shift.locator("option").filter(has_text="Spätdienst").get_attribute("value")
        wait_until_htmx_bound(page, shift)
        page.evaluate("window.__shiftNavigationMarker = 'alive'")
        with page.expect_response(
            lambda response: "/partials/timeline/feed/" in response.url and response.status == 200
        ):
            shift.select_option(target)
        expect(shift).to_have_value(target)
        expect(event_list).to_be_visible()
        assert page.evaluate("window.__shiftNavigationMarker") == "alive"


class TestEventErstellung:
    """Event-Erstellung mit Dokumenttyp, dynamische Felder, Autocomplete, Speichern."""

    @pytest.mark.smoke
    def test_event_create_with_dynamic_fields(self, authenticated_page, base_url):
        page = authenticated_page

        # Kontakt dokumentieren → Dokumentationstyp-Auswahl → dynamische Felder
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")
        assert page.locator("h1").inner_text() == "Kontakt dokumentieren"

        # Dokumenttyp wählen → dynamische Felder laden (HTMX)
        page.select_option("select[name='document_type']", label="Kontakt")

        # HTMX lädt Felder asynchron — auf konkretes Element warten
        page.locator("label:has-text('Dauer')").wait_for(state="visible", timeout=10000)

        # Dynamische Felder sollten sichtbar sein
        assert page.locator("label:has-text('Dauer')").is_visible()
        assert page.locator("label:has-text('Notiz')").is_visible()

    @pytest.mark.smoke
    def test_client_autocomplete(self, authenticated_page, base_url):
        """Client-Autocomplete tippen → Vorschläge erscheinen."""
        page = authenticated_page
        page.goto(f"{base_url}/events/new/")

        page.select_option("select[name='document_type']", label="Kontakt")
        page.wait_for_load_state("domcontentloaded")

        # Autocomplete tippen
        autocomplete = page.locator("input[placeholder='Pseudonym eingeben...']")
        autocomplete.fill("Stern")
        # Warten auf Alpine.js Debounce (200ms) + Fetch
        suggestion = page.locator("button:has-text('Stern-42')")
        suggestion.wait_for(state="visible", timeout=5000)

        # Vorschlag sollte erscheinen
        assert suggestion.is_visible()

        # Auswählen
        page.locator("button:has-text('Stern-42')").click()
        assert autocomplete.input_value() == "Stern-42"

    @pytest.mark.smoke
    def test_event_create_with_case_assignment(self, authenticated_page, base_url):
        """Event mit Fall-Zuordnung anlegen → Detailseite zeigt Fall-Link."""
        page = authenticated_page
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")

        page.select_option("select[name='document_type']", label="Kontakt")
        page.locator("input[name='dauer']").wait_for(state="attached", timeout=5000)

        # Klientel auswählen, zu dem ein offener Fall existiert (Seed: Stern-42 → „Gesundheitsversorgung")
        autocomplete = page.locator("input[placeholder='Pseudonym eingeben...']")
        autocomplete.fill("Stern-42")
        option = page.locator("button:has-text('Stern-42')")
        option.wait_for(state="visible", timeout=5000)
        option.click()

        # Fall-Dropdown erscheint dynamisch nach Klientel-Auswahl (Refs #620).
        # Nur Fälle des ausgewählten Klientels sind drin — daher reicht der Titel.
        case_select = page.locator("select[name='case']")
        case_select.wait_for(state="visible", timeout=5000)
        case_select.select_option(label="Gesundheitsversorgung")

        page.fill("input[name='dauer']", "25")
        page.fill("textarea[name='notiz']", "E2E-Test Fall-Zuordnung")

        page.click("button:has-text('Speichern')")
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))

        # Refs #1802: der Fall steht als verlinkte Kontext-Pille im Kopf,
        # nicht mehr als Zeile in der Metadaten-<dl>.
        fall_badge = page.locator("[data-testid='context-badge-case']")
        expect(fall_badge).to_be_visible()
        expect(fall_badge).to_contain_text("Gesundheitsversorgung")
        assert re.search(r"/cases/[0-9a-f-]+/$", fall_badge.get_attribute("href"))

    def test_case_dropdown_filtered_to_selected_client(self, authenticated_page, base_url):
        """Nach Klientel-Auswahl enthält das Fall-Dropdown nur passende Fälle (Refs #620)."""
        page = authenticated_page
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")
        page.select_option("select[name='document_type']", label="Kontakt")
        page.locator("input[name='dauer']").wait_for(state="attached", timeout=5000)

        # Stern-42 hat im Seed den offenen Fall „Gesundheitsversorgung".
        autocomplete = page.locator("input[placeholder='Pseudonym eingeben...']")
        autocomplete.fill("Stern-42")
        page.locator("button:has-text('Stern-42')").first.wait_for(state="visible", timeout=5000)
        page.locator("button:has-text('Stern-42')").first.click()

        case_select = page.locator("select[name='case']")
        case_select.wait_for(state="visible", timeout=5000)
        options = case_select.locator("option")
        # Platzhalter + exakt ein passender Fall; „Wohnungssuche – Sonne-99"
        # gehört zu einem anderen Klientel und darf NICHT auftauchen.
        option_texts = options.all_inner_texts()
        assert any("Gesundheitsversorgung" in t for t in option_texts)
        assert not any("Wohnungssuche" in t for t in option_texts)

    def test_event_create_anonymous_hides_case_without_client_link(self, authenticated_page, base_url):
        """Anonymer Kontakt ohne Fall speichern → Detailseite zeigt keine Fall-Zeile."""
        page = authenticated_page
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")

        page.select_option("select[name='document_type']", label="Kontakt")
        page.locator("input[name='dauer']").wait_for(state="attached", timeout=5000)
        page.fill("input[name='dauer']", "5")

        page.click("button:has-text('Speichern')")
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))

        assert page.locator("dt:has-text('Fall')").count() == 0

    @pytest.mark.smoke
    def test_empty_number_field_renders_no_python_literal_in_detail(self, authenticated_page, base_url):
        """Zahlenfeld leer lassen → Detail-Seite zeigt keinen Python-Literal (Refs #2220).

        Der Fall aus dem Installations-Trockenlauf: Beim ersten dokumentierten
        Kontakt bleibt das optionale Zahlenfeld „Dauer" leer. Ein leeres
        ``IntegerField`` liefert ``None`` (nicht ``""`` wie ein Textfeld), und die
        Detailseite hat dieses ``None`` frueher woertlich gerendert. Seit #2244
        steht an dieser Stelle der fuer Screenreader angesagte, sichtbar leere
        Platzhalter „Nicht angegeben" — und sonst nichts.
        """
        page = authenticated_page
        page.goto(f"{base_url}/events/new/")

        _select_doc_type_and_await_swap(page, "Kontakt")
        # The package pre-fills "Dauer" with its default (15); this case needs it
        # emptied again, so the field is cleared on purpose before saving.
        _fill_after_htmx_swap(page, "textarea[name='notiz']", "E2E ohne Dauer")
        expect(page.locator("input[name='dauer']")).to_have_value("15")
        page.locator("input[name='dauer']").fill("")
        expect(page.locator("input[name='dauer']")).to_have_value("")

        page.click("button:has-text('Speichern')")
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))
        page.wait_for_load_state("domcontentloaded")

        # Anchor-then-content wie in ``test_event_save_and_appears_in_detail``.
        page.locator("dt:has-text('Dauer')").first.wait_for(state="visible", timeout=30000)
        # ``state="attached"`` statt ``visible``: der ``dd`` traegt nur den
        # sr-only-Platzhalter und hat keine sichtbare Hoehe — genau der Zustand,
        # den dieser Test als korrekt festschreibt. ``text_content`` liest den
        # Knoten unabhaengig von der Sichtbarkeit; frueher stand hier ``None``.
        dauer_value = page.locator("dt:has-text('Dauer') + dd").first
        dauer_value.wait_for(state="attached", timeout=10000)
        rendered = (dauer_value.text_content() or "").strip()
        assert rendered == "Nicht angegeben", rendered
        expect(dauer_value.locator(".sr-only")).to_have_text("Nicht angegeben")

        # Gegenprobe: Die gefuellte Nachbarzelle steht weiterhin da.
        page.locator("dl").get_by_text("E2E ohne Dauer").first.wait_for(state="visible", timeout=5000)

        # Kein ``dd`` der Seite besteht nur aus dem Literal „None".
        assert page.locator("dd").filter(has_text=re.compile(r"^\s*None\s*$")).count() == 0

    @pytest.mark.smoke
    def test_event_save_and_appears_in_detail(self, authenticated_page, base_url):
        """Event speichern → Detail-Seite mit Daten."""
        page = authenticated_page
        page.goto(f"{base_url}/events/new/")

        # Formular ausfüllen
        # document_type-Wechsel laedt die FieldTemplate-Felder per HTMX nach
        # (hx-target=#dynamic-fields). Erst den Swap synchronisieren, dann
        # fuellen — sonst kann der DOM-Swap unter CI-Last das gerade befuellte
        # Feld ersetzen (Refs #1013).
        _select_doc_type_and_await_swap(page, "Kontakt")
        _fill_after_htmx_swap(page, "input[name='dauer']", "20")
        _fill_after_htmx_swap(page, "textarea[name='notiz']", "E2E-Test Kontakt")

        # Kein Klientel ausgewählt → wird automatisch anonym

        page.click("button:has-text('Speichern')")
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))
        # ``wait_for_url`` triggert bereits am URL-Wechsel, nicht am Render-Ende.
        # Unter Stage-CI-Last (2 Worker, 367 Tests) ist der DOM-Aufbau auf der
        # Detail-Seite noch im Gang, wenn die folgenden Locator-Waits starten —
        # ohne diesen Load-State-Sync wird einer der dd:notiz-Waits zur Flake.
        page.wait_for_load_state("domcontentloaded")

        # Strukturelle Anker: erst auf dt:Notiz warten, dann den dazugehoerigen
        # dd-Inhalt pruefen. Anchor-then-content statt ungebundene dd:has-text-
        # Suche, weil letztere unter parallelem CI-Lauf zugeschlagen hat.
        page.locator("[role='alert']:has-text('Kontakt wurde dokumentiert.')").first.wait_for(
            state="visible", timeout=30000
        )
        page.locator("dt:has-text('Notiz')").first.wait_for(state="visible", timeout=30000)
        page.locator("dt:has-text('Notiz') + dd").first.wait_for(state="visible", timeout=5000)
        page.locator("dl").get_by_text("E2E-Test Kontakt").first.wait_for(state="visible", timeout=5000)
        page.locator("dl").get_by_text("Anonym").first.wait_for(state="visible", timeout=5000)

        # EventHistory-Eintrag CREATE
        page.locator("h2:has-text('Änderungshistorie')").wait_for(state="visible", timeout=10000)


class TestEventEditAndDelete:
    """Event bearbeiten und löschen."""

    def _create_identified_event(self, page, base_url):
        """Hilfsfunktion: Event für identified Client erstellen."""
        page.goto(f"{base_url}/events/new/")
        page.select_option("select[name='document_type']", label="Kontakt")
        page.wait_for_load_state("domcontentloaded")

        # Autocomplete: identifizierten Client wählen
        autocomplete = page.locator("input[placeholder='Pseudonym eingeben...']")
        autocomplete.fill("Blitz")
        # Auf die dynamisch geladene Option warten, statt auf Debounce-Timeout.
        page.wait_for_load_state("domcontentloaded")
        option = page.locator("button:has-text('Blitz-08')")
        option.wait_for(state="visible", timeout=5000)
        option.click()

        page.fill("input[name='dauer']", "10")
        page.click("button:has-text('Speichern')")
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))
        return page.url

    @pytest.mark.smoke
    def test_event_edit_creates_history(self, authenticated_page, base_url):
        """Event bearbeiten → EventHistory-Eintrag."""
        page = authenticated_page
        self._create_identified_event(page, base_url)

        # Bearbeiten
        page.click("a:has-text('Bearbeiten')")
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/edit/$"))

        page.fill("input[name='dauer']", "45")
        page.click("button:has-text('Änderungen speichern')")
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))

        # History prüfen
        assert page.locator("[role='alert']:has-text('Ereignis wurde aktualisiert.')").first.is_visible()
        assert page.locator("span:has-text('Aktualisiert')").first.is_visible()
        assert page.locator("span:has-text('Erstellt')").first.is_visible()

    @pytest.mark.smoke
    def test_event_delete_identified_direct(self, authenticated_page, base_url):
        """Event löschen (identified) → direkt gelöscht."""
        page = authenticated_page
        self._create_identified_event(page, base_url)

        # Löschen — Refs #1813: nie primär, sondern im ⋮-Menü der Aktionsleiste.
        open_desktop_overflow(page, "event").locator("[data-testid='event-action-delete']").click()
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/delete/$"))

        # Identified Client → kein 4-Augen, direkter Löschen-Button
        # (data-testid="event-delete-confirm", Refs #2167 — stabiler als der
        # Text-Selektor, an beiden Confirm-Branches identisch vergeben)
        assert page.locator('[data-testid="event-delete-confirm"]').is_visible()

        page.click('[data-testid="event-delete-confirm"]')
        page.wait_for_url(lambda url: "/events/" not in url)

        assert page.locator("[role='alert']:has-text('Ereignis wurde gelöscht.')").first.is_visible()


class TestNachtdienstShiftAssignment:
    """Event erscheint im korrekten Schicht-Tab (Refs #281)."""

    @pytest.mark.parametrize("clock", ["09:00", "16:00"])
    def test_event_appears_only_in_its_selected_shift(self, authenticated_page, base_url, clock):
        """A contact on the boundary appears only in the incoming shift."""
        page = authenticated_page
        day = (timezone.localdate() - timedelta(days=1)).isoformat()
        page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")
        page.select_option("select[name='document_type']", label="Kontakt")
        fill_date(page, "#id_occurred_at", f"{day}T{clock}")
        page.locator("#event-submit-btn").click()
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))
        event_id = page.url.rstrip("/").rsplit("/", 1)[1]

        timeline_url = f"{base_url}/timeline/?date={day}"
        page.goto(timeline_url, wait_until="domcontentloaded")
        shift = page.get_by_test_id("zeitstrom-shift-select")
        early_shift = shift.locator('option[data-label="Frühdienst"]').get_attribute("value")
        late_shift = shift.locator('option[data-label="Spätdienst"]').get_attribute("value")
        page.goto(f"{timeline_url}&time_filter={early_shift}", wait_until="domcontentloaded")
        expect(shift).to_have_value(early_shift)
        contact = page.locator(f"#feed-list button[aria-controls='event-detail-{event_id}']")
        if clock == "09:00":
            expect(contact).to_be_visible()
        else:
            expect(contact).to_have_count(0)

        def is_late_shift_response(response):
            url = urlsplit(response.url)
            params = dict(parse_qsl(url.query))
            return (
                url.path == "/partials/timeline/feed/"
                and response.status == 200
                and params.get("date") == day
                and params.get("time_filter") == late_shift
                and response.request.headers.get("x-zeitstrom-filter-transition") == "time_filter"
            )

        wait_until_htmx_bound(page, shift)
        with page.expect_response(is_late_shift_response):
            shift.select_option(late_shift)
        expect(shift).to_have_value(late_shift)
        if clock == "09:00":
            expect(contact).to_have_count(0)
        else:
            expect(contact).to_be_visible()


class TestQualifiedClientEventDeletion:
    """Event-Löschung für qualifizierten Klientel → DeletionRequest wird erstellt."""

    def _create_event_for_stern42(self, page, base_url):
        """Neues Event für Stern-42 (qualifiziert) erstellen."""
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")

        page.select_option("select[name='document_type']", label="Kontakt")
        page.wait_for_load_state("domcontentloaded")

        autocomplete = page.locator("input[placeholder='Pseudonym eingeben...']")
        autocomplete.fill("Stern")
        page.locator("button:has-text('Stern-42')").wait_for(state="visible", timeout=5000)
        page.locator("button:has-text('Stern-42')").click()

        # Refs #1349: primärer Button — SUBMIT ist auf der Event-Anlege-Seite
        # seit "Speichern & nächster Kontakt" mehrdeutig.
        page.locator("#event-submit-btn").click()
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))

        assert re.search(r"/events/[0-9a-f-]+/$", page.url)

    def test_delete_qualified_event_creates_deletion_request(self, authenticated_page, base_url):
        """Event eines qualifizierten Klientel löschen → DeletionRequest erstellt + in Liste sichtbar."""
        page = authenticated_page
        self._create_event_for_stern42(page, base_url)

        # Refs #1813: „Löschen" liegt im ⋮-Menü „Weitere Aktionen".
        open_desktop_overflow(page, "event").locator("[data-testid='event-action-delete']").click()
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/delete/$"))

        reason = "E2E-Test: Qualifizierter Klientel"
        page.locator("textarea[name='reason']").fill(reason)

        page.locator(SUBMIT).click()
        page.wait_for_url(lambda url: "/delete/" not in url)

        assert page.url == f"{base_url}/timeline/"
        assert page.locator("text=Löschantrag").first.is_visible()

        # Löschantrag erscheint in der Liste
        page.goto(f"{base_url}/deletion-requests/")
        page.wait_for_load_state("domcontentloaded")

        expect(page.get_by_role("heading", name="Löschanträge", exact=True)).to_be_visible()
        request_card = page.get_by_test_id("deletion-request-card").filter(has_text=reason).first
        expect(request_card.get_by_text("Ausstehend", exact=True)).to_be_visible()


def _create_event_for_blitz08(page, base_url, doc_type_label: str = "Kontakt") -> str:
    """Hilfsroutine: Event für identified Klient Blitz-08 anlegen, liefert Detail-URL."""
    page.goto(f"{base_url}/events/new/")
    # The form pre-renders the fields of the default type; they are disabled while the field
    # request runs and then replaced. Wait for that swap, not just for the page.
    with page.expect_response(re.compile(r"/partials/events/fields/")):
        page.select_option("select[name='document_type']", label=doc_type_label)
    expect(page.locator("#dynamic-fields-fence")).not_to_have_attribute("disabled", re.compile(r".*"))
    autocomplete = page.locator("input[placeholder='Pseudonym eingeben...']")
    autocomplete.fill("Blitz")
    option = page.locator("button:has-text('Blitz-08')").first
    option.wait_for(state="visible", timeout=5000)
    option.click()
    # „Kontakt" hat ein Pflicht-Number-Feld ``dauer``; bei anderen DocTypes
    # ggf. fülen via if-vorhanden.
    dauer = page.locator("input[name='dauer']")
    if dauer.count() > 0:
        dauer.first.fill("15")
    page.click("button:has-text('Speichern')")
    page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))
    return page.url


# Holds back the request that swaps the dynamic fields, as a slow response under CPU load does.
SLOW_FIELD_SWAP_SCRIPT = """
(() => {
    const open = XMLHttpRequest.prototype.open;
    const send = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (method, url) {
        this.__heldUrl = String(url);
        return open.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function () {
        if (this.__heldUrl.includes('/partials/events/fields/')) {
            const args = arguments;
            setTimeout(() => send.apply(this, args), 3000);
            return undefined;
        }
        return send.apply(this, arguments);
    };
})();
"""


class TestCreateEventHelperWaitsForFieldSwap:
    """The create helper must not touch the fields of the pre-rendered type while the swap runs.

    ``/events/new/`` pre-renders the fields of the default document type (``Kontakt``, with
    ``dauer``). While the field request of a type change is open the old fields are disabled
    and then replaced; a helper that reads them in that window fills a node that is about to
    go away. The slow response makes the window wide enough to hit it every time.
    """

    def test_slow_field_swap_to_a_type_without_dauer(self, lead_page, base_url):
        lead_page.add_init_script(SLOW_FIELD_SWAP_SCRIPT)

        detail_url = _create_event_for_blitz08(lead_page, base_url, doc_type_label="Medizinische Versorgung")

        assert re.search(r"/events/[0-9a-f-]+/$", detail_url)


class TestEventOptimisticLocking:
    """Refs Matrix ENT-EVT-06 — Two-Session-Konflikt beim Event-Edit."""

    def test_concurrent_edit_triggers_conflict_message(
        self, authenticated_page, base_url, browser, _login_storage_state
    ):
        page_a = authenticated_page
        detail_url = _create_event_for_blitz08(page_a, base_url)
        event_pk = re.search(r"/events/([0-9a-f-]+)/$", detail_url).group(1)
        edit_url = f"{base_url}/events/{event_pk}/edit/"

        # Session A: Edit-Form laden (snapshot v1).
        page_a.goto(edit_url, wait_until="domcontentloaded")
        v1 = page_a.locator("input[name='expected_updated_at']").get_attribute("value")
        assert v1, "Hidden expected_updated_at muss in Session A gesetzt sein."

        # Session B: zweiter Browser-Kontext mit derselben Login-Session.
        context_b = browser.new_context(storage_state=_login_storage_state, locale="de-DE")
        page_b = context_b.new_page()
        page_b.set_default_timeout(30000)
        try:
            page_b.goto(edit_url, wait_until="domcontentloaded")
            v1_b = page_b.locator("input[name='expected_updated_at']").get_attribute("value")
            assert v1_b == v1, "Beide Sessions müssen denselben v1-Timestamp sehen."

            # Session B speichert eine Änderung → updated_at rückt vor.
            page_b.fill("input[name='dauer']", "33")
            page_b.click("button:has-text('Änderungen speichern')")
            page_b.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"), timeout=10000)

            # Session A submittet mit altem v1-Snapshot → Konflikt-Flash.
            page_a.fill("input[name='dauer']", "44")
            page_a.click("button:has-text('Änderungen speichern')")
            page_a.wait_for_load_state("domcontentloaded")

            # Erwartung: Flash/Banner mit „zwischenzeitlich bearbeitet" sichtbar.
            conflict = page_a.locator(":text-matches('zwischenzeitlich bearbeitet', 'i')").first
            conflict.wait_for(state="visible", timeout=10000)
        finally:
            context_b.close()


class TestEventHighSensitivityHidden:
    """Refs Matrix ENT-EVT-07 — Staff sieht HIGH-Sensitivity-Event nicht.

    Lead legt eine ``Medizinische Versorgung``-Event (DocType-Sensitivity HIGH)
    an; Staff (ROLE_MAX_SENSITIVITY=ELEVATED) bekommt beim Detail-Aufruf 404
    (nicht 403, damit die Existenz nicht geleakt wird) und sieht das Event
    weder im Zeitstrom noch im Detail.
    """

    def test_staff_gets_404_on_high_sensitivity_event(self, lead_page, staff_page, base_url):
        page = lead_page
        # Lead legt das HIGH-DocType-Event an.
        detail_url = _create_event_for_blitz08(page, base_url, doc_type_label="Medizinische Versorgung")
        event_pk = re.search(r"/events/([0-9a-f-]+)/$", detail_url).group(1)

        # Staff versucht Direct-Access auf das Detail.
        response = staff_page.goto(f"{base_url}/events/{event_pk}/")
        assert response is not None
        assert response.status == 404, (
            f"Staff darf HIGH-Sensitivity-Event nicht sehen — erwartet 404, bekomme {response.status}."
        )

        # Im Zeitstrom darf das Event nicht in der Liste auftauchen.
        staff_page.goto(f"{base_url}/timeline/", wait_until="domcontentloaded")
        # Detail-Link mit dieser PK ist nicht im DOM.
        assert staff_page.locator(f"a[href='/events/{event_pk}/']").count() == 0, (
            "HIGH-Sensitivity-Event darf im Zeitstrom für Staff nicht erscheinen."
        )


class TestEventFieldSensitivityHidden:
    """Refs Matrix ENT-EVT-10 — Felder oberhalb der Role-Sensitivity werden ausgeblendet.

    ``Krisengespräch`` hat DocType-Sensitivity ELEVATED (für Staff sichtbar),
    aber das Feld ``Notiz (Krise)`` ist ``encrypted=True`` → field_sensitivity
    HIGH. Für Staff darf das Feld auf der Detail-Seite NICHT auftauchen.
    """

    def test_staff_does_not_see_high_field_on_elevated_event(self, lead_page, staff_page, base_url):
        page = lead_page
        page.goto(f"{base_url}/events/new/")
        page.select_option("select[name='document_type']", label="Krisengespräch")
        page.wait_for_load_state("domcontentloaded")
        autocomplete = page.locator("input[placeholder='Pseudonym eingeben...']")
        autocomplete.fill("Blitz")
        page.locator("button:has-text('Blitz-08')").first.wait_for(state="visible", timeout=5000)
        page.locator("button:has-text('Blitz-08')").first.click()

        secret_marker = "GEHEIM-NOTIZ-HIGH"
        # „Notiz (Krise)" hat slug ``notiz-krise`` — HIGH-Feld.
        page.fill("textarea[name='notiz-krise']", secret_marker)
        page.fill("input[name='dauer']", "20")
        # „Art der Krise" (select) auswählen, sonst Form-Fehler.
        page.select_option("select[name='art-der-krise']", value="psychische-krise")
        page.click("button:has-text('Speichern')")
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))
        detail_url = page.url
        event_pk = re.search(r"/events/([0-9a-f-]+)/$", detail_url).group(1)

        # Staff darf das Event sehen (DocType ist ELEVATED, Staff-Rolle erlaubt das),
        # aber das HIGH-Feld muss aus dem DOM raus sein.
        response = staff_page.goto(f"{base_url}/events/{event_pk}/")
        assert response is not None and response.status == 200, (
            f"Staff darf das ELEVATED-Event sehen, bekomme {response.status if response else 'None'}."
        )
        body = staff_page.content()
        assert secret_marker not in body, (
            f"HIGH-Field-Wert ({secret_marker!r}) darf im Staff-Detail NICHT auftauchen — "
            f"field_sensitivity-Filter greift nicht."
        )


# ---------------------------------------------------------------------------
# Refs #1983 (Folgeabdeckung aus #1961): Rollenanzeige verschlüsselter
# Event-Historie — der tatsächlich gerenderte Abschnitt „Änderungshistorie".
# ---------------------------------------------------------------------------

# Minimaler gültiger PDF-Header, damit der Magic-Bytes-Check des File-Vaults
# (libmagic, Refs #610) den Upload akzeptiert — Muster aus test_file_vault.py.
_HISTORY_PDF_BYTES = (
    b"%PDF-1.4\n"
    b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Count 0/Kids[]>>endobj\n"
    b"xref\n0 3\n0000000000 65535 f\n"
    b"trailer<</Size 3/Root 1 0 R>>\n"
    b"startxref\n9\n%%EOF\n"
)

_HISTORY_DT_NAME = "Historien-Matrix"

_RESTRICTED = "[Eingeschränkt]"
_ATTACHMENT = "[Anhang]"
_ENCRYPTED_DOTS = "●●●●●"


def _arrange_history_matrix_doc_type(e2e_env):
    """Dokumentationstyp (NORMAL) mit drei verschlüsselten Textfeldern der
    Sensibilitäten Normal/Erhöht/Hoch plus FILE-Feld per ORM-Shell anlegen.

    Der Seed bringt kein ELEVATED-verschlüsseltes Feld mit — deshalb
    ORM-Arrange (etabliertes Muster, vgl. ``test_workitem_ui._run_shell``;
    Lehre aus #1899: Arrange über die Shell statt fragiler UI-Klickstrecken).
    Liefert die generierten Slugs in Spezifikations-Reihenfolge
    (basis, stufe2, stufe3, anhang) — so hängt der Test nicht an
    Slugify-Details.
    """
    import sys

    python = ".venv/bin/python" if os.path.exists(".venv/bin/python") else sys.executable
    code = (
        "from core.models import DocumentType, DocumentTypeField, FieldTemplate, Facility\n"
        "f = Facility.objects.get(name='Hauptstelle')\n"
        "dt, _ = DocumentType.objects.get_or_create(\n"
        f"    facility=f, name='{_HISTORY_DT_NAME}',\n"
        "    defaults={'sensitivity': 'normal', 'entity_type': 'event', 'is_active': True},\n"
        ")\n"
        "specs = [\n"
        "    ('Geheim Basis', 'textarea', ''),\n"
        "    ('Geheim Stufe2', 'textarea', 'elevated'),\n"
        "    ('Geheim Stufe3', 'textarea', 'high'),\n"
        "    ('Anhang Historie', 'file', ''),\n"
        "]\n"
        "slugs = []\n"
        "for order, (name, ftype, sens) in enumerate(specs):\n"
        "    ft = FieldTemplate.objects.filter(facility=f, name=name).first()\n"
        "    if ft is None:\n"
        "        ft = FieldTemplate.objects.create(\n"
        "            facility=f, name=name, field_type=ftype, is_encrypted=True, sensitivity=sens,\n"
        "        )\n"
        "    DocumentTypeField.objects.get_or_create(\n"
        "        document_type=dt, field_template=ft, defaults={'sort_order': order},\n"
        "    )\n"
        "    slugs.append(ft.slug)\n"
        "print('SLUGS ' + ' '.join(slugs))\n"
    )
    result = run_child(
        [python, "src/manage.py", "shell", "--no-imports", "-c", code],
        env=e2e_env,
        check=False,
        timeout=SHELL_TIMEOUT_SECONDS,
    )
    assert result.returncode == 0, f"Arrange-Shell fehlgeschlagen: {result.stderr}\n{result.stdout}"
    line = [ln for ln in result.stdout.splitlines() if ln.startswith("SLUGS ")][-1]
    slugs = line.split()[1:]
    assert len(slugs) == 4, f"Erwarte 4 Feld-Slugs, bekomme: {slugs!r}"
    return slugs


class TestEventHistoryRoleVisibility:
    """Refs #1983 — die Unit-Logik aus #1961 (history_diff) im echten Browser.

    Leitung legt ein Ereignis mit verschlüsselten Feldern aller drei
    Sensibilitäten + Anhang an und ändert zwei davon; Basis-Feld und Anhang
    bleiben unverändert (der Server verfernet-et sie beim Speichern trotzdem
    neu — genau das darf KEINE Diff-Zeile erzeugen). Danach wird die
    Detailseite als Leitung, Fachkraft und Assistenz geöffnet und die
    Sichtbarkeitsmatrix im gerenderten Historien-DOM geprüft, verankert am
    jeweiligen Feldlabel.
    """

    BASIS_V1 = "BASIS-KLARTEXT-V1"
    STUFE2_V1 = "STUFE2-KLARTEXT-V1"
    STUFE2_V2 = "STUFE2-KLARTEXT-V2"
    STUFE3_V1 = "STUFE3-KLARTEXT-V1"
    STUFE3_V2 = "STUFE3-KLARTEXT-V2"

    # ── DOM-Helfer ────────────────────────────────────────────────────────
    def _open_history(self, page, detail_url):
        """Detailseite laden, Historie aufklappen, Abschnitts-Locator liefern."""
        page.goto(detail_url, wait_until="domcontentloaded")
        section = page.locator("div.card:has(h2:has-text('Änderungshistorie'))")
        section.wait_for(state="visible", timeout=10_000)
        # Erst wenn Alpine alle Einträge initialisiert hat (x-cloak entfernt),
        # funktionieren die Details-Toggles — sonst klickt der Test ins Leere.
        expect(section.locator("[x-cloak]")).to_have_count(0, timeout=10_000)
        buttons = section.locator("button:has-text('Details')")
        for i in range(buttons.count()):
            buttons.nth(i).click()
        # Beide Einträge offen: UPDATE rendert eine Tabelle, CREATE eine <dl>.
        section.locator("table").first.wait_for(state="visible", timeout=5_000)
        section.locator("dl").first.wait_for(state="visible", timeout=5_000)
        return section

    def _update_entry(self, section):
        entry = section.locator("div[x-data='historyEntryDetails']:has(span:has-text('Aktualisiert'))")
        expect(entry).to_have_count(1)
        return entry

    def _create_entry(self, section):
        entry = section.locator("div[x-data='historyEntryDetails']:has(span:has-text('Erstellt'))")
        expect(entry).to_have_count(1)
        return entry

    def _assert_update_row(self, section, label, old, new):
        """Vorher-/Nachher-Wert am Feldlabel verankert (Tabellenzeile)."""
        row = self._update_entry(section).locator(f"tr:has(td:text-is('{label}'))")
        expect(row).to_have_count(1)
        cells = row.locator("td")
        expect(cells.nth(1)).to_have_text(old)
        expect(cells.nth(2)).to_have_text(new)

    def _assert_no_update_row(self, section, label):
        row = self._update_entry(section).locator(f"tr:has(td:text-is('{label}'))")
        expect(row).to_have_count(0)

    def _assert_create_value(self, section, label, value):
        """CREATE-Wert am Feldlabel verankert (<dt>/<dd>-Paar)."""
        pair = self._create_entry(section).locator(f"div.flex:has(dt:text-is('{label}'))")
        expect(pair).to_have_count(1)
        expect(pair.locator("dd")).to_have_text(value)

    def _assert_section_free_of(self, section, forbidden):
        text = section.inner_text()
        for marker in forbidden:
            assert marker not in text, f"{marker!r} darf im gerenderten Historien-Abschnitt nicht auftauchen."

    # ── Der Test ──────────────────────────────────────────────────────────
    def test_history_role_matrix_encrypted_fields(
        self, lead_page, staff_page, assistant_page, base_url, e2e_env, tmp_path
    ):
        basis, stufe2, stufe3, anhang = _arrange_history_matrix_doc_type(e2e_env)
        pdf_path = tmp_path / "historien-anhang.pdf"
        pdf_path.write_bytes(_HISTORY_PDF_BYTES)

        # ── Anlegen als Leitung ──────────────────────────────────────────
        page = lead_page
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")
        # Frisch geswappten Feldblock abwarten (Stempel-Muster aus
        # test_file_vault.select_doc_type_and_wait — der Default-Typ ist
        # bereits server-seitig gerendert).
        page.evaluate(
            "() => document.querySelectorAll('#dynamic-fields > *')"
            ".forEach((el) => el.setAttribute('data-pre-swap', '1'))"
        )
        page.select_option("select[name='document_type']", label=_HISTORY_DT_NAME)
        page.wait_for_selector(
            f"css=#dynamic-fields > :not([data-pre-swap]) >> textarea[name='{basis}']",
            timeout=10_000,
        )

        autocomplete = page.locator("input[placeholder='Pseudonym eingeben...']")
        autocomplete.fill("Blitz")
        option = page.locator("button:has-text('Blitz-08')").first
        option.wait_for(state="visible", timeout=5_000)
        option.click()

        page.fill(f"textarea[name='{basis}']", self.BASIS_V1)
        page.fill(f"textarea[name='{stufe2}']", self.STUFE2_V1)
        page.fill(f"textarea[name='{stufe3}']", self.STUFE3_V1)
        # Datei über den echten File-Chooser (Repo-Konvention — kein
        # page.set_input_files auf HTMX-geswappten Feldern).
        with page.expect_file_chooser() as fc_info:
            page.click(f"input[name='{anhang}']")
        fc_info.value.set_files(str(pdf_path))

        page.locator("#event-submit-btn").click()
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))
        detail_url = page.url

        # ── Bearbeiten als Leitung: NUR Stufe2/Stufe3 ändern ─────────────
        page.click("a:has-text('Bearbeiten')")
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/edit/$"))
        # Prefill-Annahme festnageln: das Edit-Formular zeigt Berechtigten den
        # entschlüsselten Bestandswert; unverändertes Absenden erzeugt ein
        # FRISCHES Fernet-Token für denselben Klartext (#1961-Rauschfall).
        expect(page.locator(f"textarea[name='{basis}']")).to_have_value(self.BASIS_V1)
        page.fill(f"textarea[name='{stufe2}']", self.STUFE2_V2)
        page.fill(f"textarea[name='{stufe3}']", self.STUFE3_V2)
        page.click("button:has-text('Änderungen speichern')")
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))

        # ── Leitung: sieht alle drei Stufen im Klartext ──────────────────
        section = self._open_history(lead_page, detail_url)
        self._assert_update_row(section, "Geheim Stufe2", self.STUFE2_V1, self.STUFE2_V2)
        self._assert_update_row(section, "Geheim Stufe3", self.STUFE3_V1, self.STUFE3_V2)
        # Fernet-Rausch: Basis-Feld und Anhang wurden unverändert neu
        # gespeichert — KEINE Diff-Zeile.
        self._assert_no_update_row(section, "Geheim Basis")
        self._assert_no_update_row(section, "Anhang Historie")
        # CREATE-Eintrag: Klartext für Berechtigte.
        self._assert_create_value(section, "Geheim Basis", self.BASIS_V1)
        self._assert_create_value(section, "Geheim Stufe2", self.STUFE2_V1)
        self._assert_create_value(section, "Geheim Stufe3", self.STUFE3_V1)
        # Das Datei-Feld fehlt im CREATE-Eintrag BY DESIGN: create_event
        # schreibt den Audit-Snapshot VOR finalize_staged_files; der
        # __files__-Marker landet erst danach im data_json — bewusst ohne
        # weiteren Audit-Eintrag (Hashchain-Advisory-Lock, Refs #1345).
        # [Anhang] erscheint in der Historie nur, wenn ein Update die
        # Datei-Einträge ÄNDERT (Placeholder-Rendering unit-getestet).
        create_entry = self._create_entry(section)
        expect(create_entry.locator("dt:text-is('Anhang Historie')")).to_have_count(0)
        # #1961-Kernbug: Berechtigte sahen ●●●●● — darf nicht mehr vorkommen;
        # Datei-Marker/-Interna gehören nie ins DOM.
        self._assert_section_free_of(section, [_ENCRYPTED_DOTS, "__file__", "__files__", _RESTRICTED])

        # ── Fachkraft: Normal + Erhöht im Klartext, Hoch [Eingeschränkt] ─
        section = self._open_history(staff_page, detail_url)
        self._assert_update_row(section, "Geheim Stufe2", self.STUFE2_V1, self.STUFE2_V2)
        self._assert_update_row(section, "Geheim Stufe3", _RESTRICTED, _RESTRICTED)
        self._assert_no_update_row(section, "Geheim Basis")
        self._assert_create_value(section, "Geheim Basis", self.BASIS_V1)
        self._assert_create_value(section, "Geheim Stufe2", self.STUFE2_V1)
        self._assert_create_value(section, "Geheim Stufe3", _RESTRICTED)
        # Datei-Feld fehlt im CREATE-Eintrag by design (s. Leitung oben).
        expect(self._create_entry(section).locator("dt:text-is('Anhang Historie')")).to_have_count(0)
        self._assert_section_free_of(
            section, [self.STUFE3_V1, self.STUFE3_V2, _ENCRYPTED_DOTS, "__file__", "__files__"]
        )

        # ── Assistenz: nur Normal im Klartext ────────────────────────────
        section = self._open_history(assistant_page, detail_url)
        self._assert_update_row(section, "Geheim Stufe2", _RESTRICTED, _RESTRICTED)
        self._assert_update_row(section, "Geheim Stufe3", _RESTRICTED, _RESTRICTED)
        self._assert_no_update_row(section, "Geheim Basis")
        self._assert_create_value(section, "Geheim Basis", self.BASIS_V1)
        self._assert_create_value(section, "Geheim Stufe2", _RESTRICTED)
        self._assert_create_value(section, "Geheim Stufe3", _RESTRICTED)
        # Datei-Feld fehlt im CREATE-Eintrag by design (s. Leitung oben).
        expect(self._create_entry(section).locator("dt:text-is('Anhang Historie')")).to_have_count(0)
        self._assert_section_free_of(
            section,
            [
                self.STUFE2_V1,
                self.STUFE2_V2,
                self.STUFE3_V1,
                self.STUFE3_V2,
                _ENCRYPTED_DOTS,
                "__file__",
                "__files__",
            ],
        )
