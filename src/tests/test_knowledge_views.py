"""The knowledge views distinguish drafts, publications and facility access."""

import pytest
from django.urls import reverse

from core.services.knowledge import archive_article, save_article

pytestmark = pytest.mark.django_db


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
    assert reverse("core:knowledge_edit", args=[draft.pk]).encode() in overview.content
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
