import pytest
from django.urls import reverse

from core.models import SavedListFilter
from core.services.knowledge import save_article
from core.services.saved_list_filters import make_definition, make_view_definition, mutate_saved_filter

pytestmark = pytest.mark.django_db


def test_personal_pin_uses_the_normal_load_path_and_preserves_definition(client, facility, lead_user, admin_user):
    values = {"artikel-titel": "Anleitung", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Text"}
    draft = save_article(facility, lead_user, values)
    published = save_article(facility, lead_user, values, publish=True)
    conditions = make_definition("knowledge", {"status": "draft"}, facility, lead_user)
    saved = mutate_saved_filter(facility, lead_user, "knowledge", "create", name="Entwürfe", definition=conditions)
    encrypted = saved.definition_encrypted
    view = mutate_saved_filter(
        facility,
        lead_user,
        "knowledge",
        "create",
        name="Veröffentlichte Artikel",
        definition=make_view_definition("knowledge", {"status": "published"}, facility, lead_user, ["own:base:title"]),
    )
    detail = reverse("core:saved_filter_detail", args=["knowledge", saved.pk])
    load = reverse("core:saved_filter_load", args=["knowledge", saved.pk])
    editorial = reverse("core:knowledge_editorial")
    client.force_login(lead_user)
    assert client.post(detail, {"operation": "set_pin", "revision": saved.revision}).status_code == 302
    saved.refresh_from_db()
    assert saved.is_pinned and saved.definition_encrypted == encrypted
    active_view = client.get(reverse("core:saved_filter_load", args=["knowledge", view.pk]), follow=True)
    assert list(active_view.context["page"]) == [published]
    assert load in active_view.content.decode()
    loaded = client.get(load, follow=True)
    assert list(loaded.context["page"]) == [draft]
    assert loaded.context["saved_filter_ui"]["selected"] == saved
    assert client.get(editorial, {"pins": saved.pk}).url == load
    assert (
        client.post(
            reverse("core:saved_filter_detail", args=["knowledge", view.pk]),
            {"operation": "set_pin", "revision": view.revision},
        ).status_code
        == 400
    )

    stale_link = f"{editorial}?pins={saved.pk},{view.pk}"
    response = client.get(stale_link)
    assert b'id="knowledge-results"' not in response.content
    assert load in response.content.decode()
    assert "no-store" in response["Cache-Control"]
    assert (
        client.get(stale_link, HTTP_HX_REQUEST="true", HTTP_HX_TARGET="knowledge-results")["HX-Redirect"] == stale_link
    )

    client.force_login(admin_user)
    assert client.post(detail, {"operation": "unset_pin", "revision": saved.revision}).status_code == 404
    assert load not in client.get(stale_link).content.decode()

    client.force_login(lead_user)
    SavedListFilter.objects.filter(pk=saved.pk).update(definition_encrypted="unreadable")
    assert client.get(load).url == detail
    assert b'id="knowledge-results"' not in client.get(editorial, {"pins": saved.pk}).content
    assert client.post(detail, {"operation": "unset_pin", "revision": saved.revision}).status_code == 302
    saved.refresh_from_db()
    assert not saved.is_pinned
    assert b'id="knowledge-results"' not in client.get(editorial, {"pins": saved.pk}).content
