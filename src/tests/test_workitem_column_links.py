"""Task cards use personal and named column links on full and partial responses."""

from urllib.parse import urlencode, urlsplit

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import WorkItem

pytestmark = pytest.mark.django_db


def _row(response, item):
    return response.content.decode().split(f'id="workitem-{item.pk}"', 1)[1].split('id="workitem-', 1)[0]


def test_inbox_column_links_and_per_card_open_action(client, staff_user, facility):
    dated = WorkItem.objects.create(
        facility=facility, created_by=staff_user, title="Mit Termin", due_date=timezone.localdate()
    )
    undated = WorkItem.objects.create(facility=facility, created_by=staff_user, title="Ohne Termin")
    client.force_login(staff_user)
    inbox = reverse("core:workitem_inbox")
    dated_url = reverse("core:workitem_detail", args=[dated.pk])
    undated_url = reverse("core:workitem_detail", args=[undated.pk])
    editor_url = reverse("core:list_columns", kwargs={"list_kind": "workitems"})

    initial = client.get(inbox)
    assert editor_url in initial.content.decode()
    assert f'href="{dated_url}"' in _row(initial, dated)

    response = client.post(
        editor_url,
        {
            "operation": "save",
            "revision": 0,
            "columns": ["own:base:title", "own:base:due_date"],
            "layout_present": "1",
            "linked_columns_present": "1",
            "linked_columns": ["own:base:due_date"],
        },
    )
    assert response.status_code == 302
    for response in (client.get(inbox), client.get(inbox, HTTP_HX_REQUEST="true")):
        assert f'href="{dated_url}"' in _row(response, dated)
        assert "Fällig:" in _row(response, dated)
        assert "Öffnen" not in _row(response, dated)
        assert f'href="{undated_url}"' in _row(response, undated)
        assert "Öffnen" in _row(response, undated)
        assert 'name="workitem_ids"' in _row(response, undated)

    update = client.post(
        reverse("core:workitem_status_update", args=[undated.pk]),
        {"status": "in_progress"},
        HTTP_HX_REQUEST="true",
    )
    assert update.status_code == 200
    assert "Öffnen" in _row(update, undated)


@pytest.mark.usefixtures("_encryption_key")
def test_named_view_keeps_column_links_and_all_assignments(client, staff_user, lead_user, facility):
    assigned = WorkItem.objects.create(
        facility=facility, created_by=lead_user, assigned_to=lead_user, title="Aufgabe der Leitung"
    )
    own = WorkItem.objects.create(facility=facility, created_by=staff_user, title="Eigene Aufgabe")
    client.force_login(staff_user)
    inbox = reverse("core:workitem_inbox")
    assert assigned not in client.get(inbox).context["open_items"]

    create_url = reverse("core:saved_filter_create", kwargs={"list_kind": "workitems"})
    create = client.post(
        create_url + "?definition_kind=view&assigned_to=all",
        {"operation": "create", "name": "Alle Aufgaben"},
    )
    assert create.status_code == 302
    loaded = client.get(create.url)
    assert assigned in loaded.context["open_items"]
    assert loaded.context["selected_assigned_to"] == ""
    assert not loaded.context["saved_filter_ui"]["dirty"]

    menu = loaded.context["list_columns"]["configure_url"]
    saved_filter_ui = loaded.context["saved_filter_ui"]
    edit = client.post(
        menu,
        {
            "operation": "save",
            "revision": saved_filter_ui["revision"],
            "columns": ["own:base:title"],
            "layout_present": "1",
            "linked_columns_present": "1",
        },
    )
    assert edit.status_code == 302
    draft = client.get(edit.url)
    assert draft.context["saved_filter_ui"]["dirty"]
    save = client.post(
        draft.context["saved_filter_ui"]["edit_url"],
        {"operation": "overwrite", "name": "Alle Aufgaben", "revision": saved_filter_ui["revision"]},
    )
    assert save.status_code == 302

    view_query = urlsplit(save.url).query
    with_view = client.get(inbox + "?" + view_query, HTTP_HX_REQUEST="true")
    without_view = client.get(inbox + "?" + urlencode({"assigned_to": "all"}))
    assert "Öffnen" in _row(with_view, assigned)
    assert "Öffnen" not in _row(without_view, assigned)

    partial = client.post(
        reverse("core:workitem_status_update", args=[own.pk]),
        {"status": "in_progress"},
        HTTP_HX_REQUEST="true",
        HTTP_HX_CURRENT_URL=save.url,
    )
    assert partial.status_code == 200
    assert "Öffnen" in _row(partial, own)
