"""Quick templates populate create forms without changing their write contracts."""

from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse

from core.models import Case, DocumentType, DocumentTypeField, FieldTemplate, KnowledgeArticle, QuickTemplate
from core.services.knowledge_schema import assign_knowledge_core_fields

pytestmark = pytest.mark.django_db


def make_template(facility, entity, **values):
    doc_type = DocumentType.objects.create(facility=facility, entity_type=entity, name=f"Vorlagentyp {entity}")
    DocumentType.objects.create(facility=facility, entity_type=entity, name=f"Anderer Typ {entity}")
    if entity == DocumentType.EntityType.KNOWLEDGE:
        assign_knowledge_core_fields(doc_type)
    field = FieldTemplate.objects.create(
        facility=facility, name="Vorlagenfeld", field_type=FieldTemplate.FieldType.TEXT
    )
    DocumentTypeField.objects.create(document_type=doc_type, field_template=field)
    return QuickTemplate.objects.create(
        facility=facility,
        document_type=doc_type,
        name=f"Schnellvorlage {entity}",
        prefilled_data={field.slug: "Allgemeiner Baustein", **values},
    )


@pytest.mark.parametrize(
    ("entity", "form_defaults"),
    [
        ("client", {"contact_stage": "qualified"}),
        ("case", {"title": "Beratungsfall"}),
        ("episode", {"title": "Erstgespräch"}),
        ("workitem", {"title": "Rückruf", "priority": "important", "item_type": "hint"}),
    ],
)
def test_template_prefills_metadata_and_dynamic_fields(client, facility, staff_user, case_open, entity, form_defaults):
    template = make_template(facility, entity, __form__=form_defaults)
    client.force_login(staff_user)
    case = {"case_pk": case_open.pk} if entity == "episode" else {}
    path = reverse(f"core:{entity}_create", kwargs=case)
    response = client.get(path, {"template": template.pk, "client": case_open.client_id})

    assert response.status_code == 200
    assert response.context["form"]["document_type"].value() == template.document_type_id
    for key, value in form_defaults.items():
        assert response.context["form"][key].value() == value
    assert response.context["data_form"]["vorlagenfeld"].value() == "Allgemeiner Baustein"
    assert response.context["applied_quick_template"] == template
    if entity in ("case", "workitem"):
        assert response.context["client_id"] == str(case_open.client_id)
        assert parse_qs(urlsplit(response.context["quick_template_links"][0][1]).query)["client"] == [
            str(case_open.client_id)
        ]


def test_article_template_opens_editable_form_without_creating_article(client, facility, lead_user):
    template = make_template(
        facility,
        "knowledge",
        **{"artikel-titel": "Checkliste", "artikel-kategorie": "checklisten", "artikel-inhalt": "## Vorbereitung"},
    )
    client.force_login(lead_user)
    response = client.get(reverse("core:knowledge_create"), {"template": template.pk})

    assert response.status_code == 200
    assert response.context["document_type"] == template.document_type
    assert response.context["form"]["artikel-titel"].value() == "Checkliste"
    assert response.context["form"]["artikel-inhalt"].value() == "## Vorbereitung"
    assert response.context["form"]["vorlagenfeld"].value() == "Allgemeiner Baustein"
    assert not KnowledgeArticle.objects.for_facility(facility).exists()


@pytest.mark.parametrize("entity", DocumentType.EntityType.values)
def test_create_form_shows_available_templates_after_validation(client, facility, lead_user, case_open, entity):
    template = make_template(facility, entity)
    client.force_login(lead_user)
    case = {"case_pk": case_open.pk} if entity == "episode" else {}
    path = reverse(f"core:{entity}_create", kwargs=case)
    data = {"document_type": template.document_type_id}
    if entity in ("case", "workitem"):
        data["client"] = case_open.client_id

    response = client.post(path, data)
    content = response.content.decode()
    assert response.status_code in (200, 400)
    assert template.name in content
    if entity == "event":
        assert 'data-testid="quick-templates"' in content
    else:
        assert content.index("data-quick-template-choices") < content.index("data-quick-template-form")
        assert "data-quick-template-preserve-input" in content
    if entity in ("case", "workitem"):
        url = response.context["quick_template_links"][0][1]
        assert parse_qs(urlsplit(url).query)["client"] == [str(case_open.client_id)]


def test_unavailable_template_cannot_prefill_or_replace_submitted_values(client, facility, staff_user, case_open):
    template = make_template(facility, "case", __form__={"title": "Beratungsfall"})
    client.force_login(staff_user)
    url = f"{reverse('core:case_create')}?template={template.pk}"
    response = client.post(url, {"title": "Eigene Eingabe", "document_type": template.document_type_id})
    assert response.status_code == 200
    assert response.context["form"]["title"].value() == "Eigene Eingabe"
    assert [item for item, _url in response.context["quick_template_links"]] == [template]
    assert "data-quick-template-preserve-input" in response.content.decode()
    assert not Case.objects.filter(title="Eigene Eingabe").exists()

    template.is_active = False
    template.save(update_fields=["is_active"])
    response = client.get(url, {"template": template.pk, "client": case_open.client_id})
    assert response.status_code == 200
    assert response.context["form"]["title"].value() is None
    assert response.context["quick_template_unavailable"]


def test_episode_template_case_picker_offers_only_open_cases(client, facility, staff_user, case_open, case_closed):
    template = make_template(facility, "episode")
    client.force_login(staff_user)
    picker = reverse("core:quick_template_episode_case")
    response = client.get(picker, {"template": template.pk})
    path = reverse("core:episode_create", kwargs={"case_pk": case_open.pk})

    assert response.status_code == 200
    assert f"{path}?template={template.pk}" in response.content.decode()
    assert case_closed.title not in response.content.decode()
    # The picker is entered from the start page, which lives at / (Refs #2991).
    assert response.context["back_link"]["url"] == reverse("core:home")


def test_episode_template_case_picker_leaves_out_held_cases(client, facility, admin_user, staff_user, case_open):
    """The picker offers no case whose episodes a legal hold freezes (Refs #3123)."""
    from core.retention.legal_holds import create_hold_for_target, dismiss_legal_hold

    template = make_template(facility, "episode")
    free = Case.objects.create(facility=facility, client=case_open.client, title="Freier Fall", created_by=staff_user)
    client.force_login(staff_user)
    picker = reverse("core:quick_template_episode_case")
    held_path = reverse("core:episode_create", kwargs={"case_pk": case_open.pk})
    free_path = reverse("core:episode_create", kwargs={"case_pk": free.pk})
    hold = create_hold_for_target(facility, target_type="Case", target_id=case_open.pk, user=admin_user, reason="AZ")

    content = client.get(picker, {"template": template.pk}).content.decode()
    assert held_path not in content
    assert free_path in content

    dismiss_legal_hold(hold, admin_user)
    assert held_path in client.get(picker, {"template": template.pk}).content.decode()
