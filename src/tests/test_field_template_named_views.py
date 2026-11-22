"""Field-template lists load and retain complete personal views."""

from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse

from core.models import FieldTemplate
from core.services.saved_list_filters import make_view_definition, mutate_saved_filter
from tests.test_event_list_templates import Elements

pytestmark = pytest.mark.django_db


def saved_view(facility, user):
    return mutate_saved_filter(
        facility,
        user,
        "field_templates",
        "create",
        name="Inactive numbers",
        definition=make_view_definition(
            "field_templates",
            {"field_type": "number", "is_active": "false", "sort": "-own:base:name"},
            facility,
            user,
            ["own:base:name", "own:base:field_type"],
        ),
    )


def test_load_retains_filter_columns_sort_and_selection(client, facility, admin_user, monkeypatch):
    from core.views.config.field_templates import ConfigFieldTemplateListView

    monkeypatch.setattr(ConfigFieldTemplateListView, "page_size", 1)
    rows = [
        FieldTemplate.objects.create(facility=facility, name=name, field_type="number", is_active=False)
        for name in ("Alpha", "Zulu")
    ]
    FieldTemplate.objects.create(facility=facility, name="Visible active", field_type="number")
    FieldTemplate.objects.create(facility=facility, name="Visible text", field_type="text", is_active=False)
    saved = saved_view(facility, admin_user)
    client.force_login(admin_user)
    loaded = client.get(reverse("core:saved_filter_load", kwargs={"list_kind": "field_templates", "pk": saved.pk}))
    response = client.get(loaded.url)
    assert response.status_code == 200
    assert response.context["saved_filter_ui"]["selected"].pk == saved.pk
    assert not response.context["saved_filter_ui"]["dirty"]
    assert [row.pk for row in response.context["field_templates"]] == [rows[1].pk]
    columns = response.context["list_columns"]
    assert [column["key"] for column in columns["columns"]] == [
        "own:base:id",
        "own:base:name",
        "own:base:field_type",
    ]
    assert [cell["is_id"] for cell in columns["rows"][0]["cells"] if cell["linked"]] == [True]
    query = parse_qs(response.context["pagination_params"])
    assert query == {
        "field_type": ["number"],
        "is_active": ["false"],
        "sort": ["-own:base:name"],
        "saved": [str(saved.pk)],
        "saved_revision": ["1"],
    }
    html = Elements(response.content)
    assert html.find("input", name="saved", value=str(saved.pk))
    assert html.find("input", name="saved_revision", value="1")
    assert '<option value="-own:base:name" selected>' in response.content.decode()
    page_two = client.get(loaded.url + "&page=2", HTTP_HX_REQUEST="true")
    assert [row.pk for row in page_two.context["field_templates"]] == [rows[0].pk]
    assert Elements(page_two.content).find("form", id="fieldtemplate-filters", **{"hx-swap-oob": "outerHTML"})


@pytest.mark.parametrize("selection", ["saved", "adjust_saved"])
def test_stale_revision_blocks_before_field_query(client, facility, admin_user, selection):
    saved = saved_view(facility, admin_user)
    client.force_login(admin_user)
    with patch(
        "core.views.config.field_templates.FieldTemplate.objects.for_facility",
        side_effect=AssertionError("No domain query"),
    ):
        response = client.get(
            reverse("core:config_fieldtemplate_list"), {selection: str(saved.pk), "saved_revision": "0"}
        )
    assert response.status_code == 302
    assert response.url == reverse("core:saved_filter_detail", kwargs={"list_kind": "field_templates", "pk": saved.pk})


def test_filter_change_and_search_mark_view_dirty_without_saving_search(client, facility, admin_user):
    saved = saved_view(facility, admin_user)
    client.force_login(admin_user)
    params = {
        "adjust_saved": str(saved.pk),
        "saved_revision": "1",
        "field_type": "text",
        "is_active": "true",
        "sort": "own:base:name",
        "q": "PRIVATE QUERY",
    }
    response = client.get(reverse("core:config_fieldtemplate_list"), params, HTTP_HX_REQUEST="true")
    assert response.status_code == 200
    ui = response.context["saved_filter_ui"]
    assert ui["dirty"]
    query = parse_qs(urlsplit(ui["view_create_url"]).query)
    assert query["q"] == ["PRIVATE QUERY"]
    assert query["adjust_saved"] == [str(saved.pk)]
    assert query["sort"] == ["own:base:name"]
    before = type(saved).objects.count()
    rejected = client.post(ui["view_create_url"], {"operation": "create", "name": "Must not save"})
    assert rejected.status_code == 400
    assert type(saved).objects.count() == before


def test_unknown_field_filters_are_normalized(client, admin_user):
    client.force_login(admin_user)
    response = client.get(reverse("core:config_fieldtemplate_list"), {"field_type": "bogus", "is_active": "1"})
    assert response.status_code == 200
    assert response.context["selected_field_type"] == ""
    assert response.context["selected_active"] == ""
    assert parse_qs(response.context["pagination_params"]) == {"no_default": ["1"]}


def test_filter_requests_push_url_and_share_request_scope(client, admin_user):
    client.force_login(admin_user)
    html = Elements(client.get(reverse("core:config_fieldtemplate_list")).content)
    form = html.find("form", id="fieldtemplate-filters")[0]
    assert form["hx-push-url"] == "true"
    assert form["hx-sync"] == "this:replace"
    controls = [html.find("input", id="fieldtemplate-list-query")[0]]
    controls += [html.find("select", name=name)[0] for name in ("field_type", "is_active")]
    for control in controls:
        assert control["hx-include"] == "#fieldtemplate-filters"
        assert "hx-push-url" not in control
        assert "hx-sync" not in control


def test_filter_chips_keep_sort_and_other_conditions(client, admin_user):
    client.force_login(admin_user)
    response = client.get(
        reverse("core:config_fieldtemplate_list"),
        {"field_type": "number", "is_active": "false", "q": "Messung", "sort": "-own:base:name"},
        HTTP_HX_REQUEST="true",
    )
    html = Elements(response.content)
    link = html.find("a", **{"data-filter-key": "field_type"})[0]
    assert parse_qs(urlsplit(link["href"]).query) == {
        "is_active": ["false"],
        "q": ["Messung"],
        "sort": ["-own:base:name"],
    }
    assert html.find("form", id="fieldtemplate-filters", **{"hx-swap-oob": "outerHTML"})
    assert html.find("p", id="fieldtemplate-list-status", **{"hx-swap-oob": "innerHTML"})
