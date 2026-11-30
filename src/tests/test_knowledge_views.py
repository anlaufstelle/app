"""The knowledge views distinguish drafts, publications and facility access."""

import re
from html import unescape

import pytest
from django.urls import reverse

from core.models import DocumentType, DocumentTypeField, FieldTemplate, KnowledgeArticle, PersonalListColumns
from core.services.knowledge import archive_article, save_article
from core.services.knowledge_schema import assign_knowledge_core_fields, ensure_knowledge_schema

pytestmark = pytest.mark.django_db


def test_editorial_creator_is_optional_and_stays_with_the_original_author(
    client, facility, lead_user, admin_user, assistant_user
):
    from tests.test_a11y_board_navigation import TreeParser

    values = {"artikel-titel": "Anleitung", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Abschnitt"}
    article = save_article(facility, lead_user, values)
    previous_draft = article.draft_revision_id
    save_article(facility, admin_user, values, article=article, expected_revision=previous_draft)
    assert not article.revisions.filter(pk=previous_draft).exists()

    editorial = reverse("core:knowledge_editorial")
    editor = reverse("core:list_columns", kwargs={"list_kind": "knowledge"})
    client.force_login(assistant_user)
    assert client.get(editor).status_code == 403
    client.force_login(lead_user)
    assert 'data-label="Erstellt von"' not in client.get(editorial).content.decode()
    response = client.post(editor, {"columns": ["own:base:created_by"], "operation": "save", "revision": 0})
    assert response.status_code == 302

    def author_cell():
        root = TreeParser(client.get(editorial).content.decode()).root
        return root.find('.//td[@data-label="Erstellt von"]//span[@data-cell-state]')

    assert author_cell().text.strip() == str(lead_user)
    article.created_by = None
    article.save(update_fields=["created_by"])
    assert author_cell().text.strip() == "Nicht angegeben"

    form = client.get(editor).context["form"]
    response = client.post(
        editor,
        {"operation": "reset", "revision": form["revision"].value(), "preference_id": form["preference_id"].value()},
    )
    assert response.status_code == 302
    assert author_cell() is None


def test_editorial_link_falls_back_only_for_rows_with_no_usable_cell(client, facility, lead_user):
    from tests.test_a11y_board_navigation import TreeParser

    fields = {"artikel-kategorie": "ablaeufe", "artikel-inhalt": "Abschnitt"}
    with_creator = save_article(facility, lead_user, {**fields, "artikel-titel": "Mit Autor"})
    without_creator = save_article(facility, lead_user, {**fields, "artikel-titel": "Ohne Autor"})
    KnowledgeArticle.objects.filter(pk=without_creator.pk).update(created_by=None)
    PersonalListColumns.objects.create(
        facility=facility,
        owner=lead_user,
        list_kind="knowledge",
        columns=["own:base:title", "own:base:created_by", "own:base:status"],
        linked_columns=["own:base:created_by"],
    )
    client.force_login(lead_user)
    response = client.get(reverse("core:knowledge_editorial"))
    table = TreeParser(response.content.decode()).root.find('.//table[@aria-label="Redaktion"]')
    assert table is not None
    rows = table.findall("tbody/tr")
    for row, article, location in (
        (rows[0], with_creator, "Erstellt von"),
        (rows[1], without_creator, "Aktionen"),
    ):
        url = reverse("core:knowledge_edit", args=[article.pk])
        assert row.find(f'td[@data-label="{location}"]//a[@href="{url}"]') is not None
        assert len(row.findall(f'.//a[@href="{url}"]')) == 1

    preference = PersonalListColumns.objects.get(owner=lead_user, list_kind="knowledge")
    preference.linked_columns = ["own:base:status"]
    preference.save(update_fields=["linked_columns"])
    response = client.get(reverse("core:knowledge_editorial"))
    table = TreeParser(response.content.decode()).root.find('.//table[@aria-label="Redaktion"]')
    for row, article in zip(table.findall("tbody/tr"), [with_creator, without_creator], strict=True):
        url = reverse("core:knowledge_edit", args=[article.pk])
        assert row.find(f'td[@data-label="Status"]//a[@href="{url}"]') is not None
        assert len(row.findall(f'.//a[@href="{url}"]')) == 1


def test_knowledge_publication_flow(client, lead_user, assistant_user):
    index = reverse("core:knowledge_index")
    create = reverse("core:knowledge_create")
    client.force_login(lead_user)
    response = client.get(create)
    assert response.status_code == 200
    form = response.context["form"]
    category = next(value for value, _ in form.fields["artikel-kategorie"].choices if value)
    article = {
        "artikel-titel": "Erste Handlungsanleitung",
        "artikel-kategorie": category,
        "artikel-inhalt": "## Beginn\n\nEinstieg\n\n## Rückruf\n\nRückrufplan",
    }
    response = client.post(create, {**article, "action": "draft"})
    assert response.status_code == 303
    editor = response["Location"]
    response = client.get(editor)
    article_id = response.context["article"].pk
    detail = reverse("core:knowledge_detail", args=[article_id])
    revision = response.context["form"]["revision"].value()

    client.force_login(assistant_user)
    assert client.get(index).status_code == 200
    assert client.get(detail).status_code == 404
    assert client.get(editor).status_code == 403

    client.force_login(lead_user)
    response = client.post(editor, {**article, "revision": revision, "action": "publish"})
    assert response.status_code == 303
    assert response["Location"] == detail
    stale = client.post(editor, {**article, "revision": revision, "action": "publish"})
    assert stale.status_code == 409
    assert stale.context["form"]["artikel-inhalt"].value() == article["artikel-inhalt"]

    client.force_login(assistant_user)
    assert b"Erste Handlungsanleitung" in client.get(index, {"q": "Rückrufplan"}).content
    partial = client.get(
        index,
        {"q": "Rückrufplan"},
        headers={"HX-Request": "true", "HX-Target": "knowledge-results"},
    )
    assert b"Erste Handlungsanleitung" in partial.content
    assert b"<html" not in partial.content
    assert b'hx-swap-oob="innerHTML"' in partial.content
    response = client.get(detail)
    assert response.status_code == 200
    assert b'id="abschnitt-beginn"' in response.content
    assert b'href="#abschnitt-beginn"' in response.content

    client.force_login(lead_user)
    archive = reverse("core:knowledge_archive", args=[article_id])
    response = client.get(archive)
    revision = response.context["article"].latest_revision.pk
    assert client.post(archive, {"revision": revision}).status_code == 303
    assert client.get(detail).status_code == 200
    stale = client.post(editor, {**article, "revision": revision, "action": "draft"})
    assert stale.status_code == 409
    assert stale.context["form"]["artikel-inhalt"].value() == article["artikel-inhalt"]
    assert client.get(reverse("core:knowledge_history", args=[article_id])).status_code == 200


def test_knowledge_urls_do_not_reveal_foreign_articles(client, lead_user, foreign_knowledge_article):
    client.force_login(lead_user)
    for route in (
        "knowledge_detail",
        "knowledge_edit",
        "knowledge_history",
        "knowledge_archive",
        "knowledge_reactivate",
    ):
        assert client.get(reverse(f"core:{route}", args=[foreign_knowledge_article.pk])).status_code == 404


def test_editorial_default_table_lists_current_titles_and_keeps_search_scoped(
    client, facility, lead_user, assistant_user, foreign_knowledge_article
):
    def article(title, *, publish=False):
        return save_article(
            facility,
            lead_user,
            {"artikel-titel": title, "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Abschnitt"},
            publish=publish,
        )

    current = article("Zweiter Artikel", publish=True)
    draft = article("Erster Artikel")
    url = reverse("core:knowledge_editorial")
    client.force_login(lead_user)
    overview = client.get(url)
    assert b'class="list-table' in overview.content
    assert overview.content.index(b"Erster Artikel") < overview.content.index(b"Zweiter Artikel")
    editor = reverse("core:knowledge_edit", args=[draft.pk])
    html = overview.content.decode()
    assert html.count(f'href="{editor}"') == 1
    assert 'data-testid="editorial-column-link">Erster Artikel</a>' in html
    assert "data-list-bulk-item" in html
    assert b'data-testid="list-footer"' in overview.content
    assert str(foreign_knowledge_article.pk).encode() not in overview.content

    filtered = client.get(
        url,
        {"q": "erster"},
        headers={"HX-Request": "true", "HX-Target": "knowledge-results"},
    )
    assert b'class="list-table' in filtered.content
    assert b"Erster Artikel" in filtered.content
    assert str(current.pk).encode() not in filtered.content
    assert b"<html" not in filtered.content

    client.force_login(assistant_user)
    assert client.get(url).status_code == 403


def test_history_handles_published_revisions_without_an_author(client, facility, lead_user):
    article = save_article(
        facility,
        lead_user,
        {"artikel-titel": "Gefüllte Versionshistorie", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Inhalt"},
        publish=True,
    )
    article.revisions.update(created_by=None)
    client.force_login(lead_user)
    history = reverse("core:knowledge_history", args=[article.pk])
    response = client.get(history, {"version": article.published_revision_id})
    assert response.status_code == 200
    assert "Gefüllte Versionshistorie" in response.content.decode()


def test_editorial_filters_current_status_and_category(client, facility, lead_user, monkeypatch):
    values = {
        "artikel-titel": "Anleitung",
        "artikel-kategorie": "ablaeufe",
        "artikel-inhalt": "Inhalt",
    }
    revised = save_article(facility, lead_user, values, publish=True)
    revised = save_article(
        facility,
        lead_user,
        {**values, "artikel-kategorie": "checklisten"},
        article=revised,
        expected_revision=revised.latest_revision_id,
    )
    draft = save_article(facility, lead_user, {**values, "artikel-kategorie": "checklisten"})
    published = save_article(facility, lead_user, values, publish=True)
    archived = save_article(facility, lead_user, values)
    archive_article(archived, lead_user, expected_revision=archived.latest_revision_id)

    client.force_login(lead_user)
    url = reverse("core:knowledge_editorial")
    for status, expected in (("draft", draft), ("published", published), ("revision", revised), ("archived", archived)):
        response = client.get(url, {"status": status})
        assert list(response.context["page"]) == [expected]

    response = client.get(
        url,
        {"status": "revision", "category": "checklisten", "q": "Anlei"},
        headers={"HX-Request": "true", "HX-Target": "knowledge-results"},
    )
    assert list(response.context["page"]) == [revised]
    assert response.context["pagination_params"] == "q=Anlei&status=revision&category=checklisten"
    assert b'role="status"' in response.content and b'hx-swap-oob="innerHTML"' in response.content
    assert b"<html" not in response.content
    chips = {chip["key"]: chip["remove_url"] for chip in response.context["active_filters"]}
    assert chips["status"] == f"{url}?q=Anlei&category=checklisten"
    assert chips["category"] == f"{url}?q=Anlei&status=revision"
    assert chips["q"] == f"{url}?status=revision&category=checklisten"
    assert client.get(url, {"status": "forged", "category": "unknown"}).context["result_count"] == 4

    monkeypatch.setattr("core.views.knowledge.DEFAULT_PAGE_SIZE", 1)
    first_page = client.get(url, {"category": "checklisten"})
    assert "?page=2&category=checklisten" in unescape(first_page.content.decode())
    second_page = client.get(url, {"category": "checklisten", "page": 2})
    assert second_page.context["page"].number == 2
    assert second_page.context["result_count"] == 2


def test_article_type_changes_confirm_exact_fields_and_preserve_shared_values(client, facility, lead_user):
    first = ensure_knowledge_schema(facility)
    second = DocumentType.objects.create(facility=facility, name="Checkliste", entity_type="knowledge")
    assign_knowledge_core_fields(second)
    for name in ("Erste Angabe", "Zweite Angabe"):
        field = FieldTemplate.objects.create(facility=facility, name=name)
        DocumentTypeField.objects.create(document_type=first, field_template=field)
    field = FieldTemplate.objects.create(
        facility=facility,
        name="Stationen",
        field_type="multi_select",
        options_json=[{"slug": "telefon", "label": "Telefon"}, {"slug": "vor-ort", "label": "Vor Ort"}],
    )
    DocumentTypeField.objects.create(document_type=second, field_template=field)
    client.force_login(lead_user)
    url = reverse("core:knowledge_create")
    payload = {
        "artikel-titel": "Titel aus dem Entwurf",
        "artikel-kategorie": "checklisten",
        "artikel-inhalt": "Test",
        "document_type": second.pk,
        "__article_fields_type": first.pk,
        "erste-angabe": "Vorhanden",
    }

    response = client.post(url, {**payload, "action": "load_fields"})
    assert response.context["type_change"].lost_fields == ("Erste Angabe",)
    first_confirmation = response.context["type_change"].confirmation
    response = client.post(
        url,
        {
            **payload,
            "zweite-angabe": "Eben ergänzt",
            "action": "confirm_type",
            "__article_type_confirmation": first_confirmation,
        },
    )
    assert set(response.context["type_change"].lost_fields) == {"Erste Angabe", "Zweite Angabe"}
    response = client.post(
        url,
        {
            **payload,
            "zweite-angabe": "Eben ergänzt",
            "action": "confirm_type",
            "__article_type_confirmation": response.context["type_change"].confirmation,
        },
    )
    assert "stationen" in response.context["form"].fields
    assert response.context["form"]["artikel-titel"].value() == payload["artikel-titel"]
    assert "erste-angabe" not in response.context["form"].fields
    assert not KnowledgeArticle.objects.for_facility(facility).exists()

    response = client.post(
        url,
        {**payload, "__article_fields_type": second.pk, "action": "publish", "stationen": ["telefon", "vor-ort"]},
    )
    assert response.status_code == 303
    article = KnowledgeArticle.objects.for_facility(facility).get()
    assert article.document_type == second
    assert "erste-angabe" not in article.published_revision.data_json
    rendered = client.get(response.url).content.decode()
    assert "Telefon\nVor Ort" in rendered
    assert "['Telefon', 'Vor Ort']" not in rendered


def test_article_type_change_htmx_loads_the_selected_type(client, facility, lead_user):
    ensure_knowledge_schema(facility)
    second = DocumentType.objects.create(facility=facility, name="Checkliste", entity_type="knowledge")
    assign_knowledge_core_fields(second)
    field = FieldTemplate.objects.create(facility=facility, name="Abschnitt")
    DocumentTypeField.objects.create(document_type=second, field_template=field)
    client.force_login(lead_user)
    response = client.post(
        reverse("core:knowledge_create"),
        {"document_type": second.pk, "action": "load_fields", "artikel-titel": "Titel"},
        headers={"HX-Request": "true", "HX-Target": "knowledge-editor"},
    )
    assert response.status_code == 200
    assert b"<html" not in response.content
    assert b'name="abschnitt"' in response.content
    assert b'value="Titel"' in response.content


ARTICLE_CORE = {"artikel-titel": "Titel", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Text"}


def test_unticked_checkbox_is_neither_stored_nor_lost_on_a_type_change(client, facility, lead_user):
    """Refs #2994: a checkbox nobody ticked holds no input worth confirming or keeping."""
    first = ensure_knowledge_schema(facility)
    second = DocumentType.objects.create(facility=facility, name="Checkliste", entity_type="knowledge")
    assign_knowledge_core_fields(second)
    flag = FieldTemplate.objects.create(facility=facility, name="Geprüft", field_type="boolean")
    assignment = DocumentTypeField.objects.create(document_type=first, field_template=flag)
    client.force_login(lead_user)
    url = reverse("core:knowledge_create")

    response = client.post(
        url, {**ARTICLE_CORE, "document_type": second.pk, "__article_fields_type": first.pk, "action": "load_fields"}
    )
    assert response.context["type_change"].lost_fields == ()

    response = client.post(
        url, {**ARTICLE_CORE, "document_type": first.pk, "__article_fields_type": first.pk, "action": "publish"}
    )
    assert response.status_code == 303
    article = KnowledgeArticle.objects.for_facility(facility).get()
    assert flag.slug not in article.published_revision.data_json
    assignment.delete()


def test_a_field_saved_empty_can_still_leave_the_type(client, admin_user, lead_user, facility):
    """Refs #2994: an article saved with an untouched field does not pin that field to its type."""
    article_type = ensure_knowledge_schema(facility)
    note = FieldTemplate.objects.create(facility=facility, name="Hinweis", field_type="text")
    detail = reverse("core:config_doctype_detail", args=[article_type.pk])
    client.force_login(admin_user)
    add = reverse("core:config_doctype_field_add", args=[article_type.pk])
    assert client.post(add, {"field_template": note.pk}).url == detail
    assignment = article_type.fields.get(field_template=note)

    client.force_login(lead_user)
    response = client.post(reverse("core:knowledge_create"), {**ARTICLE_CORE, note.slug: "", "action": "publish"})
    assert response.status_code == 303
    assert note.slug not in KnowledgeArticle.objects.for_facility(facility).get().published_revision.data_json

    client.force_login(admin_user)
    remove = reverse("core:config_doctype_field_remove", args=[article_type.pk, assignment.pk])
    client.post(remove)
    assert not article_type.fields.filter(field_template=note).exists()


def test_a_second_type_created_while_writing_keeps_the_input_unsaved(client, facility, lead_user):
    """Refs #2994: the form was opened with one type; saving now asks for a type instead of guessing."""
    first = ensure_knowledge_schema(facility)
    note = FieldTemplate.objects.create(facility=facility, name="Notiz", field_type="text")
    DocumentTypeField.objects.create(document_type=first, field_template=note)
    client.force_login(lead_user)
    url = reverse("core:knowledge_create")
    assert 'name="document_type"' not in client.get(url).content.decode()
    second = DocumentType.objects.create(facility=facility, name="Checkliste", entity_type="knowledge")
    assign_knowledge_core_fields(second)

    response = client.post(
        url, {**ARTICLE_CORE, note.slug: "Wichtig", "__article_fields_type": first.pk, "action": "publish"}
    )

    assert response.status_code == 400
    assert not KnowledgeArticle.objects.for_facility(facility).exists()
    assert response.context["form"][note.slug].value() == "Wichtig"
    assert response.context["form"]["artikel-titel"].value() == ARTICLE_CORE["artikel-titel"]
    assert 'name="document_type"' in response.content.decode()


@pytest.mark.parametrize("several_types", [False, True])
def test_enter_in_the_editor_saves_a_draft(client, facility, lead_user, several_types):
    """Refs #2994: browsers submit with the first submit button, so it must save, not reload the fields."""
    ensure_knowledge_schema(facility)
    if several_types:
        second = DocumentType.objects.create(facility=facility, name="Checkliste", entity_type="knowledge")
        assign_knowledge_core_fields(second)
    client.force_login(lead_user)

    content = client.get(reverse("core:knowledge_create")).content.decode()
    form = content[content.index('id="knowledge-editor"') :]
    form = form[: form.index("</form>")]

    assert re.search(r'<button type="submit" name="action" value="(\w+)"', form)[1] == "draft"
    assert ('value="load_fields"' in form) is several_types


def test_knowledge_editor_responses_vary_on_htmx_headers(client, facility, lead_user):
    ensure_knowledge_schema(facility)
    second = DocumentType.objects.create(facility=facility, name="Checkliste", entity_type="knowledge")
    assign_knowledge_core_fields(second)
    client.force_login(lead_user)
    create = reverse("core:knowledge_create")
    headers = {"HX-Request": "true", "HX-Target": "knowledge-editor"}
    load_fields = {"document_type": second.pk, "action": "load_fields", "artikel-titel": "Titel"}

    for response in (
        client.get(create),
        client.get(create, headers=headers),
        client.post(create, load_fields, headers=headers),
    ):
        assert response.status_code == 200
        assert {"HX-Request", "HX-Target"} <= set(response["Vary"].split(", "))


@pytest.mark.parametrize("publish", [False, True])
def test_archived_article_can_be_read_by_editors_before_reactivating_its_previous_state(
    client, facility, lead_user, assistant_user, publish
):
    article = save_article(
        facility,
        lead_user,
        {"artikel-titel": "Archivdemo", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Demo"},
        publish=publish,
    )
    revision = article.latest_revision_id
    article.revisions.update(created_by=None)
    article = archive_article(article, lead_user, expected_revision=revision)
    editorial = reverse("core:knowledge_editorial")
    editor = reverse("core:knowledge_edit", args=[article.pk])
    history = reverse("core:knowledge_history", args=[article.pk])
    detail = reverse("core:knowledge_detail", args=[article.pk])
    client.force_login(lead_user)
    content = client.get(editorial, {"q": "Archivdemo"}).content.decode()
    assert "Archivdemo" in content and "Archiviert" in content
    assert f'href="{editor}"' not in content
    assert f'href="{detail}"' in content
    response = client.get(detail)
    assert response.status_code == 200
    assert f'href="{editor}"' not in response.content.decode()
    assert f'href="{history}"' in response.content.decode()
    assert b"Archiviert" in response.content
    assert client.get(history).status_code == 200
    assert client.get(editor).status_code == 404
    assert client.post(editor, {"action": "publish"}).status_code == 409
    public_index = client.get(reverse("core:knowledge_index"), {"q": "Archivdemo"})
    assert f'href="{detail}"' not in public_index.content.decode()

    reactivate = reverse("core:knowledge_reactivate", args=[article.pk])
    expected_archive_time = {"archived_at": article.archived_at.isoformat()}
    client.force_login(assistant_user)
    assert client.get(detail).status_code == 404
    assert client.get(history).status_code == 403
    assert client.post(reactivate, expected_archive_time).status_code == 403
    client.force_login(lead_user)
    assert client.get(reactivate).status_code == 200
    assert client.post(reactivate, expected_archive_time).status_code == 303
    article.refresh_from_db()
    assert article.archived_at is None
    assert article.latest_revision_id == revision
    assert client.get(history).status_code == 200
    assert client.get(detail).status_code == (200 if publish else 404)

    archive_article(article, lead_user, expected_revision=revision)
    assert client.post(reactivate, expected_archive_time).status_code == 303
    article.refresh_from_db()
    assert article.archived_at is not None


@pytest.mark.parametrize(
    ("language", "message"),
    [
        ("de", "Hier erscheinen die veröffentlichten Artikel Ihrer Einrichtung."),
        ("en", "Published articles for your facility appear here."),
    ],
)
def test_empty_public_knowledge_use_facility_in_the_active_language(client, assistant_user, language, message):
    assistant_user.preferred_language = language
    assistant_user.save(update_fields=["preferred_language"])
    client.force_login(assistant_user)

    response = client.get(reverse("core:knowledge_index"))

    assert response.status_code == 200
    assert message in response.content.decode()


def test_reader_category_filter_uses_the_published_revision_and_combines_with_search(
    client, facility, lead_user, assistant_user
):
    values = {"artikel-titel": "Anleitung", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Anrufen"}
    revised = save_article(facility, lead_user, values, publish=True)
    save_article(
        facility,
        lead_user,
        {**values, "artikel-kategorie": "checklisten"},
        article=revised,
        expected_revision=revised.latest_revision_id,
    )
    published = save_article(facility, lead_user, {**values, "artikel-titel": "Ablauf"}, publish=True)
    checklist = save_article(facility, lead_user, {**values, "artikel-kategorie": "checklisten"}, publish=True)
    other = {**values, "artikel-titel": "Notfall", "artikel-inhalt": "Sonstiges"}
    save_article(facility, lead_user, other, publish=True)

    client.force_login(assistant_user)
    index = reverse("core:knowledge_index")

    def shown(params, **kwargs):
        response = client.get(index, params, **kwargs)
        return response, {article.pk for _, articles in response.context["groups"] for article in articles}

    response, articles = shown({"category": "ablaeufe", "status": "archived", "q": "Anrufen"})
    assert articles == {revised.pk, published.pk}
    assert b'name="category"' in response.content and b'name="status"' not in response.content
    assert b'<option value="ablaeufe" selected>' in response.content
    assert shown({"category": "checklisten"})[1] == {checklist.pk}
    assert len(shown({"category": "forged"})[1]) == 4

    partial, articles = shown(
        {"category": "ablaeufe", "q": "Anrufen"}, headers={"HX-Request": "true", "HX-Target": "knowledge-results"}
    )
    assert articles == {revised.pk, published.pk}
    assert b"<html" not in partial.content
    assert "2 Artikel gefunden." in partial.content.decode()
    assert b'hx-include="this, #knowledge-filter-category"' in partial.content
    empty = client.get(index, {"category": "internes"})
    assert empty.context["result_count"] == 0
    assert "Keine passenden Artikel gefunden." in empty.content.decode()


def test_editor_names_the_type_and_explains_publication_visibility(client, facility, lead_user):
    document_type = DocumentType.objects.create(
        facility=facility, name="Merkblatt Datenschutz", entity_type=DocumentType.EntityType.KNOWLEDGE
    )
    assign_knowledge_core_fields(document_type)
    article = save_article(
        facility,
        lead_user,
        {"artikel-titel": "Vordruck", "artikel-kategorie": "checklisten", "artikel-inhalt": "Abschnitt"},
        document_type=document_type,
    )
    client.force_login(lead_user)
    response = client.get(reverse("core:knowledge_edit", args=[article.pk]))
    assert response.status_code == 200
    content = response.content.decode()
    assert "Dokumentationstyp · Merkblatt Datenschutz" in content
    assert (
        "Veröffentlichte Artikel sind für Mitarbeitende dieser Einrichtung sichtbar, "
        "deren Rolle die Sensibilitätsstufe des Dokumentationstyps umfasst."
    ) in content


def test_reader_category_and_count_hide_elevated_articles_from_assistants(
    client, facility, lead_user, staff_user, assistant_user
):
    from core.services.knowledge import category_choices

    article_type = ensure_knowledge_schema(facility)
    elevated = DocumentType.objects.create(
        facility=facility,
        name="Intern",
        entity_type=DocumentType.EntityType.KNOWLEDGE,
        sensitivity=DocumentType.Sensitivity.ELEVATED,
    )
    assign_knowledge_core_fields(elevated)
    base = {"artikel-kategorie": "checklisten", "artikel-inhalt": "Anrufen"}
    normal = save_article(
        facility, lead_user, {**base, "artikel-titel": "Öffentliche Liste"}, document_type=article_type, publish=True
    )
    assert normal.document_type.sensitivity == DocumentType.Sensitivity.NORMAL
    hidden = save_article(
        facility, lead_user, {**base, "artikel-titel": "Vertrauliche Liste"}, document_type=elevated, publish=True
    )
    only_hidden = save_article(
        facility,
        lead_user,
        {**base, "artikel-kategorie": "internes", "artikel-titel": "Nur intern"},
        document_type=elevated,
        publish=True,
    )
    index = reverse("core:knowledge_index")
    results = {"HX-Request": "true", "HX-Target": "knowledge-results"}

    def shown(user, params, **kwargs):
        client.force_login(user)
        response = client.get(index, params, **kwargs)
        assert response.status_code == 200
        return response, {article.pk for _, articles in response.context["groups"] for article in articles}

    assert shown(staff_user, {"category": "checklisten"})[1] == {normal.pk, hidden.pk}
    assert shown(staff_user, {"category": "internes"})[1] == {only_hidden.pk}

    response, articles = shown(assistant_user, {"category": "checklisten"})
    assert articles == {normal.pk}
    assert response.context["result_count"] == 1
    assert "Vertrauliche Liste" not in response.content.decode()
    assert response.context["categories"] == category_choices(facility)
    partial, articles = shown(assistant_user, {"category": "checklisten", "q": "Anrufen"}, headers=results)
    assert articles == {normal.pk}
    assert "1 Artikel gefunden." in partial.content.decode()
    empty, articles = shown(assistant_user, {"category": "internes"})
    assert articles == set()
    assert empty.context["result_count"] == 0
    assert "Keine passenden Artikel gefunden." in empty.content.decode()
    assert "Nur intern" not in empty.content.decode()
    assert shown(assistant_user, {})[1] == {normal.pk}


def test_configured_article_default_and_redaktion_type_prefill_the_picker(client, facility, lead_user, settings_obj):
    standard = ensure_knowledge_schema(facility)
    guide = DocumentType.objects.create(facility=facility, name="Anleitung", entity_type="knowledge")
    assign_knowledge_core_fields(guide)
    settings_obj.default_knowledge_document_type = guide
    settings_obj.save()
    client.force_login(lead_user)
    create = reverse("core:knowledge_create")

    response = client.get(create)
    assert response.context["document_type"] == guide
    assert "artikel-titel" in response.context["form"].fields
    assert str(response.context["type_selection"]["document_type"].value()) == str(guide.pk)
    assert client.get(create, {"doc_type": standard.pk}).context["document_type"] == standard
    assert client.get(create, {"document_type": standard.pk}).context["document_type"] == standard
    assert client.get(create, {"doc_type": "forged"}).context["document_type"] == guide

    editorial = reverse("core:knowledge_editorial")
    typed = client.get(editorial, {"doc_type": str(guide.pk)}).content.decode()
    assert f'href="{create}?doc_type={guide.pk}"' in typed
    assert f'href="{create}"' in client.get(editorial).content.decode()

    article = save_article(
        facility,
        lead_user,
        {"artikel-titel": "Ablauf", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Text"},
        document_type=guide,
    )
    edit = client.get(reverse("core:knowledge_edit", args=[article.pk])).content.decode()
    assert "Dokumentationstyp · Anleitung" in edit


@pytest.mark.parametrize("foreign", ["event_type_of_the_facility", "article_type_of_another_facility"])
def test_requested_type_outside_the_facility_articles_falls_back_to_the_default(
    client, facility, second_facility, lead_user, settings_obj, foreign
):
    """``doc_type`` accepts only article types of the own facility (Refs #2994)."""
    ensure_knowledge_schema(facility)
    guide = DocumentType.objects.create(facility=facility, name="Anleitung", entity_type="knowledge")
    assign_knowledge_core_fields(guide)
    settings_obj.default_knowledge_document_type = guide
    settings_obj.save()
    if foreign == "event_type_of_the_facility":
        requested = DocumentType.objects.create(facility=facility, name="Kontaktart", entity_type="event")
    else:
        requested = DocumentType.objects.create(
            facility=second_facility, name="Fremde Anleitung", entity_type="knowledge"
        )
        assign_knowledge_core_fields(requested)
    client.force_login(lead_user)

    response = client.get(reverse("core:knowledge_create"), {"doc_type": requested.pk})
    assert response.status_code == 200
    assert response.context["document_type"] == guide


def test_quick_template_keeps_its_type_over_the_editorial_type_filter(client, facility, lead_user):
    """The template is the more explicit choice than the type filter of the editorial list (Refs #2994)."""
    from core.models import QuickTemplate

    standard = ensure_knowledge_schema(facility)
    guide = DocumentType.objects.create(facility=facility, name="Anleitung", entity_type="knowledge")
    assign_knowledge_core_fields(guide)
    template = QuickTemplate.objects.create(
        facility=facility, document_type=standard, name="Ablaufvorlage", prefilled_data={"artikel-titel": "Ablauf"}
    )
    client.force_login(lead_user)

    response = client.get(reverse("core:knowledge_create"), {"doc_type": guide.pk, "template": template.pk})
    assert response.context["document_type"] == standard
    assert response.context["applied_quick_template"] == template
    assert not response.context["quick_template_unavailable"]
    assert response.context["form"]["artikel-titel"].value() == "Ablauf"


def test_reading_view_follows_the_form_block_order_and_its_groups(client, facility, lead_user, staff_user):
    """Refs #3043: the reading view lists extra fields in the form's block order with group headings."""
    from core.forms.knowledge import KnowledgeArticleForm
    from core.models import FieldGroup

    article_type = ensure_knowledge_schema(facility)
    group = FieldGroup.objects.create(document_type=article_type, name="Gruppe Vorgehen", sort_order=0)
    lead_group = FieldGroup.objects.create(document_type=article_type, name="Gruppe Leitung", sort_order=2)
    values = {}
    for slug, name, field_group, position, sensitivity in [
        ("b-gruppe-eins", "B gruppe eins", group, 0, ""),
        ("c-gruppe-zwei", "C gruppe zwei", group, 1, ""),
        ("d-gruppe-leitung", "D gruppe leitung", group, 2, "high"),
        ("a-frei", "A frei", None, 1, ""),
        ("e-nur-leitung", "E nur leitung", lead_group, 0, "high"),
    ]:
        field = FieldTemplate.objects.create(facility=facility, name=name, slug=slug, sensitivity=sensitivity)
        DocumentTypeField.objects.create(
            document_type=article_type, field_template=field, field_group=field_group, sort_order=position
        )
        values[slug] = f"Wert {name}"
    article = save_article(facility, lead_user, {**ARTICLE_CORE, **values}, publish=True)
    form = KnowledgeArticleForm(facility=facility, document_type=article_type)
    form_order = [name for name in form.fields if name in values]
    detail = reverse("core:knowledge_detail", args=[article.pk])

    client.force_login(lead_user)
    html = client.get(detail).content.decode()
    read_order = sorted(values, key=lambda slug: html.index(values[slug]))
    assert read_order == form_order == ["b-gruppe-eins", "c-gruppe-zwei", "d-gruppe-leitung", "a-frei", "e-nur-leitung"]
    assert html.index("Gruppe Vorgehen") < html.index("Wert B gruppe eins")
    assert html.index("Wert A frei") < html.index("Gruppe Leitung") < html.index("Wert E nur leitung")
    assert f'data-field-group="{group.pk}"' in html and f'data-field-group="{lead_group.pk}"' in html

    client.force_login(staff_user)
    html = client.get(detail).content.decode()
    assert html.index("Gruppe Vorgehen") < html.index("Wert B gruppe eins") < html.index("Wert C gruppe zwei")
    assert html.index("Wert C gruppe zwei") < html.index("Wert A frei")
    for hidden in ("D gruppe leitung", "E nur leitung", "Gruppe Leitung"):
        assert hidden not in html
    assert f'data-field-group="{lead_group.pk}"' not in html


@pytest.mark.parametrize("with_default", [False, True])
def test_article_create_says_why_it_cannot_be_saved_without_a_type(
    client, facility, lead_user, settings_obj, with_default
):
    """Refs #3043: without a preselected type the locked save buttons point at a visible hint."""
    ensure_knowledge_schema(facility)
    guide = DocumentType.objects.create(facility=facility, name="Anleitung", entity_type="knowledge")
    assign_knowledge_core_fields(guide)
    if with_default:
        settings_obj.default_knowledge_document_type = guide
        settings_obj.save()
    client.force_login(lead_user)

    page = client.get(reverse("core:knowledge_create")).content.decode()

    hint = re.search(r'<p id="knowledge-type-required" data-article-type-hint[^>]*>([^<]*)</p>', page)
    assert hint is not None
    assert hint.group(1) == "Bitte zuerst einen Dokumentationstyp wählen. Danach lässt sich der Artikel speichern."
    assert (" hidden" in hint.group(0)) is with_default
    buttons = re.findall(r"<button[^>]*data-article-save[^>]*>", page)
    assert len(buttons) == 2
    described = ['aria-describedby="knowledge-type-required"' in button for button in buttons]
    assert described == [not with_default] * 2


def test_article_create_with_a_single_type_shows_no_type_hint(client, facility, lead_user):
    ensure_knowledge_schema(facility)
    client.force_login(lead_user)
    page = client.get(reverse("core:knowledge_create")).content.decode()
    assert "data-article-type-hint" not in page
    assert "knowledge-type-required" not in page
