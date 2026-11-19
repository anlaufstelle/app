"""The shared search lives once in the sticky header on desktop and mobile.

The search page uses that same header position with direct full-result updates.
Enter keeps the native GET fallback; role gates, focus order and result targets
remain part of the search contract.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.urls import reverse

# Robust gegen den Arbeitsordner des Laufs (Repo-Wurzel wie ``make ci`` oder
# ``src/`` bei gezielten Einzeltests).
TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
PARTIAL = "partials/_search_field.html"

# The header has a dropdown variant and a full-results page variant.
FIELD_TESTIDS = ("search-field-header", "search-field-page")


def _tag(content: str, needle: str, tag_name: str = "form") -> str:
    """Oeffnender ``<tag ...>`` um die Fundstelle ``needle``."""
    idx = content.index(needle)
    return content[content.rindex(f"<{tag_name}", 0, idx) : content.index(">", idx)]


def _field_form(content: str, testid: str) -> str:
    return _tag(content, f'data-testid="{testid}"', "form")


def _field_input(content: str, testid: str) -> str:
    """Das ``<input name="q">`` innerhalb des Formulars mit ``testid``."""
    start = content.index(f'data-testid="{testid}"')
    form_end = content.index("</form>", start)
    segment = content[start:form_end]
    idx = segment.index('name="q"')
    return segment[segment.rindex("<input", 0, idx) : segment.index(">", idx)]


@pytest.fixture
def layout(client, staff_user):
    """Full layout with the single persistent header search (a page without a list)."""
    client.force_login(staff_user)
    return client.get(reverse("core:account_profile")).content.decode()


@pytest.fixture
def search_page(client, staff_user):
    client.force_login(staff_user)
    return client.get(reverse("core:search")).content.decode()


class TestOneHeaderSearch:
    def test_base_layout_includes_the_shared_partial(self):
        assert PARTIAL in (TEMPLATES / "base.html").read_text()
        for path in ("partials/_navigation_desktop.html", "partials/_navigation_mobile.html", "core/search/index.html"):
            assert PARTIAL not in (TEMPLATES / path).read_text()

    @pytest.mark.django_db
    @pytest.mark.parametrize("route", ["core:client_list", "core:event_list", "core:search", "core:case_list"])
    def test_each_page_has_exactly_one_global_search(self, client, staff_user, route):
        client.force_login(staff_user)
        content = client.get(reverse(route)).content.decode()
        assert content.count('role="search"') == 1
        assert content.count('data-testid="header-search"') == 1
        assert "mobile-search-overlay" not in content
        assert "search-field-desktop" not in content
        assert "search-field-mobile" not in content


@pytest.mark.django_db
class TestEnterReachesTheFullSearch:
    """Der zweite Weg hinein — bisher gab es nur den Mausklick."""

    def test_navigation_field_is_a_form_targeting_the_full_search(self, layout):
        form = _field_form(layout, "search-field-header")

        assert f'action="{reverse("core:search")}"' in form, form
        assert 'method="get"' in form, form

    def test_search_page_field_is_a_form_too(self, search_page):
        form = _field_form(search_page, "search-field-page")

        assert f'action="{reverse("core:search")}"' in form, form
        assert 'method="get"' in form, form

    def test_enter_is_decoupled_from_the_live_trigger(self, layout):
        """Der htmx-Trigger haengt am ``input``-Event.

        Mit ``keyup`` wuerde derselbe Enter-Anschlag beides ausloesen: den
        HTMX-Request UND die native Formular-Navigation. ``input`` feuert bei
        Enter nicht (der Wert aendert sich nicht) — ein Anschlag, ein Weg.
        """
        field = _field_input(layout, "search-field-header")

        assert 'hx-trigger="input changed delay:400ms"' in field, field
        assert "keyup" not in field, field

    def test_the_search_page_field_shares_the_trigger(self, search_page):
        field = _field_input(search_page, "search-field-page")

        assert 'hx-trigger="input changed delay:400ms"' in field, field
        assert "keyup" not in field, field


@pytest.mark.django_db
class TestSpinnerAndAriaParity:
    """The persistent header and full-search page keep spinner and ARIA contracts."""

    def test_navigation_field_shows_a_spinner_while_searching(self, layout):
        field = _field_input(layout, "search-field-header")
        indicator = re.search(r'hx-indicator="#([\w-]+)"', field)

        assert indicator, f"kein hx-indicator am Kopf-Suchfeld: {field}"
        assert f'id="{indicator.group(1)}"' in layout, "hx-indicator zeigt ins Leere"

    def test_search_page_keeps_its_spinner_id(self, search_page):
        """Refs #1016 — ``test_htmx_ux.py`` haengt an genau diesen beiden Strings."""
        assert 'id="search-results-spinner"' in search_page
        assert 'hx-indicator="#search-results-spinner"' in search_page

    def test_field_points_at_its_result_container(self, layout):
        field = _field_input(layout, "search-field-header")
        assert 'aria-controls="global-search-results"' in field
        assert 'hx-target="#global-search-results"' in field

    def test_result_container_announces_its_updates(self, layout):
        """Das mobile Ziel war eine stumme ``<div>`` — Ergebnisse erschienen
        fuer Screenreader ohne jede Ankuendigung."""
        container = _tag(layout, 'id="global-search-results"', "div")

        # Refs #2946: the hits are options of a listbox; counts and the limit
        # are announced by live regions outside of it.
        assert 'role="listbox"' in container, container
        assert "aria-live" not in container, container
        status = _tag(layout, 'data-testid="global-search-status"', "p")
        assert 'role="status"' in status and 'aria-live="polite"' in status, status


@pytest.mark.django_db
class TestExistingSelectorsSurviveTheRefactor:
    """Die beiden ``data-testid``, an denen E2E- und Unit-Guards haengen
    (``test_dashboard.py``, ``e2e/test_dashboard.py``, ``e2e/test_mobile.py``,
    ``e2e/test_fuzzy_search.py``, ``e2e/test_super_admin.py``)."""

    def test_global_search_input_and_results_keep_their_testids(self, layout):
        assert 'data-testid="global-search-input"' in layout
        assert 'data-testid="global-search-results"' in layout

    def test_header_field_keeps_its_focus_anchor(self, layout):
        assert 'x-ref="input"' in _field_input(layout, "search-field-header")

    def test_search_page_field_prefills_and_updates_full_results(self, client, staff_user):
        client.force_login(staff_user)
        content = client.get(reverse("core:search"), {"q": "needle & thread"}).content.decode()
        field = _field_input(content, "search-field-page")
        assert 'value="needle &amp; thread"' in field
        assert 'hx-target="#search-results"' in field
        assert f'hx-get="{reverse("core:search")}"' in field
        assert 'hx-push-url="true"' in field

    def test_client_filters_preserve_legacy_query_without_a_second_visible_search(self, client, staff_user):
        client.force_login(staff_user)
        content = client.get(reverse("core:client_list"), {"q": "needle & thread"}).content.decode()
        hidden = _tag(content, 'id="client-list-query"', "input")
        assert 'type="hidden"' in hidden
        assert 'name="q"' in hidden
        assert 'value="needle &amp; thread"' in hidden
        assert "data-filter-persist-exclude" in hidden
        assert content.count('role="search"') == 1
        for name in ("stage", "age"):
            control = _tag(content, f'name="{name}"', "select")
            assert 'hx-include="#client-filters"' in control
            assert "[name='q']" not in control

    def test_super_admin_still_has_no_search_field(self, client, super_admin_user):
        """Refs #1735: das Suchfeld ist facility-scoped und bleibt fuer die
        Systemrolle unerreichbar — auch nach dem Partial-Umbau."""
        client.force_login(super_admin_user)
        content = client.get(reverse("core:system_dashboard")).content.decode()

        assert 'data-testid="global-search-input"' not in content
        for testid in FIELD_TESTIDS:
            assert f'data-testid="{testid}"' not in content


@pytest.mark.django_db
def test_pages_without_a_list_keep_the_typing_dropdown(client, staff_user):
    client.force_login(staff_user)
    content = client.get(reverse("core:account_profile")).content.decode()
    header = _field_input(content, "search-field-header")
    assert "data-list-search" not in header
    assert 'data-testid="global-search-open"' not in content


@pytest.mark.django_db
def test_legacy_contact_query_stays_visible_and_clearable_after_the_header_move(client, staff_user):
    from urllib.parse import parse_qs, urlsplit

    client.force_login(staff_user)
    response = client.get(
        reverse("core:event_list"), {"q": "needle & thread", "range": "this_week", "created_via": "tally"}
    )
    query_chip = next(chip for chip in response.context["active_filters"] if chip["key"] == "q")
    assert "needle & thread" in query_chip["text"]
    remaining = parse_qs(urlsplit(query_chip["remove_url"]).query)
    assert "q" not in remaining
    assert remaining["created_via"] == ["tally"] and remaining["range"] == ["this_week"]
    assert 'data-filter-chip="q"' in response.content.decode()


class TestSearchLimitOnTheFullSearch:
    """Refs #2946: Enter at the limit must not end on a blank page."""

    @pytest.fixture(autouse=True)
    def _enable_ratelimit(self, ratelimit_enabled):
        return ratelimit_enabled

    @pytest.mark.django_db
    def test_a_navigation_at_the_limit_shows_the_notice_on_the_search_page(self, client, staff_user):
        client.force_login(staff_user)
        for _ in range(30):
            assert client.get(reverse("core:search"), {"q": "Wolke"}).status_code == 200
        response = client.get(reverse("core:search"), {"q": "Wolke"})
        assert response.status_code == 429
        html = response.content.decode()
        alert = re.search(r'<div role="alert"[^>]*data-testid="search-limited"[^>]*>(.*?)</div>', html, re.S)[1]
        assert "Zu viele Anfragen in kurzer Zeit." in alert
        assert 'value="Wolke"' in html and 'data-testid="search-group-clients"' not in html
