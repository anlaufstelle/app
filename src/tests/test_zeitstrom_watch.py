"""Security and response contracts for the Zeitstrom live watcher (Refs #1916)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import Activity, AuditLog, Client, DocumentType, Event, TimeFilter, User, WorkItem
from core.services.case.handover_note import current_shift, save_note
from core.services.dashboard.activity import log_activity
from core.services.zeitstrom_filters import resolve_zeitstrom_state
from core.services.zeitstrom_watch import (
    build_zeitstrom_component_validator,
    build_zeitstrom_page_scope,
    build_zeitstrom_tally_topology_validator,
    build_zeitstrom_watch_snapshot,
)
from tests._factories import make_document_type, make_event


def _scope_for_client(client):
    user_id = client.session.get("_auth_user_id")
    if not user_id:
        return None
    user = User.objects.select_related("facility").get(pk=user_id)
    if user.facility is None:
        return None
    return build_zeitstrom_page_scope(user, user.facility)


def _watch(client, *, params=None, etag=None, validators=None, scope="auto"):
    headers = {"If-None-Match": etag} if etag else {}
    if scope == "auto":
        scope = _scope_for_client(client)
    if scope is not None:
        headers["X-Zeitstrom-Page-Scope"] = scope
    if validators is not None:
        headers["X-Zeitstrom-Validators"] = json.dumps(validators, separators=(",", ":"))
    return client.get(reverse("core:zeitstrom_watch"), params or {}, headers=headers)


def _page_scope(response):
    match = re.search(r'data-page-scope="([^"]+)"', response.content.decode())
    assert match is not None
    return match.group(1)


def _filter_transition_headers(page):
    return {
        "HX-Request": "true",
        "X-Zeitstrom-Filter-Transition": "time_filter",
        "X-Zeitstrom-Page-Scope": _page_scope(page),
        "X-Zeitstrom-Previous-State": json.dumps(page.context["zeitstrom_filter_state"]),
        "X-Zeitstrom-Validators": json.dumps({"tally_topology": page.context["zeitstrom_tally_topology"]}),
    }


@pytest.mark.django_db
class TestZeitstromWatchHttpContract:
    def test_anonymous_get_is_json_401_instead_of_login_html(self, client):
        response = _watch(client)

        assert response.status_code == 401
        assert response["Content-Type"].startswith("application/json")
        assert response.json()["detail"] == "authentication_required"
        assert response.json()["login_url"].startswith("/login/")

    def test_non_facility_role_is_json_403(self, client, super_admin_user):
        client.force_login(super_admin_user)

        response = _watch(client)

        assert response.status_code == 403
        assert response["Content-Type"].startswith("application/json")
        assert response.json() == {"detail": "forbidden"}

    def test_response_has_private_no_store_cookie_vary_and_opaque_validators(self, client, assistant_user):
        client.force_login(assistant_user)

        response = _watch(client)

        assert response.status_code == 200
        assert response["Cache-Control"] == "no-store, private"
        assert "Cookie" in response["Vary"]
        assert response["ETag"].startswith('"') and response["ETag"].endswith('"')
        payload = response.json()
        assert set(payload) == {"components", "validators"}
        assert set(payload["components"]) == {
            "feed",
            "tally_counts",
            "tally_topology",
            "kpi",
            "focus_box",
            # Refs #1917: Hausverbotswarnungen werden über eine opake
            # Revision mitüberwacht.
            "bans",
        }
        assert set(payload["validators"]) == set(payload["components"])
        assert all(value.startswith('"') and value.endswith('"') for value in payload["validators"].values())
        serialized = response.content.decode()
        assert "html" not in serialized.lower()
        assert "count" not in serialized.lower().replace("tally_counts", "")

    @pytest.mark.usefixtures("midday_clock")
    def test_matching_if_none_match_returns_empty_304(self, client, staff_user):
        client.force_login(staff_user)
        first = _watch(client)
        audit_count = AuditLog.objects.count()

        response = _watch(client, etag=f'"other", {first["ETag"]}')

        assert response.status_code == 304
        assert response.content == b""
        assert response["ETag"] == first["ETag"]
        assert response["Cache-Control"] == "no-store, private"
        assert "Cookie" in response["Vary"]
        assert AuditLog.objects.count() == audit_count

    @pytest.mark.usefixtures("midday_clock")
    def test_anonymous_event_moves_tally_and_kpi_validators(self, client, staff_user, facility, doc_type_contact):
        client.force_login(staff_user)
        params = {"type": "workitems"}
        first = _watch(client, params=params)
        previous = first.json()["validators"]

        Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            is_anonymous=True,
            data_json={},
            created_by=staff_user,
        )
        changed = _watch(client, params=params, etag=first["ETag"], validators=previous)

        assert changed.status_code == 200
        # The KPI row carries the tally total and moves with the tile counters.
        assert sorted(changed.json()["components"]) == ["kpi", "tally_counts"]
        assert set(changed.json()["validators"]) == {"kpi", "tally_counts"}

    @pytest.mark.usefixtures("midday_clock")
    def test_type_filter_change_invalidates_only_the_feed_component(self, client, staff_user):
        client.force_login(staff_user)
        first = _watch(client)

        changed = _watch(
            client,
            params={"type": "events"},
            validators=first.json()["validators"],
        )

        assert changed.status_code == 200
        assert changed.json()["components"] == ["feed"]
        assert set(changed.json()["validators"]) == {"feed"}

    @pytest.mark.usefixtures("midday_clock")
    def test_tally_component_is_absent_outside_live_context(self, client, staff_user, facility, doc_type_contact):
        client.force_login(staff_user)
        yesterday = timezone.localdate() - timedelta(days=1)
        params = {"date": yesterday.isoformat(), "time_filter": "all", "type": "workitems"}
        first = _watch(client, params=params)
        assert "tally_counts" not in first.json()["components"]

        Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            is_anonymous=True,
            data_json={},
            created_by=staff_user,
        )

        unchanged = _watch(client, params=params, etag=first["ETag"])
        assert unchanged.status_code == 304

    def test_handover_without_notes_watches_only_the_shift_selection(self, client, assistant_user):
        """The page knows the validator of its own header, so an unchanged page has nothing to renew."""
        client.force_login(assistant_user)
        page = client.get(reverse("core:handover"))
        known = {"tally_topology": page.context["zeitstrom_tally_topology"]}

        first = _watch(client, params=page.context["zeitstrom_filter_state"])
        response = _watch(client, params=page.context["zeitstrom_filter_state"], validators=known)

        assert first.json()["validators"] == known
        assert response.json()["components"] == []
        assert response.json()["validators"] == {}

    def test_handover_check_costs_no_query_for_the_shift_selection(
        self, facility, staff_user, django_assert_num_queries
    ):
        state = resolve_zeitstrom_state({"view": "uebergabe"}, facility)

        with django_assert_num_queries(0):
            validator = build_zeitstrom_tally_topology_validator(staff_user, facility, state)

        assert (
            build_zeitstrom_watch_snapshot(staff_user, facility, state).changed_validators["tally_topology"]
            == validator
        )

    @pytest.mark.usefixtures("midday_clock")
    def test_uebergabenotiz_aendert_nur_ihren_validator(self, client, staff_user, facility):
        client.force_login(staff_user)
        params = {"view": "uebergabe"}
        first = _watch(client, params=params)

        assert first.json()["components"] == ["tally_topology", "handover_note"]
        previous = first.json()["validators"]

        save_note(facility, current_shift(facility), staff_user, "Frisch von Nutzer A")
        changed = _watch(client, params=params, validators=previous)

        assert changed.status_code == 200
        assert changed.json()["components"] == ["handover_note"]
        assert set(changed.json()["validators"]) == {"handover_note"}

        unchanged = _watch(
            client,
            params=params,
            etag=changed["ETag"],
            validators=previous | changed.json()["validators"],
        )
        assert unchanged.status_code == 304
        assert unchanged.content == b""

    @pytest.mark.usefixtures("midday_clock")
    def test_uebergabenotiz_followup_nutzt_bestehende_route(self, client, staff_user, facility):
        client.force_login(staff_user)
        params = {"view": "uebergabe"}
        watched = _watch(client, params=params)
        validator = watched.json()["validators"]["handover_note"]
        scope = _scope_for_client(client)

        response = client.get(
            reverse("core:handover_note"),
            params,
            headers={
                "X-Zeitstrom-Watch": "1",
                "X-Zeitstrom-Page-Scope": scope,
                "If-Match": validator,
            },
        )

        assert response.status_code == 200
        assert response["ETag"] == validator
        assert 'id="handover-note"' in response.content.decode()

    def test_page_scope_is_opaque_and_facility_or_role_change_requires_reload(
        self,
        client,
        staff_user,
        second_facility,
    ):
        client.force_login(staff_user)
        page = client.get(reverse("core:zeitstrom"))
        scope = _page_scope(page)
        serialized = page.content.decode()
        assert re.fullmatch(r"[0-9a-f]{64}", scope)
        assert scope != str(staff_user.pk)
        assert scope != str(staff_user.facility_id)
        assert scope in serialized

        staff_user.facility = second_facility
        staff_user.save(update_fields=["facility"])
        # The move ends the session like a change of the role (Refs #3361).
        signed_out = _watch(client, scope=scope)
        assert signed_out.status_code == 401
        assert signed_out.json()["detail"] == "authentication_required"
        assert str(second_facility.pk) not in signed_out.content.decode()
        assert second_facility.name not in signed_out.content.decode()
        client.force_login(staff_user)
        facility_changed = _watch(client, scope=scope)
        assert facility_changed.status_code == 409
        assert facility_changed.json() == {"detail": "reload_required"}
        assert str(second_facility.pk) not in facility_changed.content.decode()

        staff_user.facility = second_facility
        staff_user.role = User.Role.ASSISTANT
        staff_user.save(update_fields=["facility", "role"])
        client.force_login(staff_user)
        role_changed = _watch(client, scope=scope)
        assert role_changed.status_code == 409
        assert role_changed.json() == {"detail": "reload_required"}


@pytest.mark.django_db
class TestZeitstromWatchVisibility:
    @pytest.mark.usefixtures("midday_clock")
    def test_low_user_high_event_keeps_etag_and_returns_304(self, client, assistant_user, staff_user, facility):
        """A hidden HIGH event must not become a timing side channel."""
        high_type = make_document_type(
            facility=facility,
            name="Nur Leitung sichtbar",
            sensitivity=DocumentType.Sensitivity.HIGH,
        )
        client.force_login(assistant_user)
        first = _watch(client)

        Event.objects.create(
            facility=facility,
            document_type=high_type,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )

        response = _watch(client, etag=first["ETag"])
        assert response.status_code == 304
        assert response["ETag"] == first["ETag"]

    @pytest.mark.usefixtures("midday_clock")
    def test_hidden_field_change_does_not_change_low_user_validator(
        self, client, assistant_user, staff_user, facility, doc_type_contact
    ):
        hidden_field = doc_type_contact.fields.get(field_template__name="Notiz").field_template
        hidden_field.sensitivity = DocumentType.Sensitivity.HIGH
        hidden_field.save(update_fields=["sensitivity"])
        event = Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={"notiz": "erster geheimer Wert"},
            created_by=staff_user,
        )
        client.force_login(assistant_user)
        first = _watch(client)

        event.data_json = {"notiz": "zweiter geheimer Wert"}
        event.save(update_fields=["data_json", "updated_at"])

        response = _watch(client, etag=first["ETag"])
        assert response.status_code == 304

    @pytest.mark.usefixtures("midday_clock")
    def test_read_view_switch_refreshes_feed_but_hidden_value_changes_do_not(self, client, staff_user, sample_event):
        field = sample_event.document_type.fields.get(field_template__slug="notiz").field_template
        client.force_login(staff_user)
        params = {"type": "events", "time_filter": "all"}
        first = _watch(client, params=params)
        validators = first.json()["validators"]

        field.show_in_read_views = False
        field.save(update_fields=["show_in_read_views"])
        hidden = _watch(client, params=params, etag=first["ETag"], validators=validators)
        assert hidden.status_code == 200
        assert hidden.json()["components"] == ["feed"]
        validators.update(hidden.json()["validators"])

        sample_event.data_json["notiz"] = "Geänderte Notiz"
        sample_event.save(update_fields=["data_json", "updated_at"])
        assert _watch(client, params=params, etag=hidden["ETag"]).status_code == 304

        field.show_in_read_views = True
        field.save(update_fields=["show_in_read_views"])
        shown = _watch(client, params=params, etag=hidden["ETag"], validators=validators)
        assert shown.status_code == 200
        assert shown.json()["components"] == ["feed"]

    @pytest.mark.usefixtures("midday_clock")
    def test_system_role_hides_a_previously_visible_creator(self, client, admin_user, staff_user, sample_event):
        assert sample_event.created_by == staff_user
        client.force_login(admin_user)
        params = {"type": "events"}
        first = _watch(client, params=params)
        User.objects.filter(pk=staff_user.pk).update(role=User.Role.SUPER_ADMIN)
        hidden = _watch(client, params=params, etag=first["ETag"], validators=first.json()["validators"])
        assert hidden.status_code == 200
        assert set(hidden.json()["components"]) == {"feed"}
        User.objects.filter(pk=staff_user.pk).update(display_name="Private name")
        assert _watch(client, params=params, etag=hidden["ETag"]).status_code == 304

    def test_visible_event_changes_feed_validator(self, client, assistant_user, facility, doc_type_contact):
        client.force_login(assistant_user)
        first = _watch(client)

        Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={},
            created_by=assistant_user,
        )

        response = _watch(client, etag=first["ETag"])
        assert response.status_code == 200
        assert "feed" in response.json()["components"]

    @pytest.mark.usefixtures("midday_clock")
    @pytest.mark.parametrize("kind", ["activities", "workitems", "handover"])
    def test_system_role_hides_every_named_account(self, client, staff_user, facility, client_identified, kind):
        """Refs #3316: activities, tasks and the handover note follow the shared account rule."""
        author = User.objects.create_user(
            username="private-author", display_name="Author", role=User.Role.STAFF, facility=facility
        )
        if kind == "activities":
            entry = log_activity(
                facility=facility,
                actor=author,
                verb=Activity.Verb.UPDATED,
                target=client_identified,
                action=Activity.Action.CLIENT_UPDATED,
            )
            # The field default calls the real clock, see ``midday_clock``.
            Activity.objects.filter(pk=entry.pk).update(occurred_at=timezone.now())
            params, component = {"type": "activities"}, "feed"
        elif kind == "workitems":
            WorkItem.objects.create(
                facility=facility,
                client=client_identified,
                created_by=staff_user,
                assigned_to=author,
                item_type=WorkItem.ItemType.TASK,
                status=WorkItem.Status.OPEN,
                title="Task",
            )
            params, component = {"type": "workitems"}, "feed"
        else:
            save_note(facility, current_shift(facility), author, "Note")
            params, component = {"view": "uebergabe"}, "handover_note"
        client.force_login(staff_user)
        first = _watch(client, params=params)
        User.objects.filter(pk=author.pk).update(role=User.Role.SUPER_ADMIN)
        hidden = _watch(client, params=params, etag=first["ETag"], validators=first.json()["validators"])
        assert hidden.status_code == 200
        assert component in hidden.json()["components"]
        User.objects.filter(pk=author.pk).update(display_name="Private name")
        assert _watch(client, params=params, etag=hidden["ETag"]).status_code == 304

    @pytest.mark.usefixtures("midday_clock")
    def test_visible_dynamic_field_change_changes_feed_but_hidden_only_does_not(
        self, client, assistant_user, facility, doc_type_contact
    ):
        event = Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={"dauer": 5},
            created_by=assistant_user,
        )
        client.force_login(assistant_user)
        first = _watch(client)

        event.data_json = {"dauer": 10}
        event.save(update_fields=["data_json", "updated_at"])

        response = _watch(client, etag=first["ETag"])
        assert response.status_code == 200
        assert "feed" in response.json()["components"]

    @pytest.mark.usefixtures("midday_clock")
    def test_event_card_client_pseudonym_change_changes_only_feed(
        self,
        client,
        staff_user,
        facility,
        client_identified,
        doc_type_contact,
    ):
        make_event(
            facility=facility,
            client=client_identified,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        client.force_login(staff_user)
        params = {"type": "events"}
        first = _watch(client, params=params)

        Client.objects.filter(pk=client_identified.pk).update(pseudonym="Neu sichtbares Pseudonym")

        response = _watch(
            client,
            params=params,
            etag=first["ETag"],
            validators=first.json()["validators"],
        )
        assert response.status_code == 200
        assert response.json()["components"] == ["feed"]

    @pytest.mark.usefixtures("midday_clock")
    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("status", WorkItem.Status.IN_PROGRESS),
            ("data_json", {"detail": "Changed dynamic detail"}),
            ("title", "Neuer sichtbarer Titel"),
            ("priority", WorkItem.Priority.URGENT),
        ],
    )
    def test_visible_workitem_source_changes_feed_revision(self, client, staff_user, facility, field, value):
        item = WorkItem.objects.create(
            facility=facility,
            created_by=staff_user,
            title="Ausgangstitel",
        )
        client.force_login(staff_user)
        params = {"type": "workitems"}
        first = _watch(client, params=params)

        setattr(item, field, value)
        item.save(update_fields=[field, "updated_at"])

        response = _watch(client, params=params, etag=first["ETag"])
        assert response.status_code == 200
        assert "feed" in response.json()["components"]

    @pytest.mark.usefixtures("midday_clock")
    def test_other_facility_change_keeps_validator(self, client, staff_user, second_facility, second_facility_user):
        client.force_login(staff_user)
        first = _watch(client)
        other_type = make_document_type(facility=second_facility, name="Fremder Kontakt")
        Event.objects.create(
            facility=second_facility,
            document_type=other_type,
            occurred_at=timezone.now(),
            data_json={},
            created_by=second_facility_user,
        )

        response = _watch(client, etag=first["ETag"])
        assert response.status_code == 304

    def test_validator_is_bound_to_user(self, client, staff_user, assistant_user):
        client.force_login(staff_user)
        staff_response = _watch(client)
        client.force_login(assistant_user)

        assistant_response = _watch(client)

        assert assistant_response["ETag"] != staff_response["ETag"]

    @pytest.mark.usefixtures("midday_clock")
    def test_activity_targeting_hidden_event_does_not_change_low_etag(
        self, client, assistant_user, staff_user, facility
    ):
        high_type = make_document_type(
            facility=facility,
            name="Verdecktes Ereignis",
            sensitivity=DocumentType.Sensitivity.HIGH,
        )
        hidden_event = Event.objects.create(
            facility=facility,
            document_type=high_type,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        client.force_login(assistant_user)
        first = _watch(client, params={"type": "activities"})

        Activity.objects.create(
            facility=facility,
            actor=staff_user,
            verb=Activity.Verb.UPDATED,
            target_type=ContentType.objects.get_for_model(Event),
            target_id=hidden_event.pk,
            context={"schema": 1, "action": Activity.Action.EVENT_CREATED},
            occurred_at=timezone.now(),
        )

        response = _watch(client, params={"type": "activities"}, etag=first["ETag"])
        assert response.status_code == 304

    @pytest.mark.usefixtures("midday_clock")
    def test_visible_activity_target_change_changes_feed_revision(
        self, client, staff_user, facility, client_identified
    ):
        Activity.objects.create(
            facility=facility,
            actor=staff_user,
            verb=Activity.Verb.UPDATED,
            target_type=ContentType.objects.get_for_model(client_identified),
            target_id=client_identified.pk,
            context={"schema": 1, "action": Activity.Action.CLIENT_UPDATED},
            occurred_at=timezone.now(),
        )
        client.force_login(staff_user)
        params = {"type": "activities"}
        first = _watch(client, params=params)

        type(client_identified).objects.filter(pk=client_identified.pk).update(pseudonym="Neuer sichtbarer Text")

        response = _watch(client, params=params, etag=first["ETag"])
        assert response.status_code == 200
        assert "feed" in response.json()["components"]

    @pytest.mark.usefixtures("midday_clock")
    def test_activity_card_actor_name_change_changes_feed_revision(
        self,
        client,
        staff_user,
        facility,
        client_identified,
    ):
        Activity.objects.create(
            facility=facility,
            actor=staff_user,
            verb=Activity.Verb.UPDATED,
            target_type=ContentType.objects.get_for_model(client_identified),
            target_id=client_identified.pk,
            context={"schema": 1, "action": Activity.Action.CLIENT_UPDATED},
            occurred_at=timezone.now(),
        )
        client.force_login(staff_user)
        params = {"type": "activities"}
        first = _watch(client, params=params)

        type(staff_user).objects.filter(pk=staff_user.pk).update(display_name="Neuer Anzeigename")

        response = _watch(client, params=params, etag=first["ETag"])
        assert response.status_code == 200
        assert "feed" in response.json()["components"]

    @pytest.mark.usefixtures("midday_clock")
    def test_ban_feed_card_creator_name_change_changes_feed_revision(
        self,
        client,
        staff_user,
        facility,
        client_identified,
    ):
        ban_type = make_document_type(
            facility=facility,
            name="Hausverbot Feed",
            system_type=DocumentType.SystemType.BAN,
            min_contact_stage="identified",
        )
        make_event(
            facility=facility,
            client=client_identified,
            document_type=ban_type,
            occurred_at=timezone.now(),
            data_json={"aktiv": True},
            created_by=staff_user,
        )
        client.force_login(staff_user)
        params = {"type": "bans"}
        first = _watch(client, params=params)

        type(staff_user).objects.filter(pk=staff_user.pk).update(display_name="Neue Erstellerin")

        response = _watch(client, params=params, etag=first["ETag"])
        assert response.status_code == 200
        assert "feed" in response.json()["components"]

    @pytest.mark.usefixtures("midday_clock")
    def test_safety_banner_changes_are_not_part_of_the_live_watcher(
        self, client, assistant_user, staff_user, facility, client_identified
    ):
        ban_type = make_document_type(
            facility=facility,
            name="Sicherheits-Hausverbot",
            system_type=DocumentType.SystemType.BAN,
            min_contact_stage="identified",
            sensitivity=DocumentType.Sensitivity.ELEVATED,
        )
        client.force_login(assistant_user)
        initial = _watch(client, params={"view": "uebergabe"})
        make_event(
            facility=facility,
            client=client_identified,
            document_type=ban_type,
            occurred_at=timezone.now(),
            data_json={"aktiv": True, "bis": "", "grund": "nicht sichtbar"},
            created_by=staff_user,
        )
        unchanged = _watch(client, params={"view": "uebergabe"}, etag=initial["ETag"])

        assert unchanged.status_code == 304


@pytest.mark.django_db
class TestZeitstromWatchQueryBudget:
    def test_watch_never_calls_render_builders(self, client, staff_user):
        client.force_login(staff_user)
        with (
            patch("core.views.zeitstrom.render", side_effect=AssertionError("template render called")),
            patch("core.services.events.build_feed_items", side_effect=AssertionError("feed renderer called")),
            patch("core.services.events.enrich_events_with_preview", side_effect=AssertionError("preview called")),
            patch("core.services.case.build_handover_summary", side_effect=AssertionError("handover builder called")),
            patch("core.services.dashboard.build_focus_box", side_effect=AssertionError("focus builder called")),
        ):
            response = _watch(client)

        assert response.status_code == 200

    @pytest.mark.parametrize("total_rows", [50, 200])
    def test_query_count_is_constant_for_one_vs_many_feed_rows(
        self, client, staff_user, facility, doc_type_contact, total_rows
    ):
        client.force_login(staff_user)
        now = timezone.now()
        Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=now,
            data_json={},
            created_by=staff_user,
        )
        scope = _scope_for_client(client)
        with CaptureQueriesContext(connection) as one:
            assert _watch(client, params={"type": "events"}, scope=scope).status_code == 200

        Event.objects.bulk_create(
            [
                Event(
                    facility=facility,
                    document_type=doc_type_contact,
                    occurred_at=now,
                    data_json={},
                    created_by=staff_user,
                )
                for _ in range(total_rows - 1)
            ]
        )
        with CaptureQueriesContext(connection) as many:
            assert _watch(client, params={"type": "events"}, scope=scope).status_code == 200

        # One grouped tally read is added to the former 20-query budget (#2661);
        # the first request also includes one fixed middleware read after the
        # session save to check key existence and the current auth revision.
        assert len(one) <= 22, "\n".join(query["sql"] for query in one.captured_queries)
        assert len(many) <= 21, "\n".join(query["sql"] for query in many.captured_queries)
        assert len(many) <= len(one) + 2, (
            f"Watch queries must stay constant: 1 row={len(one)}, {total_rows} rows={len(many)}"
        )
        event_projection_queries = [
            query["sql"]
            for query in many.captured_queries
            if 'FROM "core_event"' in query["sql"] and '"core_event"."data_json"' in query["sql"]
        ]
        assert event_projection_queries
        assert any("LIMIT 200" in sql for sql in event_projection_queries)


@pytest.mark.django_db
class TestZeitstromWatchChromeProjections:
    @pytest.mark.usefixtures("midday_clock")
    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("title", "Neuer Fokustitel"),
            ("remind_at", timezone.localdate()),
            ("recurrence", WorkItem.Recurrence.WEEKLY),
            ("item_type", WorkItem.ItemType.HINT),
            ("priority", WorkItem.Priority.URGENT),
        ],
    )
    def test_focus_box_revision_tracks_rendered_badges_without_feed_noise(
        self,
        client,
        staff_user,
        facility,
        field,
        value,
    ):
        item = WorkItem.objects.create(
            facility=facility,
            created_by=staff_user,
            title="Alter Fokustitel",
            due_date=timezone.localdate() - timedelta(days=1),
        )
        client.force_login(staff_user)
        params = {"type": "events"}
        first = _watch(client, params=params)
        previous = first.json()["validators"]

        setattr(item, field, value)
        item.save(update_fields=[field, "updated_at"])

        response = _watch(client, params=params, etag=first["ETag"], validators=previous)
        assert response.status_code == 200
        assert response.json()["components"] == ["focus_box"]


@pytest.mark.django_db
class TestZeitstromWatchRefreshPartials:
    @pytest.mark.usefixtures("midday_clock")
    def test_normal_time_filter_partial_advertises_its_consistent_feed_and_topology_snapshot(
        self,
        client,
        staff_user,
        facility,
    ):
        selected = TimeFilter.objects.create(
            facility=facility,
            label="Tagdienst",
            start_time="06:00",
            end_time="21:59",
        )
        client.force_login(staff_user)
        params = {
            "date": timezone.localdate().isoformat(),
            "time_filter": "all",
            "type": "events",
            "doc_type": "",
            "view": "",
        }

        page = client.get(reverse("core:zeitstrom"), params)
        assert page.content.decode().count('hx-sync="#feed-list:replace"') == 1  # the shift select
        requested = {**params, "time_filter": str(selected.pk)}

        response = client.get(
            reverse("core:zeitstrom_feed_partial"),
            requested,
            headers=_filter_transition_headers(page),
        )

        assert response.status_code == 200
        assert 'hx-swap-oob="innerHTML"' in response.content.decode()
        validators = json.loads(response["X-Zeitstrom-Validators"])
        assert set(validators) == {"feed", "tally_topology"}
        assert response["ETag"] == validators["feed"]
        assert all(re.fullmatch(r'"[0-9a-f]{64}"', value) for value in validators.values())
        state = resolve_zeitstrom_state(requested, facility)
        assert validators["feed"] == build_zeitstrom_component_validator(
            staff_user,
            facility,
            state,
            "feed",
        )
        assert validators["tally_topology"] == build_zeitstrom_tally_topology_validator(
            staff_user,
            facility,
            state,
            tally_summary=response.context["tally_summary"],
        )

    @pytest.mark.parametrize("position", ["previous", "requested"])
    @pytest.mark.parametrize("change", ["delete", "deactivate"])
    @pytest.mark.usefixtures("midday_clock")
    def test_time_filter_transition_reloads_when_requested_filter_is_no_longer_canonical(
        self,
        client,
        staff_user,
        facility,
        change,
        position,
    ):
        previous = TimeFilter.objects.create(
            facility=facility,
            label="Verschwindender Dienst",
            start_time="00:00",
            end_time="23:59",
        )
        requested = TimeFilter.objects.create(
            facility=facility,
            label="Zieldienst",
            start_time="00:00",
            end_time="23:59",
        )
        client.force_login(staff_user)
        params = {
            "date": timezone.localdate().isoformat(),
            "time_filter": str(previous.pk),
            "type": "events",
            "doc_type": "",
            "view": "",
        }
        page = client.get(reverse("core:zeitstrom"), params)
        headers = _filter_transition_headers(page)
        requested_id = str(requested.pk)
        stale = previous if position == "previous" else requested
        if change == "delete":
            stale.delete()
        else:
            stale.is_active = False
            stale.save(update_fields=["is_active"])

        response = client.get(
            reverse("core:zeitstrom_feed_partial"),
            {**params, "time_filter": requested_id},
            headers=headers,
        )

        assert response.status_code == 409
        assert response.content == b""
        assert "X-Zeitstrom-Validators" not in response

    @pytest.mark.usefixtures("midday_clock")
    @pytest.mark.parametrize("change", ["rename", "add", "eligibility"])
    def test_time_filter_transition_reloads_when_tally_structure_changed_since_page_render(
        self,
        client,
        staff_user,
        doc_type_contact,
        change,
    ):
        doc_type_contact.tally_enabled = True
        doc_type_contact.save(update_fields=["tally_enabled"])
        client.force_login(staff_user)
        params = {
            "date": timezone.localdate().isoformat(),
            "time_filter": "all",
            "type": "events",
            "doc_type": "",
            "view": "",
        }
        page = client.get(reverse("core:zeitstrom"), params)
        headers = _filter_transition_headers(page)
        if change == "rename":
            doc_type_contact.name = "Nach Seitenaufbau umbenannt"
            doc_type_contact.save(update_fields=["name"])
        elif change == "add":
            make_document_type(
                facility=doc_type_contact.facility,
                name="Nach Seitenaufbau ergänzt",
                tally_enabled=True,
            )
        else:
            doc_type_contact.tally_enabled = False
            doc_type_contact.save(update_fields=["tally_enabled"])

        response = client.get(reverse("core:zeitstrom_feed_partial"), params, headers=headers)

        assert response.status_code == 409
        assert response.content == b""
        assert "X-Zeitstrom-Validators" not in response

    @pytest.mark.parametrize(
        ("header", "value"),
        [
            ("X-Zeitstrom-Previous-State", None),
            (
                "X-Zeitstrom-Previous-State",
                json.dumps(
                    {
                        "date": timezone.localdate().isoformat(),
                        "time_filter": "all",
                        "type": "activities",
                        "doc_type": "",
                        "view": "",
                    }
                ),
            ),
            ("X-Zeitstrom-Validators", json.dumps({"tally_topology": '"wrong"'})),
        ],
        # Feste IDs: der Baseline-Fall enthält das Tagesdatum; ohne ``ids`` änderte
        # sich die Node-ID um Mitternacht, und Testauswahlen aus einem früheren
        # Sammellauf (mutmut) fanden den Test nicht mehr (Refs #2174).
        ids=["previous-state-missing", "previous-state-baseline-today", "validators-topology-wrong"],
    )
    def test_time_filter_transition_rejects_missing_or_mismatched_baseline(
        self,
        client,
        staff_user,
        header,
        value,
    ):
        client.force_login(staff_user)
        params = {
            "date": timezone.localdate().isoformat(),
            "time_filter": "all",
            "type": "events",
            "doc_type": "",
            "view": "",
        }
        page = client.get(reverse("core:zeitstrom"), params)
        headers = _filter_transition_headers(page)
        if value is None:
            del headers[header]
        else:
            headers[header] = value

        response = client.get(reverse("core:zeitstrom_feed_partial"), params, headers=headers)

        assert response.status_code == 409
        assert response.content == b""
        assert "X-Zeitstrom-Validators" not in response

    def test_time_filter_snapshot_contract_is_limited_to_scoped_normal_htmx_transitions(
        self,
        client,
        staff_user,
    ):
        client.force_login(staff_user)
        params = {
            "date": timezone.localdate().isoformat(),
            "time_filter": "all",
            "type": "events",
            "doc_type": "",
            "view": "",
        }
        scope = _scope_for_client(client)

        ordinary = client.get(
            reverse("core:zeitstrom_feed_partial"),
            params,
            headers={"HX-Request": "true", "X-Zeitstrom-Page-Scope": scope},
        )
        feed_only = client.get(
            reverse("core:zeitstrom_feed_partial"),
            {**params, "feed_only": "1"},
            headers={
                "HX-Request": "true",
                "X-Zeitstrom-Filter-Transition": "time_filter",
                "X-Zeitstrom-Page-Scope": scope,
            },
        )
        stale_scope = client.get(
            reverse("core:zeitstrom_feed_partial"),
            params,
            headers={
                "HX-Request": "true",
                "X-Zeitstrom-Filter-Transition": "time_filter",
                "X-Zeitstrom-Page-Scope": "0" * 64,
            },
        )

        assert "X-Zeitstrom-Validators" not in ordinary
        assert "X-Zeitstrom-Validators" not in feed_only
        assert stale_scope.status_code == 409
        assert stale_scope.content == b""
        assert stale_scope["Cache-Control"] == "no-store, private"

    @pytest.mark.usefixtures("midday_clock")
    def test_followup_is_bound_to_scope_and_exact_watch_snapshot(
        self,
        client,
        staff_user,
        facility,
        doc_type_contact,
    ):
        client.force_login(staff_user)
        scope = _scope_for_client(client)
        watched = _watch(client, params={"type": "events"}, scope=scope)
        expected = watched.json()["validators"]["feed"]

        changed_event = Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        response = client.get(
            reverse("core:zeitstrom_feed_partial"),
            {"type": "events", "feed_only": "1"},
            headers={
                "X-Zeitstrom-Watch": "1",
                "X-Zeitstrom-Page-Scope": scope,
                "If-Match": expected,
            },
        )

        assert response.status_code == 412
        assert response.content == b""
        assert response["ETag"] != expected

        changed_event.delete()
        returned_to_a = _watch(
            client,
            params={"type": "events"},
            etag=watched["ETag"],
            validators=watched.json()["validators"],
            scope=scope,
        )
        assert returned_to_a.status_code == 304

    def test_watch_followup_rejects_missing_or_stale_page_scope(self, client, staff_user, second_facility):
        client.force_login(staff_user)
        old_scope = _scope_for_client(client)
        missing = client.get(
            reverse("core:zeitstrom_kpi_partial"),
            headers={"X-Zeitstrom-Watch": "1", "If-Match": '"invalid"'},
        )
        assert missing.status_code == 409

        staff_user.facility = second_facility
        staff_user.save(update_fields=["facility"])
        # The move ends the session like a change of the role (Refs #3361).
        signed_out = client.get(
            reverse("core:zeitstrom_kpi_partial"),
            headers={"X-Zeitstrom-Watch": "1", "X-Zeitstrom-Page-Scope": old_scope, "If-Match": '"invalid"'},
        )
        assert signed_out.status_code == 302
        assert signed_out.url.startswith(reverse("login"))
        assert str(second_facility.pk) not in signed_out.url + signed_out.content.decode()
        assert second_facility.name not in signed_out.content.decode()
        client.force_login(staff_user)
        stale = client.get(
            reverse("core:zeitstrom_kpi_partial"),
            headers={
                "X-Zeitstrom-Watch": "1",
                "X-Zeitstrom-Page-Scope": old_scope,
                "If-Match": '"invalid"',
            },
        )
        assert stale.status_code == 409
        assert stale.content == b""

        current_scope = _scope_for_client(client)
        staff_user.role = User.Role.ASSISTANT
        staff_user.save(update_fields=["role"])
        client.force_login(staff_user)
        stale_role = client.get(
            reverse("core:zeitstrom_focus_box_partial"),
            headers={
                "X-Zeitstrom-Watch": "1",
                "X-Zeitstrom-Page-Scope": current_scope,
                "If-Match": '"invalid"',
            },
        )
        assert stale_role.status_code == 409
        assert stale_role.content == b""

    @pytest.mark.usefixtures("midday_clock")
    def test_tally_topology_revision_tracks_visible_name_and_eligibility(
        self,
        client,
        staff_user,
        doc_type_contact,
    ):
        client.force_login(staff_user)
        first = _watch(client)
        previous = first.json()["validators"]

        doc_type_contact.name = "Umbenannte Strichliste"
        doc_type_contact.save(update_fields=["name"])
        renamed = _watch(client, validators=previous)
        assert renamed.json()["components"] == ["tally_topology"]

        previous.update(renamed.json()["validators"])
        doc_type_contact.tally_enabled = False
        doc_type_contact.save(update_fields=["tally_enabled"])
        removed = _watch(client, validators=previous)
        assert "tally_topology" in removed.json()["components"]

        previous.update(removed.json()["validators"])
        make_document_type(
            facility=doc_type_contact.facility,
            name="Neue Strichliste",
            tally_enabled=True,
        )
        added = _watch(client, validators=previous)
        assert "tally_topology" in added.json()["components"]

    def test_tally_topology_changes_at_shift_boundary(self, staff_user, facility):
        early = TimeFilter.objects.create(
            facility=facility,
            label="Früh",
            start_time="06:00",
            end_time="13:59",
        )
        late = TimeFilter.objects.create(
            facility=facility,
            label="Spät",
            start_time="14:00",
            end_time="21:59",
        )
        day = timezone.localdate()
        early_now = timezone.make_aware(datetime.combine(day, datetime.min.time()).replace(hour=10))
        late_now = early_now.replace(hour=16)
        early_state = resolve_zeitstrom_state({}, facility, today=day, now=early_now)
        late_state = resolve_zeitstrom_state({}, facility, today=day, now=late_now)

        assert early_state.live_context.time_filter == early
        assert late_state.live_context.time_filter == late
        assert build_zeitstrom_tally_topology_validator(
            staff_user,
            facility,
            early_state,
        ) != build_zeitstrom_tally_topology_validator(
            staff_user,
            facility,
            late_state,
        )

    def test_page_exposes_initial_tally_topology_validator(self, client, staff_user):
        client.force_login(staff_user)
        response = client.get(reverse("core:zeitstrom"))
        match = re.search(r'data-tally-topology="([^"]+)"', response.content.decode())
        assert match is not None
        assert match.group(1).startswith("&quot;")

    @pytest.mark.usefixtures("midday_clock")
    def test_tally_counts_partial_contains_only_authoritative_count_spans(
        self, client, staff_user, facility, doc_type_contact
    ):
        Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            is_anonymous=True,
            data_json={},
            created_by=staff_user,
        )
        client.force_login(staff_user)
        scope = _scope_for_client(client)
        validator = _watch(client, scope=scope).json()["validators"]["tally_counts"]

        response = client.get(
            reverse("core:zeitstrom_tally_counts_partial"),
            headers={
                "X-Zeitstrom-Watch": "1",
                "X-Zeitstrom-Page-Scope": scope,
                "If-Match": validator,
            },
        )

        assert response.status_code == 200
        content = response.content.decode()
        assert f'id="tally-count-{doc_type_contact.pk}"' in content
        assert 'data-confirmed-count="1"' in content
        assert "1 Kontakt für Kontakt" in content
        assert "tally-row-" not in content
        assert "<form" not in content
        assert "hx-post" not in content
        assert "tally-panel" not in content

    def test_historical_tally_counts_partial_is_empty(self, client, staff_user):
        client.force_login(staff_user)
        yesterday = timezone.localdate() - timedelta(days=1)

        response = client.get(
            reverse("core:zeitstrom_tally_counts_partial"),
            {"date": yesterday.isoformat(), "time_filter": "all"},
        )

        assert response.status_code == 204
        assert response.content == b""

    def test_watch_feed_refresh_never_contains_tally_oob(self, client, staff_user):
        client.force_login(staff_user)
        params = {
            "date": timezone.localdate().isoformat(),
            "time_filter": "all",
            "type": "events",
            "doc_type": "",
            "view": "",
            "feed_only": "1",
        }
        scope = _scope_for_client(client)
        validator = _watch(client, params=params, scope=scope).json()["validators"]["feed"]

        response = client.get(
            reverse("core:zeitstrom_feed_partial"),
            params,
            headers={
                "X-Zeitstrom-Watch": "1",
                "X-Zeitstrom-Page-Scope": scope,
                "If-Match": validator,
            },
        )

        assert response.status_code == 200
        assert 'hx-swap-oob="innerHTML"' not in response.content.decode()

    @pytest.mark.usefixtures("midday_clock")
    @pytest.mark.parametrize(
        ("url_name", "wrapper_id"),
        [
            ("zeitstrom_kpi_partial", "zeitstrom-kpi-slot"),
            ("zeitstrom_focus_box_partial", "zeitstrom-focus-box-slot"),
        ],
    )
    def test_chrome_partials_return_stable_wrappers(self, client, staff_user, url_name, wrapper_id):
        client.force_login(staff_user)
        scope = _scope_for_client(client)
        component = {
            "zeitstrom_kpi_partial": "kpi",
            "zeitstrom_focus_box_partial": "focus_box",
        }[url_name]
        validator = _watch(client, scope=scope).json()["validators"][component]

        response = client.get(
            reverse(f"core:{url_name}"),
            headers={
                "X-Zeitstrom-Watch": "1",
                "X-Zeitstrom-Page-Scope": scope,
                "If-Match": validator,
            },
        )

        assert response.status_code == 200
        assert response["ETag"] == validator
        assert f'id="{wrapper_id}"' in response.content.decode()

    @pytest.mark.parametrize("url_name", ["zeitstrom", "handover"])
    @pytest.mark.parametrize(
        ("language", "text", "button"),
        [
            ("de", "Diese Seite ist nicht mehr aktuell", "Neu laden"),
            ("en", "This page is no longer up to date", "Reload"),
        ],
    )
    def test_page_brings_the_notice_for_a_waiting_reload(self, client, staff_user, url_name, language, text, button):
        """Hidden in a template until zeitstrom-live-watch.js shows it below the header."""
        staff_user.preferred_language = language
        staff_user.save()
        client.force_login(staff_user)

        content = client.get(reverse(f"core:{url_name}"), headers={"Accept-Language": language}).content.decode()

        [notice] = re.findall(r'<template id="timeline-reload-notice">(.*?)</template>', content, re.S)
        assert text in notice
        assert re.search(rf'<button type="button" data-timeline-reload [^>]*>{button}</button>', notice)
        assert 'id="zeitstrom-head"' in content

    def test_page_exposes_watch_contract_and_stable_slots(self, client, staff_user):
        client.force_login(staff_user)
        response = client.get(reverse("core:zeitstrom"))
        content = response.content.decode()

        assert f'data-watch-url="{reverse("core:zeitstrom_watch")}"' in content
        assert 'id="zeitstrom-bans-slot"' in content
        # Refs #1917: Hausverbote sind nicht mehr an den Seiten-Reload
        # gebunden — der Watcher kennt jetzt eine eigene Banner-URL.
        assert f'data-bans-url="{reverse("core:zeitstrom_bans_partial")}"' in content
        assert f'data-handover-note-url="{reverse("core:handover_note")}"' in content
        assert 'id="zeitstrom-kpi-slot"' in content
        assert 'id="zeitstrom-focus-box-slot"' in content
        assert content.index("zeitstrom-filter-state.js") < content.index("zeitstrom-live-watch.js")
        assert content.index("zeitstrom-live-watch.js") < content.index("offline-tally.js")
