"""Role-specific entry points under ``/start/``."""

from __future__ import annotations

from datetime import datetime, time, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, DocumentType, Event, PersonalDashboardLayout, QuickTemplate, WorkItem
from tests._tally_helpers import post_tally


@pytest.mark.django_db
class TestRoleDashboardView:
    def _login(self, client, user):
        client.force_login(user)

    @pytest.mark.parametrize("role", ["staff_user", "assistant_user", "admin_user"])
    def test_operational_roles_can_open_the_separate_dashboard(self, client, request, role):
        self._login(client, request.getfixturevalue(role))
        response = client.get(reverse("core:dashboard"))

        assert response.status_code == 200
        for testid in (
            "operational-dashboard",
            "dashboard-new",
            "zeitstrom-kpi-slot",
            "dashboard-feed",
            "dashboard-handover",
            "dashboard-tasks",
        ):
            assert f'data-testid="{testid}"'.encode() in response.content
        assert b'data-testid="dashboard-create-event"' in response.content
        for action in (b'data-testid="dashboard-create-client"', b'data-testid="dashboard-create-workitem"'):
            assert (action in response.content) is (role != "assistant_user")

        zeitstrom = client.get(reverse("core:zeitstrom"))
        assert zeitstrom.status_code == 200
        assert b'data-testid="zeitstrom-head"' in zeitstrom.content
        assert b'data-testid="operational-dashboard"' not in zeitstrom.content

    def test_facilityless_users_cannot_open_operational_data(self, client, facility_less_admin):
        self._login(client, facility_less_admin)
        assert client.get(reverse("core:dashboard")).status_code == 403

    def test_quick_templates_list_contains_only_usable_local_contacts(
        self, client, assistant_user, facility, other_facility
    ):
        contact_type = DocumentType.objects.create(facility=facility, name="Kontakt Typ")
        template = QuickTemplate.objects.create(facility=facility, document_type=contact_type, name="Telefonat")
        for name, owner, type_fields, active in (
            ("Vertrauliche Vorlage", facility, {"sensitivity": DocumentType.Sensitivity.HIGH}, True),
            ("Deaktivierter Typ Vorlage", facility, {"is_active": False}, True),
            ("Inaktive Vorlage", facility, {}, False),
            ("Fremde Vorlage", other_facility, {}, True),
        ):
            kind = DocumentType.objects.create(facility=owner, name=f"{name} Typ", **type_fields)
            QuickTemplate.objects.create(facility=owner, document_type=kind, name=name, is_active=active)

        self._login(client, assistant_user)
        response = client.get(reverse("core:dashboard"))
        body = response.content.decode()
        template_url = f"{reverse('core:event_create')}?template={template.pk}"

        assert 'data-testid="dashboard-quick-templates"' in body
        assert f'href="{template_url}"' in body
        assert "Telefonat" in body
        assert all(
            name not in body
            for name in ("Vertrauliche Vorlage", "Deaktivierter Typ Vorlage", "Inaktive Vorlage", "Fremde Vorlage")
        )
        assert client.get(template_url).context["applied_template"] == template

        contact_type.is_active = False
        contact_type.save(update_fields=["is_active"])
        assert client.get(template_url).context["applied_template"] is None

    def test_existing_personal_layout_can_enable_the_new_quick_templates_widget(self, client, admin_user, facility):
        PersonalDashboardLayout.objects.create(owner=admin_user, facility=facility, widgets=["tally"])
        self._login(client, admin_user)

        body = client.get(reverse("core:dashboard")).content
        assert b'data-testid="dashboard-quick-templates"' not in body
        editor = client.get(reverse("core:dashboard_layout"))
        row = next(row for row in editor.context["rows"] if row["key"] == "quick_templates")
        assert not row["visible"]

    @pytest.mark.parametrize("who", ("admin_user", "lead_user"))
    def test_template_widgets_can_be_selected_independently(self, client, request, facility, who):
        records = (
            ("quick_templates", DocumentType.EntityType.EVENT, "Telefonat erfassen", "event_create"),
            ("quick_templates_cases", DocumentType.EntityType.CASE, "Beratungsfall anlegen", "case_create"),
            ("quick_templates_articles", DocumentType.EntityType.KNOWLEDGE, "Checkliste schreiben", "knowledge_create"),
        )
        links = {}
        for widget, entity_type, name, route in records:
            kind = DocumentType.objects.create(facility=facility, entity_type=entity_type, name=name)
            template = QuickTemplate.objects.create(facility=facility, document_type=kind, name=name)
            links[widget] = f"{reverse(f'core:{route}')}?template={template.pk}".encode()

        self._login(client, request.getfixturevalue(who))
        editor_url = reverse("core:dashboard_layout")
        start_url = reverse("core:dashboard")
        editor = client.get(editor_url)
        rows = {row["key"]: row["visible"] for row in editor.context["rows"]}
        assert rows["quick_templates"] is (who == "admin_user")
        assert rows["quick_templates_cases"] is rows["quick_templates_articles"] is False

        for visible in (["quick_templates", "quick_templates_cases"], ["quick_templates_articles"]):
            response = client.post(
                editor_url,
                {
                    "order": list(rows),
                    "visible": visible,
                    "revision": editor.context["layout_revision"],
                    "operation": "save",
                },
            )
            assert response.status_code == 302
            body = client.get(start_url).content
            assert {widget for widget, link in links.items() if link in body} == set(visible)
            editor = client.get(editor_url)

    @pytest.mark.parametrize(
        "who, expected",
        (
            ("assistant_user", {"quick_templates"}),
            (
                "staff_user",
                {
                    "quick_templates",
                    "quick_templates_clients",
                    "quick_templates_cases",
                    "quick_templates_episodes",
                    "quick_templates_tasks",
                },
            ),
            ("super_admin_user", set()),
        ),
    )
    def test_template_widgets_follow_form_permissions(self, client, request, who, expected):
        self._login(client, request.getfixturevalue(who))
        editor = client.get(reverse("core:dashboard_layout"))
        keys = {row["key"] for row in editor.context["rows"] if row["key"].startswith("quick_templates")}
        assert keys == expected
        if who == "assistant_user":
            assert (
                client.post(
                    reverse("core:dashboard_layout"),
                    {
                        "order": [row["key"] for row in editor.context["rows"]],
                        "visible": ["quick_templates_cases"],
                        "revision": editor.context["layout_revision"],
                        "operation": "save",
                    },
                ).status_code
                == 400
            )

    def test_feed_preview_limits_visible_entries_and_reuses_the_contact_count(
        self, client, assistant_user, facility, other_facility, doc_type_contact, monkeypatch
    ):
        now = datetime.combine(timezone.localdate(), time(13), tzinfo=timezone.get_current_timezone())
        monkeypatch.setattr(timezone, "now", lambda: now)
        local_events = [
            Event.objects.create(
                facility=facility,
                document_type=doc_type_contact,
                occurred_at=now - timedelta(minutes=index + 1),
                is_anonymous=True,
                created_by=assistant_user,
            )
            for index in range(6)
        ]
        restricted = DocumentType.objects.create(
            facility=facility, name="Vertraulicher Typ", sensitivity=DocumentType.Sensitivity.HIGH
        )
        foreign = DocumentType.objects.create(facility=other_facility, name="Typ der fremden Einrichtung")
        for kind in (restricted, foreign):
            Event.objects.create(facility=kind.facility, document_type=kind, occurred_at=now, is_anonymous=True)
        self._login(client, assistant_user)

        url = reverse("core:dashboard")
        response = client.get(url)
        partial = client.get(url, {"partial": "feed"}, headers={"HX-Request": "true"})
        for page in (response, partial):
            assert page.status_code == 200
            assert page.context["kpis"]["contacts_count"] == 6
            preview_ids = [item["object"].pk for item in page.context["feed_items"]]
            assert preview_ids == [event.pk for event in local_events[:5]]
            assert b"Vertraulicher Typ" not in page.content
            assert b"Typ der fremden Einrichtung" not in page.content
        assert b'data-testid="operational-dashboard"' not in partial.content

    def test_tally_submission_returns_to_start_and_keeps_the_counts_separate(self, client, staff_user, sample_event):
        self._login(client, staff_user)
        url = reverse("core:dashboard")
        dashboard = client.get(url)
        state = dashboard.context
        tally = state["tally_summary"]
        kind = sample_event.document_type
        row = next(row for row in tally["rows"] if row["document_type"] == kind)
        assert f'data-testid="tally-increment-{kind.pk}"'.encode() in dashboard.content
        assert state["tally_next"] == url
        assert state["kpis"]["contacts_count"] == 1
        assert state["kpis"]["tally_total"] == 0

        response = post_tally(
            client,
            {
                **state["tally_filter_state"],
                "document_type": str(kind.pk),
                "next": state["tally_next"],
                "tally_window_start": tally["window_start"].isoformat(),
                "tally_window_end": tally["window_end"].isoformat(),
            },
            idempotency_key=row["idempotency_key"],
        )

        assert response.status_code == 302
        assert response.url == url
        kpis = client.get(response.url).context["kpis"]
        assert kpis["contacts_count"] == kpis["tally_total"] == 1

    def test_personalized_start_page_orders_widgets_and_feed_refresh_honors_visibility(
        self, client, staff_user, facility
    ):
        PersonalDashboardLayout.objects.create(owner=staff_user, facility=facility, widgets=["tally", "metrics"])
        self._login(client, staff_user)
        url = reverse("core:dashboard")
        body = client.get(url).content
        assert body.index(b'data-dashboard-widget="tally"') < body.index(b'data-dashboard-widget="metrics"')
        assert b'data-testid="dashboard-feed"' not in body
        assert b'data-testid="dashboard-edit-layout"' in body

        partial = client.get(url, {"partial": "feed"}, headers={"HX-Request": "true"})
        assert b'data-testid="zeitstrom-kpi-slot"' in partial.content
        assert b"feed-rows" not in partial.content

    def test_reminders_show_own_open_items_through_the_rolling_week(self, client, staff_user, assistant_user, facility):
        today = timezone.localdate()
        pending, ignored = [], []
        for days, assignee, status, expected in (
            (-1, staff_user, WorkItem.Status.OPEN, True),
            (6, staff_user, WorkItem.Status.IN_PROGRESS, True),
            (7, staff_user, WorkItem.Status.OPEN, False),
            (0, assistant_user, WorkItem.Status.OPEN, False),
            (0, staff_user, WorkItem.Status.DONE, False),
        ):
            task = WorkItem.objects.create(
                facility=facility,
                assigned_to=assignee,
                status=status,
                title="Wiedervorlage",
                remind_at=today + timedelta(days=days),
            )
            (pending if expected else ignored).append(reverse("core:workitem_detail", args=[task.pk]))
        PersonalDashboardLayout.objects.create(owner=staff_user, facility=facility, widgets=["my_reminders"])

        self._login(client, staff_user)
        body = client.get(reverse("core:dashboard")).content.decode()

        assert 'data-testid="dashboard-my-reminders"' in body
        assert body.index(pending[0]) < body.index(pending[1])
        assert all(item not in body for item in ignored)

    def test_critical_events_link_only_recent_visible_operational_records(self, client, assistant_user, facility):
        now = timezone.now()
        crisis = DocumentType.objects.create(
            facility=facility, name="Krise", system_type=DocumentType.SystemType.CRISIS
        )
        restricted = DocumentType.objects.create(
            facility=facility,
            name="Vertrauliche Krise",
            system_type=DocumentType.SystemType.CRISIS,
            sensitivity=DocumentType.Sensitivity.HIGH,
        )
        ordinary = DocumentType.objects.create(facility=facility, name="Regulärer Kontakt")
        events = [
            Event.objects.create(facility=facility, document_type=kind, occurred_at=instant, is_anonymous=True)
            for kind, instant in (
                (crisis, now),
                (crisis, now - timedelta(hours=25)),
                (restricted, now),
                (ordinary, now),
            )
        ]
        PersonalDashboardLayout.objects.create(owner=assistant_user, facility=facility, widgets=["critical_events"])

        self._login(client, assistant_user)
        body = client.get(reverse("core:dashboard")).content.decode()

        assert 'data-testid="dashboard-critical-events"' in body
        assert reverse("core:event_detail", args=[events[0].pk]) in body
        assert all(reverse("core:event_detail", args=[event.pk]) not in body for event in events[1:])
        assert "Vertrauliche Krise" not in body

    def test_my_tasks_shows_only_open_own_tasks_in_its_preview(self, client, staff_user, assistant_user, facility):
        WorkItem.objects.create(facility=facility, assigned_to=staff_user, title="Meine offene Aufgabe")
        WorkItem.objects.create(facility=facility, assigned_to=assistant_user, title="Andere offene Aufgabe")
        WorkItem.objects.create(
            facility=facility, assigned_to=staff_user, title="Erledigte Aufgabe", status=WorkItem.Status.DONE
        )
        PersonalDashboardLayout.objects.create(owner=staff_user, facility=facility, widgets=["my_tasks"])
        self._login(client, staff_user)
        body = client.get(reverse("core:dashboard")).content
        assert b"Meine offene Aufgabe" in body
        assert b"Andere offene Aufgabe" not in body
        assert b"Erledigte Aufgabe" not in body

    def test_lead_sees_lead_template(self, client, lead_user):
        self._login(client, lead_user)
        response = client.get(reverse("core:dashboard"))
        assert response.status_code == 200
        assert b"lead-dashboard-cards" in response.content
        # "Löschanträge" UTF-8-kodiert
        assert "Löschanträge".encode() in response.content

    def test_lead_sees_the_storage_row(self, client, lead_user):
        """Refs #2129: der Speicherstand steht als eigene Zeile unter dem
        Karten-Raster (nicht als vierte Rasterkarte, siehe #1759)."""
        self._login(client, lead_user)
        content = client.get(reverse("core:dashboard")).content.decode()
        assert 'data-testid="lead-dashboard-storage"' in content
        assert "Speicher" in content

    def test_lead_storage_warning_is_rendered_as_text_not_only_colour(
        self, client, lead_user, facility, doc_type_contact
    ):
        """Refs #2129 (R-L7a-3): Ab 90 % Belegung muss die Leitung einen
        lesbaren Satz sehen — eine allein farblich codierte Warnung waere
        weder WCAG-konform (1.4.1) noch handlungsleitend."""
        import uuid

        from core.models import Client as ClientModel
        from core.models import FieldTemplate, Settings
        from core.models.attachment import Attachment
        from core.services.file_vault.encryption import encrypt_field

        Settings.objects.update_or_create(facility=facility, defaults={"max_storage_mb": 10})
        person = ClientModel.objects.create(facility=facility, pseudonym="SPEICHER-01")
        vorlage = FieldTemplate.objects.create(facility=facility, name="Scan", field_type=FieldTemplate.FieldType.FILE)
        Attachment.objects.create(
            facility=facility,
            client=person,
            field_template=vorlage,
            storage_filename=f"{uuid.uuid4()}.enc",
            original_filename_encrypted=encrypt_field("bestand.pdf"),
            file_size=9 * 1024 * 1024,
            mime_type="application/pdf",
            is_current=True,
            entry_id=uuid.uuid4(),
        )

        self._login(client, lead_user)
        content = client.get(reverse("core:dashboard")).content.decode()

        assert 'data-testid="lead-storage-warning"' in content
        assert "Speicherkontingent zu 90" in content

    def test_facility_admin_can_open_verwaltung_from_the_dashboard(self, client, admin_user):
        self._login(client, admin_user)
        dashboard = client.get(reverse("core:dashboard")).content
        assert b'data-testid="nav-verwaltung"' in dashboard
        content = client.get(reverse("core:verwaltung_uebersicht")).content
        assert b'data-testid="card-users-without-mfa"' in content
        assert b'data-testid="card-settings-warnings"' in content

    def test_super_admin_redirected_to_system(self, client, super_admin_user):
        """F5: der Systembereich IST der Einstieg dieser Rolle."""
        self._login(client, super_admin_user)
        response = client.get(reverse("core:dashboard"))
        assert response.status_code == 302
        assert response.url == reverse("core:system_dashboard")

    def test_unauthenticated_redirects_to_login(self, client):
        response = client.get(reverse("core:dashboard"))
        # Mixin sollte 302 zur Login-Page liefern
        assert response.status_code in (302, 403)


@pytest.mark.django_db
class TestSuperAdminDashboardAuditLinks:
    """Refs #1048: super_admin hat ``facility=None`` — ``core:audit_log``
    (``/audit/``) ist ueber ``FacilityAdminRequiredMixin`` gescopt und
    liefert fuer super_admin 403. Die Audit-Karten muessen deshalb auf die
    installationsweite View ``core:system_audit_list`` (``/system/audit/``)
    zeigen — die Zaehler im Kontext sind bereits installationsweit.

    Refs #1813: die Karten stehen seit dem Wegfall der System-Arbeitszentrale
    auf ``/system/`` (dorthin leitet ``/start/`` jetzt weiter). Die Aussage
    ist unveraendert, nur ihr Ort hat gewechselt.
    """

    def test_audit_cards_link_to_system_audit(self, client, super_admin_user):
        client.force_login(super_admin_user)
        response = client.get(reverse("core:system_dashboard"))
        assert response.status_code == 200
        content = response.content.decode()
        assert 'data-testid="card-audit-events"' in content
        assert 'data-testid="card-critical-events"' in content
        assert reverse("core:system_audit_list") in content
        # Exakter href-Match: "/audit/" ist Substring von "/system/audit/".
        assert f'href="{reverse("core:audit_log")}"' not in content

    def test_critical_audit_tile_links_to_record_and_filtered_overview(self, client, super_admin_user):
        entry = AuditLog.objects.create(action=AuditLog.Action.SECURITY_VIOLATION)
        client.force_login(super_admin_user)
        response = client.get(reverse("core:system_dashboard"))
        body = response.content.decode()

        assert 'data-testid="dashboard-critical-events"' in body
        assert reverse("core:system_audit_detail", args=[entry.pk]) in body
        assert f"{reverse('core:system_audit_list')}?critical=system&amp;hours=24" in body

    def test_audit_card_target_returns_200_for_super_admin(self, client, super_admin_user):
        client.force_login(super_admin_user)
        response = client.get(reverse("core:system_audit_list"))
        assert response.status_code == 200

    def test_users_card_shows_active_count(self, client, super_admin_user, staff_user):
        """Verify-Befund #1813: Die alte System-Arbeitszentrale trug die Karte
        „Benutzer aktiv (über alle Mandanten)" — beim Umzug nach ``/system/``
        darf die Aktiv-Zahl nicht verloren gehen. ``total_users`` zählt alle
        Konten inkl. deaktivierter; die Karte weist beide Werte aus."""
        staff_user.is_active = False
        staff_user.save(update_fields=["is_active"])
        client.force_login(super_admin_user)
        content = client.get(reverse("core:system_dashboard")).content.decode()
        assert 'data-testid="card-users-active"' in content
        from core.models import User

        active = User.objects.filter(is_active=True).count()
        total = User.objects.count()
        assert total == active + 1
        assert f"davon {active} aktiv" in content
