"""Unit-Tests für die HTMX-UX-Härtung (Refs #1016, Workstream C — C2/C3).

Render-Ebene: prüft, dass der globale Fehler-Handler (C2), der Lade-Spinner (C3)
und der Doppel-Submit-Schutz (C3) korrekt in die Templates verdrahtet sind. Das
Laufzeitverhalten selbst (Toast bei 4xx/5xx, Spinner-Sichtbarkeit, geblockter
2. Submit) ist client-seitig und wird in den E2E-Tests abgedeckt (manuell-first).
"""

import json
import re
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils.translation import gettext

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "templates"


@pytest.mark.django_db
class TestHtmxErrorHandlerWiring:
    """C2: base.html lädt den globalen htmx:responseError-Fehler-Handler."""

    def test_base_loads_htmx_error_handler(self, client, staff_user):
        client.force_login(staff_user)
        content = client.get(reverse("core:client_list")).content.decode()
        assert "js/htmx-errors.js" in content

    def test_base_swaps_regular_4xx_without_overriding_the_local_target(self, client, staff_user):
        client.force_login(staff_user)
        content = client.get(reverse("core:client_list")).content.decode()
        match = re.search(r'<meta name="htmx-config" content=\'(?P<config>[^\']+)\'>', content)

        assert match is not None
        handling = json.loads(match.group("config"))["responseHandling"]
        regular_4xx = next(rule for rule in handling if rule["code"] == "4..")
        assert regular_4xx == {"code": "4..", "swap": True, "error": True}

    @pytest.mark.parametrize("status", ["401", "403", "422", "429"])
    def test_base_keeps_special_4xx_out_of_the_global_swap(self, client, staff_user, status):
        client.force_login(staff_user)
        content = client.get(reverse("core:client_list")).content.decode()
        match = re.search(r'<meta name="htmx-config" content=\'(?P<config>[^\']+)\'>', content)

        assert match is not None
        handling = json.loads(match.group("config"))["responseHandling"]
        first_match = next(rule for rule in handling if re.fullmatch(rule["code"], status))
        assert first_match == {"code": status, "swap": False, "error": True}


@pytest.mark.django_db
class TestHtmxLoadingIndicator:
    """C3: Live-Such-Listen besitzen einen hx-indicator-Lade-Spinner."""

    def test_client_list_has_loading_indicator(self, client, staff_user):
        client.force_login(staff_user)
        content = client.get(reverse("core:client_list")).content.decode()
        assert 'id="client-table-spinner"' in content
        assert 'hx-indicator="#client-table-spinner"' in content
        assert "htmx-indicator" in content

    def test_case_list_has_loading_indicator(self, client, staff_user):
        client.force_login(staff_user)
        content = client.get(reverse("core:case_list")).content.decode()
        assert 'id="case-table-spinner"' in content
        assert 'hx-indicator="#case-table-spinner"' in content

    def test_search_has_loading_indicator(self, client, staff_user):
        client.force_login(staff_user)
        content = client.get(reverse("core:search")).content.decode()
        assert 'id="search-results-spinner"' in content
        assert 'hx-indicator="#search-results-spinner"' in content


@pytest.mark.django_db
class TestDoubleSubmitGuardWiring:
    """C3: base.html lädt den Doppel-Submit-Schutz für Standard-Formulare."""

    def test_base_loads_double_submit_guard(self, client, staff_user):
        client.force_login(staff_user)
        content = client.get(reverse("core:client_list")).content.decode()
        assert "js/double-submit.js" in content


class TestFilterLoadingIndicatorTemplates:
    """Refs #2005: Select-Filter verdrahten auf existierende Spinner."""

    def test_workitem_inbox_filters_share_loading_indicator(self):
        content = (TEMPLATES_DIR / "core/workitems/inbox.html").read_text()

        assert 'spinner_id="workitem-filters-spinner"' in content
        assert content.count('hx-indicator="#workitem-filters-spinner"') == 6

    def test_zeitstrom_document_type_filter_has_loading_indicator(self):
        content = (TEMPLATES_DIR / "core/zeitstrom/index.html").read_text()

        assert 'spinner_id="zeitstrom-doc-type-spinner"' in content
        assert 'hx-indicator="#zeitstrom-doc-type-spinner"' in content


@pytest.mark.django_db
class TestListSearchAccessibilityTemplates:
    """Refs #2006, #2866: Shared header and local case search retain names."""

    @pytest.mark.parametrize("route", ["core:client_list", "core:case_list"])
    def test_header_search_input_has_accessible_label(self, client, staff_user, route):
        client.force_login(staff_user)
        response = client.get(reverse(route))
        assert response.status_code == 200
        content = response.content.decode()

        fields = re.findall(r'<input\b[^>]*data-testid="global-search-input"[^>]*>', content)
        assert len(fields) == 1
        search_label = gettext("Suchfeld")
        assert f'aria-label="{search_label}"' in fields[0]
        assert 'type="text"' in fields[0]
        assert 'name="q"' in fields[0]

    def test_local_case_search_has_associated_label(self, client, staff_user):
        client.force_login(staff_user)
        response = client.get(reverse("core:case_list"))
        assert response.status_code == 200
        content = response.content.decode()

        fields = re.findall(r'<input\b[^>]*\bid="case-q"[^>]*>', content)
        assert len(fields) == 1
        assert 'type="search"' in fields[0]
        assert 'name="q"' in fields[0]
        labels = re.findall(r'<label\b[^>]*\bfor="case-q"[^>]*>(.*?)</label>', content, re.DOTALL)
        assert labels == [gettext("Suchbegriff")]
