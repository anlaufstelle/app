"""E2E-Tests: Filter für WorkItem-Inbox und Timeline.

Testet:
- WorkItem-Inbox: Typ-, Priorität- und Zuweisungs-Filter
- Timeline: Dokumentationstyp-Filter
"""

import re

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell

pytestmark = pytest.mark.e2e


class TestWorkItemInboxFilters:
    """WorkItem-Inbox-Filter aktualisieren die Liste per HTMX."""

    def test_mobile_filter_disclosure_restores_and_summarizes_selection(self, staff_page, base_url):
        page = staff_page
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{base_url}/workitems/?priority=urgent", wait_until="domcontentloaded")

        toggle = page.get_by_test_id("workitem-filter-toggle")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(toggle).to_contain_text("Dringend")
        expect(page.locator("#filter-priority")).to_be_hidden()
        assert toggle.evaluate("el => el.offsetHeight + parseFloat(getComputedStyle(el).marginBottom)") <= 56

        toggle.press("Space")
        expect(toggle).to_be_focused()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        page.locator("#filter-priority").select_option("important")
        expect(page).to_have_url(re.compile(r"[?&]priority=important"))
        expect(toggle).to_contain_text("Wichtig")
        expect(toggle).to_have_attribute("aria-expanded", "true")

        toggle.press("Enter")
        expect(toggle).to_be_focused()
        expect(page.locator("#filter-priority")).to_be_hidden()

        page.goto(f"{base_url}/workitems/", wait_until="domcontentloaded")
        expect(toggle).to_contain_text("Wichtig")
        expect(toggle).to_have_attribute("aria-expanded", "false")

        page.set_viewport_size({"width": 1280, "height": 900})
        expect(toggle).to_be_hidden()
        expect(page.locator("#filter-priority")).to_be_visible()

    def _create_workitem(self, page, base_url, title, item_type="Aufgabe", priority="Normal", assignee_label=None):
        """WorkItem über das Formular erstellen.

        ``assignee_label=None`` lässt die Aufgabe unzugewiesen (Teamaufgabe);
        ein Label weist sie der genannten Person zu.
        """
        page.goto(f"{base_url}/workitems/new/")
        page.wait_for_load_state("domcontentloaded")

        page.fill("input[name='title']", title)
        page.select_option("select[name='item_type']", label=item_type)
        page.select_option("select[name='priority']", label=priority)
        if assignee_label is not None:
            page.select_option("select[name='assigned_to']", label=assignee_label)

        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/workitems/$"))

    def test_inbox_type_filter(self, authenticated_page, base_url):
        """Typ-Filter in der Inbox filtert WorkItems nach Typ."""
        page = authenticated_page

        self._create_workitem(page, base_url, "E2E-Aufgabe-Filter", item_type="Aufgabe")
        self._create_workitem(page, base_url, "E2E-Hinweis-Filter", item_type="Hinweis")

        page.goto(f"{base_url}/workitems/")
        page.wait_for_load_state("domcontentloaded")

        # Beide sichtbar
        assert page.locator("text=E2E-Aufgabe-Filter").count() > 0
        assert page.locator("text=E2E-Hinweis-Filter").count() > 0

        # Nach Aufgabe filtern
        page.select_option("#filter-item-type", value="task")
        page.wait_for_load_state("domcontentloaded")
        # HTMX-Swap: Hinweis-Eintrag muss aus der Inbox verschwinden.
        expect(page.locator("#inbox-content").locator("text=E2E-Hinweis-Filter")).to_have_count(0)

        assert page.locator("text=E2E-Aufgabe-Filter").count() > 0
        assert page.locator("#inbox-content").locator("text=E2E-Hinweis-Filter").count() == 0

    def test_inbox_priority_filter(self, authenticated_page, base_url):
        """Priorität-Filter in der Inbox filtert WorkItems nach Priorität."""
        page = authenticated_page

        self._create_workitem(page, base_url, "E2E-Dringend-Filter", priority="Dringend")
        self._create_workitem(page, base_url, "E2E-Normal-Filter", priority="Normal")

        page.goto(f"{base_url}/workitems/")
        page.wait_for_load_state("domcontentloaded")

        # Nach Dringend filtern
        page.select_option("#filter-priority", value="urgent")
        page.wait_for_load_state("domcontentloaded")
        # HTMX-Swap: Normal-Eintrag muss aus der Inbox verschwinden.
        expect(page.locator("#inbox-content").locator("text=E2E-Normal-Filter")).to_have_count(0)

        assert page.locator("text=E2E-Dringend-Filter").count() > 0
        assert page.locator("#inbox-content").locator("text=E2E-Normal-Filter").count() == 0

    def test_default_filter_matches_list_and_me_is_strict(self, staff_page, base_url):
        """Refs #1145: Der sichtbare Default-Filter passt zur geladenen Liste.

        Beim Aufruf der Aufgabenübersicht ohne Filter (z.B. aus einem anderen
        Menüpunkt) zeigte das Dropdown sichtbar "Mir zugewiesen", lieferte aber
        zusätzlich unzugewiesene Teamaufgaben — Anzeige und Filterwirkung liefen
        auseinander, bis der Filter einmal manuell umgeschaltet wurde.

        Erwartet jetzt:
        - Default-Auswahl ist nicht der strikte "me"-Filter, sondern die eigene
          Option "Mir & unzugewiesene"; die unzugewiesene Aufgabe ist sichtbar.
        - Erst die bewusste Wahl von "Mir zugewiesen" blendet die unzugewiesene
          Aufgabe aus und zeigt ausschließlich eigene Aufgaben — ohne dass ein
          Wechsel auf einen anderen Filter und zurück nötig ist.
        """
        page = staff_page
        mine = "E2E-Mir-zugewiesen"
        team = "E2E-Team-unzugewiesen"
        self._create_workitem(page, base_url, mine, assignee_label="Miriam Schmidt")
        self._create_workitem(page, base_url, team, assignee_label=None)

        # Frischer Aufruf ohne Query-Parameter (wie aus einem anderen Menü).
        page.goto(f"{base_url}/workitems/")
        page.wait_for_load_state("domcontentloaded")
        page.wait_for_selector("#inbox-content")

        select = page.locator("#filter-assigned-to")
        # Sichtbare Auswahl ist der Default-Sentinel, nicht der strikte me-Filter.
        assert select.input_value() == "mine_team"
        expect(select.locator("option[value='mine_team']")).to_have_attribute("selected", "")
        # Default-Liste enthält die unzugewiesene Teamaufgabe (passt zum Label).
        assert page.locator(f"#inbox-content a:has-text('{team}')").count() > 0
        assert page.locator(f"#inbox-content a:has-text('{mine}')").count() > 0

        # Bewusst auf "Mir zugewiesen" (strikt) wechseln — ein einziger Schritt.
        page.select_option("#filter-assigned-to", value="me")
        page.wait_for_load_state("domcontentloaded")
        # Die unzugewiesene Teamaufgabe verschwindet, die eigene bleibt.
        expect(page.locator(f"#inbox-content a:has-text('{team}')")).to_have_count(0)
        assert page.locator(f"#inbox-content a:has-text('{mine}')").count() > 0

    def test_changing_type_filter_keeps_assigned_scope(self, staff_page, base_url):
        """Refs #1145 (Reopen): Ein anderer Filter darf die Zuweisungs-Sicht nicht
        heimlich auf "Alle" aufweiten.

        Wurzel des wiedereröffneten Tickets: Die Bulk-Aktions-Forms tragen eigene
        Selects ``name="assigned_to"`` / ``name="priority"``. Solange die
        Filter-Selects ihre Geschwister per ``hx-include="[name='…']"`` einbanden,
        matchten diese Selektoren **auch** die (leeren) Bulk-Selects: HTMX hängte
        beim Typ-/Prioritäts-Filter einen zweiten leeren ``assigned_to=`` an die
        Query, und ``request.GET.get`` nahm den letzten (leeren = "Alle") Wert. Der
        sichtbare Filter blieb auf "Mir & unzugewiesene", die Liste zeigte aber
        plötzlich fremd-zugewiesene Aufgaben.

        Erwartet jetzt: Nach dem Umschalten des Typ-Filters bleibt die
        Default-Sicht erhalten — die fremd-zugewiesene Aufgabe taucht nicht auf,
        und das Zuweisungs-Select steht weiter auf ``mine_team``.
        """
        page = staff_page
        mine = "E2E-Scope-Mir"
        anchor = "E2E-Scope-Hinweis"
        foreign = "E2E-Scope-Fremd"
        # Miriam (staff) ist eingeloggt; die Fremd-Aufgabe wird Emma zugewiesen.
        self._create_workitem(page, base_url, mine, item_type="Aufgabe", assignee_label="Miriam Schmidt")
        # Eigener Hinweis als Swap-Anker: er ist im Default sichtbar und
        # *verschwindet* beim Wechsel auf den Typ-Filter "Aufgabe". Erst sein
        # Verschwinden belegt zuverlässig, dass der HTMX-Swap abgeschlossen ist —
        # ohne diesen Anker prüft ``to_have_count(0)`` für die Fremd-Aufgabe ggf.
        # noch den (foreign-freien) Pre-Swap-DOM und wäre falsch-grün.
        self._create_workitem(page, base_url, anchor, item_type="Hinweis", assignee_label="Miriam Schmidt")
        self._create_workitem(page, base_url, foreign, item_type="Aufgabe", assignee_label="Emma Müller")

        # Frischer Default-Aufruf: Fremd-Aufgabe ist nicht sichtbar, eigene da.
        page.goto(f"{base_url}/workitems/")
        page.wait_for_load_state("domcontentloaded")
        page.wait_for_selector("#inbox-content")
        select = page.locator("#filter-assigned-to")
        assert select.input_value() == "mine_team"
        expect(page.locator(f"#inbox-content a:has-text('{anchor}')")).to_have_count(1)
        expect(page.locator(f"#inbox-content a:has-text('{foreign}')")).to_have_count(0)
        assert page.locator(f"#inbox-content a:has-text('{mine}')").count() > 0

        # Typ-Filter auf "Aufgabe" umschalten (nicht der Zuweisungs-Filter).
        page.select_option("#filter-item-type", value="task")
        page.wait_for_load_state("domcontentloaded")
        # Swap-Abschluss-Anker: der eigene Hinweis ist nach dem Typ-Filter weg.
        expect(page.locator(f"#inbox-content a:has-text('{anchor}')")).to_have_count(0)
        # Jetzt gegen den vollständig getauschten DOM prüfen: die fremd-
        # zugewiesene Aufgabe darf nicht hereinrutschen, die eigene bleibt.
        expect(page.locator(f"#inbox-content a:has-text('{foreign}')")).to_have_count(0)
        assert page.locator(f"#inbox-content a:has-text('{mine}')").count() > 0
        # Die sichtbare Zuweisungs-Auswahl ist unverändert die Default-Sicht.
        assert select.input_value() == "mine_team"


@pytest.fixture
def assignee_without_workitems(e2e_env):
    assignee_id = django_shell(
        e2e_env,
        """
from uuid import uuid4
from core.models import User

facility = User.objects.get(username="admin").facility
assignee = User.objects.create_user(username=f"e2e-reset-{uuid4().hex}", facility=facility, role=User.Role.STAFF)
print(assignee.pk)
""",
    )[-1]
    try:
        yield assignee_id
    finally:
        django_shell(e2e_env, f"from core.models import User; User.objects.filter(pk={assignee_id!r}).delete()")


class TestInboxFilterUrlPersistence:
    """Refs #1611: Der aktive Filter landet in der URL und wird ohne Flash restauriert.

    Ersetzt den bisherigen "ungefiltert rendern -> ~50 ms später per HTMX-Swap
    gefiltert ersetzen"-Flash: Die Filter-Selects tragen ``hx-replace-url``
    (Querystring landet in der URL, ohne History-Spam), und der Restore beim
    Einstieg ohne Querystring läuft per ``location.replace`` — der Server
    rendert sofort korrekt gefiltert.
    """

    def _create_workitem(self, page, base_url, title, item_type="Aufgabe", priority="Normal"):
        page.goto(f"{base_url}/workitems/new/")
        page.wait_for_load_state("domcontentloaded")
        page.fill("input[name='title']", title)
        page.select_option("select[name='item_type']", label=item_type)
        page.select_option("select[name='priority']", label=priority)
        page.locator("#main-content button[type='submit']").click()
        page.wait_for_url(re.compile(r"/workitems/$"))

    def test_filter_writes_querystring_to_url(self, authenticated_page, base_url):
        """Ein Filterwechsel schreibt den Querystring per hx-replace-url in die URL."""
        page = authenticated_page
        page.goto(f"{base_url}/workitems/")
        page.wait_for_load_state("domcontentloaded")

        page.select_option("#filter-priority", value="important")
        page.wait_for_load_state("domcontentloaded")

        expect(page).to_have_url(re.compile(r"[?&]priority=important"))

    def test_persisted_filter_restored_via_url_without_flash(self, authenticated_page, base_url):
        """Rückkehr ohne Querystring (Sidebar-Stil) landet direkt auf der gefilterten URL.

        Der persistierte Filter wird per Redirect in die URL gehoben; die nicht
        passende Aufgabe fehlt vom ersten Server-Render an (kein Flash).
        """
        page = authenticated_page
        self._create_workitem(page, base_url, "E2E-URL-Aufgabe", item_type="Aufgabe")
        self._create_workitem(page, base_url, "E2E-URL-Hinweis", item_type="Hinweis")

        page.goto(f"{base_url}/workitems/")
        page.wait_for_load_state("domcontentloaded")
        # Typ-Filter setzen -> in sessionStorage persistiert und in der URL.
        page.select_option("#filter-item-type", value="task")
        page.wait_for_load_state("domcontentloaded")

        # Woanders hin, dann per query-loser URL (wie über den Sidebar-Link) zurück.
        page.goto(f"{base_url}/clients/")
        page.wait_for_load_state("domcontentloaded")
        page.goto(f"{base_url}/workitems/")

        # Restore-Redirect hebt den Filter in die URL.
        page.wait_for_url(re.compile(r"[?&]item_type=task"))
        # Der Hinweis ist vom ersten (gefilterten) Server-Render an nicht sichtbar.
        expect(page.locator("#inbox-content").locator("text=E2E-URL-Hinweis")).to_have_count(0)
        assert page.locator("text=E2E-URL-Aufgabe").count() > 0

    def test_reset_link_clears_persisted_filters(self, authenticated_page, base_url, assignee_without_workitems):
        """ "Filter zurücksetzen" löscht den persistierten State dauerhaft."""
        page = authenticated_page
        self._create_workitem(page, base_url, "E2E-Reset-Aufgabe", item_type="Aufgabe", priority="Normal")

        page.goto(f"{base_url}/workitems/")
        page.wait_for_load_state("domcontentloaded")
        # Eine eigene Zuweisung ohne Aufgaben bleibt auch nach anderen Tests leer.
        page.select_option("#filter-assigned-to", value=assignee_without_workitems)
        expect(page).to_have_url(re.compile(rf"[?&]assigned_to={assignee_without_workitems}\b"))

        reset = page.locator("#inbox-content [data-filter-reset]").first
        expect(reset).to_be_visible()
        reset.click()
        page.wait_for_url(re.compile(r"/workitems/$"))

        # sessionStorage ist geleert -> kein Restore-Redirect zurück in die leere Sicht.
        stored = page.evaluate("() => sessionStorage.getItem('filters:/workitems/')")
        assert stored is None
        assert page.locator("text=E2E-Reset-Aufgabe").count() > 0


class TestTimelineDocTypeFilter:
    """Timeline-Dokumentationstyp-Filter filtert Events."""

    def test_timeline_doc_type_filter_exists(self, authenticated_page, base_url):
        """Dokumentationstyp-Dropdown ist auf der Timeline-Seite sichtbar."""
        page = authenticated_page

        page.goto(f"{base_url}/timeline/")
        page.wait_for_load_state("domcontentloaded")

        doc_type_select = page.locator("#filter-doc-type")
        assert doc_type_select.count() > 0, "Dokumentationstyp-Filter-Dropdown nicht gefunden"

    @pytest.mark.usefixtures("steady_shift")
    def test_timeline_doc_type_filter_updates_events(self, authenticated_page, base_url):
        """Dokumentationstyp-Filter aktualisiert die Event-Liste per HTMX."""
        page = authenticated_page

        # Event erstellen
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")
        page.select_option("select[name='document_type']", label="Kontakt")
        page.wait_for_load_state("domcontentloaded")

        autocomplete = page.locator("input[placeholder='Pseudonym eingeben...']")
        autocomplete.fill("Stern")
        page.locator("button:has-text('Stern-42')").wait_for(state="visible", timeout=5000)
        page.locator("button:has-text('Stern-42')").click()

        # Refs #1349: primärer Button — generischer Submit-Selektor ist auf
        # der Event-Anlege-Seite seit "Speichern & nächster Kontakt" mehrdeutig.
        page.locator("#event-submit-btn").click()
        page.wait_for_url(re.compile(r"/events/[0-9a-f-]+/$"))

        # Zeitstrom aufrufen (Doc-Type-Filter ist auf /)
        page.goto(f"{base_url}/timeline/")
        page.wait_for_load_state("domcontentloaded")

        doc_type_select = page.locator("#filter-doc-type")
        expect(doc_type_select).to_be_visible()
        with page.expect_response(
            lambda response: "/partials/timeline/feed/" in response.url and response.status == 200
        ):
            doc_type_select.select_option(label="Kontakt")
        selected = doc_type_select.input_value()
        expect(page.locator("#feed-list")).to_be_visible()
        expect(page.get_by_test_id("zeitstrom-contacts-list")).to_have_attribute(
            "href", re.compile(rf"doc_type={selected}.*created_via=standard")
        )


class TestFilterPersistenceExcludesQ:
    """Filter-Persistenz schliesst ``q``-Felder aus (Refs #787, C-19).

    Pseudonym-Suchbegriffe sind Klartext-PII. Die Filter-Persistence-JS legte
    bisher alle named Inputs in SessionStorage ab, einschliesslich ``q``. Nach
    dem Fix bleibt ``q`` aussen vor; kategoriale Filter (``stage``, ``age``)
    werden weiterhin persistiert.

    Refs #929: zuvor in ``test_filter_persistence_q.py`` (61 LOC),
    hier eingegliedert, Original gelöscht.
    """

    def test_q_not_in_session_storage(self, authenticated_page, base_url):
        page = authenticated_page
        page.goto(f"{base_url}/clients/")
        page.wait_for_load_state("domcontentloaded")

        # The single global header search is outside the persisted list filters.
        q_input = page.locator("[data-testid='global-search-input']")
        expect(q_input).to_be_visible(timeout=10000)
        q_input.fill("Stern")
        # Etwas warten, damit die debounced saveFilters()-Logik durchlaeuft.
        page.wait_for_timeout(500)

        stored = page.evaluate("() => sessionStorage.getItem('filters:/clients/')")
        # Entweder kein Eintrag (alles default), oder Eintrag ohne 'q'-Schluessel.
        if stored is not None:
            import json

            state = json.loads(stored)
            assert "q" not in state, f"q-Suchbegriff darf nicht in SessionStorage stehen, gefunden: {state}. Refs #787."

    def test_categorical_filter_still_persists(self, authenticated_page, base_url):
        """Sanity: kategoriale Filter (z.B. ``stage``) werden weiterhin gespeichert,
        damit die Default-Persistierung nicht gleich mit-deaktiviert wurde."""
        page = authenticated_page
        page.goto(f"{base_url}/clients/")
        page.wait_for_load_state("domcontentloaded")

        # Stage-Select auf "Nur Pseudonym" stellen.
        stage_select = page.locator("select[name='stage']")
        expect(stage_select).to_be_visible(timeout=10000)
        stage_select.select_option("identified")
        page.wait_for_timeout(500)

        stored = page.evaluate("() => sessionStorage.getItem('filters:/clients/')")
        assert stored is not None, (
            "Kategoriale Filter muessen weiterhin persistiert werden — "
            "wenn dieser Assert kippt, hat C-19 zu viel ausgeschlossen."
        )
        import json

        state = json.loads(stored)
        assert state.get("stage") == "identified"
        assert "q" not in state
