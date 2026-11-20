"""Legacy knowledge links resolve to the corresponding canonical routes."""

from uuid import UUID

import pytest
from django.urls import reverse

ARTICLE_ID = UUID("b5adcbcc-1700-4502-ac9c-b4be43d3a577")


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("route", "suffix", "kwargs"),
    [
        ("knowledge_index", "", {}),
        ("knowledge_editorial", "redaktion/", {}),
        ("knowledge_create", "neu/", {}),
        ("knowledge_detail", f"{ARTICLE_ID}/", {"pk": ARTICLE_ID}),
        ("knowledge_edit", f"{ARTICLE_ID}/bearbeiten/", {"pk": ARTICLE_ID}),
        ("knowledge_history", f"{ARTICLE_ID}/versionen/", {"pk": ARTICLE_ID}),
        ("knowledge_archive", f"{ARTICLE_ID}/archivieren/", {"pk": ARTICLE_ID}),
        ("knowledge_reactivate", f"{ARTICLE_ID}/reaktivieren/", {"pk": ARTICLE_ID}),
    ],
)
def test_legacy_knowledge_links_preserve_destination_and_query(client, lead_user, route, suffix, kwargs):
    client.force_login(lead_user)
    assert reverse(f"core:{route}", kwargs=kwargs) == f"/knowledge/{suffix}"

    response = client.get(f"/wissen/{suffix}?q=Erste+Hilfe&status=draft")

    assert response.status_code == 308
    assert response["Location"] == f"/knowledge/{suffix}?q=Erste+Hilfe&status=draft"


@pytest.mark.django_db
def test_legacy_article_edit_redirect_preserves_post_method(client, lead_user):
    client.force_login(lead_user)

    response = client.post(f"/wissen/{ARTICLE_ID}/bearbeiten/", {"action": "draft"})

    assert response.status_code == 308
    assert response["Location"] == f"/knowledge/{ARTICLE_ID}/bearbeiten/"
    assert client.get("/wissen/unbekannt/").status_code == 404


@pytest.mark.django_db
def test_legacy_editorial_redirect_retains_the_destination_role_check(client, assistant_user):
    client.force_login(assistant_user)

    response = client.get("/wissen/redaktion/?status=draft", follow=True)

    assert response.redirect_chain == [("/knowledge/redaktion/?status=draft", 308)]
    assert response.status_code == 403
