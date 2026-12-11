"""Einstellungen-Reiter im Verwaltungs-Hub (Refs #1885)."""

from __future__ import annotations

from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

import pytest
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.urls import reverse
from django.utils import translation

from core.forms import CaseForm, ClientForm, EpisodeForm
from core.forms.facility_settings import FacilitySettingsForm
from core.forms.workitems import WorkItemForm
from core.models import AuditLog, DocumentType, DocumentTypeField, Settings
from core.modules import MODULES
from core.services.system import update_settings
from core.services.system.settings import get_default_document_type

DEFAULT_TYPE_FIELDS = {
    "event": "default_document_type",
    "client": "default_client_document_type",
    "case": "default_case_document_type",
    "episode": "default_episode_document_type",
    "workitem": "default_workitem_document_type",
    "knowledge": "default_knowledge_document_type",
}

EDITABLE_FIELDS = {
    "facility_full_name",
    "feature_clients",
    "feature_cases",
    "feature_episodes",
    "feature_goals",
    "feature_time_budget",
    "feature_file_vault",
    "feature_handover",
    "feature_workitems",
    "default_document_type",
    "default_client_document_type",
    "default_case_document_type",
    "default_episode_document_type",
    "default_workitem_document_type",
    "default_knowledge_document_type",
    "session_timeout_minutes",
    "session_absolute_hours",
    "retention_anonymous_days",
    "retention_identified_days",
    "retention_qualified_days",
    "retention_activities_days",
    "retention_urgency_red_days",
    "retention_urgency_yellow_days",
    # Refs #2042: die Frist der manuellen Schichtnotiz gehoert in dieselbe
    # Formular-Gruppe "Datenschutz und Fristen"; der Drift-Guard unten
    # erzwingt ihre Aufnahme ins Formular.
    "retention_handover_notes_days",
    "retention_personal_notes_days",
    "client_trash_days",
    "knowledge_deletion_requires_approval",
    "knowledge_trash_days",
    "legal_hold_article_enabled",
    "legal_hold_client_enabled",
    "legal_hold_case_enabled",
    "legal_hold_event_enabled",
    "legal_hold_activity_enabled",
    "auditlog_retention_months",
    "deletion_request_retention_days",
    # ADR-050 D3/D8 (Refs #2065): beide Historien-Fristen sind Betreiber-Regler,
    # der Drift-Guard unten erzwingt ihre Aufnahme ins Formular.
    "eventhistory_detail_months",
    "eventhistory_chronicle_months",
    "allowed_file_types",
    "max_file_size_mb",
    # Refs #2129: das Speicherkontingent je Einrichtung gehoert in dieselbe
    # Formular-Gruppe "Dateien"; der Drift-Guard unten erzwingt seine Aufnahme.
    "max_storage_mb",
    "mfa_enforced_facility_wide",
    "retention_auto_approve_after_defer",
    "retention_max_defer_count",
    "retention_rejected_retry_days",
    "retention_open_case_inactive_days",
    "retention_use_k_anonymization",
    "k_anonymity_threshold",
    "search_trigram_threshold",
    # Refs #2136, #3098: shoulder-surfing protection. These are operator settings
    # and must be in the form; the drift guard below enforces that.
    "shoulder_surfing_protection_enabled",
    "quick_exit_url",
    "privacy_screen_on_blur",
}


def _post_data(settings_obj: Settings) -> dict[str, str]:
    data: dict[str, str] = {"expected_updated_at": settings_obj.updated_at.isoformat()}
    for name in FacilitySettingsForm.Meta.fields:
        value = getattr(settings_obj, name)
        if isinstance(value, bool):
            if value:
                data[name] = "on"
        elif isinstance(value, DocumentType):
            data[name] = str(value.pk)
        elif value is None:
            # Refs #2129: ``max_storage_mb`` ist das erste NULLbare Feld des
            # Formulars — ``str(None)`` haette "None" gepostet und das Formular
            # ungueltig gemacht. Leer heisst hier "kein eigenes Kontingent".
            data[name] = ""
        else:
            data[name] = str(value)
    return data


@pytest.mark.django_db
class TestFacilitySettingsForm:
    @pytest.mark.parametrize(("red", "yellow", "field"), [(0, 30, "red"), (7, 0, "yellow"), (15, 15, "yellow")])
    def test_rejects_invalid_retention_warning_thresholds(self, facility, settings_obj, red, yellow, field):
        data = _post_data(settings_obj) | {"retention_urgency_red_days": red, "retention_urgency_yellow_days": yellow}
        form = FacilitySettingsForm(data, instance=settings_obj, facility=facility)

        assert not form.is_valid()
        assert f"retention_urgency_{field}_days" in form.errors

    def test_retention_warning_threshold_order_is_enforced_by_database(self, settings_obj):
        with pytest.raises(IntegrityError, match="settings_retention_urgency_order"), transaction.atomic():
            Settings.objects.filter(pk=settings_obj.pk).update(retention_urgency_red_days=30)

    def test_exposes_every_editable_settings_field(self, facility, settings_obj):
        form = FacilitySettingsForm(instance=settings_obj, facility=facility)
        editable_model_fields = {
            field.name
            for field in Settings._meta.fields
            if field.editable and field.name not in {"facility", "updated_at"}
        }

        assert set(form.fields) == EDITABLE_FIELDS
        assert editable_model_fields == EDITABLE_FIELDS

    def test_auto_approve_help_matches_reached_defer_limit(self, facility, settings_obj):
        from core.admin.system import SettingsAdmin
        from core.admin_site import anlaufstelle_admin_site

        form = FacilitySettingsForm(instance=settings_obj, facility=facility)
        model_admin = SettingsAdmin(Settings, anlaufstelle_admin_site)
        admin_field = model_admin.formfield_for_dbfield(
            Settings._meta.get_field("retention_auto_approve_after_defer"), request=None
        )

        for help_text in (form.fields["retention_auto_approve_after_defer"].help_text, admin_field.help_text):
            assert "nach Erreichen der maximalen" in str(help_text)
            assert "Ablauf der Wiedervorlage" in str(help_text)

    def test_default_document_type_choices_are_facility_scoped(
        self, facility, second_facility, settings_obj, doc_type_contact
    ):
        foreign = DocumentType.objects.create(facility=second_facility, name="Fremder Typ")

        form = FacilitySettingsForm(instance=settings_obj, facility=facility)

        choices = set(form.fields["default_document_type"].queryset.values_list("pk", flat=True))
        assert doc_type_contact.pk in choices
        assert foreign.pk not in choices

    @pytest.mark.parametrize(
        ("entity_type", "field_name", "form_class"),
        [
            ("client", "default_client_document_type", ClientForm),
            ("case", "default_case_document_type", CaseForm),
            ("episode", "default_episode_document_type", EpisodeForm),
            ("workitem", "default_workitem_document_type", WorkItemForm),
        ],
    )
    def test_restricted_default_is_ignored(
        self, facility, staff_user, settings_obj, entity_type, field_name, form_class
    ):
        restricted = DocumentType.objects.create(
            facility=facility,
            name="Geschützter Typ",
            entity_type=entity_type,
            sensitivity=DocumentType.Sensitivity.HIGH,
        )
        for name in ("Erster erlaubter Typ", "Zweiter erlaubter Typ"):
            DocumentType.objects.create(facility=facility, name=name, entity_type=entity_type)
        setattr(settings_obj, field_name, restricted)
        settings_obj.save(update_fields=[field_name])

        form = form_class(facility=facility, user=staff_user)

        assert form["document_type"].value() is None

    @pytest.mark.parametrize(
        ("entity_type", "form_class"),
        [("client", ClientForm), ("case", CaseForm), ("episode", EpisodeForm), ("workitem", WorkItemForm)],
    )
    def test_bound_form_without_type_key_gets_no_default(
        self, facility, staff_user, settings_obj, entity_type, form_class
    ):
        """Guards ``not form.is_bound``: a queued offline payload omits the key."""
        chosen = DocumentType.objects.create(facility=facility, name="Vorauswahl", entity_type=entity_type)
        DocumentType.objects.create(facility=facility, name="Alternative", entity_type=entity_type)
        field_name = DEFAULT_TYPE_FIELDS[entity_type]
        setattr(settings_obj, field_name, chosen)
        settings_obj.save(update_fields=[field_name])

        bound = form_class({"title": "Ohne Typ"}, facility=facility, user=staff_user)

        assert bound.initial.get("document_type") is None
        assert "document_type" not in bound.changed_data

    @pytest.mark.parametrize(
        ("entity_type", "form_class", "record_fixture"),
        [
            ("client", ClientForm, "client_identified"),
            ("case", CaseForm, "case_open"),
            ("episode", EpisodeForm, "episode"),
            ("workitem", WorkItemForm, "sample_workitem"),
        ],
    )
    def test_edit_form_of_record_without_type_gets_no_default(
        self, request, facility, staff_user, settings_obj, entity_type, form_class, record_fixture
    ):
        """Guards ``"document_type" not in form.initial`` for edit forms: the instance's empty type stays."""
        record = request.getfixturevalue(record_fixture)
        assert record.document_type_id is None
        chosen = DocumentType.objects.create(facility=facility, name="Vorauswahl", entity_type=entity_type)
        DocumentType.objects.create(facility=facility, name="Alternative", entity_type=entity_type)
        field_name = DEFAULT_TYPE_FIELDS[entity_type]
        setattr(settings_obj, field_name, chosen)
        settings_obj.save(update_fields=[field_name])

        form = form_class(instance=record, facility=facility, user=staff_user)

        assert form["document_type"].value() is None

    def test_caller_initial_type_wins_over_the_default(self, facility, staff_user, settings_obj):
        """Guards ``"document_type" not in form.initial``: a preselected type is kept."""
        chosen = DocumentType.objects.create(facility=facility, name="Vorauswahl", entity_type="client")
        requested = DocumentType.objects.create(facility=facility, name="Angefragt", entity_type="client")
        settings_obj.default_client_document_type = chosen
        settings_obj.save(update_fields=["default_client_document_type"])

        form = ClientForm(initial={"document_type": requested.pk}, facility=facility, user=staff_user)

        assert form["document_type"].value() == requested.pk

    def test_carrier_without_standard_is_ignored(self, facility, settings_obj):
        assert get_default_document_type(facility, "unknown") is None

    def test_prefill_only_applies_to_unbound_new_records(self, facility, settings_obj, staff_user, client_identified):
        configured = DocumentType.objects.create(facility=facility, name="Vorauswahl", entity_type="client")
        other = DocumentType.objects.create(facility=facility, name="Alternative", entity_type="client")
        settings_obj.default_client_document_type = configured
        settings_obj.save(update_fields=["default_client_document_type"])
        client_identified.document_type = other
        client_identified.save()

        assert ClientForm(facility=facility, user=staff_user)["document_type"].value() == configured.pk
        assert ClientForm(data={}, facility=facility, user=staff_user)["document_type"].value() is None
        edit_form = ClientForm(instance=client_identified, facility=facility, user=staff_user)
        assert edit_form["document_type"].value() == other.pk


@pytest.mark.django_db
class TestFacilitySettingsView:
    def test_retention_warning_thresholds_are_saved_and_audited(self, client, admin_user, settings_obj):
        client.force_login(admin_user)
        data = _post_data(settings_obj) | {"retention_urgency_red_days": 10, "retention_urgency_yellow_days": 40}

        assert client.post(reverse("core:facility_settings"), data).status_code == 302
        settings_obj.refresh_from_db()
        assert (settings_obj.retention_urgency_red_days, settings_obj.retention_urgency_yellow_days) == (10, 40)
        entry = AuditLog.objects.get(action=AuditLog.Action.SETTINGS_CHANGE)
        assert entry.detail["changes"] == {
            "retention_urgency_red_days": {"old": 7, "new": 10},
            "retention_urgency_yellow_days": {"old": 30, "new": 40},
        }

    def test_admin_sees_grouped_accessible_form(self, client, admin_user, settings_obj):
        client.force_login(admin_user)

        response = client.get(reverse("core:facility_settings"))

        assert response.status_code == 200
        content = response.content.decode()
        for heading in ("Allgemein und Komfort", "Sicherheit", "Datenschutz und Fristen", "Dateien"):
            assert heading in content
        for name in EDITABLE_FIELDS:
            assert f'name="{name}"' in content
            assert f'for="id_{name}"' in content

    @pytest.mark.parametrize("file_vault", [True, False], ids=["files-on", "files-off"])
    def test_file_group_stays_and_says_it_needs_the_files_module(self, client, admin_user, settings_obj, file_vault):
        """Refs #2790: the "Dateien" group stays in both module states and names the module it depends on."""
        settings_obj.feature_file_vault = file_vault
        settings_obj.save(update_fields=["feature_file_vault"])
        client.force_login(admin_user)

        content = client.get(reverse("core:facility_settings")).content.decode()

        group = next(part for part in content.split("<fieldset")[1:] if 'name="allowed_file_types"' in part)
        group = group.split("</fieldset>", 1)[0]
        assert "Dateien</legend>" in group
        for name in ("allowed_file_types", "max_file_size_mb", "max_storage_mb"):
            assert f'name="{name}"' in group
        assert "Diese Einstellungen gelten bei eingeschaltetem Modul „Dateien“." in group

    @pytest.mark.parametrize(
        ("language", "children"),
        [
            (
                "de",
                {
                    "feature_cases": "„Personen“",
                    "feature_episodes": "„Fälle“",
                    "feature_goals": "„Fälle“",
                    "feature_time_budget": "„Fälle“",
                },
            ),
            (
                "en",
                {
                    "feature_cases": "People",
                    "feature_episodes": "Cases",
                    "feature_goals": "Cases",
                    "feature_time_budget": "Cases",
                },
            ),
        ],
    )
    def test_submodule_switch_names_the_module_it_needs(self, client, admin_user, settings_obj, language, children):
        """A submodule switch is disabled while its parent is off; its description says why (WCAG 1.3.1, 3.3.2)."""
        admin_user.preferred_language = language
        admin_user.save(update_fields=["preferred_language"])
        client.force_login(admin_user)

        content = client.get(reverse("core:facility_settings"), headers={"accept-language": language}).content.decode()

        parser = _DescribedSwitches()
        parser.feed(content)
        for name, parent in children.items():
            description = " ".join(parser.texts.get(target, "") for target in parser.described_by[name])
            assert parent in description, f"{name}: {description!r}"
        # A top-level module keeps its plain description.
        with translation.override(language):
            for key in ("clients", "workitems"):
                module = MODULES[key]
                described = " ".join(parser.texts.get(t, "") for t in parser.described_by[module.field])
                assert described == str(module.help_text)

    @pytest.mark.parametrize("user_fixture", ["lead_user", "staff_user", "assistant_user", "super_admin_user"])
    def test_non_admin_roles_are_forbidden(self, client, request, settings_obj, user_fixture):
        client.force_login(request.getfixturevalue(user_fixture))

        assert client.get(reverse("core:facility_settings")).status_code == 403

    @override_settings(SUDO_MODE_ENABLED=True)
    def test_page_requires_sudo_mode_when_enabled(self, client, admin_user, settings_obj):
        client.force_login(admin_user)

        response = client.get(reverse("core:facility_settings"))

        assert response.status_code == 302
        assert response.url.startswith(reverse("sudo_mode"))
        assert parse_qs(urlsplit(response.url).query)["next"] == ["/administration/settings/"]

    def test_post_updates_through_service_and_writes_one_minimized_audit_row(self, client, admin_user, settings_obj):
        client.force_login(admin_user)
        data = _post_data(settings_obj)
        data["facility_full_name"] = "Neue Beratungsstelle Nord"
        data["mfa_enforced_facility_wide"] = "on"

        response = client.post(reverse("core:facility_settings"), data)

        assert response.status_code == 302
        assert response.url == reverse("core:facility_settings")
        settings_obj.refresh_from_db()
        assert settings_obj.facility_full_name == "Neue Beratungsstelle Nord"
        assert settings_obj.mfa_enforced_facility_wide is True
        entry = AuditLog.objects.get(action=AuditLog.Action.SETTINGS_CHANGE)
        assert entry.target_id == str(settings_obj.pk)
        assert entry.detail["changed_fields"] == ["facility_full_name", "mfa_enforced_facility_wide"]
        assert entry.detail["changes"] == {
            "mfa_enforced_facility_wide": {"old": False, "new": True},
        }
        assert "Neue Beratungsstelle Nord" not in str(entry.detail)

    def test_article_trash_settings_are_validated_and_audited(self, client, admin_user, settings_obj):
        client.force_login(admin_user)
        url = reverse("core:facility_settings")
        data = _post_data(settings_obj)
        data.pop("knowledge_deletion_requires_approval")

        rejected = client.post(url, {**data, "knowledge_trash_days": "0"})
        assert "knowledge_trash_days" in rejected.context["form"].errors
        settings_obj.refresh_from_db()
        assert settings_obj.knowledge_deletion_requires_approval
        assert settings_obj.knowledge_trash_days == 30

        assert client.post(url, {**data, "knowledge_trash_days": "7"}).status_code == 302
        settings_obj.refresh_from_db()
        assert not settings_obj.knowledge_deletion_requires_approval
        assert settings_obj.knowledge_trash_days == 7
        log = AuditLog.objects.get(action=AuditLog.Action.SETTINGS_CHANGE)
        assert log.detail["changes"] == {
            "knowledge_deletion_requires_approval": {"old": True, "new": False},
            "knowledge_trash_days": {"old": 30, "new": 7},
        }

    def test_foreign_default_document_type_is_rejected_without_write(
        self, client, admin_user, settings_obj, second_facility
    ):
        foreign = DocumentType.objects.create(facility=second_facility, name="Fremder Typ")
        client.force_login(admin_user)
        data = _post_data(settings_obj)
        data["default_document_type"] = str(foreign.pk)

        response = client.post(reverse("core:facility_settings"), data)

        assert response.status_code == 200
        settings_obj.refresh_from_db()
        assert settings_obj.default_document_type is None
        assert not AuditLog.objects.filter(action=AuditLog.Action.SETTINGS_CHANGE).exists()

    @pytest.mark.parametrize(
        ("entity_type", "field_name"),
        [
            ("event", "default_document_type"),
            ("client", "default_client_document_type"),
            ("case", "default_case_document_type"),
            ("episode", "default_episode_document_type"),
            ("workitem", "default_workitem_document_type"),
        ],
    )
    def test_saved_default_prefills_create_form(
        self, client, admin_user, staff_user, facility, settings_obj, case_open, field_template, entity_type, field_name
    ):
        chosen = DocumentType.objects.create(facility=facility, name="Vorauswahl", entity_type=entity_type)
        DocumentType.objects.create(facility=facility, name="Alternative", entity_type=entity_type)
        DocumentTypeField.objects.create(document_type=chosen, field_template=field_template)
        settings_url = reverse("core:facility_settings")
        create_url = reverse(
            f"core:{entity_type}_create", kwargs={"case_pk": case_open.pk} if entity_type == "episode" else {}
        )
        client.force_login(admin_user)
        data = _post_data(settings_obj)
        data[field_name] = str(chosen.pk)

        assert client.post(settings_url, data).status_code == 302
        settings_obj.refresh_from_db()
        assert getattr(settings_obj, field_name) == chosen
        entry = AuditLog.objects.get(action=AuditLog.Action.SETTINGS_CHANGE)
        assert entry.detail == {"changed_fields": [field_name], "changes": {}}

        client.force_login(staff_user)
        response = client.get(create_url)
        assert response.status_code == 200
        metadata_form = response.context["meta_form" if entity_type == "event" else "form"]
        assert metadata_form["document_type"].value() == chosen.pk
        assert field_template.slug in response.context["data_form"].fields

        chosen.is_active = False
        chosen.save(update_fields=["is_active"])
        response = client.get(create_url)
        metadata_form = response.context["meta_form" if entity_type == "event" else "form"]
        assert metadata_form["document_type"].value() != chosen.pk
        assert field_template.slug not in response.context["data_form"].fields
        chosen.is_active = True
        chosen.save(update_fields=["is_active"])

        client.force_login(admin_user)
        data = _post_data(settings_obj)
        data[field_name] = ""
        assert client.post(settings_url, data).status_code == 302
        client.force_login(staff_user)
        response = client.get(create_url)
        metadata_form = response.context["meta_form" if entity_type == "event" else "form"]
        assert metadata_form["document_type"].value() is None

    @pytest.mark.parametrize("invalid_type", ["foreign", "wrong_entity", "inactive"])
    def test_invalid_person_default_is_rejected(
        self, client, admin_user, facility, settings_obj, second_facility, invalid_type
    ):
        document_type = DocumentType.objects.create(
            name="Unzulässiger Typ",
            facility=second_facility if invalid_type == "foreign" else facility,
            entity_type="event" if invalid_type == "wrong_entity" else "client",
            is_active=invalid_type != "inactive",
        )
        client.force_login(admin_user)
        data = _post_data(settings_obj)
        data["default_client_document_type"] = str(document_type.pk)
        response = client.post(reverse("core:facility_settings"), data)

        assert "default_client_document_type" in response.context["form"].errors
        assert not AuditLog.objects.filter(action=AuditLog.Action.SETTINGS_CHANGE).exists()

    def test_personal_notes_retention_is_saved_and_audited_next_to_a_default(
        self, client, admin_user, facility, settings_obj
    ):
        """Refs #2998 (C-1): the new group must not drop the personal-notes period."""
        chosen = DocumentType.objects.create(facility=facility, name="Personentyp", entity_type="client")
        old_period = settings_obj.retention_personal_notes_days
        client.force_login(admin_user)
        data = _post_data(settings_obj)
        data["retention_personal_notes_days"] = str(old_period + 5)
        data["default_client_document_type"] = str(chosen.pk)

        response = client.post(reverse("core:facility_settings"), data)

        assert response.status_code == 302
        settings_obj.refresh_from_db()
        assert settings_obj.retention_personal_notes_days == old_period + 5
        assert settings_obj.default_client_document_type == chosen
        entry = AuditLog.objects.get(action=AuditLog.Action.SETTINGS_CHANGE)
        assert entry.detail["changed_fields"] == ["default_client_document_type", "retention_personal_notes_days"]
        assert entry.detail["changes"] == {
            "retention_personal_notes_days": {"old": old_period, "new": old_period + 5},
        }

    def test_stale_form_is_rejected_without_overwriting_newer_value(self, client, admin_user, settings_obj):
        stale_token = settings_obj.updated_at.isoformat()
        settings_obj.facility_full_name = "Parallel gespeichert"
        settings_obj.save(update_fields=["facility_full_name", "updated_at"])
        settings_obj.refresh_from_db()
        data = _post_data(settings_obj)
        data["expected_updated_at"] = stale_token
        data["facility_full_name"] = "Veralteter Stand"
        client.force_login(admin_user)

        response = client.post(reverse("core:facility_settings"), data)

        assert response.status_code == 409
        settings_obj.refresh_from_db()
        assert settings_obj.facility_full_name == "Parallel gespeichert"
        assert not AuditLog.objects.filter(action=AuditLog.Action.SETTINGS_CHANGE).exists()

    def test_configuration_warnings_link_to_settings_tab(self, client, admin_user, settings_obj):
        client.force_login(admin_user)

        content = client.get(reverse("core:verwaltung_uebersicht")).content.decode()

        assert content.count(f'href="{reverse("core:facility_settings")}"') >= 2


class _DescribedSwitches(HTMLParser):
    """Map each module switch to the ids that describe it and collect the text of every element by id."""

    def __init__(self):
        super().__init__()
        self.described_by: dict[str, list[str]] = {}
        self.texts: dict[str, str] = {}
        self._open: list[str] = []

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        name = attr.get("name") or ""
        if tag == "input" and name.startswith("feature_"):
            self.described_by[name] = (attr.get("aria-describedby") or "").split()
        if attr.get("id") and tag == "p":
            self._open.append(attr["id"])
            self.texts[attr["id"]] = ""

    def handle_endtag(self, tag):
        if tag == "p" and self._open:
            self._open.pop()

    def handle_data(self, data):
        for element_id in self._open:
            self.texts[element_id] += data


class _SubmittedForm(HTMLParser):
    """Sammelt die Werte, die ein Browser beim Absenden des Formulars schicken wuerde."""

    def __init__(self):
        super().__init__()
        self.data: dict[str, str] = {}
        self._select: str | None = None
        self._textarea: str | None = None

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        name = attr.get("name")
        if tag == "input" and name and name != "csrfmiddlewaretoken":
            if attr.get("type") == "checkbox":
                if "checked" in attr:
                    self.data[name] = attr.get("value") or "on"
            else:
                self.data[name] = attr.get("value") or ""
        elif tag == "select" and name:
            self._select = name
            self.data.setdefault(name, "")
        elif tag == "option" and self._select and "selected" in attr:
            self.data[self._select] = attr.get("value") or ""
        elif tag == "textarea" and name:
            self._textarea = name
            self.data[name] = ""

    def handle_endtag(self, tag):
        if tag == "select":
            self._select = None
        elif tag == "textarea":
            self._textarea = None

    def handle_data(self, data):
        if self._textarea:
            self.data[self._textarea] += data


def _submitted_values(response) -> dict[str, str]:
    parser = _SubmittedForm()
    parser.feed(response.content.decode())
    return parser.data


@pytest.mark.django_db
class TestFacilitySettingsConflictRerender:
    """Nach einer Konfliktmeldung zeigt das Formular den aktuellen Stand (Refs #2371)."""

    def _conflict_response(self, client, admin_user, settings_obj):
        client.force_login(admin_user)
        stale = _post_data(settings_obj)
        update_settings(
            Settings.objects.get(pk=settings_obj.pk),
            admin_user,
            facility_full_name="Parallel gespeichert",
        )
        stale["facility_full_name"] = "Stand aus Tab A"
        return client.post(reverse("core:facility_settings"), stale)

    def test_conflict_rerender_shows_current_values_and_current_token(self, client, admin_user, settings_obj):
        response = self._conflict_response(client, admin_user, settings_obj)

        assert response.status_code == 409
        settings_obj.refresh_from_db()
        values = _submitted_values(response)
        assert values["facility_full_name"] == "Parallel gespeichert"
        assert values["expected_updated_at"] == settings_obj.updated_at.isoformat()
        assert "zwischenzeitlich bearbeitet" in response.content.decode()

    def test_conflict_hint_names_discarded_fields_only(self, client, admin_user, settings_obj):
        response = self._conflict_response(client, admin_user, settings_obj)

        content = response.content.decode()
        assert response.status_code == 409
        assert response.context["conflict_fields"] == ["Vollständiger Name"]
        assert "Nicht übernommen wurde Ihre Eingabe bei: Vollständiger Name" in content
        assert "Stand aus Tab A" not in content

    def test_resubmitting_conflict_form_keeps_parallel_change(self, client, admin_user, settings_obj):
        response = self._conflict_response(client, admin_user, settings_obj)
        assert response.status_code == 409

        again = client.post(reverse("core:facility_settings"), _submitted_values(response))

        assert again.status_code == 302
        settings_obj.refresh_from_db()
        assert settings_obj.facility_full_name == "Parallel gespeichert"

    @pytest.mark.parametrize(
        "token",
        [None, "", "kein-zeitstempel", "2026-01-01T00:00:00"],
        ids=["fehlend", "leer", "unlesbar", "ohne-zeitzone"],
    )
    def test_missing_or_unusable_token_is_treated_as_conflict(self, client, admin_user, settings_obj, token):
        client.force_login(admin_user)
        stale = _post_data(settings_obj)
        update_settings(
            Settings.objects.get(pk=settings_obj.pk),
            admin_user,
            facility_full_name="Parallel gespeichert",
        )
        stale["facility_full_name"] = "Stand aus Tab A"
        if token is None:
            del stale["expected_updated_at"]
        else:
            stale["expected_updated_at"] = token

        response = client.post(reverse("core:facility_settings"), stale)

        assert response.status_code == 409
        settings_obj.refresh_from_db()
        assert settings_obj.facility_full_name == "Parallel gespeichert"
        values = _submitted_values(response)
        assert values["facility_full_name"] == "Parallel gespeichert"
        assert values["expected_updated_at"] == settings_obj.updated_at.isoformat()
        assert "Nicht übernommen wurde Ihre Eingabe bei: Vollständiger Name" in response.content.decode()

        again = client.post(reverse("core:facility_settings"), values)

        assert again.status_code == 302
        settings_obj.refresh_from_db()
        assert settings_obj.facility_full_name == "Parallel gespeichert"

    def test_other_service_error_keeps_input_with_submitted_token(self, client, admin_user, settings_obj, monkeypatch):
        from django.core.exceptions import ValidationError

        import core.views.facility_settings as view_module

        def _reject(*args, **kwargs):
            raise ValidationError("Fachlich abgelehnt", code="rejected")

        monkeypatch.setattr(view_module, "update_settings", _reject)
        client.force_login(admin_user)
        data = _post_data(settings_obj)
        data["facility_full_name"] = "Eigene Eingabe"

        response = client.post(reverse("core:facility_settings"), data)

        assert response.status_code == 200
        values = _submitted_values(response)
        assert values["facility_full_name"] == "Eigene Eingabe"
        assert values["expected_updated_at"] == data["expected_updated_at"]
        assert "Fachlich abgelehnt" in response.content.decode()
