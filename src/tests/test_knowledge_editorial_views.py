from urllib.parse import urlencode

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from core.models import DocumentTypeField, FieldTemplate
from core.services.knowledge import archive_article, save_article
from core.services.knowledge_schema import ensure_knowledge_schema
from core.services.list_columns import column_catalogue, save_columns
from core.services.saved_list_filters import (
    decode_definition,
    make_definition,
    make_view_definition,
    mutate_saved_filter,
)
from tests.test_a11y_board_navigation import TreeParser

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("custom_columns", [False, True])
@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize(
    ("filters", "message"),
    [
        ({}, "Es gibt noch keine Artikel."),
        ({"q": "fehlender Artikel"}, "Keine passenden Artikel gefunden."),
        ({"status": "draft"}, "Keine passenden Artikel gefunden."),
    ],
)
def test_editorial_empty_state(client, facility, lead_user, custom_columns, partial, filters, message):
    if custom_columns:
        save_columns(facility, lead_user, "knowledge", ["own:base:title"], preference_id=None, revision=0)
    if filters:
        save_article(
            facility,
            lead_user,
            {"artikel-titel": "Veröffentlicht", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Inhalt"},
            publish=True,
        )
    client.force_login(lead_user)
    headers = {"HX-Request": "true", "HX-Target": "knowledge-results"} if partial else {}
    response = client.get(reverse("core:knowledge_editorial"), filters, headers=headers)

    assert response.status_code == 200
    assert b'<table class="list-table' not in response.content
    assert message in response.content.decode()
    assert reverse("core:knowledge_create").encode() in response.content
    assert (b"data-filter-clear-all=" in response.content) is bool(filters)


def test_editorial_views_filter_sort_and_show_custom_fields_and_creators(client, facility, lead_user, admin_user):
    document_type = ensure_knowledge_schema(facility)
    priority = FieldTemplate.objects.create(
        facility=facility, name="Fachpriorität", field_type="number", is_filterable=True
    )
    DocumentTypeField.objects.create(document_type=document_type, field_template=priority)
    admin_user.display_name = "Artikelautorin"
    admin_user.save(update_fields=["display_name"])

    base = {"artikel-kategorie": "ablaeufe", "artikel-inhalt": "Inhalt"}
    lower = save_article(
        facility,
        lead_user,
        {**base, "artikel-titel": "Früher", priority.slug: "2"},
        document_type=document_type,
    )
    higher = save_article(
        facility,
        admin_user,
        {**base, "artikel-titel": "Später", priority.slug: "10"},
        document_type=document_type,
    )
    field_column = f"own:field:{priority.pk}"
    column_keys = ["own:base:title", "own:base:created_by", field_column]
    catalogue = column_catalogue(facility, lead_user, "knowledge")
    assert all(key in catalogue for key in column_keys)
    save_columns(facility, lead_user, "knowledge", column_keys, preference_id=None, revision=0)
    conditions = {"doc_type": str(document_type.pk), f"f.{priority.slug}.min": "2", "sort": "-" + field_column}
    definition = make_view_definition("knowledge", conditions, facility, lead_user, column_keys)
    saved = mutate_saved_filter(facility, lead_user, "knowledge", "create", name="Fachübersicht", definition=definition)

    client.force_login(lead_user)
    response = client.get(reverse("core:saved_filter_load", kwargs={"list_kind": "knowledge", "pk": saved.pk}))
    assert response.status_code == 302
    response = client.get(response.url)
    assert list(response.context["page"]) == [higher, lower]
    body = response.content.decode()
    assert "Artikelautorin" in body
    assert "Fachpriorität" in body
    assert "Fachübersicht" in body
    assert "Auswahl prüfen" in body
    assert body.count("data-list-bulk-item") >= 2
    rendered = TreeParser(body).root
    for article in (higher, lower):
        target = reverse("core:knowledge_edit", args=[article.pk])
        assert body.count(f'href="{target}"') == 1
        link = rendered.find(f'.//a[@href="{target}"][@data-testid="editorial-column-link"]')
        assert link is not None
        assert "".join(link.itertext()).strip() == article.latest_revision.title


def test_editorial_saved_conditions_reject_unavailable_fields_and_non_editors(facility, lead_user, assistant_user):
    document_type = ensure_knowledge_schema(facility)
    with pytest.raises(ValidationError):
        make_definition("knowledge", {"doc_type": str(document_type.pk), "f.unbekannt": "1"}, facility, lead_user)
    with pytest.raises(PermissionDenied):
        column_catalogue(facility, assistant_user, "knowledge")


def test_editorial_default_actions_and_personal_column_links(client, facility, lead_user):
    base = {"artikel-kategorie": "ablaeufe", "artikel-inhalt": "Inhalt"}
    published = save_article(facility, lead_user, {**base, "artikel-titel": "Aktiver Artikel"}, publish=True)
    archived = save_article(facility, lead_user, {**base, "artikel-titel": "Alter Artikel"})
    archive_article(archived, lead_user, expected_revision=archived.latest_revision_id)
    client.force_login(lead_user)
    editorial = reverse("core:knowledge_editorial")
    editor = reverse("core:list_columns", args=["knowledge"])
    edit_url = reverse("core:knowledge_edit", args=[published.pk])
    public_url = reverse("core:knowledge_detail", args=[published.pk])
    reactivate_url = reverse("core:knowledge_reactivate", args=[archived.pk])

    default = client.get(editorial).content.decode()
    assert f'href="{edit_url}"' in default
    assert 'data-label="Aktionen"' in default
    assert f'href="{public_url}"' in default
    assert f'href="{reactivate_url}"' in default
    response = client.post(
        editor,
        {
            "operation": "save",
            "revision": 0,
            "columns": ["own:base:title", "own:base:category"],
            "linked_columns_present": "1",
            "linked_columns": ["own:base:category"],
        },
        follow=True,
    )
    assert response.status_code == 200
    row = response.context["list_columns"]["rows"][0]
    assert [cell["article_link"] for cell in row["cells"]] == [False, True]
    assert not row["show_open_action"]
    assert 'name="linked_columns"' in client.get(editor).content.decode()


def test_editorial_named_view_saves_empty_links_and_keeps_legacy_view_valid(client, facility, lead_user):
    save_article(
        facility,
        lead_user,
        {"artikel-titel": "Entwurf", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Inhalt"},
    )
    columns = ["own:base:title"]
    definition = make_view_definition("knowledge", {}, facility, lead_user, columns)
    saved = mutate_saved_filter(facility, lead_user, "knowledge", "create", name="Übersicht", definition=definition)
    client.force_login(lead_user)
    back = client.get(reverse("core:saved_filter_load", args=["knowledge", saved.pk])).url
    original = client.get(back)
    assert original.status_code == 200
    assert not original.context["saved_filter_ui"]["dirty"]

    params = {"saved": str(saved.pk), "saved_revision": 1}
    editor = reverse("core:list_columns", args=["knowledge"], query={**params, "back": back})
    response = client.post(
        editor, {"operation": "save", "revision": 1, "columns": columns, "linked_columns_present": "1"}, follow=True
    )
    assert response.context["saved_filter_ui"]["dirty"]
    assert response.context["list_columns"]["rows"][0]["show_open_action"]
    assert 'data-testid="editorial-open"' in response.content.decode()

    save_url = reverse("core:saved_filter_edit", args=["knowledge", saved.pk]) + "?" + urlencode(params)
    assert client.post(save_url, {"name": "Übersicht", "operation": "overwrite", "revision": 1}).status_code == 302
    saved.refresh_from_db()
    assert decode_definition(saved)["linked_columns"] == []
    loaded = client.get(reverse("core:saved_filter_load", args=["knowledge", saved.pk]), follow=True)
    assert not loaded.context["saved_filter_ui"]["dirty"]
    assert loaded.context["list_columns"]["rows"][0]["show_open_action"]
