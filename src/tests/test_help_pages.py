"""In-App-Hilfe und kontextuelle Orientierung (Refs #2043)."""

import re
from html import unescape

import pytest
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.translation import gettext, override

from core import nav
from core.models import User
from core.services.client import create_or_get_client_deletion_request
from core.views.help import HELP_PAGES

HELP_SLUGS = (
    "home",
    "work-center",
    "timeline",
    "workitems",
    "clients",
    "cases",
    "attachments",
    "statistics",
    "privacy",
    "administration",
    "system",
)


@pytest.mark.django_db
class TestHelpPages:
    @pytest.mark.parametrize(
        ("route", "slug", "role"),
        (
            ("zeitstrom", "timeline", "staff_user"),
            ("workitem_inbox", "workitems", "staff_user"),
            ("client_list", "clients", "staff_user"),
            ("case_list", "cases", "staff_user"),
            ("attachment_list", "attachments", "staff_user"),
            ("config_doctype_list", "administration", "admin_user"),
            ("account_profile", None, "staff_user"),
        ),
    )
    def test_help_links_point_to_current_area(self, client, request, route, slug, role):
        client.force_login(request.getfixturevalue(role))
        response = client.get(reverse(f"core:{route}"))
        target = reverse("core:help_page", kwargs={"slug": slug}) if slug else reverse("core:help_overview")

        assert response.status_code == 200
        for testid in ("nav-help", "mobile-nav-help", "footer-help"):
            link = re.search(rf'<a\b[^>]*data-testid="{testid}"[^>]*>', response.content.decode())
            assert link and f'href="{target}"' in link[0]

    @pytest.mark.parametrize(
        ("role", "slug"),
        (
            ("assistant_user", "home"),
            ("staff_user", "home"),
            ("admin_user", "home"),
            ("lead_user", "work-center"),
        ),
    )
    def test_start_page_help_follows_the_role(self, client, request, role, slug):
        client.force_login(request.getfixturevalue(role))

        response = client.get(reverse("core:dashboard"))

        assert response.status_code == 200
        target = reverse("core:help_page", kwargs={"slug": slug})
        for testid in ("nav-help", "mobile-nav-help", "footer-help"):
            link = re.search(rf'<a\b[^>]*data-testid="{testid}"[^>]*>', response.content.decode())
            assert link and f'href="{target}"' in link[0]

    def test_overview_lists_the_start_page_help_for_operational_roles(self, client, staff_user, lead_user):
        client.force_login(staff_user)
        body = client.get(reverse("core:help_overview")).content.decode()
        assert 'href="/help/home/"' in body
        assert 'href="/help/work-center/"' not in body

        client.force_login(lead_user)
        body = client.get(reverse("core:help_overview")).content.decode()
        assert 'href="/help/work-center/"' in body
        assert 'href="/help/home/"' not in body

    @pytest.mark.parametrize(
        "role,href,label",
        [
            ("assistant_user", "/", "Startseite"),
            ("staff_user", "/", "Startseite"),
            ("admin_user", "/", "Startseite"),
            ("lead_user", "/", "Arbeitszentrale"),
            ("super_admin_user", "/system/", "Systembereich"),
        ],
    )
    def test_overview_back_link_returns_to_the_role_home(self, client, request, role, href, label):
        """Refs #2991: the help returns to the start page like the error pages, not to the timeline."""
        client.force_login(request.getfixturevalue(role))
        body = client.get(reverse("core:help_overview")).content.decode()
        match = re.search(r'<a href="([^"]+)"[^>]*data-testid="back-link"[^>]*>(.*?)</a>', body, re.S)
        assert match, "back link of the help overview not found"
        assert match.group(1) == href
        assert label in unescape(re.sub(r"<[^>]+>", "", match.group(2)))
        assert "Zeitstrom" not in unescape(re.sub(r"<[^>]+>", "", match.group(2)))

    def test_overview_is_login_required(self, client):
        response = client.get(reverse("core:help_overview"))

        assert response.status_code == 302
        assert response.url.startswith(f"{reverse('login')}?next=")

    @pytest.mark.parametrize("slug", HELP_SLUGS)
    def test_every_whitelisted_page_is_available_to_logged_in_users(self, client, staff_user, slug):
        client.force_login(staff_user)

        response = client.get(reverse("core:help_page", kwargs={"slug": slug}))

        assert response.status_code == 200
        assert f'data-help-slug="{slug}"' in response.content.decode()

    def test_work_center_help_names_the_files_page(self, client, lead_user):
        """The storage destination uses the visible page title (Refs #2489)."""
        client.force_login(lead_user)

        response = client.get(reverse("core:help_page", kwargs={"slug": "work-center"}))

        assert response.status_code == 200
        assert "die Zeile „Speicher“ zur Seite „Dateien“." in response.content.decode()

    def test_statistics_help_explains_all_current_tabs(self, client, lead_user):
        """Explain the current statistics navigation through the help view."""
        client.force_login(lead_user)

        response = client.get(reverse("core:help_page", kwargs={"slug": "statistics"}))

        assert response.status_code == 200
        body = response.content.decode()
        for tab_name in ("„Übersicht“", "„Datensatz-Berichte“", "„Freigaben“"):
            assert tab_name in body
        assert "Allgemeine Kennzahlen" in body
        assert "Ereignisliste (intern)" in body
        assert "Unterdrückung, Grundgesamtheit und Datenquelle" in body
        assert "Balkendiagramm" in body
        assert "Daten als Tabelle" in body
        assert "Lücke" in body

    def test_administration_help_explains_report_display_settings(self, client, admin_user):
        client.force_login(admin_user)

        response = client.get(reverse("core:help_page", kwargs={"slug": "administration"}))

        assert response.status_code == 200
        body = response.content.decode()
        assert "welche Typen und Felder einen Bericht speisen" in body
        assert "Berichtskarten ausblenden" in body

    def test_timeline_help_explains_contacts_list_and_search_limits(self, client, staff_user):
        """Explain the contacts entry and its limited search scope (Refs #2521)."""
        client.force_login(staff_user)

        response = client.get(reverse("core:help_page", kwargs={"slug": "timeline"}))

        assert response.status_code == 200
        body = response.content.decode()
        assert 'id="events-list"' in body
        for guidance in (
            "Ereignisliste",
            "im Arbeitsbereich der Seitenleiste",
            "Mehr → Ereignisse",
            "Pseudonym und Ereignis-Suchtext",
            "keine Suchvorschläge",
            "keinen Export und keine Massenaktionen",
        ):
            assert guidance in body
        # The handover entry sits between the timeline and the events entry.
        assert "direkt unter „Zeitstrom“" not in body

    def test_cases_help_names_episode_and_goal_links_only_for_enabled_modules(self, client, staff_user, settings_obj):
        client.force_login(staff_user)
        url = reverse("core:help_page", kwargs={"slug": "cases"})

        body = client.get(url).content.decode()

        assert "Kontakte lassen sich einer Episode zuordnen." in body
        assert "Kontakte lassen sich einem Wirkungsziel oder Meilenstein zuordnen." in body

        settings_obj.feature_episodes = False
        settings_obj.feature_goals = False
        settings_obj.save(update_fields=["feature_episodes", "feature_goals"])
        staff_user = User.objects.get(pk=staff_user.pk)
        client.force_login(staff_user)

        body = client.get(url).content.decode()

        assert "Kontakte lassen sich" not in body

    def test_timeline_help_explains_the_stopwatch_at_the_duration_field(self, client, staff_user):
        """Refs #2783: what Stop and saving do, and where the measurement ends."""
        client.force_login(staff_user)

        body = client.get(reverse("core:help_page", kwargs={"slug": "timeline"})).content.decode()

        assert 'id="stopwatch"' in body
        for guidance in (
            "Dauer mit der Stoppuhr messen",
            "trägt die Dauer in ganzen Minuten ein",
            "Speichern stoppt eine laufende Messung",
            "Abmelden und „Schnell verlassen“ löschen die Messung",
        ):
            assert guidance in body

    def test_administration_help_names_the_stopwatch_option(self, client, admin_user):
        client.force_login(admin_user)

        body = client.get(reverse("core:help_page", kwargs={"slug": "administration"})).content.decode()

        assert 'id="stopwatch-number-fields"' in body
        assert "„Stoppuhr anbieten“" in body

    def test_timeline_help_names_current_contact_entry_and_expandable_fields(self, client, staff_user):
        """Explain the figures-row entry and field expansion through the public help page."""
        client.force_login(staff_user)

        response = client.get(reverse("core:help_page", kwargs={"slug": "timeline"}))

        assert response.status_code == 200
        body = response.content.decode()
        assert "Die Kontaktzahl in der Kennzahlenzeile" in body
        assert "ohne Strichlisten-Einträge" in body
        assert "Zeilen lassen sich für rollenberechtigte Feldwerte aufklappen" in body
        # Refs #2946: the contact list opens entries from the ID link; "Zum Eintrag" is gone there.
        assert "die ID über der Zeile öffnet die Detailansicht" in body
        assert "Zum Eintrag" not in body
        assert "Die Liste zeigt keine Feldwerte" not in body
        assert "Der lokale Kontakte-Link" not in body

    @pytest.mark.parametrize(
        "guidance",
        (
            '"Events" is in the work area of the sidebar, or "More → Events" on mobile. '
            "The contact figure in the key figures row carries over day, document type and shift "
            "and opens the list without tally entries.",
            "Expand rows to see field values permitted for your role; the ID above the row opens the detail view. "
            "The list offers no export or bulk actions.",
        ),
        ids=("contact-entry", "expandable-fields"),
    )
    def test_timeline_help_renders_current_contact_guidance_in_english(self, client, staff_user, guidance):
        """Render both current contact instructions in the selected visit language."""
        client.force_login(staff_user)

        response = client.get(reverse("core:help_page", kwargs={"slug": "timeline"}), {"lang": "en"})

        assert response.status_code == 200
        assert response.wsgi_request.LANGUAGE_CODE == "en"
        assert guidance in unescape(response.content.decode())

    def test_help_page_is_login_required(self, client):
        response = client.get(reverse("core:help_page", kwargs={"slug": "clients"}))

        assert response.status_code == 302
        assert response.url.startswith(f"{reverse('login')}?next=")

    def test_unknown_slug_returns_404(self, client, staff_user):
        client.force_login(staff_user)

        response = client.get(reverse("core:help_page", kwargs={"slug": "nicht-erlaubt"}))

        assert response.status_code == 404

    def test_encoded_traversal_is_not_a_template_path(self, client, staff_user):
        client.force_login(staff_user)

        response = client.get("/help/%2e%2e/base/")

        assert response.status_code == 404

    def test_overview_links_role_visible_registry_areas(self, client, staff_user):
        client.force_login(staff_user)

        body = client.get(reverse("core:help_overview")).content.decode()

        assert 'href="/help/timeline/"' in body
        assert 'href="/help/clients/"' in body
        assert 'href="/help/system/"' not in body


@pytest.mark.django_db
class TestHelpEntryPoints:
    def test_help_is_linked_from_footer_desktop_and_mobile_navigation(self, client, staff_user):
        client.force_login(staff_user)

        body = client.get(reverse("core:account_profile")).content.decode()

        assert 'data-testid="footer-help"' in body
        assert 'data-testid="nav-help"' in body
        assert 'data-testid="mobile-nav-help"' in body
        assert body.count('href="/help/"') >= 3


@pytest.mark.django_db
class TestContextHelpPlacements:
    def test_contact_stage_and_offline_help_render_on_client_list(self, client, staff_user):
        client.force_login(staff_user)

        body = client.get(reverse("core:client_list")).content.decode()

        assert 'data-context-help="contact-stage"' in body
        assert 'data-context-help="offline"' in body
        assert "Was bedeutet die Kontaktstufe?" in body
        assert "Wie funktioniert die Offline-Arbeit?" in body

    def test_condition_help_renders_in_document_type_board(self, client, admin_user, doc_type_contact):
        client.force_login(admin_user)

        body = client.get(reverse("core:config_condition_board", kwargs={"pk": doc_type_contact.pk})).content.decode()

        assert 'data-context-help="document-conditions"' in body
        assert "Wie funktionieren Feldbedingungen?" in body

    def test_retention_help_renders_on_dashboard(self, client, lead_user):
        client.force_login(lead_user)

        body = client.get(reverse("core:retention_dashboard")).content.decode()

        assert 'data-context-help="retention"' in body
        assert "Wie funktionieren Löschfristen?" in body

    def test_four_eyes_help_renders_on_client_detail(self, client, staff_user, client_identified):
        client.force_login(staff_user)
        body_without_request = client.get(
            reverse("core:client_detail", kwargs={"pk": client_identified.pk})
        ).content.decode()

        assert 'data-context-help="four-eyes"' not in body_without_request

        create_or_get_client_deletion_request(client_identified, staff_user, "Widerruf")[0]

        body = client.get(reverse("core:client_detail", kwargs={"pk": client_identified.pk})).content.decode()

        assert 'data-context-help="four-eyes"' in body
        assert "Wie funktioniert das Vier-Augen-Prinzip?" in body
        assert body.index('data-testid="client-deletion-pending-banner"') < body.index('data-context-help="four-eyes"')

    def test_precached_client_list_has_no_online_only_help_link(self, client):
        body = client.get(reverse("core:offline_client_list_shell")).content.decode()

        assert 'data-context-help="contact-stage"' in body
        assert 'href="/help/clients/"' not in body

    def test_shared_component_uses_native_details_without_active_content(self):
        html = render_to_string(
            "components/_context_help.html",
            {
                "help_id": "probe",
                "help_text": "Erklärung",
                "help_url": "/help/",
                "summary_label": "Wie funktioniert die Probe?",
            },
        )

        assert '<details data-context-help="probe"' in html
        assert "<summary" in html
        assert "Wie funktioniert die Probe?" in html
        assert "Was ist das?" not in html
        assert "<script" not in html
        assert "<style" not in html
        assert "style=" not in html


class TestHelpNavigationIcon:
    def test_help_uses_its_own_rendered_icon(self):
        help_icon = render_to_string("partials/_nav_icons.html", {"icon": "help"})
        privacy_icon = render_to_string("partials/_nav_icons.html", {"icon": "datenschutz"})

        assert nav.HILFE.icon == "help"
        assert "<svg" in help_icon
        assert help_icon != privacy_icon


@pytest.mark.parametrize("role", [choice for choice, _label in User.Role.choices])
def test_help_navigation_families_do_not_overlap(role):
    """Per role, every route maps to at most one help page.

    ``/start/`` belongs to two help pages whose navigation items are never
    visible to the same role (start page and lead work centre).
    """
    user = User(role=role)
    routes = [
        route
        for page in HELP_PAGES.values()
        if nav.is_visible(nav.item(page.nav_key), user)
        for route in nav.item(page.nav_key).family
    ]
    assert len(routes) == len(set(routes))


class TestHelpTranslations:
    def test_key_help_strings_are_available_in_english(self):
        with override("en"):
            assert gettext("Hilfe") == "Help"
            assert gettext("Was bedeutet die Kontaktstufe?") == "What does the contact stage mean?"
            assert gettext("Wie funktionieren Feldbedingungen?") == "How do field conditions work?"
            assert gettext("Wie funktionieren Löschfristen?") == "How do deletion periods work?"
            assert gettext("Wie funktioniert das Vier-Augen-Prinzip?") == "How does the four-eyes principle work?"
            assert gettext("Wie funktioniert die Offline-Arbeit?") == "How does offline work?"
            assert gettext("Mehr erfahren") == "Learn more"
            assert gettext("Hilfe-Übersicht") == "Help overview"
