"""Tests für die Live-Formularvorschau in der Config-UI (M0 P11, Refs #1056).

Die Vorschau verwendet den gemeinsamen dynamischen Formularaufbau, zeigt die
Felder für eine ausgewählte Rolle und bleibt auf die Anwendungsbetreuung der
Einrichtung beschränkt. Board-Mutationen aktualisieren sie per HTMX.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from django.urls import reverse

from core.models import DocumentType, DocumentTypeField, FieldGroup, FieldTemplate, User
from tests import test_event_list_feed_layout as layout
from tests.test_a11y_board_navigation import TreeParser, find
from tests.test_feed_printout import PAPER, assert_only_these_buttons_print, texts

BOARD_PARTIAL = "core/config/document_types/partials/field_board.html"


def _template_names(response):
    return [t.name for t in response.templates if t.name]


# ---------------------------------------------------------------------------
# Vorschau-Pane auf der Detailseite (aktiver Typ)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestDetailPreviewPane:
    def test_detail_renders_default_role_and_native_get_fallback(self, client, admin_user, doc_type_contact):
        client.force_login(admin_user)
        url = reverse("core:config_doctype_detail", kwargs={"pk": doc_type_contact.pk})
        response = client.get(url)
        assert response.status_code == 200
        body = response.content.decode()
        assert f'hx-get="{url}"' in body
        assert f'action="{url}#config-preview"' in body
        assert 'name="preview_role"' in body
        assert 'value="facility_admin" selected' in body
        assert 'data-testid="config-preview-pane"' in body

    def test_preview_pane_refreshes_on_board_mutation_via_trigger(self, client, admin_user, doc_type_contact):
        """Die Vorschau lauscht CSP-konform auf das gebubbelte ``refresh-preview``-
        Event am Body — passend zum ``HX-Trigger``-Header der Board-Mutationen."""
        client.force_login(admin_user)
        response = client.get(reverse("core:config_doctype_detail", kwargs={"pk": doc_type_contact.pk}))
        body = response.content.decode()
        assert "refresh-preview from:body" in body
        assert 'hx-sync="this:replace"' in body

    def test_preview_uses_configpreview_alpine_component(self, client, admin_user, doc_type_contact):
        client.force_login(admin_user)
        response = client.get(reverse("core:config_doctype_detail", kwargs={"pk": doc_type_contact.pk}))
        body = response.content.decode()
        assert 'x-data="configPreview"' in body
        assert "data-start-open" in body


@pytest.mark.django_db
@pytest.mark.parametrize("collapsed", [False, True], ids=["open", "collapsed"])
def test_heading_of_the_preview_prints(client, admin_user, doc_type_contact, monkeypatch, collapsed):
    """The heading is the button that collapses the preview; on paper only the heading stays (Refs #3368)."""
    client.force_login(admin_user)
    response = client.get(reverse("core:config_doctype_detail", kwargs={"pk": doc_type_contact.pk}))
    root = TreeParser(response.content.decode()).root
    preview = find(root, "id", "config-preview")
    toggle = find(preview, "data-testid", "config-preview-toggle")
    body = find(preview, "x-show", "open")
    if collapsed:
        body.set("style", "display: none;")  # Alpine leaves this inline style.
    cascade = layout.Cascade(root)
    (arrow,) = toggle.iter("svg")
    for width in PAPER:
        for medium in ("screen", "print"):
            assert texts(cascade, [toggle], width, monkeypatch, medium) == ["Live-Vorschau"], (width, medium)
            assert cascade.rendered(arrow, width) is (medium == "screen"), (width, medium)
            assert cascade.rendered(body, width) is not collapsed, (width, medium)
    assert_only_these_buttons_print(preview, cascade, [toggle], monkeypatch)


# ---------------------------------------------------------------------------
# Inaktiver Typ → Hinweis statt Vorschau (Partial würde 404 filtern)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestInactiveDocTypePreview:
    def test_inactive_doctype_shows_hint_not_preview(self, client, admin_user, facility):
        inactive = DocumentType.objects.create(
            facility=facility,
            name="Inaktiver Typ",
            is_active=False,
        )
        client.force_login(admin_user)
        response = client.get(reverse("core:config_doctype_detail", kwargs={"pk": inactive.pk}))
        assert response.status_code == 200
        body = response.content.decode()
        assert "Vorschau nur für aktive Typen" in body
        # Kein HTMX-Vorschau-Pane (das Partial würde is_active=True filtern → 404).
        assert 'data-testid="config-preview-pane"' not in body
        assert "event_fields_partial" not in body
        assert reverse("core:event_fields_partial") not in body


# ---------------------------------------------------------------------------
# board_response-Erweiterung: HX-Trigger: refresh-preview (additiv)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestBoardResponseRefreshHeader:
    def test_field_add_htmx_carries_refresh_trigger(self, client, admin_user, doc_type_contact, field_template):
        client.force_login(admin_user)
        url = reverse("core:config_doctype_field_add", kwargs={"pk": doc_type_contact.pk})
        response = client.post(url, {"field_template": str(field_template.pk)}, HTTP_HX_REQUEST="true")
        assert response.status_code == 200
        # #1718: neben der Vorschau stößt die Mutation auch das Bedingungs-Board an.
        assert response["HX-Trigger"] == "refresh-preview, refresh-conditions"
        # Verhalten sonst unverändert: weiterhin das Board-Partial.
        assert BOARD_PARTIAL in _template_names(response)

    def test_field_remove_htmx_carries_refresh_trigger(self, client, admin_user, doc_type_contact, doc_type_field):
        client.force_login(admin_user)
        url = reverse(
            "core:config_doctype_field_remove",
            kwargs={"pk": doc_type_contact.pk, "dtf_pk": doc_type_field.pk},
        )
        response = client.post(url, HTTP_HX_REQUEST="true")
        assert response.status_code == 200
        assert response["HX-Trigger"] == "refresh-preview, refresh-conditions"

    def test_non_htmx_redirect_has_no_trigger_header(self, client, admin_user, doc_type_contact, doc_type_field):
        """Der Nicht-HX-Zweig (Redirect) trägt den Header NICHT — Verhalten unverändert."""
        client.force_login(admin_user)
        url = reverse(
            "core:config_doctype_field_remove",
            kwargs={"pk": doc_type_contact.pk, "dtf_pk": doc_type_field.pk},
        )
        response = client.post(url)
        assert response.status_code == 302
        assert not response.has_header("HX-Trigger")


# ---------------------------------------------------------------------------
# AuthZ: facility_admin darf das Vorschau-Partial abrufen (Gruppen-Header im Body)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestPreviewPartialAuthZ:
    def test_facility_admin_gets_partial_with_group_header(self, client, admin_user, doc_type_contact, facility):
        # Ein Feld einer benannten Gruppe zuordnen → Gruppen-Header erscheint.
        group = FieldGroup.objects.create(document_type=doc_type_contact, name="Vorschau-Gruppe")
        ft = FieldTemplate.objects.create(
            facility=facility,
            name="Gruppenfeld-Preview",
            field_type=FieldTemplate.FieldType.TEXT,
        )
        DocumentTypeField.objects.create(
            document_type=doc_type_contact,
            field_template=ft,
            field_group=group,
            sort_order=5,
        )
        client.force_login(admin_user)
        url = reverse("core:config_doctype_detail", kwargs={"pk": doc_type_contact.pk})
        response = client.get(url, {"preview_role": User.Role.FACILITY_ADMIN}, HTTP_HX_REQUEST="true")
        assert response.status_code == 200
        body = response.content.decode()
        assert "Vorschau-Gruppe" in body
        assert "Gruppenfeld-Preview" in body

    def test_roles_use_the_same_field_visibility_without_loading_values(
        self, client, admin_user, assistant_user, doc_type_contact, facility
    ):
        visible = FieldTemplate.objects.create(
            facility=facility,
            name="Sichtbare Angabe",
            field_type=FieldTemplate.FieldType.TEXT,
            default_value="PREVIEW_DEFAULT_VALUE",
        )
        restricted = FieldTemplate.objects.create(
            facility=facility,
            name="Geschütztes Pflichtfeld",
            field_type=FieldTemplate.FieldType.TEXT,
            sensitivity=DocumentType.Sensitivity.ELEVATED,
            is_required=True,
        )
        for field in (visible, restricted):
            DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=field)

        client.force_login(admin_user)
        url = reverse("core:config_doctype_detail", kwargs={"pk": doc_type_contact.pk})
        assistant_params = {"preview_role": User.Role.ASSISTANT}
        response = client.get(url, assistant_params, HTTP_HX_REQUEST="true")
        body = response.content.decode()
        assert f'name="{visible.slug}"' in body
        assert f'name="{restricted.slug}"' not in body
        assert "Geschütztes Pflichtfeld" in body
        assert 'data-testid="preview-hidden-required"' in body
        assert "PREVIEW_DEFAULT_VALUE" not in body

        full_page = client.get(url, assistant_params)
        assert f'name="{visible.slug}"' in full_page.content.decode()
        assert f'name="{restricted.slug}"' not in full_page.content.decode()
        lead = client.get(url, {"preview_role": User.Role.LEAD}, HTTP_HX_REQUEST="true")
        assert f'name="{restricted.slug}"' in lead.content.decode()

        client.force_login(assistant_user)
        assert client.get(url, assistant_params, HTTP_HX_REQUEST="true").status_code == 403
        real_form = client.get(
            reverse("core:event_fields_partial"),
            {"document_type": doc_type_contact.pk, "preview_role": User.Role.FACILITY_ADMIN},
            HTTP_HX_REQUEST="true",
        )
        assert f'name="{restricted.slug}"' not in real_form.content.decode()

    def test_assistant_preview_rejects_staff_only_entities(self, client, admin_user, facility):
        doc_type = DocumentType.objects.create(facility=facility, name="Falltyp", entity_type="case")
        client.force_login(admin_user)
        url = reverse("core:config_doctype_detail", kwargs={"pk": doc_type.pk})
        response = client.get(url, {"preview_role": User.Role.ASSISTANT}, HTTP_HX_REQUEST="true")
        assert response.status_code == 200
        assert 'data-testid="preview-type-unavailable"' in response.content.decode()

    def test_preview_rejects_foreign_type_and_unrecognized_role(
        self, client, admin_user, doc_type_contact, second_facility
    ):
        foreign = DocumentType.objects.create(facility=second_facility, name="Fremder Typ")
        client.force_login(admin_user)
        url = reverse("core:config_doctype_detail", kwargs={"pk": doc_type_contact.pk})
        foreign_url = reverse("core:config_doctype_detail", kwargs={"pk": foreign.pk})
        params = {"preview_role": User.Role.ASSISTANT}
        assert client.get(foreign_url, params, HTTP_HX_REQUEST="true").status_code == 404
        assert client.get(url, {"preview_role": User.Role.SUPER_ADMIN}, HTTP_HX_REQUEST="true").status_code == 400


# ---------------------------------------------------------------------------
# CSP: alpine/config.js VOR alpine-csp.min.js laden (Reihenfolge-Guard)
# ---------------------------------------------------------------------------


class TestConfigJsLoadOrder:
    _BASE = Path("src/templates/base.html")
    _CONFIG_JS = Path("src/static/js/alpine/config.js")

    def test_config_js_loaded_before_alpine_csp(self):
        source = self._BASE.read_text()
        config_marker = "js/alpine/config.js"
        csp_marker = "js/alpine-csp.min.js"
        assert config_marker in source, "base.html lädt alpine/config.js nicht."
        assert csp_marker in source
        assert source.index(config_marker) < source.index(csp_marker), (
            "alpine/config.js muss VOR alpine-csp.min.js geladen werden, sonst ist "
            "die 'alpine:init'-Registrierung von configPreview nicht rechtzeitig da."
        )

    def test_config_js_registers_config_preview(self):
        source = self._CONFIG_JS.read_text()
        assert 'Alpine.data("configPreview"' in source
