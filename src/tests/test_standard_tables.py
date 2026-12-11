"""Exercise the common list frame through its real routes."""

import re
import uuid

import pytest
from django.template import Context, Template
from django.urls import reverse

from core.models import DocumentType, LegalHold
from core.services.list_columns import save_columns
from tests._factories import make_document_type


@pytest.mark.parametrize("value", [0, False, "—", "–", "", "<span>Text</span>"])
def test_table_links_render_existing_display_content_safely(value):
    source = (
        '{% load table_links %}{% table_record "/detail/" "Label" as row_link %}'
        "{% table_value row_link True %}{{ value }}{% endtable_value %}"
        '{% include "components/_table_record_open.html" %}'
    )
    markup = Template(source).render(Context({"value": value}))
    assert markup.count('href="/detail/"') == 1
    assert ('data-testid="table-record-open"' in markup) == (value in ("—", "–", ""))
    assert "<span>Text</span>" not in markup
    if isinstance(value, str) and value.startswith("<"):
        assert "&lt;span&gt;Text&lt;/span&gt;" in markup


@pytest.mark.django_db
def test_document_type_column_links_fall_back_only_in_rows_without_a_value(client, admin_user, facility):
    plain = make_document_type(facility=facility, name="Optional plain")
    ban = make_document_type(facility=facility, name="Optional ban", system_type=DocumentType.SystemType.BAN)
    client.force_login(admin_user)
    response = client.post(
        reverse("core:list_columns", kwargs={"list_kind": "doctype"}),
        {
            "operation": "save",
            "columns": ["own:base:name", "own:base:system_type"],
            "revision": 0,
            "layout_present": "1",
            "linked_columns_present": "1",
            "linked_columns": ["own:base:system_type"],
        },
    )
    assert response.status_code == 302

    response = client.get(reverse("core:config_doctype_list"), {"q": "Optional"})
    rows = re.findall(r'<tr\b[^>]+data-testid="doctype-row"[^>]*>(.*?)</tr>', response.text, re.DOTALL)
    plain_row = next(row for row in rows if plain.name in row)
    ban_row = next(row for row in rows if ban.name in row)
    assert 'data-testid="table-record-open"' in plain_row
    assert f'href="{reverse("core:config_doctype_detail", args=[plain.pk])}"' in plain_row
    assert 'data-testid="table-record-open"' not in ban_row
    assert f'href="{reverse("core:config_doctype_detail", args=[ban.pk])}"' in ban_row


@pytest.mark.django_db
def test_document_types_search_filter_sort_and_htmx_frame(client, admin_user, facility):
    for name in ("Text Alpha", "Text Beta"):
        make_document_type(facility=facility, name=name, entity_type=DocumentType.EntityType.EVENT)
    make_document_type(facility=facility, name="Text Client", entity_type=DocumentType.EntityType.CLIENT)
    client.force_login(admin_user)
    response = client.get(
        reverse("core:config_doctype_list"),
        {"q": "Text", "entity_type": DocumentType.EntityType.EVENT, "sort": "-own:base:name"},
        HTTP_HX_REQUEST="true",
        HTTP_HX_TARGET="standard-table",
    )
    assert response.status_code == 200
    assert [row.name for row in response.context["doc_types"]] == ["Text Beta", "Text Alpha"]
    assert 'id="standard-table"' in response.content.decode()
    assert response.context["list_ordering"]["value"] == "-own:base:name"
    assert [chip["key"] for chip in response.context["active_filters"]] == ["q", "entity_type"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "route",
    [
        "attachment_list",
        "audit_log",
        "case_trash",
        "client_trash",
        "config_quick_template_list",
        "facility_legal_hold_list",
        "import_list",
        "knowledge_hold_list",
        "knowledge_trash",
        "statistics_report_releases",
        "user_access_list",
    ],
)
def test_facility_list_has_shared_frame(client, admin_user, route):
    client.force_login(admin_user)
    response = client.get(reverse(f"core:{route}"))
    assert response.status_code == 200
    assert 'id="standard-table"' in response.content.decode()
    assert response.context["saved_filter_ui"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "route",
    [
        "system_audit_list",
        "system_legal_hold_list",
        "system_lockout_list",
        "system_organization",
        "system_retention",
    ],
)
def test_system_list_has_shared_frame_for_super_admin(client, super_admin_user, route, facility):
    client.force_login(super_admin_user)
    response = client.get(reverse(f"core:{route}"))
    assert response.status_code == 200
    assert 'id="standard-table"' in response.content.decode()
    assert response.context["saved_filter_ui"]


@pytest.mark.django_db
def test_legal_hold_can_be_dismissed_whatever_columns_are_shown(client, super_admin_user, facility, lead_user):
    hold = LegalHold.objects.create(
        facility=facility, target_type="Event", target_id=uuid.uuid4(), reason="Reason", created_by=lead_user
    )
    save_columns(None, super_admin_user, "system_holds", ["own:base:facility"], preference_id=None, revision=0)
    client.force_login(super_admin_user)

    page = client.get(reverse("core:system_legal_hold_list")).content.decode()

    assert 'data-label="Ablauf"' not in page
    assert reverse("core:system_legal_hold_dismiss", args=[hold.pk]) in page
    table = page[page.index('<table class="list-table">') : page.index("</table>")]
    assert len(re.findall(r"<th\b", table)) == len(re.findall(r"<td\b", table))
