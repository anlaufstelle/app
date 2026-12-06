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


def test_editorial_column_back_link_uses_the_canonical_list_path(client, lead_user):
    client.force_login(lead_user)
    back = reverse("core:knowledge_editorial", query={"no_default": "1", "sort": "titel"}, fragment="results")
    editor = reverse("core:list_columns", args=["knowledge"], query={"back": f" {back}"})

    response = client.get(editor)

    assert response.status_code == 200
    assert response.context["back_url"] == back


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


def test_editorial_field_filters_span_all_article_types_without_choosing_one(
    client, facility, lead_user, assistant_user
):
    from urllib.parse import parse_qs, urlsplit

    from core.models import DocumentType
    from core.services.knowledge_schema import assign_knowledge_core_fields
    from core.services.saved_list_filters import restore_definition

    doc = ensure_knowledge_schema(facility)
    guide = DocumentType.objects.create(facility=facility, name="Anleitung", entity_type="knowledge")
    assign_knowledge_core_fields(guide)
    tags = FieldTemplate.objects.create(
        facility=facility,
        name="Textsorten",
        field_type="multi_select",
        is_filterable=True,
        options_json=[{"slug": value, "label": label} for value, label in (("a", "Alpha"), ("b", "Beta"), ("c", "C"))],
    )
    size = FieldTemplate.objects.create(facility=facility, name="Umfang", field_type="number", is_filterable=True)
    doc.fields.create(field_template=tags, sort_order=3)
    doc.fields.create(field_template=size, sort_order=4)
    guide.fields.create(field_template=tags, sort_order=3)
    base = {"artikel-kategorie": "checklisten", "artikel-inhalt": "Inhalt"}
    article = save_article(
        facility,
        lead_user,
        {**base, "artikel-titel": "Anleitung", tags.slug: ["c"], size.slug: "1"},
        document_type=doc,
        publish=True,
    )
    article = save_article(
        facility,
        lead_user,
        {**base, "artikel-titel": "Anleitung", tags.slug: ["b"], size.slug: "7"},
        article=article,
        expected_revision=article.latest_revision_id,
    )
    other = {**base, "artikel-titel": "Liste", tags.slug: ["a"], size.slug: "2"}
    save_article(facility, lead_user, other, document_type=doc)
    guided = save_article(
        facility, lead_user, {**base, "artikel-titel": "Merkblatt", tags.slug: ["b"]}, document_type=guide
    )
    tag_filter, size_filter = f"f.{tags.slug}", f"f.{size.slug}"
    editorial = reverse("core:knowledge_editorial")
    client.force_login(lead_user)

    plain = client.get(editorial)
    assert [control["name"] for control in plain.context["field_controls"]] == [tag_filter, size_filter]
    assert b'name="f.doc_type_origin"' not in plain.content
    filters = {tag_filter: ["a", "b"], size_filter + ".min": "5"}
    response = client.get(editorial, filters)
    assert list(response.context["page"]) == [article]
    tags_chip, size_chip = response.context["active_filters"]
    assert tags_chip["label"] == "Textsorten: Alpha, Beta"
    assert size_chip["label"] == "Umfang: ab 5"
    assert parse_qs(urlsplit(size_chip["remove_url"]).query) == {tag_filter: ["a", "b"]}
    assert f"{tag_filter}=a&{tag_filter}=b" in response.context["pagination_params"]
    assert set(client.get(editorial, {tag_filter: "b"}).context["page"]) == {article, guided}
    assert list(
        client.get(editorial, {"doc_type": guide.pk, tag_filter: "b", size_filter + ".min": "5"}).context["page"]
    ) == [guided]

    definition = make_definition("knowledge", filters, facility, lead_user)
    assert "doc_type" not in definition["params"]
    assert {entry["id"] for entry in definition["fields"]} == {str(tags.pk), str(size.pk)}
    assert restore_definition(definition, "knowledge", facility, lead_user) == (filters, True)
    created = client.post(response.context["saved_filter_ui"]["create_url"], {"operation": "create", "name": "Lang"})
    assert created.status_code == 302
    loaded = client.get(created.url)
    assert list(loaded.context["page"]) == [article]
    assert not loaded.context["saved_filter_ui"]["dirty"]

    # A changed type (origin marker) drops every field rule, also when switching to all types.
    for params in ({"doc_type": doc.pk, "f.doc_type_origin": guide.pk}, {"f.doc_type_origin": guide.pk}):
        switched = client.get(editorial, {**params, tag_filter: "b"})
        assert not [chip for chip in switched.context["active_filters"] if chip["key"].startswith("f.")]
    assert client.get(editorial, {"doc_type": "forged", tag_filter: "b"}).context["result_count"] == 3

    size.is_filterable = False
    size.save(update_fields=["is_filterable"])
    stale = client.get(
        reverse("core:saved_filter_load", args=["knowledge", loaded.context["saved_filter_ui"]["selected"].pk]),
        follow=True,
    )
    assert not stale.context["valid"]

    client.force_login(assistant_user)
    assert client.get(editorial, filters).status_code == 403


def test_editorial_cross_type_field_filter_never_offers_or_applies_an_encrypted_field(client, facility, lead_user):
    from core.models import DocumentType
    from core.services.knowledge_schema import assign_knowledge_core_fields

    doc = ensure_knowledge_schema(facility)
    guide = DocumentType.objects.create(facility=facility, name="Anleitung", entity_type="knowledge")
    assign_knowledge_core_fields(guide)
    secret = FieldTemplate.objects.create(
        facility=facility, name="Geheimstufe", field_type="number", is_filterable=True, is_encrypted=True
    )
    visible = FieldTemplate.objects.create(facility=facility, name="Umfang", field_type="number", is_filterable=True)
    for document_type in (doc, guide):
        document_type.fields.create(field_template=secret, sort_order=3)
        document_type.fields.create(field_template=visible, sort_order=4)
    base = {"artikel-kategorie": "checklisten", "artikel-inhalt": "Inhalt"}
    long_doc = save_article(
        facility, lead_user, {**base, "artikel-titel": "Lang", visible.slug: "8"}, document_type=doc
    )
    save_article(facility, lead_user, {**base, "artikel-titel": "Kurz", visible.slug: "1"}, document_type=guide)
    long_guide = save_article(
        facility, lead_user, {**base, "artikel-titel": "Lang 2", visible.slug: "9"}, document_type=guide
    )
    editorial = reverse("core:knowledge_editorial")
    secret_min = {f"f.{secret.slug}.min": "1"}
    client.force_login(lead_user)

    plain = client.get(editorial)
    assert [control["name"] for control in plain.context["field_controls"]] == [f"f.{visible.slug}"]
    assert f"f.{secret.slug}".encode() not in plain.content

    forged = client.get(editorial, secret_min)
    assert forged.context["result_count"] == plain.context["result_count"] == 3
    assert not [chip for chip in forged.context["active_filters"] if chip["key"].startswith("f.")]
    combined = client.get(editorial, {**secret_min, f"f.{visible.slug}.min": "5"})
    assert set(combined.context["page"]) == {long_doc, long_guide}
    assert [chip["key"] for chip in combined.context["active_filters"]] == [f"f.{visible.slug}.min"]
    with pytest.raises(ValidationError):
        make_definition("knowledge", secret_min, facility, lead_user)
