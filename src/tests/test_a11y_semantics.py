"""Gerenderte ARIA-Semantik der WCAG-2.1-AA-Welle (Refs #1059, #1989).

Die Befunde dieser Welle sind Zustands- und Rollenangaben, die es im
gerenderten HTML entweder gibt oder nicht: ``aria-expanded`` an den
Disclosure-Triggern, ``aria-controls`` auf ein Panel, das es wirklich gibt,
``aria-pressed`` an den Zeitfilter-Knoepfen (kein Tab-Pattern) und am
Sprachumschalter sowie die Combobox-Rollen des Personen-Autocompletes.

Bewusst eine eigene Datei statt Anbau an die Feature-Tests: die Zusagen
gehoeren zusammen, nicht zu je einer Ansicht — und ein spaeteres
Screenreader-Audit (B3) findet hier den maschinell pruefbaren Teil.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.urls import reverse

from core.models import EventHistory


def _html(client, user, url: str) -> str:
    client.force_login(user)
    response = client.get(url)
    assert response.status_code == 200, f"{url} -> {response.status_code}"
    return response.content.decode()


def _id_count(html: str, element_id: str) -> int:
    """Zaehlt echte ``id=``-Attribute.

    Ein nacktes ``in``/``count`` auf ``id="x"`` zaehlt auch
    ``data-testid="x"`` mit — genau die Falle, die ein Doppel-id-Guard
    uebersehen wuerde.
    """
    return len(re.findall(rf'(?:^|\s)id="{re.escape(element_id)}"', html))


def _autocomplete_label(html: str) -> str:
    """Das <label> des Personen-Autocompletes — ueber das Eingabefeld gefunden.

    Ein Suchen nach ">Person" traefe auch den Navigationseintrag
    „Person anlegen"; das Label ist nur ueber seine Nachbarschaft zum
    ``aria-label="Person suchen"``-Feld eindeutig.
    """
    input_at = html.index('aria-label="Person suchen"')
    label_end = html.rindex("</label>", 0, input_at)
    label_start = html.rindex("<label", 0, label_end)
    return html[label_start:label_end]


def _tag_with(html: str, needle: str) -> str:
    """Gibt das oeffnende Tag zurueck, das ``needle`` enthaelt."""
    index = html.index(needle)
    start = html.rindex("<", 0, index)
    end = html.index(">", index)
    return html[start : end + 1]


def _status_text(html: str, region_id: str) -> str:
    """Textinhalt der ``<p id="{region_id}">…</p>``-Ansagezeile, getrimmt."""
    tag = _tag_with(html, f'id="{region_id}"')
    start = html.index(tag) + len(tag)
    end = html.index("</p>", start)
    return html[start:end].strip()


@pytest.mark.django_db
class TestOverflowMenuState:
    """A11Y-015 — der ``⋮``-Trigger meldete weder Zustand noch Ziel."""

    #: Detailseite -> Praefix der Panel-id aus der jeweiligen ``_actions.html``.
    def _urls(self, client_identified, case_open, sample_event):
        return [
            (reverse("core:client_detail", args=[client_identified.pk]), "client-overflow-"),
            (reverse("core:case_detail", args=[case_open.pk]), "case-overflow-"),
            (reverse("core:event_detail", args=[sample_event.pk]), "event-overflow-"),
        ]

    def test_trigger_announces_state_and_panel(self, client, lead_user, client_identified, case_open, sample_event):
        for url, prefix in self._urls(client_identified, case_open, sample_event):
            html = _html(client, lead_user, url)
            triggers = [_tag_with(html, f'data-testid="{variant}-overflow-menu"') for variant in ("desktop", "mobile")]
            assert triggers, url
            for variant, tag in zip(("desktop", "mobile"), triggers, strict=True):
                assert 'aria-haspopup="true"' in tag, (url, tag)
                assert 'aria-expanded="false"' in tag, (url, tag)
                assert ':aria-expanded="ariaExpanded"' in tag, (url, tag)
                assert f'aria-controls="{prefix}{variant}"' in tag, (url, tag)

    def test_every_aria_controls_target_exists_exactly_once(
        self, client, lead_user, client_identified, case_open, sample_event
    ):
        """Ein ``aria-controls`` auf eine fehlende — oder doppelte — id ist wertlos."""
        for url, prefix in self._urls(client_identified, case_open, sample_event):
            html = _html(client, lead_user, url)
            for variant in ("desktop", "mobile"):
                assert _id_count(html, f"{prefix}{variant}") == 1, (url, variant)

    def test_escape_is_bound_on_the_menu_scope(self, client, lead_user, client_identified, case_open, sample_event):
        for url, _prefix in self._urls(client_identified, case_open, sample_event):
            html = _html(client, lead_user, url)
            assert '@keydown.escape="closeWithFocus"' in html, url
            assert 'x-ref="trigger"' in html, url


@pytest.mark.django_db
class TestNavigationDisclosureState:
    """A11Y-028/029 — create, mobile More, and the persistent header search."""

    def test_sidebar_creation_uses_native_disclosure_with_focus_return(self, client, staff_user):
        html = _html(client, staff_user, reverse("core:zeitstrom"))
        root = _tag_with(html, 'data-testid="quick-create-desktop"')
        trigger = _tag_with(html, 'data-testid="sidebar-create-btn"')
        assert root.startswith("<details ")
        assert '@keydown.escape="closeWithFocus"' in root
        assert trigger.startswith("<summary ")
        assert 'x-ref="trigger"' in trigger
        for kind in ("event", "client", "workitem", "case"):
            assert f'data-testid="sidebar-create-{kind}"' in html

    def test_mobile_create_button(self, client, staff_user):
        html = _html(client, staff_user, reverse("core:zeitstrom"))
        tag = _tag_with(html, 'data-testid="mobile-nav-create"')

        assert 'aria-haspopup="true"' in tag
        assert ':aria-expanded="ariaExpanded"' in tag
        assert 'aria-controls="mobile-create-menu"' in tag
        assert _id_count(html, "mobile-create-menu") == 1

    def test_mobile_more_button(self, client, staff_user):
        html = _html(client, staff_user, reverse("core:zeitstrom"))
        tag = _tag_with(html, 'data-testid="mobile-nav-more"')

        assert 'aria-haspopup="true"' in tag
        assert ':aria-expanded="ariaMoreExpanded"' in tag
        assert 'aria-controls="mobile-more-items"' in tag
        assert _id_count(html, "mobile-more-items") == 1

    def test_header_search_controls_its_results(self, client, staff_user):
        html = _html(client, staff_user, reverse("core:zeitstrom"))
        tag = _tag_with(html, 'data-testid="global-search-input"')
        assert ':aria-expanded="ariaExpanded"' in tag
        assert 'aria-controls="global-search-results"' in tag
        assert _id_count(html, "global-search-results") == 1
        assert "mobile-nav-search" not in html

    def test_escape_closes_both_menus(self, client, staff_user):
        html = _html(client, staff_user, reverse("core:zeitstrom"))

        assert '@keydown.escape="closeWithFocus"' in html
        assert '@keydown.escape="closeMoreWithFocus"' in html


@pytest.mark.django_db
class TestLanguageSwitchPressedState:
    """A11Y-044 — der aktive Sprachstand lag nur in Farbklassen."""

    @pytest.mark.parametrize(
        ("testid", "value"),
        [("mobile-nav-language-de", "de"), ("mobile-nav-language-en", "en")],
    )
    def test_mobile_language_buttons_carry_aria_pressed(self, client, staff_user, testid, value):
        html = _html(client, staff_user, reverse("core:zeitstrom"))
        tag = _tag_with(html, f'data-testid="{testid}"')

        expected = "true" if value == "de" else "false"
        assert f'aria-pressed="{expected}"' in tag, tag

    def test_sidebar_language_buttons_carry_aria_pressed(self, client, staff_user):
        html = _html(client, staff_user, reverse("core:zeitstrom"))
        buttons = re.findall(r'<button[^>]*name="language"[^>]*>', html)

        assert len(buttons) == 4, "je zwei Umschalter in Sidebar und Mobil-Menue"
        assert sum('aria-pressed="true"' in tag for tag in buttons) == 2
        assert all("aria-pressed=" in tag for tag in buttons)


@pytest.mark.django_db
class TestHistoryEntryDisclosure:
    """A11Y-040 — der Verlauf-Details-Toggle im Ereignis-Detail."""

    def test_toggle_announces_state_and_target(self, client, staff_user, sample_event):
        EventHistory.objects.create(
            event=sample_event,
            action=EventHistory.Action.UPDATE,
            changed_by=staff_user,
            data_before={"notiz": "alt"},
            data_after={"notiz": "neu"},
        )
        html = _html(client, staff_user, reverse("core:event_detail", args=[sample_event.pk]))

        toggles = re.findall(r'<button[^>]*aria-controls="history-detail-\d+"[^>]*>', html)
        assert toggles, "kein Verlauf-Toggle gerendert"
        for tag in toggles:
            assert ':aria-expanded="ariaExpanded"' in tag, tag
            index = re.search(r'aria-controls="(history-detail-\d+)"', tag).group(1)
            assert _id_count(html, index) == 1, index


@pytest.mark.django_db
class TestListResultAnnouncement:
    """A11Y-035/036 — HTMX-Listen tauschten ihre Tabelle stumm aus.

    Refs #2155: die Ansage nannte bis hierher die auf der Seite SICHTBAREN
    Zeilen (client-seitig per ``focus-management.js``/``_announceResultCount``
    gezaehlt) statt des echten Paginator-Gesamtwerts. Der Vertrag ist jetzt:
    Erst-Render UND HTMX-Partial liefern denselben Satz aus
    ``<paginator>.count``/``.number``/``.paginator.num_pages`` — das Partial
    als ``hx-swap-oob="true"``-Fragment mit derselben ID wie die dauerhafte
    Zeile im Eltern-Template (``list.html``), kein Client-seitiges Zaehlen
    mehr.
    """

    LISTS = [
        ("core:client_list", "client-table", "client-list-status", "client-row"),
        ("core:case_list", "case-table", "case-list-status", "case-row"),
    ]

    @pytest.mark.parametrize(("route", "swap_id", "region_id", "_row"), LISTS)
    def test_status_region_lives_outside_the_swap_target(self, client, staff_user, route, swap_id, region_id, _row):
        """Eine Live-Region, die der Swap mit einfuegt, sagt nichts an.

        Sie muss vor dem Swap im DOM stehen — also NEBEN dem Swap-Ziel.
        """
        html = _html(client, staff_user, reverse(route))

        assert _id_count(html, region_id) == 1
        region_at = html.index(f'id="{region_id}"')
        swap_at = html.index(f'id="{swap_id}"')
        assert region_at < swap_at, "Ansagezeile liegt im oder hinter dem Swap-Ziel"

        region_tag = _tag_with(html, f'id="{region_id}"')
        assert 'role="status"' in region_tag
        assert 'aria-live="polite"' in region_tag
        assert "sr-only" in region_tag

    @pytest.mark.parametrize(("route", "swap_id", "region_id", "_row"), LISTS)
    def test_swap_target_no_longer_carries_a_client_side_announce_contract(
        self, client, staff_user, route, swap_id, region_id, _row
    ):
        """Refs #2155 (Assertion verschaerft — vormals forderte dieser Test die
        ``data-hx-announce-*``-Attribute; sie sind mit dem client-seitigen
        Zaehlpfad entfallen). Regressionswaechter: die alten Attribute duerfen
        nicht wiederkehren, sonst laeuft wieder eine zweite, aus der
        Zeilenzahl gespeiste Ansage neben dem OOB-Fragment."""
        html = _html(client, staff_user, reverse(route))
        tag = _tag_with(html, f'id="{swap_id}"')

        assert "data-hx-announce-region=" not in tag, tag
        assert "data-hx-announce-rows=" not in tag, tag
        assert "data-hx-announce-none=" not in tag, tag
        assert "data-hx-announce-one=" not in tag, tag
        assert "data-hx-announce-many=" not in tag, tag

    @pytest.mark.parametrize(("route", "swap_id", "region_id", "_row"), LISTS)
    def test_swap_target_opts_out_of_the_focus_manager(self, client, staff_user, route, swap_id, region_id, _row):
        """Sonst fokussiert focus-management.js den Container zusaetzlich —
        und die Liste wird ein zweites Mal vorgelesen (Doppelansage)."""
        html = _html(client, staff_user, reverse(route))
        tag = _tag_with(html, f'id="{swap_id}"')

        assert "data-hx-no-focus" in tag, tag

    def test_first_render_announces_the_total_not_the_row_count(self, client, staff_user, client_identified):
        """Refs #2155 (Assertion verschaerft — vormals pruefte dieser Test nur,
        dass ein ``data-hx-announce-rows``-Selektor zum Markup passt; jetzt
        steht der volle Gesamtwert-Satz direkt in der Ansagezeile)."""
        html = _html(client, staff_user, reverse("core:client_list"))

        assert _status_text(html, "client-list-status") == "1 Person gefunden."

    def test_case_first_render_announces_the_total_not_the_row_count(self, client, staff_user, case_open):
        html = _html(client, staff_user, reverse("core:case_list"))

        assert _status_text(html, "case-list-status") == "1 Fall gefunden."

    @pytest.mark.parametrize(("route", "_swap", "region_id", "_row"), LISTS)
    def test_partial_response_ships_exactly_one_oob_status_fragment(
        self, client, staff_user, route, _swap, region_id, _row
    ):
        """Refs #2155 (Assertion verschaerft — vormals durfte die Region GAR
        NICHT im Partial vorkommen; jetzt MUSS sie als ``hx-swap-oob``-Fragment
        vorkommen, GENAU EINMAL — sonst entweder Doppelansage (4.1.1, zwei
        Elemente mit derselben ID) oder gar keine Ansage nach einem Swap)."""
        client.force_login(staff_user)
        response = client.get(reverse(route), headers={"HX-Request": "true"})
        content = response.content.decode()

        assert response.status_code == 200
        assert _id_count(content, region_id) == 1
        tag = _tag_with(content, f'id="{region_id}"')
        assert 'hx-swap-oob="true"' in tag, tag
        assert 'role="status"' in tag, tag
        assert 'aria-live="polite"' in tag, tag

    def test_partial_response_total_matches_the_first_render(self, client, staff_user, client_identified):
        """Erst-Render und HTMX-Partial muessen denselben Satz liefern — sonst
        weicht die Ansage nach dem ersten Filterwechsel vom Ausgangszustand ab,
        obwohl sich am Gesamtwert nichts geaendert hat."""
        full_html = _html(client, staff_user, reverse("core:client_list"))
        full_content = _status_text(full_html, "client-list-status")

        client.force_login(staff_user)
        partial = client.get(reverse("core:client_list"), headers={"HX-Request": "true"}).content.decode()
        partial_content = _status_text(partial, "client-list-status")

        assert full_content == partial_content == "1 Person gefunden."


@pytest.fixture
def time_filters(facility):
    """Zwei benannte Zeitfilter — die Tableiste rendert erst mit ihnen."""
    from core.models import TimeFilter

    return [
        TimeFilter.objects.create(
            facility=facility,
            label="Frühdienst",
            start_time="08:00",
            end_time="16:00",
            sort_order=0,
        ),
        TimeFilter.objects.create(
            facility=facility,
            label="Nachtdienst",
            start_time="22:00",
            end_time="08:00",
            sort_order=1,
        ),
    ]


@pytest.mark.django_db
class TestShiftSelect:
    """A11Y-017 (superseded): the shift choice is a native ``<select>`` with a visible label.

    The former strip of toggle buttons carried its state in ``aria-pressed``.
    A native select exposes name, role and value to assistive technology
    without ARIA, so there is no state attribute left to keep in sync.
    """

    def _select(self, html: str) -> str:
        return re.search(r'<select[^>]*id="zeitstrom-shift-select".*?</select>', html, re.DOTALL).group(0)

    def test_select_has_a_visible_label(self, client, staff_user, time_filters):
        html = _html(client, staff_user, reverse("core:zeitstrom"))

        assert re.search(r'<label[^>]*for="zeitstrom-shift-select"[^>]*>\s*Schicht\s*</label>', html)

    def test_no_toggle_button_pattern_is_left(self, client, staff_user, time_filters):
        html = _html(client, staff_user, reverse("core:zeitstrom"))
        select = self._select(html)

        assert "aria-pressed" not in select
        assert 'role="tab' not in html

    def test_exactly_one_option_is_selected(self, client, staff_user, time_filters):
        html = _html(client, staff_user, reverse("core:zeitstrom"))

        assert len(re.findall(r"<option[^>]*\bselected\b", self._select(html))) == 1

    def test_the_selected_option_is_the_chosen_shift(self, client, staff_user, time_filters):
        chosen = time_filters[1]
        client.force_login(staff_user)
        html = client.get(reverse("core:zeitstrom"), {"time_filter": str(chosen.pk)}).content.decode()

        selected = re.findall(r"<option[^>]*\bselected\b[^>]*>", self._select(html))
        assert len(selected) == 1
        assert f'value="{chosen.pk}"' in selected[0]

    def test_all_is_selected_for_the_whole_day(self, client, staff_user, time_filters):
        client.force_login(staff_user)
        html = client.get(reverse("core:zeitstrom"), {"time_filter": "all"}).content.decode()

        selected = re.findall(r"<option[^>]*\bselected\b[^>]*>", self._select(html))
        assert len(selected) == 1 and 'value="all"' in selected[0]

    def test_the_view_switch_names_its_group_and_marks_the_current_view(self, client, staff_user, time_filters):
        html = _html(client, staff_user, reverse("core:zeitstrom"))
        group = _tag_with(html, 'aria-label="Ansicht"')

        assert 'role="group"' in group, group
        assert len(re.findall(r'data-testid="zeitstrom-tab-[a-z]+"[^>]*aria-current="page"', html)) == 1


@pytest.mark.django_db
class TestWorkitemClientAutocomplete:
    """A11Y-026 / #1989 — die gedriftete Kopie in ``workitems/form.html``."""

    URL_NAME = "core:workitem_create"

    def test_form_uses_the_shared_partial_instead_of_a_copy(self):
        """Die Drift endet nur, wenn das Markup EINMAL existiert."""
        form = Path("src/templates/core/workitems/form.html").read_text(encoding="utf-8")

        assert "components/_client_autocomplete.html" in form
        # Der Alpine-Scope steht jetzt in der Partial, nicht mehr im Formular.
        assert 'x-data="clientAutocomplete"' not in form
        assert "data-autocomplete-url" not in form

    def test_input_is_a_combobox(self, client, staff_user):
        html = _html(client, staff_user, reverse(self.URL_NAME))
        tag = _tag_with(html, 'aria-label="Person suchen"')

        assert 'role="combobox"' in tag, tag
        assert ':aria-expanded="ariaExpanded"' in tag, tag
        assert 'aria-autocomplete="list"' in tag, tag
        assert 'aria-controls="client-autocomplete-list"' in tag, tag

    @pytest.mark.parametrize(
        "handler",
        [
            "@keydown.arrow-down.prevent=&quot;moveHighlightDown&quot;",
            "@keydown.arrow-up.prevent=&quot;moveHighlightUp&quot;",
            "@keydown.enter.prevent=&quot;confirmHighlight&quot;",
            "@keydown.escape=&quot;hideResults&quot;",
        ],
    )
    def test_the_four_keyboard_handlers_are_wired(self, client, staff_user, handler):
        html = _html(client, staff_user, reverse(self.URL_NAME))
        plain = handler.replace("&quot;", '"')

        assert plain in html, plain

    def test_result_list_carries_listbox_and_option_roles(self, client, staff_user):
        html = _html(client, staff_user, reverse(self.URL_NAME))

        listbox = _tag_with(html, 'id="client-autocomplete-list"')
        assert 'role="listbox"' in listbox, listbox
        assert _id_count(html, "client-autocomplete-list") == 1

        option = _tag_with(html, 'role="option"')
        assert ':aria-selected="c.isHighlighted"' in option, option

    def test_the_optional_field_keeps_no_required_marker(self, client, staff_user):
        """``WorkItemForm.client`` ist optional (Refs #1786) — ein Sternchen
        oder ``aria-required`` waere hier schlicht falsch."""
        html = _html(client, staff_user, reverse(self.URL_NAME))
        tag = _tag_with(html, 'aria-label="Person suchen"')

        assert "aria-required" not in tag, tag
        assert "*" not in _autocomplete_label(html)

    def test_the_field_names_are_unchanged(self, client, staff_user):
        """Verhaltensneutral: dasselbe hidden input, derselbe Scope."""
        html = _html(client, staff_user, reverse(self.URL_NAME))

        assert 'name="client"' in html
        assert ':value="selectedId"' in html
        assert 'x-data="clientAutocomplete"' in html

    def test_pinned_branch_is_untouched(self, client, staff_user, sample_workitem):
        """Der ``client_locked``-Zweig bleibt ohne Autocomplete."""
        html = _html(client, staff_user, reverse("core:workitem_update", args=[sample_workitem.pk]))

        assert 'data-testid="client-pinned"' in html
        # Die globalen Suchfelder tragen seit B2 ebenfalls role="combobox";
        # gepinnt wird nur, dass das PERSONEN-Autocomplete nicht gerendert ist.
        assert 'x-data="clientAutocomplete"' not in html
        assert 'aria-label="Person suchen"' not in html

    def test_event_form_keeps_its_anonymous_branch(self, client, staff_user):
        """Gegenprobe zur zweiten Bestandseinbindung (Cross-Review B2', NIEDRIG).

        ``events/create.html`` bindet die Partial mit ``anonymous_mode=True``
        ein. Dieser Zweig steht VOR der geaenderten ``required_field``-Zeile —
        das Sternchen bleibt dort das reaktive ``x-show``-Span, und ein festes
        ``*`` oder ``aria-required`` darf nicht auftauchen.
        """
        html = _html(client, staff_user, reverse("core:event_create"))
        label = _autocomplete_label(html)
        tag = _tag_with(html, 'aria-label="Person suchen"')

        assert 'x-show="notAnonymousAllowed"' in label, label
        assert label.count("*") == 1, label
        assert "aria-required" not in tag, tag
        assert 'role="combobox"' in tag, tag

    def test_case_form_keeps_its_required_marker(self, client, staff_user, client_identified):
        """Gegenprobe: ``CaseForm.client`` ist Pflicht — dort bleibt das Sternchen."""
        html = _html(client, staff_user, reverse("core:case_create"))
        tag = _tag_with(html, 'aria-label="Person suchen"')

        assert 'aria-required="true"' in tag, tag
        assert "*" in _autocomplete_label(html)


@pytest.mark.django_db
class TestAutocompleteErrorWiring:
    """Cross-Review B2' (MITTEL, R-B2p-9) — Fehler eines OPTIONALEN Personenfelds.

    ``aria-invalid``/``aria-describedby`` lagen im ``required_field``-Zweig der
    gemeinsamen Partial. Das Aufgaben-Formular hat ein optionales
    ``client``-Feld (Refs #1786), das bei einem ungueltigen Wert dennoch einen
    Fehler traegt: Die Fehlerliste wurde gerendert, war aber mit der Combobox
    nicht verknuepft.
    """

    INVALID = "nicht-uuid"

    def _post(self, client, user, url, data):
        client.force_login(user)
        response = client.post(url, data)
        assert response.status_code == 200, "Formular sollte mit Fehlern neu rendern"
        return response.content.decode()

    def test_optional_field_with_error_is_wired_to_its_message(self, client, staff_user):
        html = self._post(
            client,
            staff_user,
            reverse("core:workitem_create"),
            {"item_type": "task", "title": "T", "priority": "normal", "client": self.INVALID},
        )
        tag = _tag_with(html, 'aria-label="Person suchen"')

        assert 'aria-invalid="true"' in tag, tag
        assert 'aria-describedby="id_client-error"' in tag, tag
        # Das Ziel muss es geben — sonst zeigt aria-describedby ins Leere.
        assert _id_count(html, "id_client-error") == 1
        # Optional bleibt optional: kein aria-required.
        assert "aria-required" not in tag, tag

    def test_required_field_with_error_keeps_both_annotations(self, client, staff_user, client_identified):
        """Gegenprobe Pflichtfeld: dort war die Verknuepfung schon vorher da."""
        html = self._post(client, staff_user, reverse("core:case_create"), {"title": "T", "client": self.INVALID})
        tag = _tag_with(html, 'aria-label="Person suchen"')

        assert 'aria-required="true"' in tag, tag
        assert 'aria-invalid="true"' in tag, tag
        assert 'aria-describedby="id_client-error"' in tag, tag

    @pytest.mark.parametrize(
        ("route", "expect_required"),
        [
            ("core:case_create", True),
            ("core:event_create", False),
            ("core:workitem_create", False),
        ],
    )
    def test_error_free_renderings_keep_their_attribute_sequence(
        self, client, staff_user, client_identified, route, expect_required
    ):
        """Der Fix darf die drei Bestandsrenderings nicht verschieben.

        Gepinnt wird die Attributfolge der Combobox — inklusive der Aussage,
        dass OHNE Fehler weder ``aria-invalid`` noch ``aria-describedby``
        auftauchen.
        """
        html = _html(client, staff_user, reverse(route))
        tag = _tag_with(html, 'aria-label="Person suchen"')
        attrs = re.findall(r"(?:^|\s)(:?(?:aria-|role)[\w-]*)=", tag)

        expected = ["aria-label"]
        if expect_required:
            expected.append("aria-required")
        expected += [
            "role",
            "aria-expanded",
            ":aria-expanded",
            "aria-autocomplete",
            "aria-controls",
            ":aria-controls",
            ":aria-activedescendant",
        ]
        assert attrs == expected, tag
        assert "aria-invalid" not in tag
        assert "aria-describedby" not in tag
