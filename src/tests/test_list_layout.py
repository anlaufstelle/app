"""Layout choices of personal lists and named views (Refs #2973)."""

from __future__ import annotations

import pytest
from django.core.exceptions import ValidationError
from django.test import RequestFactory
from django.urls import reverse

from core.forms.list_columns import ListColumnsForm
from core.models import PersonalListColumns
from core.services.list_columns import column_configuration, save_columns
from core.services.saved_list_filters import (
    decode_definition,
    make_view_definition,
    mutate_saved_filter,
    restore_definition,
    saved_filter_context,
    set_view_columns,
)

pytestmark = pytest.mark.django_db

KIND = "doctype"
COLUMNS = ["own:base:name", "own:base:is_active"]
DEFAULT_LAYOUT = {"quick_filters": [], "linked_columns": ["own:base:id"], "pinned_filters": []}


def _request(user, params=None):
    request = RequestFactory().get("/", params)
    request.user = user
    request.current_facility = user.facility
    request.session = {}
    return request


def _layout(**changes):
    return {**DEFAULT_LAYOUT, **changes}


def _saved_view(facility, user, **kwargs):
    definition = make_view_definition(KIND, {}, facility, user, COLUMNS, **kwargs)
    return mutate_saved_filter(facility, user, KIND, "create", name="View", definition=definition)


def test_a_list_without_layout_choices_stores_none(facility, lead_user):
    choice = {"quick_filters": ["status"]}
    columns = ["own:base:title"]

    saved = save_columns(facility, lead_user, "knowledge", columns, preference_id=None, revision=0, layout=choice)

    assert saved.layout == {}
    definition = make_view_definition("knowledge", {}, facility, lead_user, columns, layout=choice)
    assert "layout" not in definition
    assert not restore_definition({**definition, "layout": {}}, "knowledge", facility, lead_user)[1]


def test_personal_columns_store_the_normalized_layout_and_keep_it(facility, admin_user):
    saved = save_columns(
        facility,
        admin_user,
        KIND,
        COLUMNS,
        preference_id=None,
        revision=0,
        layout={"quick_filters": ["is_active", "unknown"], "other": 1},
    )

    assert saved.layout["quick_filters"] == ["is_active"]
    assert "other" not in saved.layout
    # A save without a layout, as sent by a form that never showed the choices, keeps it.
    save_columns(facility, admin_user, KIND, COLUMNS[:1], preference_id=saved.pk, revision=1)
    assert PersonalListColumns.objects.get(pk=saved.pk).layout == saved.layout


def test_a_named_view_carries_its_own_layout(facility, admin_user):
    PersonalListColumns.objects.create(facility=facility, owner=admin_user, list_kind=KIND, columns=COLUMNS)
    choice = {"quick_filters": ["is_active"], "linked_columns": ["own:base:name"]}
    definition = make_view_definition(KIND, {}, facility, admin_user, COLUMNS, layout=choice)

    assert definition["layout"] == _layout(**choice)
    assert restore_definition(definition, KIND, facility, admin_user)[1]
    tampered = {**definition, "layout": {**definition["layout"], "other": 1}}
    assert not restore_definition(tampered, KIND, facility, admin_user)[1]

    saved = mutate_saved_filter(facility, admin_user, KIND, "create", name="View", definition=definition)
    request = _request(admin_user, {"saved": str(saved.pk)})
    assert column_configuration(request, KIND)["layout"] == _layout(**choice)
    assert not saved_filter_context(request, KIND, {})["saved_filter_ui"]["dirty"]


def test_a_view_saved_without_a_layout_shows_the_defaults(facility, admin_user):
    saved = _saved_view(facility, admin_user)
    assert "layout" not in decode_definition(saved)

    request = _request(admin_user, {"saved": str(saved.pk)})

    assert column_configuration(request, KIND)["layout"] == DEFAULT_LAYOUT


def test_a_view_draft_keeps_the_layout_until_the_view_is_saved(facility, admin_user):
    saved = _saved_view(facility, admin_user)
    request = _request(admin_user, {"saved": str(saved.pk)})

    set_view_columns(request, KIND, COLUMNS[:1], saved.revision, layout={"quick_filters": ["is_active"]})

    config = column_configuration(request, KIND)
    assert [column["key"] for column in config["columns"]] == COLUMNS[:1]
    assert config["layout"]["quick_filters"] == ["is_active"]
    assert saved_filter_context(request, KIND, {})["saved_filter_ui"]["dirty"]
    saved.refresh_from_db()
    assert "layout" not in decode_definition(saved)
    # A manipulated draft is refused instead of being applied.
    request.session["list_view_columns"][KIND]["layout"]["quick_filters"] = ["unknown"]
    with pytest.raises(ValidationError):
        column_configuration(request, KIND)


def test_the_form_offers_layout_fields_only_with_choices():
    catalogue = {
        "own:base:name": {"key": "own:base:name", "label": "Name"},
        "own:base:slug": {"key": "own:base:slug", "label": "Slug", "linkable": False},
    }

    plain = ListColumnsForm(catalogue=catalogue, stored_columns=[])
    assert "quick_filters" not in plain.fields and "linked_columns" not in plain.fields
    form = ListColumnsForm(
        catalogue=catalogue, stored_columns=[], choose_links=True, quick_choices=[("is_active", "Status")]
    )
    assert form.fields["quick_filters"].choices == [("is_active", "Status")]
    assert form.fields["linked_columns"].choices == [("own:base:name", "Name")]


def test_the_editor_changes_the_layout_only_from_a_form_that_showed_it(client, admin_user):
    client.force_login(admin_user)
    url = reverse("core:list_columns", kwargs={"list_kind": KIND})
    page = client.get(url).content.decode()
    assert 'name="layout_present"' in page and 'name="quick_filters"' in page
    data = {"columns": COLUMNS, "revision": "0", "operation": "save"}
    chosen = {"layout_present": "1", "quick_filters": ["is_active"]}

    assert client.post(url, {**data, **chosen}).status_code == 302
    preference = PersonalListColumns.objects.get(owner=admin_user, list_kind=KIND)
    assert preference.layout["quick_filters"] == ["is_active"]

    # A reordering step keeps the ticked choice on the page before anything is saved.
    current = {**data, "preference_id": str(preference.pk), "revision": "1"}
    step = client.post(url, {**current, **chosen, "operation": "down:0"})
    assert "is_active" in step.context["form"]["quick_filters"].value()
    preference.refresh_from_db()
    assert preference.revision == 1

    assert client.post(url, current).status_code == 302
    preference.refresh_from_db()
    assert preference.revision == 2 and preference.layout["quick_filters"] == ["is_active"]
    assert client.post(url, {**current, "revision": "2", "layout_present": "1"}).status_code == 302
    preference.refresh_from_db()
    assert preference.layout["quick_filters"] == []
