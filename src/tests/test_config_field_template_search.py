"""Field-template search in the header field of the administration hub (Refs #3188).

The hub swaps the global search for suggestions from the field templates of
the own facility: name or slug, at most five, each a jump to the edit page.
Enter and "all results" lead to the filtered field-template list, which
matches the same way.
"""

from __future__ import annotations

from urllib.parse import urlencode

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import FieldTemplate

pytestmark = pytest.mark.django_db

SEARCH_URL_NAME = "core:config_fieldtemplate_search"


def _search(client, query):
    return client.get(reverse(SEARCH_URL_NAME), {"q": query})


def _edit_url(template):
    return reverse("core:config_fieldtemplate_update", args=[template.pk])


class TestHubHeaderField:
    def test_hub_header_field_suggests_field_templates_and_submits_to_the_list(self, client, admin_user):
        client.force_login(admin_user)
        body = client.get(reverse("core:verwaltung_uebersicht")).content.decode()

        assert body.count('role="search"') == 1
        assert f'hx-get="{reverse(SEARCH_URL_NAME)}"' in body
        assert f'hx-get="{reverse("core:global_search")}"' not in body
        assert f'action="{reverse("core:config_fieldtemplate_list")}"' in body
        assert 'aria-label="Feldvorlagen durchsuchen"' in body
        assert 'placeholder="Feldvorlagen durchsuchen"' in body

    def test_other_pages_keep_the_global_search(self, client, admin_user):
        client.force_login(admin_user)
        body = client.get(reverse("core:facility_settings")).content.decode()

        assert f'hx-get="{reverse("core:global_search")}"' in body
        assert reverse(SEARCH_URL_NAME) not in body
        assert f'action="{reverse("core:search")}"' in body


class TestSuggestions:
    @pytest.mark.parametrize("query", ["OHNSITU", "wohn-ref"])
    def test_matches_name_or_slug_of_the_own_facility_only(self, client, admin_user, facility, other_facility, query):
        ours = FieldTemplate.objects.create(
            facility=facility, name="Wohnsituation", slug="wohn-ref", field_type="text", is_active=False
        )
        foreign = FieldTemplate.objects.create(
            facility=other_facility, name="Wohnsituation fremd", slug="wohn-ref", field_type="text"
        )
        help_only = FieldTemplate.objects.create(facility=facility, name="Nur Hilfetext", help_text=query)
        client.force_login(admin_user)

        response = _search(client, query)
        body = response.content.decode()

        assert response.status_code == 200
        assert response.context["field_templates"] == [ours]
        assert _edit_url(ours) in body
        assert _edit_url(foreign) not in body
        assert _edit_url(help_only) not in body
        assert "Inaktiv" in body

    def test_active_template_carries_its_type_without_inactive_marker(self, client, admin_user, facility):
        FieldTemplate.objects.create(facility=facility, name="Dauer", field_type="number")
        client.force_login(admin_user)

        body = _search(client, "Dauer").content.decode()

        assert "Zahl" in body
        assert "Inaktiv" not in body

    def test_shows_five_templates_sorted_by_name(self, client, admin_user, facility):
        for name in ["Termin F", "Termin B", "Termin E", "Termin A", "Termin D", "Termin C"]:
            FieldTemplate.objects.create(facility=facility, name=name)
        client.force_login(admin_user)

        response = _search(client, "termin")

        assert [template.name for template in response.context["field_templates"]] == [
            "Termin A",
            "Termin B",
            "Termin C",
            "Termin D",
            "Termin E",
        ]

    def test_footer_links_to_the_filtered_list_and_the_global_search(self, client, admin_user, facility):
        FieldTemplate.objects.create(facility=facility, name="Dauer")
        client.force_login(admin_user)

        body = _search(client, "Dauer").content.decode()

        list_url = reverse("core:config_fieldtemplate_list")
        assert f'href="{list_url}?{urlencode({"q": "Dauer"})}"' in body
        assert f'href="{reverse("core:search")}?{urlencode({"q": "Dauer"})}"' in body
        assert body.count("data-search-action") == 2


class TestQueryLengthAndEmptyState:
    def test_one_character_runs_no_search_and_asks_for_two(self, client, admin_user, facility):
        FieldTemplate.objects.create(facility=facility, name="Dauer")
        client.force_login(admin_user)

        response = _search(client, "D")
        body = response.content.decode()

        assert response.context["field_templates"] == []
        assert "Bitte mindestens 2 Zeichen eingeben." in body
        assert 'role="option"' not in body

    def test_two_characters_search(self, client, admin_user, facility):
        template = FieldTemplate.objects.create(facility=facility, name="Dauer")
        client.force_login(admin_user)

        response = _search(client, "Da")

        assert response.context["field_templates"] == [template]
        assert "Bitte mindestens 2 Zeichen eingeben." not in response.content.decode()

    def test_empty_query_renders_nothing(self, client, admin_user, facility):
        FieldTemplate.objects.create(facility=facility, name="Dauer")
        client.force_login(admin_user)

        response = _search(client, "   ")

        assert response.status_code == 200
        assert response.content.decode().strip() == ""

    def test_no_match_keeps_both_footer_links_with_an_encoded_term(self, client, admin_user):
        client.force_login(admin_user)

        body = _search(client, "a&b").content.decode()

        assert "Keine Feldvorlagen gefunden" in body
        assert f'href="{reverse("core:config_fieldtemplate_list")}?q=a%26b"' in body
        assert f'href="{reverse("core:search")}?q=a%26b"' in body


class TestAccess:
    @pytest.mark.parametrize("user_fixture", ["lead_user", "staff_user", "assistant_user", "super_admin_user"])
    def test_only_the_facility_admin_gets_suggestions(self, client, request, user_fixture):
        client.force_login(request.getfixturevalue(user_fixture))

        assert _search(client, "wohn").status_code == 403

    def test_anonymous_is_sent_to_login(self, client):
        response = _search(client, "wohn")

        assert response.status_code == 302
        assert reverse("login") in response["Location"]


class TestRateLimit:
    """Same limit as the global search dropdown: 30 requests per minute and user."""

    @pytest.fixture(autouse=True)
    def _enable_ratelimit(self, ratelimit_enabled):
        return ratelimit_enabled

    def test_thirty_first_request_in_a_minute_is_refused(self, client, admin_user):
        client.force_login(admin_user)

        for _ in range(30):
            assert _search(client, "Dauer").status_code == 200

        assert _search(client, "Dauer").status_code == 429


class TestQueryBudget:
    def test_query_count_does_not_grow_with_the_number_of_hits(self, client, admin_user, facility):
        FieldTemplate.objects.create(facility=facility, name="Budget 1")
        client.force_login(admin_user)
        _search(client, "Budget")
        with CaptureQueriesContext(connection) as single:
            _search(client, "Budget")
        for index in range(2, 6):
            FieldTemplate.objects.create(facility=facility, name=f"Budget {index}")
        with CaptureQueriesContext(connection) as five:
            response = _search(client, "Budget")

        assert len(response.context["field_templates"]) == 5
        assert len(five) == len(single), [query["sql"] for query in five.captured_queries]


class TestListMatchesSlug:
    def test_list_query_matches_the_slug_like_the_suggestions(self, client, admin_user, facility, other_facility):
        ours = FieldTemplate.objects.create(facility=facility, name="Wohnsituation", slug="wohn-ref")
        FieldTemplate.objects.create(facility=facility, name="Anderes Feld", slug="anderes")
        FieldTemplate.objects.create(facility=other_facility, name="Fremd", slug="wohn-ref")
        client.force_login(admin_user)

        response = client.get(reverse("core:config_fieldtemplate_list"), {"q": "WOHN-REF"})

        assert list(response.context["field_templates"]) == [ours]
