"""Tests für den Zeitstrom (unified activity stream)."""

import re
from datetime import date, datetime, time, timedelta
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone
from django_otp.plugins.otp_totp.models import TOTPDevice

from core.models import DocumentType, Event, TimeFilter
from core.services.events import get_time_range


class _DetailsInTestIdBlock(HTMLParser):
    """Find ``details`` only inside the element carrying one test id."""

    # Void-Elemente ohne schliessenden Tag duerfen die Tiefe nicht erhoehen —
    # sonst bleibt ``self.depth`` nach z.B. einem nackten ``<input>``/``<br>``
    # dauerhaft zu hoch, weil nie ein passendes ``handle_endtag`` feuert
    # (Refs #2091, etabliertes Muster analog ``_ActionSequence`` in
    # ``src/tests/test_detail_actions_parity.py``).
    _VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}

    def __init__(self, testid):
        super().__init__()
        self.testid = testid
        self.depth = 0
        self.has_details = False

    def handle_starttag(self, tag, attrs):
        if self.depth:
            self.has_details |= tag == "details"
            if tag not in self._VOID:
                self.depth += 1
            return
        if dict(attrs).get("data-testid") == self.testid:
            self.has_details = tag == "details"
            if tag not in self._VOID:
                self.depth = 1

    def handle_endtag(self, tag):
        if tag in self._VOID:
            return
        if self.depth:
            self.depth -= 1


def _testid_block_has_details(content, testid):
    parser = _DetailsInTestIdBlock(testid)
    parser.feed(content)
    return parser.has_details


class TestDetailsInTestIdBlockVoidElements:
    """Void-Elemente ohne Selbstschluss duerfen die Tiefe nicht dauerhaft erhoehen (Refs #2091).

    ``_DetailsInTestIdBlock`` zaehlte ``self.depth`` bisher bei JEDEM
    ``handle_starttag`` hoch, auch fuer Void-Elemente (``<input>``, ``<br>``,
    ``<img>``) ohne schliessenden ``/>``. Da fuer diese Tags nie ein
    passender ``handle_endtag`` feuert, blieb die Tiefe dauerhaft zu hoch und
    der Scanner hielt sich faelschlich weiter "innerhalb" des gesuchten
    Containers — ein spaeteres ``<details>`` AUSSERHALB des Containers wurde
    dadurch faelschlich mitgezaehlt. Fehlerrichtung: zu breit, nie zu eng
    (Refs #2091, Recon-B Abschnitt E; etabliertes ``_VOID``-Muster analog
    ``_ActionSequence`` in ``src/tests/test_detail_actions_parity.py``).
    """

    def test_void_element_without_self_close_does_not_leak_details_from_outside(self):
        content = (
            '<div data-testid="block"><input type="text" name="x"></div>'
            "<details><summary>Ausserhalb</summary></details>"
        )
        assert not _testid_block_has_details(content, "block")

    def test_void_element_without_self_close_still_detects_details_inside(self):
        content = '<div data-testid="block"><br><details><summary>Innen</summary></details></div>'
        assert _testid_block_has_details(content, "block")


@pytest.fixture
def time_filter_frueh(facility):
    return TimeFilter.objects.create(
        facility=facility,
        label="Frühdienst",
        start_time="08:00",
        end_time="16:00",
        sort_order=0,
    )


@pytest.fixture
def time_filter_nacht(facility):
    return TimeFilter.objects.create(
        facility=facility,
        label="Nachtdienst",
        start_time=time(22, 0),
        end_time=time(8, 0),
        sort_order=2,
    )


@pytest.fixture
def time_filter_spaet(facility):
    return TimeFilter.objects.create(
        facility=facility,
        label="Spätdienst",
        start_time="16:00",
        end_time="22:00",
        sort_order=1,
    )


@pytest.mark.django_db
class TestZeitstromView:
    def test_zeitstrom_renders(self, client, staff_user, facility):
        client.force_login(staff_user)
        response = client.get(reverse("core:zeitstrom"))
        assert response.status_code == 200
        assert "Zeitstrom" in response.content.decode()

    def test_zeitstrom_requires_auth(self, client):
        response = client.get(reverse("core:zeitstrom"))
        assert response.status_code == 302

    def test_context_contains_feed_items(self, client, staff_user, facility):
        client.force_login(staff_user)
        response = client.get(reverse("core:zeitstrom"))
        assert "feed_items" in response.context

    def test_shows_events_for_today(self, client, staff_user, facility, doc_type_contact, client_identified):
        now = timezone.now()
        Event.objects.create(
            facility=facility,
            client=client_identified,
            document_type=doc_type_contact,
            occurred_at=now,
            data_json={"dauer": 10},
            created_by=staff_user,
        )
        client.force_login(staff_user)
        response = client.get(reverse("core:zeitstrom"))
        feed_items = response.context["feed_items"]
        assert len(feed_items) >= 1

    def test_time_filter_tabs(self, client, staff_user, time_filter_frueh, time_filter_spaet):
        client.force_login(staff_user)
        response = client.get(reverse("core:zeitstrom"))
        content = response.content.decode()
        assert "Frühdienst" in content
        assert "Spätdienst" in content

    def test_time_filter_selection(self, client, staff_user, facility, time_filter_frueh, doc_type_contact):
        Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        client.force_login(staff_user)
        response = client.get(
            reverse("core:zeitstrom"),
            {"time_filter": str(time_filter_frueh.pk)},
        )
        assert response.context["selected_filter"] == time_filter_frueh

    def test_doc_type_filter(self, client, staff_user, facility, doc_type_contact, doc_type_crisis):
        now = timezone.now()
        Event.objects.create(
            facility=facility, document_type=doc_type_contact, occurred_at=now, data_json={}, created_by=staff_user
        )
        Event.objects.create(
            facility=facility, document_type=doc_type_crisis, occurred_at=now, data_json={}, created_by=staff_user
        )
        client.force_login(staff_user)
        response = client.get(
            reverse("core:zeitstrom"),
            {"doc_type": str(doc_type_contact.pk), "time_filter": "all"},
        )
        feed_items = response.context["feed_items"]
        event_items = [i for i in feed_items if i["type"] == "event"]
        assert all(i["object"].document_type_id == doc_type_contact.pk for i in event_items)

    def test_date_navigation_context(self, client, staff_user, facility):
        client.force_login(staff_user)
        today = timezone.localdate()
        response = client.get(reverse("core:zeitstrom"))
        assert response.context["target_date"] == today
        assert response.context["prev_date"] == today - timedelta(days=1)
        assert response.context["next_date"] == today + timedelta(days=1)

    def test_date_param(self, client, staff_user, facility):
        client.force_login(staff_user)
        response = client.get(reverse("core:zeitstrom"), {"date": "2025-06-15"})
        assert response.context["target_date"] == date(2025, 6, 15)

    def test_focus_box_in_context(self, client, staff_user, facility):
        client.force_login(staff_user)
        response = client.get(reverse("core:zeitstrom"))
        assert "focus_box" in response.context
        box = response.context["focus_box"]
        assert set(box) == {"groups", "shown_count", "total_open_count", "has_more"}

    def test_focus_box_groups_overdue_task(self, client, staff_user, facility):
        from datetime import timedelta

        from core.models import WorkItem

        today = timezone.localdate()
        WorkItem.objects.create(
            facility=facility,
            created_by=staff_user,
            title="Überfälliges Team-Item",
            due_date=today - timedelta(days=2),
        )
        client.force_login(staff_user)
        response = client.get(reverse("core:zeitstrom"))
        keys = [g["key"] for g in response.context["focus_box"]["groups"]]
        assert "overdue" in keys
        content = response.content.decode()
        assert "Team-Aufgaben mit Handlungsbedarf" in content
        assert "Überfälliges Team-Item" in content

    def test_focus_box_renders_overview_link(self, client, staff_user, facility):
        client.force_login(staff_user)
        response = client.get(reverse("core:zeitstrom"))
        content = response.content.decode()
        assert "Zur Aufgabenübersicht" in content
        assert reverse("core:workitem_inbox") in content

    def test_ban_banner_context(self, client, staff_user, facility):
        client.force_login(staff_user)
        response = client.get(reverse("core:zeitstrom"))
        assert "active_bans" in response.context

    def test_document_types_in_context(self, client, staff_user, facility, doc_type_contact):
        client.force_login(staff_user)
        response = client.get(reverse("core:zeitstrom"))
        assert "document_types" in response.context

    def test_collapse_toggle_rendered_in_feed_mode(self, client, staff_user, facility):
        """Refs #1588: Feed-Modus zeigt die globale Auf-/Zuklapp-Steuerung."""
        client.force_login(staff_user)
        response = client.get(reverse("core:zeitstrom"))
        content = response.content.decode()
        assert 'data-testid="zeitstrom-collapse-toggle"' in content
        assert 'x-data="zeitstromCollapseToggle"' in content
        assert "Alle aufklappen" in content
        assert "Alle einklappen" in content

    def test_collapse_toggle_absent_in_uebergabe_mode(self, client, staff_user, facility):
        """Refs #1588: Im Übergabe-Modus gibt es keinen Feed und keinen Toggle."""
        client.force_login(staff_user)
        response = client.get(reverse("core:handover"))
        content = response.content.decode()
        assert 'data-testid="zeitstrom-collapse-toggle"' not in content

    @pytest.mark.parametrize("role", ["staff_user", "assistant_user", "lead_user"])
    def test_every_role_sees_the_kpi_row_and_no_cockpit(self, client, request, facility, role):
        client.force_login(request.getfixturevalue(role))
        response = client.get(reverse("core:zeitstrom"))
        assert response.context["kpis"] is not None
        assert b"zeitstrom-kpi-slot" in response.content
        assert b"zeitstrom-cockpit" not in response.content
        assert "show_cockpit" not in response.context

    def test_facility_scoping(self, client, staff_user, facility, other_facility, doc_type_contact):
        """Events from other facilities are not shown."""
        other_doc = doc_type_contact.__class__.objects.create(facility=other_facility, name="Kontakt")
        Event.objects.create(
            facility=other_facility,
            document_type=other_doc,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        client.force_login(staff_user)
        response = client.get(reverse("core:zeitstrom"))
        feed_items = response.context["feed_items"]
        assert len(feed_items) == 0


@pytest.mark.django_db
class TestZeitstromFeedPartial:
    def test_feed_partial_renders(self, client, staff_user, facility):
        client.force_login(staff_user)
        response = client.get(reverse("core:zeitstrom_feed_partial"))
        assert response.status_code == 200
        assert "feed_items" in response.context

    def test_feed_partial_requires_auth(self, client):
        response = client.get(reverse("core:zeitstrom_feed_partial"))
        assert response.status_code == 302

    def test_feed_partial_with_time_filter(self, client, staff_user, time_filter_frueh):
        client.force_login(staff_user)
        response = client.get(
            reverse("core:zeitstrom_feed_partial"),
            {"time_filter": str(time_filter_frueh.pk)},
        )
        assert response.status_code == 200

    def test_feed_partial_with_type_filter(self, client, staff_user, facility, sample_event, client_identified):
        from core.models import Activity
        from core.services.dashboard import log_activity

        log_activity(
            facility=facility,
            actor=staff_user,
            verb=Activity.Verb.CREATED,
            target=client_identified,
            action=Activity.Action.CLIENT_CREATED,
        )
        client.force_login(staff_user)
        response = client.get(
            reverse("core:zeitstrom_feed_partial"),
            {"type": "events"},
        )
        feed_items = response.context["feed_items"]
        types = {item["type"] for item in feed_items}
        assert "activity" not in types

    def test_feed_partial_with_doc_type_filter(self, client, staff_user, facility, doc_type_contact, doc_type_crisis):
        now = timezone.now()
        Event.objects.create(
            facility=facility, document_type=doc_type_contact, occurred_at=now, data_json={}, created_by=staff_user
        )
        Event.objects.create(
            facility=facility, document_type=doc_type_crisis, occurred_at=now, data_json={}, created_by=staff_user
        )
        client.force_login(staff_user)
        today = timezone.localdate().isoformat()
        response = client.get(
            reverse("core:zeitstrom_feed_partial"),
            {"doc_type": str(doc_type_contact.pk), "date": today},
        )
        assert response.status_code == 200
        feed_items = response.context["feed_items"]
        event_items = [i for i in feed_items if i["type"] == "event"]
        assert len(event_items) == 1


@pytest.mark.django_db
class TestZeitstromPreviewEnrichment:
    """Tests that feed items get preview_fields via view integration."""

    def test_event_preview_fields_in_context(self, client, staff_user, facility, doc_type_contact, client_identified):
        """Feed items should have preview_fields after enrichment in the view."""
        Event.objects.create(
            facility=facility,
            client=client_identified,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={"dauer": 42},
            created_by=staff_user,
        )
        client.force_login(staff_user)
        response = client.get(reverse("core:zeitstrom"))
        feed_items = response.context["feed_items"]
        event_items = [i for i in feed_items if i["type"] == "event"]
        assert len(event_items) >= 1
        event = event_items[0]["object"]
        assert hasattr(event, "preview_fields")
        assert any(pf["label"] == "Dauer" for pf in event.preview_fields)

    def test_feed_builds_no_handover_summary(self, client, staff_user, time_filter_frueh):
        """The feed shows figures in the KPI row; only the handover builds a summary."""
        client.force_login(staff_user)
        response = client.get(
            reverse("core:zeitstrom"),
            {"time_filter": str(time_filter_frueh.pk)},
        )
        assert "handover_summary" not in response.context
        assert "uebergabe_summary" not in response.context


@pytest.mark.django_db
class TestZeitstromNoCurrentShiftBox:
    """The running shift is no longer a card of its own (its figures sit in the KPI row)."""

    def test_running_shift_adds_no_card_and_no_summary(self, client, staff_user, facility, time_filter_spaet):
        today = date(2025, 6, 15)
        mock_now = timezone.make_aware(datetime.combine(today, time(18, 0)))
        with (
            patch("core.views.zeitstrom.timezone.localdate", return_value=today),
            patch("core.views.zeitstrom.timezone.localtime", return_value=mock_now),
        ):
            client.force_login(staff_user)
            response = client.get(reverse("core:zeitstrom"))
        content = response.content.decode()
        assert response.status_code == 200
        assert 'data-testid="current-shift"' not in content
        assert "Aktueller Dienst" not in content
        assert "current_shift_summary" not in response.context
        assert 'id="zeitstrom-kpi-slot"' in content


@pytest.mark.django_db
class TestZeitstromUebergabeMode:
    """Standalone handover with its existing selection and summary."""

    def test_handover_lives_under_english_paths(self, client, staff_user):
        """Decision 8 (#2791): page under /handover/, note under /handover/note/."""
        client.force_login(staff_user)
        assert reverse("core:handover") == "/handover/"
        assert reverse("core:handover_note") == "/handover/note/"
        assert client.get("/handover/").status_code == 200
        assert client.get("/uebergabe/").status_code == 404
        assert client.get("/uebergabe/notiz/").status_code == 404

    def test_handover_has_separate_navigation_and_no_feed_tab(self, client, assistant_user):
        client.force_login(assistant_user)
        feed = client.get(reverse("core:zeitstrom"))
        handover = client.get(reverse("core:handover"))
        assert handover.status_code == 200
        assert b"zeitstrom-tab-uebergabe" not in feed.content
        assert b'data-testid="nav-handover"' in feed.content
        assert b'data-testid="mobile-nav-handover"' in feed.content
        assert "Übergabe – Anlaufstelle".encode() in handover.content
        assert b'id="zeitstrom-live-watch"' in handover.content
        assert handover.context["zeitstrom_filter_state"]["view"] == "uebergabe"
        bundle = client.get(reverse("core:offline_facility_bundle")).json()
        assert "handover" not in bundle["navigation"]["links"]

    def test_anonymous_operation_hides_old_people_from_handover(
        self, client, staff_user, settings_obj, client_identified
    ):
        crisis_type = DocumentType.objects.create(
            facility=settings_obj.facility,
            name="Krise für die Übergabe",
            system_type=DocumentType.SystemType.CRISIS,
        )
        Event.objects.create(
            facility=settings_obj.facility,
            client=client_identified,
            document_type=crisis_type,
            occurred_at=timezone.now(),
            created_by=staff_user,
        )
        client.force_login(staff_user)
        url = reverse("core:handover", query={"date": timezone.localdate().isoformat(), "time_filter": "all"})
        assert client_identified.pseudonym.encode() in client.get(url).content

        settings_obj.feature_clients = False
        settings_obj.save(update_fields=["feature_clients"])
        response = client.get(url)
        assert response.status_code == 200
        assert client_identified.pseudonym.encode() not in response.content
        assert b"Neue Personen" not in response.content
        assert not response.context["uebergabe_summary"]["highlights"]

    def test_uebergabe_mode_has_summary(self, client, staff_user, facility):
        client.force_login(staff_user)
        response = client.get(reverse("core:handover"))
        assert response.status_code == 200
        assert response.context["uebergabe_mode"] is True
        assert response.context["uebergabe_summary"] is not None

    def test_uebergabe_mode_explicit_shift(self, client, staff_user, time_filter_frueh):
        client.force_login(staff_user)
        response = client.get(
            reverse("core:handover"),
            {"time_filter": str(time_filter_frueh.pk)},
        )
        assert response.context["uebergabe_summary"]["shift_label"] == "Frühdienst"

    def test_uebergabe_mode_auto_selects_previous_shift(
        self, client, staff_user, facility, time_filter_frueh, time_filter_spaet
    ):
        today = date(2025, 6, 15)
        mock_now = timezone.make_aware(datetime.combine(today, time(18, 0)))
        with (
            patch("core.views.zeitstrom.timezone.localdate", return_value=today),
            patch("core.views.zeitstrom.timezone.localtime", return_value=mock_now),
        ):
            client.force_login(staff_user)
            response = client.get(reverse("core:handover"))
        assert response.context["selected_filter"] == time_filter_frueh

    def test_uebergabe_mode_invalid_date_falls_back_to_today(self, client, staff_user):
        client.force_login(staff_user)
        response = client.get(reverse("core:handover"), {"date": "not-a-date"})
        assert response.status_code == 200
        assert response.context["target_date"] == timezone.localdate()

    def test_uebergabe_mode_invalid_time_filter_ignored(self, client, staff_user, facility):
        client.force_login(staff_user)
        response = client.get(
            reverse("core:handover"),
            {"time_filter": "00000000-0000-0000-0000-000000000000"},
        )
        assert response.status_code == 200
        assert response.context["selected_filter"] is None


@pytest.mark.django_db
class TestTimeRangeService:
    """Tests for the get_time_range function (migrated from test_timeline.py)."""

    def test_nachtdienst_spans_two_days(self, facility, staff_user, doc_type_contact, time_filter_nacht):
        """Nachtdienst for date X covers X 22:00 to X+1 08:00."""
        target_date = date(2025, 6, 15)
        start_dt, end_dt = get_time_range(target_date, time_filter_nacht)

        assert start_dt.hour == 22
        assert start_dt.date() == target_date
        assert end_dt.hour == 8
        assert end_dt.date() == target_date + timedelta(days=1)

    def test_nachtdienst_morning_event_belongs_to_previous_day(
        self, facility, staff_user, doc_type_contact, time_filter_nacht
    ):
        """Event at 03:42 should be in previous day's night shift range."""
        event_date = date(2025, 6, 15)
        previous_date = event_date - timedelta(days=1)

        event = Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=timezone.make_aware(datetime.combine(event_date, time(3, 42))),
            data_json={},
            created_by=staff_user,
        )

        # Previous day's night shift range should include 03:42 on event_date
        start_prev, end_prev = get_time_range(previous_date, time_filter_nacht)
        assert start_prev <= event.occurred_at <= end_prev

        # Same day's night shift range should NOT include 03:42
        start_same, end_same = get_time_range(event_date, time_filter_nacht)
        assert not (start_same <= event.occurred_at <= end_same)

    def test_auto_select_adjusts_date_for_morning_hours(
        self, client, staff_user, facility, time_filter_nacht, time_filter_frueh
    ):
        """Auto-select at 04:32 picks night shift and sets target_date to yesterday."""
        today = date(2025, 6, 15)
        mock_now = timezone.make_aware(datetime.combine(today, time(4, 32)))

        with (
            patch("core.views.zeitstrom.timezone.localdate", return_value=today),
            patch("core.views.zeitstrom.timezone.localtime", return_value=mock_now),
        ):
            client.force_login(staff_user)
            response = client.get(reverse("core:zeitstrom"))

        assert response.context["selected_filter"] == time_filter_nacht
        assert response.context["target_date"] == today - timedelta(days=1)


@pytest.mark.django_db
class TestHomeAndTimelineAddresses:
    """`/` is the role home, the Zeitstrom page lives at `/timeline/` (Refs #2991)."""

    def test_home_and_timeline_have_separate_routes(self, client, staff_user):
        client.force_login(staff_user)
        home = client.get("/")
        assert home.status_code == 200
        assert b'data-testid="operational-dashboard"' in home.content
        assert b'data-testid="zeitstrom-head"' not in home.content
        assert reverse("core:home") == "/"
        assert reverse("core:zeitstrom") == "/timeline/"
        timeline = client.get("/timeline/")
        assert timeline.status_code == 200
        assert b'data-testid="zeitstrom-head"' in timeline.content

    def test_former_zeitstrom_page_address_is_not_found(self, client, staff_user):
        client.force_login(staff_user)
        assert client.get("/zeitstrom/").status_code == 404
        assert client.get("/zeitstrom/?date=2026-11-29").status_code == 404

    def test_background_endpoints_use_the_timeline_address(self):
        assert reverse("core:zeitstrom_watch") == "/api/v1/timeline/watch/"
        assert reverse("core:zeitstrom_feed_partial") == "/partials/timeline/feed/"
        assert reverse("core:zeitstrom_ban_details") == "/timeline/ban-details/"

    def test_home_without_filter_keys_does_not_redirect(self, client, staff_user):
        client.force_login(staff_user)
        response = client.get("/?saved=7&dates=2026-11-29")
        assert response.status_code == 200
        assert b'data-testid="operational-dashboard"' in response.content

    def test_lead_sees_the_work_centre_at_home(self, client, lead_user):
        client.force_login(lead_user)
        home = client.get("/")
        assert home.status_code == 200
        assert b'data-testid="lead-dashboard-cards"' in home.content
        assert b'data-testid="operational-dashboard"' not in home.content

    def test_super_admin_lands_in_the_system_area(self, client, super_admin_user):
        client.force_login(super_admin_user)
        response = client.get("/")
        assert response.status_code == 302
        assert response.url == reverse("core:system_dashboard")

    def test_anonymous_home_asks_to_log_in_without_next(self, client):
        response = client.get("/")
        assert response.status_code == 302
        assert response.url == reverse("login")

    def test_anonymous_filter_link_keeps_the_target_for_after_login(self, client):
        response = client.get("/?date=2026-11-29")
        assert response.status_code == 302
        assert response.url == reverse("login") + "?next=/%3Fdate%3D2026-11-29"

    def test_anonymous_home_in_demo_mode_opens_the_scenario_choice(self, client, settings):
        settings.DEMO_MODE = True
        response = client.get("/")
        assert response.status_code == 302
        assert response.url.startswith(reverse("demo_scenario_select"))

    def test_second_home_address_keeps_day_window_parameters(self, client, staff_user):
        # The home day window links to /start/ with date and time_filter; only
        # the root address refuses these keys, so the day stays on the home page.
        client.force_login(staff_user)
        response = client.get("/start/?date=2026-11-29&time_filter=all")
        assert response.status_code == 200
        assert b'data-testid="operational-dashboard"' in response.content


RETIRED_HOME_QUERIES = [
    "date=2026-11-29",
    "time_filter=all",
    "type=events",
    "doc_type=7",
    "view=feed",
    "view=uebergabe",
    # The key alone is enough, with or without a value.
    "date=",
    "view=uebergabe&date=2026-04-15&time_filter=all&type=events",
    "saved=7&date=2026-11-29",
]
RETIRED_TIMELINE_QUERIES = [
    "view=uebergabe",
    "view=uebergabe&date=2026-04-15&time_filter=all",
    "view=uebergabe&type=events",
]
SIGNED_IN_ROLES = ["assistant_user", "staff_user", "lead_user", "admin_user", "super_admin_user"]


def _assert_gone(response):
    assert response.status_code == 404
    assert "Location" not in response.headers


@pytest.mark.django_db
class TestRetiredLinkForms:
    """Old link forms answer 404 and never redirect (Refs #3232)."""

    @pytest.mark.parametrize("role", SIGNED_IN_ROLES)
    @pytest.mark.parametrize("query", RETIRED_HOME_QUERIES)
    def test_home_with_timeline_filters_is_not_found(self, client, request, role, query):
        client.force_login(request.getfixturevalue(role))
        _assert_gone(client.get(f"/?{query}"))

    @pytest.mark.parametrize("role", SIGNED_IN_ROLES)
    @pytest.mark.parametrize("query", RETIRED_TIMELINE_QUERIES)
    def test_handover_view_on_the_timeline_is_not_found(self, client, request, role, query):
        client.force_login(request.getfixturevalue(role))
        _assert_gone(client.get(f"/timeline/?{query}"))

    @pytest.mark.parametrize("address", ["/?view=uebergabe", "/timeline/?view=uebergabe"])
    def test_switched_off_handover_module_changes_nothing(self, client, staff_user, settings_obj, address):
        settings_obj.feature_handover = False
        settings_obj.save(update_fields=["feature_handover"])
        client.force_login(staff_user)
        _assert_gone(client.get(address))

    @pytest.mark.parametrize("address", ["/?date=2026-11-29", "/timeline/?view=uebergabe"])
    def test_anonymous_visitor_logs_in_first_and_then_finds_nothing(self, client, staff_user, address):
        # The login redirect guards every page alike; it does not translate the old link.
        asked = client.get(address)
        assert asked.status_code == 302
        assert asked.url.startswith(reverse("login") + "?next=")

        followed = client.post(asked.url, {"username": "teststaff", "password": "testpass123"}, follow=True)

        assert followed.redirect_chain == [(address, 302)]
        assert followed.status_code == 404

    @pytest.mark.parametrize("address", ["/?date=2026-11-29", "/timeline/?view=uebergabe"])
    @pytest.mark.parametrize("step", ["password_change", "mfa_setup", "mfa_verify"])
    def test_pending_account_step_comes_before_the_404(self, client, staff_user, step, address):
        flag = {"password_change": "must_change_password", "mfa_setup": "mfa_required"}.get(step)
        if flag:
            setattr(staff_user, flag, True)
            staff_user.save(update_fields=[flag])
        else:
            TOTPDevice.objects.create(user=staff_user, name="test", confirmed=True)
        client.force_login(staff_user)

        asked = client.get(address)

        assert asked.status_code == 302
        assert urlsplit(asked.url).path == reverse(step)

        if flag:
            setattr(staff_user, flag, False)
            staff_user.save(update_fields=[flag])
        else:
            session = client.session
            session["mfa_verified"] = True
            session.save()

        _assert_gone(client.get(address))

    @pytest.mark.parametrize(
        "address",
        [
            "/",
            "/?saved=7&dates=2026-11-29",
            "/start/?date=2026-11-29&time_filter=all",
            "/timeline/",
            "/timeline/?view=feed",
            "/timeline/?date=2026-11-29&time_filter=all&type=events",
            "/handover/?date=2026-04-15&time_filter=all",
            "/handover/?view=uebergabe",
        ],
    )
    def test_neighbouring_addresses_still_answer(self, client, staff_user, address):
        client.force_login(staff_user)
        assert client.get(address).status_code == 200


# Spellings under which a template could build one of the retired forms.
RETIRED_LINK_PATTERN = re.compile(r"""view=uebergabe|\{%\s*url\s+['"]core:home['"]\s*%\}\?|["']/\?[a-z_]+=""")


class TestNoRetiredLinkIsBuilt:
    def test_pattern_recognises_the_retired_forms(self):
        for sample in ('href="?view=uebergabe"', "{% url 'core:home' %}?date=1", 'href="/?type=events"'):
            assert RETIRED_LINK_PATTERN.search(sample), sample
        for sample in ("{% url 'core:home' %}", 'href="/timeline/?date=1"', 'href="/start/?date=1"'):
            assert not RETIRED_LINK_PATTERN.search(sample), sample

    def test_templates_build_no_retired_link(self):
        templates = sorted((Path(settings.BASE_DIR) / "templates").rglob("*.html"))
        assert templates
        hits = [str(path) for path in templates if RETIRED_LINK_PATTERN.search(path.read_text())]
        assert not hits

    @pytest.mark.django_db
    @pytest.mark.parametrize("role", ["assistant_user", "staff_user", "lead_user", "admin_user"])
    def test_home_page_has_no_query_only_link(self, client, request, time_filter_frueh, role):
        # On "/" a bare "?date=..." resolves to a filtered root address, which is gone.
        client.force_login(request.getfixturevalue(role))
        html = client.get("/").content.decode()
        targets = re.findall(r'(?:href|hx-get|action)="([^"]*)"', html)
        assert targets
        assert not [target for target in targets if target.startswith(("?", "/?"))]
