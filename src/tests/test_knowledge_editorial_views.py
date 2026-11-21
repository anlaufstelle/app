import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from core.models import DocumentTypeField, FieldTemplate
from core.services.knowledge import save_article
from core.services.knowledge_schema import ensure_knowledge_schema
from core.services.list_columns import column_catalogue, save_columns
from core.services.saved_list_filters import make_definition, make_view_definition, mutate_saved_filter

pytestmark = pytest.mark.django_db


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
    for article in (higher, lower):
        target = reverse("core:knowledge_edit", args=[article.pk])
        assert body.count(f'href="{target}"') == 1
        assert f'aria-label="{str(article.pk)[:8]} · {article.latest_revision.title}"' in body


def test_editorial_saved_conditions_reject_unavailable_fields_and_non_editors(facility, lead_user, assistant_user):
    document_type = ensure_knowledge_schema(facility)
    with pytest.raises(ValidationError):
        make_definition("knowledge", {"doc_type": str(document_type.pk), "f.unbekannt": "1"}, facility, lead_user)
    with pytest.raises(PermissionDenied):
        column_catalogue(facility, assistant_user, "knowledge")
