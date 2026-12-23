"""Pin-Tests fuer die mechanischen WCAG-Fixes aus #1059."""

from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

import pytest
from django.contrib.auth.forms import SetPasswordForm
from django.template.loader import render_to_string
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from core.forms.widgets import INPUT_CSS as FIELD_CSS

pytestmark = pytest.mark.architecture

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
INPUT_CSS = Path(__file__).resolve().parents[1] / "static" / "css" / "input.css"


def _source(template: str) -> str:
    return (TEMPLATES / template).read_text(encoding="utf-8")


DIRECT_STANDALONE_TEMPLATES = (
    "500.html",
    "503.html",
    "auth/facility_archived.html",
    "auth/facility_missing.html",
    "auth/lockout_recovery_backup_code.html",
    "auth/lockout_recovery_confirm.html",
    "auth/lockout_recovery_invalid.html",
    "auth/lockout_recovery_request.html",
    "auth/lockout_recovery_sent.html",
    "auth/login.html",
    "auth/mfa_login.html",
    "auth/mfa_setup.html",
    "auth/password_change.html",
    "offline.html",
    "registration/password_reset_complete.html",
    "registration/password_reset_confirm.html",
    "registration/password_reset_done.html",
    "registration/password_reset_form.html",
)

BASE_INHERITED_TEMPLATES = (
    "403.html",
    "403_csrf.html",
    "404.html",
    "auth/mfa_backup_codes.html",
    "auth/mfa_settings.html",
    "auth/sudo_mode.html",
)


@pytest.mark.parametrize("template", DIRECT_STANDALONE_TEMPLATES)
def test_standalone_template_has_skip_link_and_main_landmark(template: str) -> None:
    source = _source(template)
    assert '<a href="#main-content"' in source
    assert '<main id="main-content"' in source


@pytest.mark.parametrize("template", ("500.html", "503.html", "offline.html"))
def test_self_styled_standalone_skip_link_works_without_tailwind(template: str) -> None:
    source = _source(template)
    assert '<a href="#main-content" class="skip-link">' in source
    assert ".skip-link {" in source
    assert ".skip-link:focus {" in source


@pytest.mark.parametrize("template", BASE_INHERITED_TEMPLATES)
def test_remaining_standalone_family_inherits_accessible_base(template: str) -> None:
    assert '{% extends "base.html" %}' in _source(template)


def test_bound_lockout_fields_use_shared_aria_renderer() -> None:
    backup = _source("auth/lockout_recovery_backup_code.html")
    request = _source("auth/lockout_recovery_request.html")
    assert '{% include "components/_form_field.html" with field=form.username %}' in backup
    assert '{% include "components/_form_field.html" with field=form.backup_code %}' in backup
    assert '{% include "components/_form_field.html" with field=form.email %}' in request


def test_password_input_supports_error_relationships() -> None:
    source = _source("components/_password_input.html")
    assert '{% if invalid %}aria-invalid="true"{% endif %}' in source
    assert '{% if invalid and described_by %}aria-describedby="{{ described_by }}"{% endif %}' in source


def test_mfa_regeneration_toggle_exposes_panel_state() -> None:
    source = _source("auth/mfa_settings.html")
    assert 'aria-expanded="false" :aria-expanded="regenOpen.toString()"' in source
    assert 'aria-controls="backup-codes-regenerate-panel"' in source
    assert '<div id="backup-codes-regenerate-panel"' in source


@pytest.mark.django_db
def test_mfa_info_message_does_not_mark_token_invalid(client, staff_user) -> None:
    TOTPDevice.objects.create(user=staff_user, name="test", confirmed=True)
    client.force_login(staff_user)
    session = client.session
    session["mfa_verified"] = True
    session.save()

    response = client.get(reverse("mfa_backup_codes"), follow=True)
    assert response.status_code == 200
    assert response.redirect_chain[-1][0] == reverse("mfa_settings")
    token = response.content.decode().split('data-testid="backup-codes-regenerate-token"', maxsplit=1)[0]
    opening_tag = token.rsplit("<input", maxsplit=1)[1]
    assert "aria-invalid" not in opening_tag


def test_static_backup_code_note_is_not_an_alert() -> None:
    opening_tag = (
        _source("auth/mfa_backup_codes.html")
        .split('{% trans "Wichtig" %}', maxsplit=1)[0]
        .rsplit("<div", maxsplit=1)[1]
    )
    assert 'role="alert"' not in opening_tag


@pytest.mark.parametrize("error_id", ["id_document_type-error", "id_case-error"])
def test_event_create_document_type_and_case_errors_are_real_lists(error_id: str) -> None:
    """Refs #2154: nachtraeglich ergaenzt.

    Diese zwei Stellen lagen zunaechst ausserhalb des bearbeiteten Bereichs (fremdes
    Template) und blieben bewusst unangetastet (die Restluecke war real
    belegt, nicht nur behauptet). Jetzt gilt fuer sie dasselbe
    Muster wie fuer die uebrigen 13 Fundstellen der Fehlerklasse: ``role="alert"``
    sitzt auf einem umschliessenden ``<div>``, das ``<ul>`` behaelt seine
    Listenrolle per ``role="list"`` UND seine ``id`` (aria-describedby-Ziel
    bleibt unveraendert erreichbar).
    """
    source = _source("core/events/create.html")

    assert f'<ul id="{error_id}" role="alert"' not in source, (
        f"{error_id}: role=alert ueberschreibt weiterhin die Listenrolle des <ul> (axe listitem)"
    )
    assert f'<ul id="{error_id}" role="list"' in source, f"{error_id}: erwartetes role=list-Muster fehlt"


def test_case_controls_have_accessible_names_and_errors() -> None:
    event_list = _source("core/cases/partials/event_list.html")
    # Refs #3204: the goal controls sit in the card, row and contact partials of the goals section.
    goals = "".join(
        _source(f"core/cases/partials/{name}.html")
        for name in ("goals_section", "_goal_card", "_milestone_row", "goal_contacts", "time_budget_fields")
    )
    episode = _source("core/cases/episode_form.html")
    # The visible label now supplies the accessible name of the contact selector.
    assert '<label for="case-add-contact"' in event_list
    assert "Nicht zugeordneten Kontakt der Person hinzufügen" in event_list
    assert '<select id="case-add-contact" name="event_id"' in event_list
    assert "Aktionen für diesen Kontakt" in event_list
    # The milestone toggle is named by its visible title and no longer carries a fixed aria-label.
    # Refs #3204: fields are named by wrapping labels; the controls without visible text name
    # themselves: goal check, budget group, "Lösen", milestone check and the title hint.
    for named in (
        'aria-label="{{ check_name }}"',
        "aria-label=\"{% trans 'Zeitbudget' %}\"",
        "aria-label=\"{% trans 'Vom Wirkungsziel lösen' %}\"",
        "{% blocktranslate with title=milestone.title %}{{ title }} – Meilenstein umschalten{% endblocktranslate %}",
    ):
        assert named in goals, named
    assert 'aria-describedby="{{ field_id }}-title-hint"' in _source("core/cases/partials/_goal_title_field.html")
    assert '{% include "components/_form_field.html" with field=field %}' in episode


def test_offline_client_fields_link_labels_to_unique_controls() -> None:
    event_fields = _source("core/clients/_offline_event_fields.html")
    workitem_fields = _source("core/clients/_offline_workitem_fields.html")
    detail = _source("core/clients/offline_detail.html")
    # Refs #3350: the person record shows this loop for a contact and for a task at once.
    field_id = "'{{ field_prefix|default:'offline-create' }}-field-' + field.slug"
    assert f':for="{field_id}"' in event_fields
    assert event_fields.count(f':id="{field_id}"') == 5
    # Refs #2796: the task document type is a labelled field of its own.
    expected_fields = (
        "title",
        "item-type",
        "document-type",
        "priority",
        "due-date",
        "due-time",
        "remind-at",
        "recurrence",
        "assigned-to",
    )
    assert workitem_fields.count('for="{{ id_prefix }}-') == len(expected_fields)
    assert workitem_fields.count('id="{{ id_prefix }}-') == len(expected_fields)
    for field in expected_fields:
        assert workitem_fields.count(f'for="{{{{ id_prefix }}}}-{field}"') == 1
        assert workitem_fields.count(f'id="{{{{ id_prefix }}}}-{field}"') == 1
    assert "wiValues.description" not in workitem_fields
    assert 'with id_prefix="offline-wi-create"' in detail
    assert 'with id_prefix="offline-wi-edit"' in detail
    assert detail.count('with field_list="taskFields" field_prefix="offline-wi-detail"') == 2
    assert ":for=\"'offline-edit-field-' + field.slug\"" in detail
    assert detail.count(":id=\"'offline-edit-field-' + field.slug\"") == 5


def test_offline_client_sync_messages_are_live_regions() -> None:
    detail = _source("core/clients/offline_detail.html")
    for testid in (
        "offline-edit-synced",
        "offline-edit-pending",
        "offline-edit-conflict",
        "offline-edit-invalid",
        "offline-edit-error",
    ):
        marker = detail.index(f'data-testid="{testid}"')
        tag_start = detail.rindex("<div", 0, marker)
        opening_tag = detail[tag_start : detail.index(">", marker)]
        assert 'role="status"' in opening_tag
        assert 'aria-live="polite"' in opening_tag


def test_client_merge_matrices_have_row_headers() -> None:
    assert _source("core/clients/merge_confirm.html").count('<th scope="row"') == 7
    assert _source("core/clients/merge_review.html").count('<th scope="row"') == 5


def test_shared_list_controls_have_specific_names() -> None:
    from core.views.attachments import AttachmentListView

    standard_filter = _source("components/_standard_table_filter.html")
    pagination = _source("components/_pagination.html")
    access = _source("core/user_access/list.html")
    assert 'for="table-filter-{{ control.key }}"' in standard_filter
    assert 'id="table-filter-{{ control.key }}"' in standard_filter
    assert "{{ control.label }}" in standard_filter
    assert str(AttachmentListView.table_extra_filter_labels["client"]) == "Person-ID"
    assert "aria-label=\"{% trans 'Vorherige Seite' %}\"" in pagination
    assert "aria-label=\"{% trans 'Nächste Seite' %}\"" in pagination
    # Refs #2946: the ID link replaced "Verwalten"; it carries the person's name as its label.
    assert (
        "with pk=row.user.pk url=cell_url label=row.user.display_name|default:row.user.username "
        'testid="user-access-detail-link"'
    ) in access


def test_favorite_icon_has_text_alternative() -> None:
    source = _source("core/account/partials/_recent_clients_widget.html")
    assert '<span class="sr-only">{% trans "Als Favorit markiert" %}</span>' in source


def test_search_field_declares_combobox_role_for_alpine_variant() -> None:
    source = _source("partials/_search_field_control.html")
    assert 'role="combobox" aria-autocomplete="list" aria-haspopup="listbox"' in source


def test_event_and_offline_controls_have_accessible_names() -> None:
    conflict = _source("core/events/conflict_review.html")
    offline_event = _source("core/events/offline_create.html")
    offline_workitem = _source("core/workitems/offline_create.html")
    assert "aria-label=\"{% trans 'Version für dieses Feld wählen' %}\"" in conflict
    for control_id in ("offline-event-client", "offline-event-doctype"):
        assert f'for="{control_id}"' in offline_event
        assert f'id="{control_id}"' in offline_event
    # The occurrence field comes from a partial shared with the offline dossier; it names its control by input_id.
    occurrence = _source("core/events/partials/_offline_occurrence.html")
    assert 'with input_id="offline-event-occurred-at"' in offline_event
    assert '<label for="{{ input_id }}"' in occurrence
    assert '<input id="{{ input_id }}"' in occurrence
    assert 'for="offline-workitem-client"' in offline_workitem
    assert 'id="offline-workitem-client"' in offline_workitem
    assert 'with id_prefix="offline-workitem-create"' in offline_workitem


def test_offline_event_reactive_messages_expose_status() -> None:
    source = _source("core/events/offline_create.html")
    assert 'data-testid="offline-event-create-stage-hint" role="status" aria-live="polite"' in source
    assert 'data-testid="offline-event-create-error" role="alert"' in source


def test_zeitstrom_filters_and_day_links_are_named() -> None:
    source = _source("core/zeitstrom/index.html")
    assert "aria-label=\"{% trans 'Nach Dokumentationstyp filtern' %}\"" in source
    assert source.count("aria-label=\"{% trans 'Vorheriger Tag' %}\"") == 1
    assert source.count("aria-label=\"{% trans 'Nächster Tag' %}\"") == 2
    assert source.count('aria-disabled="true" role="link"') == 1


def test_event_and_handover_low_opacity_text_is_removed() -> None:
    event_create = _source("core/events/create.html")
    event_card = _source("components/_event_card.html")
    handover = _source("core/handover/partials/_summary_full.html")
    assert "text-accent opacity-70" not in event_create
    assert '<span class="opacity-70">{{ pf.label }}:</span>' not in event_card
    assert "text-accent opacity-80" not in handover


def test_handover_highlight_timestamp_uses_conforming_text_token() -> None:
    highlights = _source("core/handover/partials/_highlights.html")
    assert '<span class="font-mono text-ink">{{ h.time|time:"H:i" }}</span>' in highlights
    assert 'class="font-mono text-ink-muted"' not in highlights


def test_shared_border_token_meets_the_calculated_contrast_target() -> None:
    assert "--border: oklch(0.64 0.012 75);" in INPUT_CSS.read_text(encoding="utf-8")


def test_condition_editor_uses_slot_specific_partial_ids() -> None:
    form = _source("core/config/document_types/partials/condition_form.html")
    operator = _source("core/config/document_types/partials/condition_operator_input.html")
    value = _source("core/config/document_types/partials/condition_value_input.html")
    assert 'for="{{ condition_id_prefix }}-operator"' in form
    assert 'for="{{ condition_id_prefix }}-value"' in form
    assert 'id="{{ condition_id_prefix }}-operator"' in operator
    assert value.count('id="{{ condition_id_prefix }}-value"') == 6


class _LabelTargetParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: list[str] = []
        self.label_targets: list[str] = []
        self.password_inputs = 0
        self.described_by: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if element_id := attributes.get("id"):
            self.ids.append(element_id)
        if tag == "label" and (target := attributes.get("for")):
            self.label_targets.append(target)
        if tag == "input" and attributes.get("type") == "password":
            self.password_inputs += 1
        if described_by := attributes.get("aria-describedby"):
            self.described_by.extend(described_by.split())


@pytest.mark.django_db
def test_error_free_password_pages_have_no_dangling_describedby(client, staff_user) -> None:
    login = client.get(reverse("login"))
    assert login.status_code == 200

    client.force_login(staff_user)
    password_change = client.get(reverse("password_change"))
    sudo_mode = client.get(reverse("sudo_mode"), {"next": "/"})
    assert password_change.status_code == sudo_mode.status_code == 200

    reset_confirm = render_to_string(
        "registration/password_reset_confirm.html",
        {"validlink": True, "form": SetPasswordForm(staff_user)},
    )
    parser = _LabelTargetParser()
    parser.feed(login.content.decode() + password_change.content.decode() + sudo_mode.content.decode() + reset_confirm)
    assert parser.password_inputs == 7
    id_counts = Counter(parser.ids)
    assert all(id_counts[target] == 1 for target in parser.described_by)


@pytest.mark.django_db
def test_condition_board_create_and_edit_forms_have_unique_label_targets(
    client, admin_user, doc_type_contact, field_condition
) -> None:
    client.force_login(admin_user)
    board = client.get(reverse("core:config_condition_board", kwargs={"pk": doc_type_contact.pk}))
    edit = client.get(
        reverse(
            "core:config_condition_update",
            kwargs={"pk": doc_type_contact.pk, "condition_pk": field_condition.pk},
        )
    )
    assert board.status_code == edit.status_code == 200

    parser = _LabelTargetParser()
    parser.feed(board.content.decode() + edit.content.decode())
    id_counts = Counter(parser.ids)
    assert [element_id for element_id, count in id_counts.items() if count > 1] == []
    assert parser.label_targets
    assert all(id_counts[target] == 1 for target in parser.label_targets)


@pytest.mark.django_db
def test_condition_valueless_edit_form_has_no_label_without_target(
    client, admin_user, doc_type_contact, field_condition
) -> None:
    field_condition.operator = "is_empty"
    field_condition.value = None
    field_condition.save(update_fields=["operator", "value"])
    client.force_login(admin_user)
    response = client.get(
        reverse(
            "core:config_condition_update",
            kwargs={"pk": doc_type_contact.pk, "condition_pk": field_condition.pk},
        )
    )
    assert response.status_code == 200
    parser = _LabelTargetParser()
    parser.feed(response.content.decode())
    assert not any(target.endswith("-value") for target in parser.label_targets)


def test_statistics_controls_and_chart_headings_expose_state_and_structure() -> None:
    range_bar = _source("core/statistics/_zeitraum_leiste.html")
    pill = _source("core/statistics/_zeitraum_pill.html")
    dashboard = _source("core/statistics/partials/dashboard_content.html")
    for control_id in ("statistics-date-from", "statistics-date-to"):
        assert f'for="{control_id}"' in range_bar
        assert f'id="{control_id}"' in range_bar
    assert pill.count('{% if period == pill_key %}aria-current="true"{% endif %}') == 2
    assert dashboard.count('<h2 class="text-[13px] font-bold text-ink-soft mb-3">') == 3
    assert dashboard.count('<h3 class="text-[13px] font-bold text-ink-soft mb-3">') == 0


def test_system_status_dots_have_an_image_role() -> None:
    for template in ("core/system/compliance.html", "core/system/dashboard.html"):
        source = _source(template)
        for label in ("OK", "Warnung", "Kritisch", "Unbekannt"):
            assert f'role="img" aria-label="{{% trans \'{label}\' %}}"' in source


def test_colored_action_buttons_use_conforming_backgrounds() -> None:
    proposal = _source("core/retention/partials/proposal_card.html")
    retention = _source("core/retention/partials/dashboard_content.html")
    maintenance = _source("core/system/maintenance.html")
    withdrawal = _source("core/deletion_requests/withdraw_confirm.html")
    assert "bg-green-700 text-white hover:bg-green-800" in proposal
    assert "bg-yellow-800 text-white hover:bg-yellow-900" in proposal
    assert "bg-green-700 text-white hover:bg-green-800" in retention
    assert "bg-orange-700 text-white hover:bg-orange-800" in maintenance
    assert "bg-amber-700 text-white" in withdrawal
    assert "hover:bg-amber-800" in withdrawal


class _FormFieldParser(HTMLParser):
    """Collect the class lists of text-like form fields in a template source.

    Checkboxes and radio buttons keep their native appearance, which draws its
    own frame and ignores ``border`` utilities; hidden fields are not rendered.
    Neither needs a frame from the class list, so both are left out.
    """

    _UNFRAMED_TYPES = frozenset({"checkbox", "radio", "hidden"})

    def __init__(self) -> None:
        super().__init__()
        self.fields: list[tuple[int, str, list[str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in {"input", "select", "textarea"}:
            return
        attributes = dict(attrs)
        if tag == "input" and attributes.get("type") in self._UNFRAMED_TYPES:
            return
        self.fields.append((self.getpos()[0], tag, (attributes.get("class") or "").split()))


def _form_fields(template: str) -> list[tuple[int, str, list[str]]]:
    parser = _FormFieldParser()
    parser.feed(_source(template))
    return parser.fields


@pytest.mark.parametrize(
    "template",
    [
        "core/hubs/privacy_clients.html",
        "core/hubs/privacy_client_detail.html",
        "core/workitems/offline_workitem_list.html",
    ],
)
def test_search_filter_and_status_fields_have_a_visible_frame(template: str) -> None:
    """The preflight removes every border; a field needs width and colour of its frame (WCAG 1.4.11)."""
    fields = _form_fields(template)
    assert fields
    unframed = [
        f"{template}:{line} <{tag}>" for line, tag, classes in fields if not {"border", "border-subtle"} <= set(classes)
    ]
    assert not unframed, f"Form fields without a visible frame: {unframed}"


OFFLINE_AND_OPTION_FIELD_TEMPLATES = (
    "core/events/offline_create.html",
    "core/events/partials/_offline_occurrence.html",
    "core/clients/_offline_event_fields.html",
    "core/clients/_offline_workitem_fields.html",
    "core/clients/offline_detail.html",
    "core/workitems/offline_create.html",
    "core/config/field_templates/partials/option_row.html",
)


def test_form_fields_with_a_frame_colour_have_a_frame_width() -> None:
    """``border-subtle`` only colours a frame; without ``border`` the preflight keeps its width at 0.

    Runs over every template. No exception is needed: the only fields left out
    are checkboxes, radio buttons and hidden fields (see ``_FormFieldParser``).
    """
    templates = sorted(path.relative_to(TEMPLATES).as_posix() for path in TEMPLATES.rglob("*.html"))
    assert len(templates) > 100
    unframed = [
        f"{template}:{line} <{tag}>"
        for template in templates
        for line, tag, classes in _form_fields(template)
        if "border-subtle" in classes and "border" not in classes
    ]
    assert not unframed, f"Form fields with a frame colour but no frame width: {unframed}"


@pytest.mark.parametrize("template", OFFLINE_AND_OPTION_FIELD_TEMPLATES)
def test_offline_and_option_fields_carry_the_online_field_classes(template: str) -> None:
    """Offline and online forms show the same field: the classes of the server-rendered widgets."""
    fields = _form_fields(template)
    assert fields
    unlike_online = [
        f"{template}:{line} <{tag}>"
        for line, tag, classes in fields
        if "border-subtle" in classes and not set(FIELD_CSS.split()) <= set(classes)
    ]
    assert not unlike_online, f"Form fields that do not carry the online field classes: {unlike_online}"
