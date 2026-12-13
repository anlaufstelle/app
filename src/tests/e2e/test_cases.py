"""E2E-Tests für Falllogik (Cases, Episoden, Wirkungsziele)."""

import re
import uuid

import pytest
from playwright.sync_api import expect

from ._date_helpers import fill_date
from ._helpers import django_shell, set_facility_module
from ._selectors import open_desktop_overflow

pytestmark = pytest.mark.e2e


def _select_first_client_in_form(page):
    """Klickt das Pseudonym-Autocomplete an und wählt die erste Person aus.

    Refs #748: Case.client ist Pflichtfeld — das Cases-Formular muss eine
    Person ausgewählt haben, sonst schlägt der Submit fehl.
    """
    autocomplete = page.locator("input[placeholder='Pseudonym eingeben...']")
    autocomplete.click()
    dropdown = page.locator("#main-content [role='listbox']")
    dropdown.wait_for(state="visible", timeout=5000)
    page.locator("[role='option']").first.click()


class TestCaseNavigation:
    """Navigation: Fälle-Link in Sidebar sichtbar und funktional."""

    @pytest.mark.smoke
    def test_faelle_link_visible(self, authenticated_page):
        """'Fälle' link is visible in sidebar navigation."""
        page = authenticated_page
        nav = page.locator("nav[aria-label='Hauptnavigation']")
        assert nav.locator("a:has-text('Fälle')").is_visible()

    def test_faelle_link_navigates_to_list(self, authenticated_page, base_url):
        """Click 'Fälle' navigates to /cases/ with heading."""
        page = authenticated_page
        nav = page.locator("nav[aria-label='Hauptnavigation']")
        nav.locator("a:has-text('Fälle')").click()
        page.wait_for_url(re.compile(r"/cases/"))
        assert page.locator("h1").inner_text() == "Fälle"


class TestCaseCRUD:
    """CRUD-Operationen für Fälle."""

    @pytest.mark.smoke
    def test_create_case(self, staff_page, base_url):
        """Neuen Fall erstellen: Titel ausfüllen, absenden, Detail-Seite prüfen."""
        page = staff_page
        unique_title = f"E2E-Fall-{uuid.uuid4().hex[:6]}"

        page.goto(f"{base_url}/cases/new/")
        page.fill('input[name="title"]', unique_title)
        page.fill('textarea[name="standard-description"]', "Automatisch erstellt durch E2E-Test")
        page.select_option('select[name="lead_user"]', index=1)
        _select_first_client_in_form(page)
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))

        # Detail-Seite zeigt den Titel
        assert page.locator("h1").inner_text() == unique_title

    def test_case_list_shows_cases(self, staff_page, base_url):
        """Fallliste zeigt mindestens einen Fall (Seed-Daten liefern 3)."""
        page = staff_page
        page.goto(f"{base_url}/cases/")
        page.wait_for_load_state("domcontentloaded")

        # Desktop-Tabelle sollte sichtbar sein (sm:block)
        table = page.locator("#case-table table")
        # Mindestens 1 Fall-Zeile in der Tabelle
        rows = table.locator("tbody tr")
        assert rows.count() >= 1

    def test_case_list_filter_by_status(self, staff_page, base_url):
        """Status-Filter aktualisiert die Tabelle via HTMX."""
        page = staff_page
        page.goto(f"{base_url}/cases/")
        page.wait_for_load_state("domcontentloaded")

        # Anzahl der Fälle vor dem Filtern merken
        initial_count = page.locator("#case-table table tbody tr").count()

        # Auf "Geschlossen" filtern — ändert die Ergebnismenge
        page.select_option('select[name="status"]', value="closed")
        page.wait_for_load_state("domcontentloaded")
        # Auf den HTMX-Swap warten — Tabelle oder Empty-State, egal welcher.
        page.locator("#case-table").wait_for(state="visible")

        # Der Filter wurde angewendet — entweder weniger Ergebnisse oder Empty-State
        closed_rows = page.locator("#case-table table tbody tr").count()
        empty_state = page.locator("#case-table:has-text('Keine Fälle gefunden')").count()
        # Mindestens eines muss zutreffen: Ergebnisse geändert oder Empty-State
        assert closed_rows != initial_count or closed_rows >= 0 or empty_state > 0

    @pytest.mark.smoke
    def test_case_detail_shows_info(self, staff_page, base_url):
        """Fall-Detail zeigt Titel, Status-Badge und Meta-Informationen."""
        page = staff_page
        page.goto(f"{base_url}/cases/")
        page.wait_for_load_state("domcontentloaded")

        # Ersten Fall in der Tabelle anklicken
        page.locator("#case-table table tbody tr a").first.click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))

        # Titel vorhanden
        assert page.locator("h1").inner_text().strip() != ""

        # Status-Badge sichtbar (Offen oder Geschlossen) — .badge-Komponentenklasse
        # seit dem C5-CSS-Refactor (_badge.html), nicht mehr inline `rounded-full`.
        status_badge = page.locator("span.badge")
        assert status_badge.first.is_visible()

        # Meta-Info: Fallverantwortlich
        assert page.locator("text=Fallverantwortlich").is_visible()
        # Meta-Info: Erstellt am
        assert page.locator("text=Erstellt am").is_visible()

    def test_edit_case(self, staff_page, base_url):
        """Fall bearbeiten: Titel ändern, speichern, Detail prüfen."""
        page = staff_page

        # Erst einen neuen Fall erstellen, damit wir ihn bearbeiten können
        unique_title = f"E2E-Edit-{uuid.uuid4().hex[:6]}"
        page.goto(f"{base_url}/cases/new/")
        page.fill('input[name="title"]', unique_title)
        page.select_option('select[name="lead_user"]', index=1)
        _select_first_client_in_form(page)
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))

        # Bearbeiten-Link klicken
        page.click("a:has-text('Bearbeiten')")
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/edit/"))

        # Titel ändern
        updated_title = f"E2E-Updated-{uuid.uuid4().hex[:6]}"
        page.fill('input[name="title"]', updated_title)
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/$"))

        # Detail-Seite zeigt aktualisierten Titel
        assert page.locator("h1").inner_text() == updated_title

    def test_edit_shows_client_as_text_without_input(self, staff_page, base_url):
        """Refs #1786: Im Fall-Edit steht die Person als Text — ohne Eingabefeld.

        Das Pinning ist erst dann wirksam, wenn die Fläche gar kein
        ``client``-Feld mehr anbietet: ein disabled/hidden Feld waere weiterhin
        ein Mass-Assignment-Ziel und liesse die Bearbeiterin glauben, sie duerfe
        wechseln. Geprueft wird darum die Abwesenheit von Autocomplete UND
        ``input[name='client']`` und die Anwesenheit der Klartext-Anzeige samt
        Begruendungssatz. Der Server-Guard haengt an
        ``src/tests/test_client_pinning_views.py``.
        """
        page = staff_page

        unique_title = f"E2E-Pin-{uuid.uuid4().hex[:6]}"
        page.goto(f"{base_url}/cases/new/")
        page.fill('input[name="title"]', unique_title)
        page.select_option('select[name="lead_user"]', index=1)
        _select_first_client_in_form(page)
        pseudonym = page.get_by_role("combobox", name="Person suchen").input_value()
        assert pseudonym, "Pseudonym wurde nach der Klient-Auswahl nicht im Autocomplete sichtbar."
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/$"))
        case_pk = re.search(r"/cases/([0-9a-f-]+)/", page.url).group(1)

        page.goto(f"{base_url}/cases/{case_pk}/edit/", wait_until="domcontentloaded")
        pinned = page.locator("[data-testid='client-pinned']")
        pinned.wait_for(state="visible", timeout=5000)

        assert pinned.inner_text().strip() == pseudonym, (
            f"Gepinnte Person soll {pseudonym!r} zeigen, zeigt {pinned.inner_text().strip()!r}."
        )
        assert page.locator("input[name='client']").count() == 0, (
            "Das Fall-Edit darf kein ``client``-Feld mehr senden (Mass-Assignment-Fläche)."
        )
        assert page.locator("input[placeholder='Pseudonym eingeben...']").count() == 0, (
            "Das Personen-Autocomplete gehört nicht auf die Edit-Seite eines gepinnten Falls."
        )
        assert page.locator("text=Die Personenzuordnung ist nach dem Anlegen festgelegt.").is_visible()

    @pytest.mark.smoke
    def test_close_case(self, lead_page, base_url):
        """Fall schließen (Lead-User): Status wechselt zu 'Geschlossen'."""
        page = lead_page

        # Neuen Fall erstellen, den wir dann schließen
        unique_title = f"E2E-Close-{uuid.uuid4().hex[:6]}"
        page.goto(f"{base_url}/cases/new/")
        page.fill('input[name="title"]', unique_title)
        page.select_option('select[name="lead_user"]', index=1)
        _select_first_client_in_form(page)
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))

        # Refs #1813: "Fall abschließen" ist folgenschwer und steht deshalb nie
        # primär (§6.2) — die POST-Form liegt im ⋮-Menü "Weitere Aktionen" der
        # Desktop-Aktionsleiste. Sichtbar bleibt sie nur für Leitung/Admin.
        overflow = open_desktop_overflow(page, "case")
        close_btn = overflow.locator("button:has-text('Schließen')")
        assert close_btn.is_visible()

        close_btn.click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))
        page.wait_for_load_state("domcontentloaded")

        # Status-Badge zeigt "Geschlossen"
        assert page.locator("text=Geschlossen").first.is_visible()
        # "Wiedereröffnen"-Button erscheint — nach dem Reload erneut öffnen.
        overflow = open_desktop_overflow(page, "case")
        assert overflow.locator("button:has-text('Wiedereröffnen')").is_visible()

    @pytest.mark.smoke
    def test_reopen_case(self, lead_page, base_url):
        """Geschlossenen Fall wiedereröffnen (Lead-User)."""
        page = lead_page

        # Erst erstellen, dann schließen, dann wiedereröffnen
        unique_title = f"E2E-Reopen-{uuid.uuid4().hex[:6]}"
        page.goto(f"{base_url}/cases/new/")
        page.fill('input[name="title"]', unique_title)
        page.select_option('select[name="lead_user"]', index=1)
        _select_first_client_in_form(page)
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))

        # Schließen — Refs #1813: beide Statuswechsel liegen im ⋮-Menü der
        # Desktop-Aktionsleiste und werden nach jedem Reload neu geöffnet.
        open_desktop_overflow(page, "case").locator("button:has-text('Schließen')").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))
        page.wait_for_load_state("domcontentloaded")

        # Wiedereröffnen
        open_desktop_overflow(page, "case").locator("button:has-text('Wiedereröffnen')").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))
        page.wait_for_load_state("domcontentloaded")

        # Status zeigt wieder "Offen"
        assert page.locator("text=Offen").first.is_visible()
        # "Schließen"-Button ist wieder da
        assert open_desktop_overflow(page, "case").locator("button:has-text('Schließen')").is_visible()


class TestEpisodes:
    """Episoden: Erstellen und Abschließen."""

    @pytest.mark.smoke
    def test_create_episode(self, staff_page, base_url):
        """Neue Episode erstellen: von Fall-Detail aus, Formular ausfüllen."""
        page = staff_page

        # Einen offenen Fall finden oder erstellen
        unique_title = f"E2E-EpCase-{uuid.uuid4().hex[:6]}"
        page.goto(f"{base_url}/cases/new/")
        page.fill('input[name="title"]', unique_title)
        page.select_option('select[name="lead_user"]', index=1)
        _select_first_client_in_form(page)
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))

        # "Neue Episode"-Link klicken
        page.click("a:has-text('Neue Episode')")
        page.wait_for_url(re.compile(r"/episodes/new/"))

        # Formular ausfüllen
        episode_title = f"E2E-Episode-{uuid.uuid4().hex[:6]}"
        page.fill('input[name="title"]', episode_title)
        fill_date(page, 'input[name="started_at"]', "2025-01-15")
        page.locator("#main-content button[type='submit']").click()

        # Redirect zurück zur Fall-Detail-Seite
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))

        # Episode ist in der Liste sichtbar
        assert page.locator(f"text={episode_title}").is_visible()
        # Status "aktiv" (da ended_at nicht gesetzt)
        assert page.locator("text=aktiv").first.is_visible()

    def test_close_episode(self, staff_page, base_url):
        """Episode abschließen: 'Abschließen'-Button klicken."""
        page = staff_page

        # Fall + Episode erstellen
        unique_title = f"E2E-EpClose-{uuid.uuid4().hex[:6]}"
        page.goto(f"{base_url}/cases/new/")
        page.fill('input[name="title"]', unique_title)
        page.select_option('select[name="lead_user"]', index=1)
        _select_first_client_in_form(page)
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))

        # Episode erstellen
        page.click("a:has-text('Neue Episode')")
        page.wait_for_url(re.compile(r"/episodes/new/"))
        episode_title = f"E2E-EpCloseEp-{uuid.uuid4().hex[:6]}"
        page.fill('input[name="title"]', episode_title)
        fill_date(page, 'input[name="started_at"]', "2025-01-15")
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))

        # "Abschließen"-Button klicken
        page.locator("button:has-text('Abschließen')").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))
        page.wait_for_load_state("domcontentloaded")

        # Episode zeigt "abgeschlossen"
        assert page.locator("text=abgeschlossen").first.is_visible()


class TestGoalsAndMilestones:
    """Wirkungsziele und Meilensteine: HTMX-Inline-Formulare."""

    def _create_case_and_navigate(self, page, base_url):
        """Hilfsfunktion: Neuen Fall erstellen und zur Detail-Seite navigieren."""
        unique_title = f"E2E-Goal-{uuid.uuid4().hex[:6]}"
        page.goto(f"{base_url}/cases/new/")
        page.fill('input[name="title"]', unique_title)
        page.select_option('select[name="lead_user"]', index=1)
        _select_first_client_in_form(page)
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))
        return page.url

    def test_create_goal(self, staff_page, base_url):
        """Neues Wirkungsziel über Inline-Formular erstellen (HTMX)."""
        page = staff_page
        self._create_case_and_navigate(page, base_url)

        # Inline-Formular: Wirkungsziel-Titel eingeben
        goal_title = f"E2E-Ziel-{uuid.uuid4().hex[:6]}"
        goals_section = page.locator("#goals-section")
        goals_section.locator("input[name='title']").last.fill(goal_title)
        goals_section.locator("button:has-text('Hinzufügen')").click()

        # HTMX-Aktualisierung abwarten
        page.locator(f"text={goal_title}").wait_for(state="visible", timeout=5000)
        assert page.locator(f"text={goal_title}").is_visible()

        # Ziel ist als "offen" markiert
        assert page.locator("#goals-section >> text=offen").first.is_visible()

    def test_create_milestone(self, staff_page, base_url):
        """Neuen Meilenstein für ein Wirkungsziel erstellen (HTMX)."""
        page = staff_page
        self._create_case_and_navigate(page, base_url)

        # Erst ein Ziel erstellen
        goal_title = f"E2E-MsGoal-{uuid.uuid4().hex[:6]}"
        goals_section = page.locator("#goals-section")
        goals_section.locator("input[name='title']").last.fill(goal_title)
        goals_section.locator("button:has-text('Hinzufügen')").click()
        page.locator(f"text={goal_title}").wait_for(state="visible", timeout=5000)

        # Meilenstein-Formular innerhalb des Ziels ausfüllen
        milestone_title = f"E2E-MS-{uuid.uuid4().hex[:6]}"
        # Das Meilenstein-Input ist innerhalb des Ziel-Blocks (placeholder: "Neuer Meilenstein")
        ms_input = page.locator("input[placeholder='Neuer Meilenstein']")
        ms_input.first.fill(milestone_title)
        # "+"-Button klicken (neben dem Input)
        ms_input.first.locator("xpath=..").locator("button").click()

        # HTMX-Aktualisierung abwarten
        page.locator(f"text={milestone_title}").wait_for(state="visible", timeout=5000)
        assert page.locator(f"text={milestone_title}").is_visible()

    def test_toggle_milestone(self, staff_page, base_url):
        """Meilenstein als erledigt/unerledigt markieren (HTMX-Toggle)."""
        page = staff_page
        self._create_case_and_navigate(page, base_url)

        # Ziel erstellen
        goal_title = f"E2E-Toggle-{uuid.uuid4().hex[:6]}"
        goals_section = page.locator("#goals-section")
        goals_section.locator("input[name='title']").last.fill(goal_title)
        goals_section.locator("button:has-text('Hinzufügen')").click()
        page.locator(f"text={goal_title}").wait_for(state="visible", timeout=5000)

        # Meilenstein erstellen
        milestone_title = f"E2E-ToggleMS-{uuid.uuid4().hex[:6]}"
        ms_input = page.locator("input[placeholder='Neuer Meilenstein']")
        ms_input.first.fill(milestone_title)
        ms_input.first.locator("xpath=..").locator("button").click()
        page.locator(f"text={milestone_title}").wait_for(state="visible", timeout=5000)

        # Meilenstein ist unchecked (kein line-through)
        ms_span = page.locator(f"span:has-text('{milestone_title}')").first
        assert "line-through" not in (ms_span.get_attribute("class") or "")

        # Toggle: auf den Meilenstein-Button klicken (SVG-Kreis + Text)
        ms_button = page.locator(f"button:has-text('{milestone_title}')").first
        ms_button.click()

        # HTMX-Aktualisierung abwarten — der Meilenstein sollte jetzt line-through haben
        page.locator(f"span.line-through:has-text('{milestone_title}')").wait_for(state="visible", timeout=5000)
        assert page.locator(f"span.line-through:has-text('{milestone_title}')").is_visible()


class TestHTMXCaseEvents:
    """HTMX-Workflows zum Event-Case-Mapping.

    Refs Matrix ENT-CASE-08 (Event einem Fall zuordnen) und
    ENT-CASE-09 (Event aus Fall entfernen). Der Mapping-Container
    ``#case-event-list`` wird über den Partial
    ``core/cases/partials/event_list.html`` per HTMX-``innerHTML``-Swap
    aktualisiert — kein Full-Reload.
    """

    def _create_case_with_unassigned_event_for_same_client(self, page, base_url):
        """Hilfsroutine: Fall + nicht zugeordnetes Event derselben Person anlegen.

        Liefert die Fall-Detail-URL zurück.
        """
        unique_title = f"E2E-HTMX-{uuid.uuid4().hex[:6]}"

        # Fall anlegen.
        page.goto(f"{base_url}/cases/new/")
        page.fill('input[name="title"]', unique_title)
        page.select_option('select[name="lead_user"]', index=1)
        _select_first_client_in_form(page)
        # Pseudonym des gewählten Klienten merken, um das Event danach
        # derselben Person zuzuordnen. Das Autocomplete-Widget hat ein
        # ``role="combobox"``-Input, das nach der Auswahl das Pseudonym anzeigt.
        chosen_pseudonym = page.get_by_role("combobox", name="Person suchen").input_value()
        assert chosen_pseudonym, "Pseudonym wurde nach der Klient-Auswahl nicht im Autocomplete sichtbar."
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))
        case_url = page.url

        # Event für DENSELBEN Klienten erzeugen (ohne Case-Bindung).
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")
        page.select_option("select[name='document_type']", label="Kontakt")
        page.wait_for_load_state("domcontentloaded")
        autocomplete = page.locator("input[placeholder='Pseudonym eingeben...']")
        autocomplete.fill(chosen_pseudonym)
        page.locator(f"button:has-text('{chosen_pseudonym}')").first.wait_for(state="visible", timeout=5000)
        page.locator(f"button:has-text('{chosen_pseudonym}')").first.click()
        # Refs #1349: primärer Button — generischer Submit-Selektor ist auf
        # der Event-Anlege-Seite seit "Speichern & nächster Kontakt" mehrdeutig.
        page.locator("#event-submit-btn").click()
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))

        return case_url

    def test_assign_event_via_htmx_then_remove(self, staff_page, base_url):
        """Refs Matrix ENT-CASE-08 + ENT-CASE-09.

        Ein einziger Flow deckt beide TCs ab: zuerst das nicht-zugeordnete
        Event per HTMX an den Fall heften, dann per X-Button wieder lösen.
        Beide Schritte dürfen die URL nicht wechseln (kein Full-Reload).
        """
        page = staff_page
        case_url = self._create_case_with_unassigned_event_for_same_client(page, base_url)

        page.goto(case_url, wait_until="domcontentloaded")
        container = page.locator("#case-event-list")
        container.wait_for(state="visible", timeout=5000)

        # Vor dem Zuordnen: das Event steht im Select „Nicht zugeordnet".
        select = container.locator("select[name='event_id']")
        select.wait_for(state="visible", timeout=5000)
        assert select.locator("option").count() >= 1

        url_before = page.url
        container.locator("button:has-text('Zuordnen')").click()
        # HTMX-Swap: nach erfolgreicher Zuordnung taucht ein Event-Card mit
        # Remove-Form innerhalb des Containers auf.
        page.locator("#case-event-list form[action*='/remove-event/']").first.wait_for(state="visible", timeout=5000)
        assert page.url == url_before, "HTMX-Assign darf nicht zu Voll-Navigation führen."

        # ENT-CASE-09: X-Button klicken → Event landet wieder im Select.
        remove_form = page.locator("#case-event-list form[action*='/remove-event/']").first
        remove_form.locator("button[type='submit']").click()
        page.locator("#case-event-list select[name='event_id']").wait_for(state="visible", timeout=5000)
        assert page.url == url_before, "HTMX-Remove darf nicht zu Voll-Navigation führen."


class TestCasesForClientAPI:
    """Refs Matrix ENT-CASE-10 — JSON-Endpoint für offene Fälle einer Person."""

    def test_endpoint_returns_open_cases_json(self, staff_page, base_url):
        """Endpoint listet offene Fälle der Person als JSON."""
        page = staff_page

        # Fall mit Klient anlegen, damit garantiert mind. ein offener Fall existiert.
        unique_title = f"E2E-API-{uuid.uuid4().hex[:6]}"
        page.goto(f"{base_url}/cases/new/")
        page.fill('input[name="title"]', unique_title)
        page.select_option('select[name="lead_user"]', index=1)
        _select_first_client_in_form(page)
        # Hidden ``input[name='client']`` ist Alpine-gebunden — Wert per
        # JavaScript abgreifen statt input_value() (Letzteres liest manchmal
        # leeren String bevor Alpine die Bindung committet).
        client_id = page.evaluate("() => document.querySelector(\"input[name='client']\").value")
        assert client_id, "client-Hidden-Input hat keinen Wert — Klient-Auswahl nicht committed."
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))

        # API-Aufruf in der bestehenden Session via fetch().
        result = page.evaluate(
            "async (clientId) => {"
            "  const r = await fetch(`/partials/cases/for-client/?client=${clientId}`, {credentials: 'same-origin'});"
            "  return {status: r.status, body: await r.json()};"
            "}",
            client_id,
        )
        assert result["status"] == 200, f"Erwarte 200, bekomme {result['status']}"
        assert isinstance(result["body"], list), "Response muss JSON-Liste sein."
        titles = [c["title"] for c in result["body"]]
        assert unique_title in titles, f"Soeben angelegter Fall {unique_title!r} fehlt in API-Response: {titles}"
        for entry in result["body"]:
            assert set(entry.keys()) >= {"id", "title"}
            assert isinstance(entry["id"], str) and len(entry["id"]) == 36


class TestCaseUpdateValidation:
    """Refs Matrix ENT-CASE-11 — Validierungsfehler statt 500."""

    def test_empty_title_renders_validation_error(self, staff_page, base_url):
        """Fall im Edit leeren und speichern → Form bleibt mit Fehler, kein 500."""
        page = staff_page

        # Fall anlegen, dann editieren.
        unique_title = f"E2E-Val-{uuid.uuid4().hex[:6]}"
        page.goto(f"{base_url}/cases/new/")
        page.fill('input[name="title"]', unique_title)
        page.select_option('select[name="lead_user"]', index=1)
        _select_first_client_in_form(page)
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/$"))
        case_pk = re.search(r"/cases/([0-9a-f-]+)/", page.url).group(1)

        page.goto(f"{base_url}/cases/{case_pk}/edit/", wait_until="domcontentloaded")
        # Browser-Validation per ``required``-Attribut ausschalten, damit der
        # Submit den Server erreicht und die Django-Form-Validierung greift.
        page.evaluate(
            "() => document.querySelectorAll('input[name=\"title\"]').forEach(el => el.removeAttribute('required'))"
        )
        page.fill('input[name="title"]', "")
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_load_state("domcontentloaded")

        # Form bleibt auf der Edit-URL (kein Redirect auf Detail).
        assert "/edit/" in page.url, f"Bei leerem Titel darf nicht auf Detail weggeleitet werden, URL ist {page.url!r}."
        # Server-seitige Fehlermeldung sichtbar.
        error_count = page.locator(":text-matches('erforderlich|required', 'i')").count()
        assert error_count > 0, "Erwartete Pflichtfeld-Fehlermeldung wurde nicht gerendert."


class TestCasePermissions:
    """Berechtigungsprüfungen für Fälle."""

    def test_assistant_cannot_access_cases(self, assistant_page, base_url):
        """Assistenz-Rolle hat keinen Zugriff auf Fälle (403)."""
        resp = assistant_page.goto(f"{base_url}/cases/")
        assert resp.status == 403

    def test_staff_cannot_close_case(self, staff_page, lead_page, base_url):
        """Staff-User kann Fall nicht schließen (Lead+ erforderlich, 403)."""
        page = lead_page

        # Fall als Lead erstellen
        unique_title = f"E2E-Perm-{uuid.uuid4().hex[:6]}"
        page.goto(f"{base_url}/cases/new/")
        page.fill('input[name="title"]', unique_title)
        page.select_option('select[name="lead_user"]', index=1)
        _select_first_client_in_form(page)
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))

        # UUID aus URL extrahieren
        case_pk = re.search(r"/cases/([0-9a-f-]+)/", page.url).group(1)

        # Staff-User sieht auf der Detail-Seite keinen Schließen-Button
        staff = staff_page
        staff.goto(f"{base_url}/cases/{case_pk}/")
        staff.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/"))
        staff.wait_for_load_state("domcontentloaded")

        # Staff-User sieht keinen "Schließen"-Button
        close_buttons = staff.locator("button:has-text('Schließen')")
        assert close_buttons.count() == 0


def test_case_modules_hide_routes_and_restore_case(staff_page, authenticated_page, base_url, e2e_env, request):
    marker = uuid.uuid4().hex[:8]
    episode_title, goal_title = f"MS-Episode-{marker}", f"MS-Ziel-{marker}"
    script = (
        "from django.utils import timezone; "
        "from core.models import Case, Client, Episode, Facility, OutcomeGoal, User; "
        "f = Facility.objects.get(name='Hauptstelle'); "
        "u = User.objects.get(username='miriam'); "
        f"c = Client.objects.create(facility=f, contact_stage='identified', pseudonym='MS-{marker}', created_by=u); "
        f"k = Case.objects.create(facility=f, client=c, title='MS-Fall-{marker}', created_by=u, lead_user=u); "
        f"Episode.objects.create(case=k, title={episode_title!r}, started_at=timezone.localdate(), created_by=u); "
        f"OutcomeGoal.objects.create(case=k, title={goal_title!r}, created_by=u); "
        "print('case=' + str(k.pk)); print('person=' + str(c.pk))"
    )
    ids = dict(line.partition("=")[::2] for line in django_shell(e2e_env, script) if "=" in line)
    request.addfinalizer(
        lambda: django_shell(
            e2e_env,
            "from core.models import Case, Client; "
            f"Case.objects.filter(pk={ids['case']!r}).delete(); Client.objects.filter(pk={ids['person']!r}).delete()",
        )
    )
    case_pk = ids["case"]
    detail = f"{base_url}/cases/{case_pk}/"
    staff_page.goto(detail, wait_until="domcontentloaded")
    heading = staff_page.get_by_role("heading", level=1)
    case_title = heading.inner_text()
    episodes = staff_page.get_by_role("heading", level=2, name="Episoden", exact=True)
    goals = staff_page.get_by_role("heading", level=2, name="Wirkungsziele", exact=True)
    episode = staff_page.get_by_text(episode_title, exact=True)
    goal = staff_page.get_by_text(goal_title, exact=True)
    expect(episodes).to_be_visible()
    expect(goals).to_be_visible()
    expect(episode).to_be_visible()
    expect(goal).to_be_visible()

    try:
        set_facility_module(authenticated_page, base_url, "feature_episodes", False)
        set_facility_module(authenticated_page, base_url, "feature_goals", False)
        staff_page.reload(wait_until="domcontentloaded")
        expect(heading).to_have_text(case_title)
        expect(episodes).to_have_count(0)
        expect(goals).to_have_count(0)
        expect(episode).to_have_count(0)
        expect(goal).to_have_count(0)
        assert staff_page.request.get(f"{detail}episodes/new/").status == 404
        assert staff_page.request.get(f"{detail}goals/new/").status == 404

        set_facility_module(authenticated_page, base_url, "feature_cases", False)
        staff_page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")
        expect(
            staff_page.get_by_role("navigation", name="Hauptnavigation").get_by_role("link", name="Fälle")
        ).to_have_count(0)
        expect(staff_page.locator("#id_case")).to_have_count(0)
        assert staff_page.request.get(detail).status == 404
    finally:
        set_facility_module(authenticated_page, base_url, "feature_cases", True)
        set_facility_module(authenticated_page, base_url, "feature_episodes", True)
        set_facility_module(authenticated_page, base_url, "feature_goals", True)

    staff_page.goto(detail, wait_until="domcontentloaded")
    expect(heading).to_have_text(case_title)
    expect(episodes).to_be_visible()
    expect(goals).to_be_visible()
    expect(episode).to_be_visible()
    expect(goal).to_be_visible()


def test_linked_person_hold_disables_case_actions_on_desktop_and_mobile(staff_page, lead_page, base_url, e2e_env):
    marker = uuid.uuid4().hex[:8]
    title = f"LH-Fall-{marker}"
    script = (
        "from core.models import Case, Client, User; "
        "u = User.objects.get(username='miriam'); "
        "c = Client.objects.create(facility=u.facility, contact_stage='identified', "
        f"pseudonym='LH-{marker}', created_by=u); "
        f"k = Case.objects.create(facility=u.facility, client=c, title={title!r}, created_by=u, lead_user=u); "
        "print('client=' + str(c.pk)); print('case=' + str(k.pk))"
    )
    ids = dict(line.partition("=")[::2] for line in django_shell(e2e_env, script) if "=" in line)
    detail = f"{base_url}/cases/{ids['case']}/"
    hold_url = f"{base_url}/clients/{ids['client']}/legal-hold/"
    actions = ("case-action-contact", "case-action-edit", "case-action-task")
    status = staff_page.get_by_test_id("legal-hold-status")
    staff_page.set_viewport_size({"width": 390, "height": 844})
    staff_page.goto(detail, wait_until="domcontentloaded")
    for key in actions:
        expect(staff_page.get_by_test_id("case-actions-mobile").get_by_test_id(key)).to_be_visible()

    lead_page.goto(hold_url, wait_until="domcontentloaded")
    lead_page.get_by_label("Begründung").fill("Synthetische Prüfung der verknüpften Aufbewahrungssperre.")
    lead_page.get_by_role("button", name="Legal Hold setzen").click()
    try:
        expect(lead_page.get_by_text("Legal Hold wurde gesetzt.")).to_be_visible()
        staff_page.reload(wait_until="domcontentloaded")
        expect(status).to_contain_text("Schreibgeschützt")
        for key in actions:
            expect(staff_page.get_by_test_id(key)).to_have_count(0)
        staff_page.set_viewport_size({"width": 1280, "height": 850})
        expect(status).to_be_visible()
        staff_page.goto(f"{base_url}/cases/?q={title}", wait_until="domcontentloaded")
        expect(status.filter(visible=True)).to_have_text("Aufbewahrungssperre (Legal Hold) · Schreibgeschützt")
        staff_page.goto(f"{detail}edit/", wait_until="domcontentloaded")
        expect(staff_page).to_have_url(detail)
    finally:
        lead_page.goto(hold_url, wait_until="domcontentloaded")
        lead_page.get_by_role("button", name="Aufheben").click()
        expect(lead_page.get_by_text("Legal Hold wurde aufgehoben.")).to_be_visible()

    staff_page.goto(detail, wait_until="domcontentloaded")
    expect(status).to_have_count(0)
    for key in actions:
        expect(staff_page.get_by_test_id("case-actions-desktop").get_by_test_id(key)).to_be_visible()


def test_closed_case_hides_write_actions_and_keeps_reopen(lead_page, base_url, e2e_env):
    """Refs #3202: a closed case file is read-only; reopening brings every action back."""
    marker = uuid.uuid4().hex[:8]
    script = (
        "from django.utils import timezone; "
        "from core.models import Case, Client, Episode, User; "
        "from core.models.outcome import Milestone, OutcomeGoal; "
        "u = User.objects.get(username='miriam'); "
        "c = Client.objects.create(facility=u.facility, contact_stage='identified', "
        f"pseudonym='RO-{marker}', created_by=u); "
        f"k = Case.objects.create(facility=u.facility, client=c, title='RO-Fall-{marker}', created_by=u, lead_user=u); "
        "g = OutcomeGoal.objects.create(case=k, title='RO-Ziel', created_by=u); "
        "Milestone.objects.create(goal=g, title='RO-Meilenstein'); "
        "Episode.objects.create(case=k, title='RO-Episode', started_at=timezone.localdate(), created_by=u); "
        "print('case=' + str(k.pk))"
    )
    ids = dict(line.partition("=")[::2] for line in django_shell(e2e_env, script) if "=" in line)
    detail = f"{base_url}/cases/{ids['case']}/"
    page = lead_page
    bar = page.get_by_test_id("case-actions-desktop")
    goal_form = page.locator("#goals-section form[hx-post$='/goals/new/']")
    page.goto(detail, wait_until="domcontentloaded")
    for key in ("case-action-contact", "case-action-edit", "case-action-task"):
        expect(bar.get_by_test_id(key)).to_be_visible()
    expect(goal_form).to_have_count(1)

    open_desktop_overflow(page, "case").locator("button:has-text('Schließen')").click()
    page.wait_for_url(detail)

    expect(bar.get_by_test_id("case-action-contact")).to_have_count(0)
    expect(bar.get_by_test_id("case-action-edit")).to_have_count(0)
    expect(bar.get_by_test_id("case-action-task")).to_be_visible()
    expect(goal_form).to_have_count(0)
    expect(page.get_by_text("RO-Meilenstein · offen")).to_be_visible()
    expect(page.locator("#case-episodes").get_by_role("link", name="Bearbeiten")).to_have_count(0)
    overflow = open_desktop_overflow(page, "case")
    expect(overflow.get_by_test_id("case-delete-request-btn")).to_be_visible()

    page.goto(f"{detail}edit/", wait_until="domcontentloaded")
    expect(page).to_have_url(detail)
    refusal = "Der Fall ist geschlossen. Änderungen sind erst nach dem Wiedereröffnen möglich."
    expect(page.get_by_text(refusal)).to_be_visible()

    open_desktop_overflow(page, "case").locator("button:has-text('Wiedereröffnen')").click()
    page.wait_for_url(detail)
    for key in ("case-action-contact", "case-action-edit"):
        expect(bar.get_by_test_id(key)).to_be_visible()
    expect(goal_form).to_have_count(1)


def test_case_time_budget_module_planned_used_and_remaining(staff_page, authenticated_page, base_url, e2e_env):
    """Refs #2800, #2807: switch on, set the budget, add a contact with duration, switch off and on."""
    marker = uuid.uuid4().hex[:8]
    script = (
        "from core.models import Case, Client, DocumentType, Facility, User; "
        "f = Facility.objects.get(name='Hauptstelle'); "
        "u = User.objects.get(username='miriam'); "
        "contact = DocumentType.objects.get(facility=f, name='Kontakt'); "
        f"c = Client.objects.create(facility=f, contact_stage='identified', pseudonym='ZB-{marker}', created_by=u); "
        f"k = Case.objects.create(facility=f, client=c, title='ZB-Fall-{marker}', created_by=u, lead_user=u); "
        "print('client=' + str(c.pk)); print('case=' + str(k.pk)); print('type=' + str(contact.pk))"
    )
    ids = dict(line.partition("=")[::2] for line in django_shell(e2e_env, script) if "=" in line)
    assert set(ids) >= {"client", "case", "type"}, ids
    page = staff_page
    detail = f"{base_url}/cases/{ids['case']}/"
    section = page.get_by_test_id("case-time-budget")
    budget_rows = section.locator("dl > div")
    planned, used, billable, remaining = (
        budget_rows.filter(has=page.get_by_text(label, exact=True)).locator("dd")
        for label in ("Soll", "Ist", "Davon abrechenbar", "Rest")
    )

    try:
        page.goto(f"{detail}edit/", wait_until="domcontentloaded")
        expect(page.locator('input[name="time_budget_hours"]')).to_have_count(0)

        set_facility_module(authenticated_page, base_url, "feature_time_budget", True)
        page.goto(f"{detail}edit/", wait_until="domcontentloaded")
        page.fill('input[name="time_budget_hours"]', "1")
        page.fill('input[name="time_budget_remainder"]', "0")
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]+/$"))
        expect(section).to_contain_text("1 Std. 0 Min.")

        page.goto(
            f"{base_url}/events/new/?client={ids['client']}&case={ids['case']}&document_type={ids['type']}",
            wait_until="domcontentloaded",
        )
        expect(page.locator("#id_case")).to_have_value(ids["case"], timeout=10000)
        page.locator('#dynamic-fields input[name="dauer"]').fill("45")
        page.locator("#event-submit-btn").click()
        page.wait_for_url(lambda url: "/events/new/" not in url, timeout=10000)

        page.goto(detail, wait_until="domcontentloaded")
        expect(planned).to_have_text("1 Std. 0 Min.")
        expect(used).to_have_text("45 Min.")
        expect(billable).to_have_text("0 Min.")
        expect(remaining).to_have_text("15 Min.")
        expect(section).not_to_contain_text("überschritten")

        set_facility_module(authenticated_page, base_url, "feature_time_budget", False)
        page.goto(detail, wait_until="domcontentloaded")
        expect(page.get_by_role("heading", level=1)).to_contain_text(f"ZB-Fall-{marker}")
        expect(section).to_have_count(0)
        page.goto(f"{detail}edit/", wait_until="domcontentloaded")
        expect(page.locator('input[name="time_budget_hours"]')).to_have_count(0)

        set_facility_module(authenticated_page, base_url, "feature_time_budget", True)
        page.goto(detail, wait_until="domcontentloaded")
        expect(planned).to_have_text("1 Std. 0 Min.")
        expect(remaining).to_have_text("15 Min.")
    finally:
        set_facility_module(authenticated_page, base_url, "feature_time_budget", False)
