"""Gemeinsame Nav-Badge-Semantik + Badge-Integration (Refs #1984, ADR-046).

Das Partial ``partials/_nav_badge.html`` traegt die gemeinsame Semantik aller
Navigations-Zaehler: 0/fehlend rendert NICHTS, die Anzeige ist auf ``99+``
gekappt, der volle zugaengliche Name (inkl. echter Zahl) steht als
``sr-only``-Text daneben (die Zahl selbst ist ``aria-hidden``). Die
Integrationstests pinnen, dass Sidebar-Hub, Datenschutz-Reiterzeile und der
gehaertete Aufgaben-Badge das Partial tatsaechlich speisen.
"""

import re
import uuid
from datetime import timedelta

import pytest
from django.db import connection
from django.template.loader import render_to_string
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.middleware.session_idle import ABSOLUTE_DEADLINE_KEY, LAST_RENEWAL_KEY
from core.models import Client, RectificationRequest, WorkItem
from core.models.workitem import DeletionRequest

pytestmark = pytest.mark.django_db


def _render_badge(**ctx):
    return render_to_string("partials/_nav_badge.html", ctx)


class TestNavBadgePartial:
    def test_zero_renders_nothing(self):
        assert _render_badge(count=0, kind="deletion").strip() == ""

    def test_missing_count_renders_nothing(self):
        assert _render_badge(kind="deletion").strip() == ""

    def test_small_count_shows_number_and_accessible_name(self):
        html = _render_badge(count=5, kind="deletion")
        assert ">5<" in html.replace("\n", "")
        assert 'aria-hidden="true"' in html
        assert "sr-only" in html
        assert "5 offene" in html  # voller zugaenglicher Name inkl. Zahl

    def test_large_count_capped_but_accessible_name_keeps_full_value(self):
        html = _render_badge(count=150, kind="rectification")
        assert "99+" in html
        assert "150" in html  # sr-only traegt den echten Wert

    def test_singular_plural(self):
        singular = _render_badge(count=1, kind="deletion")
        assert "1 offener Löschantrag" in singular
        plural = _render_badge(count=2, kind="deletion")
        assert "2 offene Löschanträge" in plural

    def test_english_translation_active(self):
        """EN-Katalog traegt die Badge-Wordings (kompilierte .mo, Refs #1984)."""
        from django.utils.translation import override

        with override("en"):
            html = _render_badge(count=2, kind="deletion")

        assert "2 open deletion requests" in html

    def test_unknown_kind_falls_back_to_generic_accessible_name(self):
        """Integrationsfenster-Auflage (#1984): ein Aufrufer mit (noch)
        unbekanntem kind darf den zugaenglichen Namen nicht leeren — sonst
        traegt der Badge nur eine aria-hidden-Zahl und ist fuer
        Screenreader ein stiller Totalausfall."""
        html = _render_badge(count=3, kind="kuenftige-sorte")
        assert "sr-only" in html
        assert "3 offene Vorgänge" in html

    def test_alert_variant_and_suffix(self):
        html = _render_badge(count=3, kind="workitems_overdue", variant="alert", suffix="!")
        assert "bg-red-500" in html
        assert "3!" in html.replace("\n", "").replace(" ", "")


def _pending_deletion(facility, user):
    return DeletionRequest.objects.create(
        facility=facility,
        target_type=DeletionRequest.TargetType.CLIENT,
        target_id=uuid.uuid4(),
        reason="Badge-Test",
        requested_by=user,
        status=DeletionRequest.Status.PENDING,
    )


def _pending_rectification(facility, client_obj, user, field_path="pseudonym"):
    return RectificationRequest.objects.create(
        facility=facility,
        target_client=client_obj,
        field_path=field_path,
        old_value="Alt",
        new_value="Neu",
        reason="Badge-Test",
        requested_by=user,
        status=RectificationRequest.Status.PENDING,
    )


class TestNavBadgeIntegration:
    def test_sidebar_hub_shows_datenschutz_sum(self, client, facility, lead_user, staff_user, client_identified):
        _pending_deletion(facility, staff_user)
        _pending_rectification(facility, client_identified, staff_user)
        client.force_login(lead_user)

        html = client.get("/").content.decode()

        # Desktop- und Mobil-Navigation liegen GLEICHZEITIG im DOM (nur per
        # CSS umgeschaltet) — die testids muessen je Standort eindeutig sein
        # (Konvention testid/mobile_testid, test_nav_registry).
        assert html.count('data-testid="nav-badge-datenschutz"') == 1
        assert html.count('data-testid="mobile-nav-badge-datenschutz"') == 1
        assert "2 offene Prüfvorgänge" in html

    @pytest.mark.parametrize("pending", [True, False], ids=["count", "no-count"])
    def test_mobile_more_menu_slot_adds_no_whitespace(
        self, client, facility, lead_user, staff_user, client_identified, pending
    ):
        """The mobile "Mehr" entry is a block link: whitespace inside the
        ``display: contents`` slot would render as an extra space before the
        badge (Refs #2036)."""
        if pending:
            _pending_deletion(facility, staff_user)
        client.force_login(lead_user)

        html = client.get("/").content.decode()

        match = re.search(r'<span class="contents" data-nav-badge-slot="mobile-datenschutz">(.*?)</a>', html, re.S)
        assert match is not None
        # The file's final line break ends the link and does not render.
        slot_content = match.group(1).removesuffix("\n")
        if pending:
            assert slot_content.startswith('<span class="ml-1.5 ')
            assert slot_content.endswith("</span></span>")
        else:
            assert slot_content == "</span>"

    def test_subnav_tabs_show_individual_counts(self, client, facility, lead_user, staff_user, client_identified):
        _pending_deletion(facility, staff_user)
        _pending_rectification(facility, client_identified, staff_user)
        client.force_login(lead_user)

        html = client.get("/deletion-requests/").content.decode()

        assert 'data-testid="nav-badge-deletion"' in html
        assert "1 offener Löschantrag" in html
        assert 'data-testid="nav-badge-rectification"' in html
        assert "1 offener Berichtigungsantrag" in html

    def test_staff_without_access_sees_no_badges(self, client, facility, staff_user, lead_user, client_identified):
        """Kein Existenz-Leak: Fachkraft ohne Antrag sieht weder Hub- noch
        Reiter-Badge (der Datenschutz-Hub ist fuer sie ohnehin unsichtbar)."""
        _pending_deletion(facility, lead_user)
        _pending_rectification(facility, client_identified, lead_user)
        client.force_login(staff_user)

        html = client.get("/").content.decode()

        assert "nav-badge-datenschutz" not in html
        assert "nav-badge-deletion" not in html

    def test_workitem_badge_uses_shared_semantics(self, client, facility, staff_user):
        """Haertung des bestehenden Aufgaben-Badges: 99+-Kappung + voller
        zugaenglicher Name (vorher nackte Zahl ohne aria-Anbindung)."""
        for i in range(101):
            WorkItem.objects.create(
                facility=facility,
                title=f"Badge-Aufgabe {i}",
                status=WorkItem.Status.OPEN,
                assigned_to=staff_user,
            )
        client.force_login(staff_user)

        html = client.get("/").content.decode()

        assert "99+" in html
        assert "101 offene Aufgaben" in html
        # Sidebar (Desktop) und Bottom-Bar (mobil) tragen standort-eigene
        # testids — keine Selektor-Mehrdeutigkeit (Playwright strict mode).
        assert html.count('data-testid="nav-badge-workitems_open"') == 1


class TestLiveNavBadges:
    def test_get_provides_current_counts_in_current_scope(
        self, client, facility, other_facility, staff_user, lead_user, client_identified
    ):
        client.force_login(staff_user)
        url = reverse("core:nav_badges")
        page = client.get(reverse("core:dashboard"))
        assert f'data-nav-badges-url="{url}"' in page.content.decode()
        assert b'data-nav-badge-slot="desktop-workitems"' in page.content
        assert b"nav-badge-workitems_overdue" not in client.get(url).content

        due_date = timezone.localdate() - timedelta(days=1)
        task = WorkItem.objects.create(
            facility=facility, title="Private task", assigned_to=staff_user, due_date=due_date
        )
        WorkItem.objects.create(
            facility=facility, title="Not assigned to staff", assigned_to=lead_user, due_date=due_date
        )
        WorkItem.objects.create(facility=other_facility, title="Another facility", due_date=due_date)
        _pending_deletion(facility, staff_user)
        _pending_deletion(facility, lead_user)
        _pending_deletion(other_facility, staff_user)
        _pending_rectification(facility, client_identified, staff_user)

        response = client.get(url)
        assert response.status_code == 200
        assert "no-store" in response["Cache-Control"]
        html = response.content.decode()
        assert "data-nav-badges-response" in html
        assert 'data-testid="nav-badge-workitems_overdue"' in html
        assert 'data-testid="mobile-nav-badge-workitems_overdue"' in html
        assert "1 offene Aufgabe" in html
        assert "1 überfällige Aufgabe" in html
        assert "1 offener Löschantrag" in html
        assert 'data-nav-badge-slot="rectification"' not in html
        assert "Private task" not in html

        task.status = WorkItem.Status.DONE
        task.save(update_fields=["status"])
        assert b"nav-badge-workitems_overdue" not in client.get(url).content

        client.force_login(lead_user)
        html = client.get(url).content.decode()
        assert "2 offene Löschanträge" in html
        assert 'data-testid="nav-badge-rectification"' in html

    @pytest.mark.parametrize("script_name", ["", "/sub"], ids=["root", "script-prefix"])
    def test_background_request_does_not_renew_session(self, client, staff_user, script_name):
        client.force_login(staff_user)
        session = client.session
        last_renewal = timezone.now().timestamp() - 3600
        session[LAST_RENEWAL_KEY] = last_renewal
        session[ABSOLUTE_DEADLINE_KEY] = timezone.now().timestamp() + 3600
        session.save()
        url = reverse("core:nav_badges")

        assert client.get(url, SCRIPT_NAME=script_name).status_code == 200
        assert client.session[LAST_RENEWAL_KEY] == last_renewal
        assert client.post(url).status_code == 405

    @pytest.mark.parametrize(
        ("user_fixture", "expected_count"),
        [("staff_user", "3 überfällige Aufgaben"), ("lead_user", "3 offene Berichtigungsanträge")],
    )
    def test_refresh_query_budget(
        self,
        request,
        client,
        facility,
        staff_user,
        client_identified,
        user_fixture,
        expected_count,
        django_assert_num_queries,
    ):
        """Query budget of one refresh (ADR-046 §5): every visible tab repeats it
        every 30 seconds, so it stays flat and read-only. Ten queries for both
        roles: session, user, facility, RLS ``set_config``, two second-factor
        checks, settings, one combined work item COUNT, and either the requester EXISTS
        plus the deletion COUNT (staff) or the deletion and rectification COUNTs
        (lead)."""
        due_date = timezone.localdate() - timedelta(days=1)
        for i in range(3):
            WorkItem.objects.create(facility=facility, title=f"Task {i}", assigned_to=staff_user, due_date=due_date)
            _pending_deletion(facility, staff_user)
            _pending_rectification(facility, client_identified, staff_user, field_path=f"field_{i}")
        client.force_login(request.getfixturevalue(user_fixture))
        url = reverse("core:nav_badges")
        # The first request after force_login writes the one-off session grace stamp.
        client.get(url)

        with django_assert_num_queries(10) as captured:
            response = client.get(url)

        assert response.status_code == 200
        assert expected_count in response.content.decode()
        writes = [
            query["sql"]
            for query in captured.captured_queries
            if query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        ]
        assert writes == []

    def test_anonymous_request_does_not_receive_counts(self, client):
        assert client.get(reverse("core:nav_badges")).status_code == 302

    @pytest.mark.parametrize("view_name", ["offline_fallback", "core:offline_workitem_list_shell"])
    def test_offline_pages_do_not_poll(self, client, staff_user, view_name):
        client.force_login(staff_user)
        response = client.get(reverse(view_name))
        assert response.status_code == 200
        assert b"data-nav-badges-url" not in response.content
        assert b"nav-badges.js" not in response.content


class TestBadgeMatchesListContext:
    """Integrator-Auflage (#1984): Zaehler und Zielansicht PAARWEISE pinnen —
    der Badge darf nie eine andere Zahl tragen, als die gerenderte Liste
    Zeilen zeigt. Beide Werte kommen aus demselben Response-Kontext (Liste
    aus der View, Zaehler aus dem review_counts-Context-Processor)."""

    def test_deletion_badge_equals_list_for_lead(self, client, facility, lead_user, staff_user):
        _pending_deletion(facility, staff_user)
        _pending_deletion(facility, lead_user)
        client.force_login(lead_user)

        response = client.get(reverse("core:deletion_request_list"))

        assert len(response.context["pending_requests"]) == 2
        assert response.context["open_deletion_requests_count"] == 2

    def test_deletion_badge_equals_list_for_requester(self, client, facility, staff_user, lead_user):
        """Der Antragsteller-Fall erstmals durch die GERENDERTE Seite: eigene
        Zeile + eigener Zaehler, der fremde Antrag erscheint in keinem von
        beiden (Refs #1736 B)."""
        _pending_deletion(facility, staff_user)
        _pending_deletion(facility, lead_user)
        client.force_login(staff_user)

        response = client.get(reverse("core:deletion_request_list"))

        assert len(response.context["pending_requests"]) == 1
        assert response.context["open_deletion_requests_count"] == 1

    def test_deletion_badge_equals_list_for_confirmer(self, client, facility, staff_user, lead_user):
        """#1053-Genehmiger-Pool auch am Paar: volle Liste, voller Zaehler."""
        staff_user.can_confirm_deletion = True
        staff_user.save(update_fields=["can_confirm_deletion"])
        _pending_deletion(facility, lead_user)
        client.force_login(staff_user)

        response = client.get(reverse("core:deletion_request_list"))

        assert len(response.context["pending_requests"]) == 1
        assert response.context["open_deletion_requests_count"] == 1

    def test_rectification_badge_equals_list_for_lead(self, client, facility, lead_user, staff_user, client_identified):
        """Auch die Ausschluss-Faelle (widerrufene Zielperson) laufen durchs
        Paar — Liste und Zaehler teilen dieselbe pending-Definition."""
        _pending_rectification(facility, client_identified, staff_user)
        revoked = Client.objects.create(facility=facility, pseudonym="Widerrufen-02", is_deleted=True)
        _pending_rectification(facility, revoked, staff_user)
        client.force_login(lead_user)

        response = client.get(reverse("core:rectification_list"))

        assert len(response.context["pending_requests"]) == 1
        assert response.context["open_rectification_requests_count"] == 1


@pytest.mark.parametrize("view_name", ["core:datenschutz_uebersicht", "core:dashboard"])
def test_overviews_share_review_counts(view_name, client, facility, lead_user, staff_user, client_identified):
    _pending_deletion(facility, staff_user)
    _pending_rectification(facility, client_identified, staff_user)
    client.force_login(lead_user)

    with CaptureQueriesContext(connection) as captured:
        response = client.get(reverse(view_name))

    assert response.status_code == 200
    assert response.context["open_deletion_requests_count"] == 1
    assert response.context["open_rectification_requests_count"] == 1
    for table in (DeletionRequest._meta.db_table, RectificationRequest._meta.db_table):
        counts = [query["sql"] for query in captured if "COUNT(" in query["sql"] and f'FROM "{table}"' in query["sql"]]
        assert len(counts) == 1, counts
