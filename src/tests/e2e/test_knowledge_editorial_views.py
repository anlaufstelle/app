"""Personal editorial views and reviewable article actions in Chromium."""

import json
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell
from .test_list_field_filters import views_menu

pytestmark = pytest.mark.e2e


@pytest.fixture
def editorial_articles(e2e_env):
    suffix = uuid4().hex[:8]
    name = f"Redaktionsansicht {suffix}"
    script = f"""
import json
from core.models import DocumentType, DocumentTypeField, Facility, FieldTemplate, User
from core.services.knowledge import save_article
from core.services.knowledge_schema import assign_knowledge_core_fields
facility = Facility.objects.get(name="Hauptstelle")
editor = User.objects.get(facility=facility, role="lead")
doc = DocumentType.objects.create(facility=facility, entity_type="knowledge", name="Ablauftyp {suffix}")
assign_knowledge_core_fields(doc)
flag = FieldTemplate.objects.create(
    facility=facility, name="Freigegeben {suffix}", field_type="boolean", is_filterable=True
)
DocumentTypeField.objects.create(document_type=doc, field_template=flag)
for prefix, flag_value in (("Alpha", True), ("Beta", False)):
    save_article(
        facility,
        editor,
        {{"artikel-titel": f"{{prefix}} {suffix}", "artikel-kategorie": "ablaeufe",
          "artikel-inhalt": "Wissensartikel für die Chromium-Abnahme.", flag.slug: flag_value}},
        document_type=doc,
        publish=True,
    )
print("EDITORIAL " + json.dumps({{"type": str(doc.pk), "slug": flag.slug, "editor": str(editor.pk)}}))
"""
    lines = django_shell(e2e_env, script)
    values = json.loads(next(line.removeprefix("EDITORIAL ") for line in lines if line.startswith("EDITORIAL ")))
    yield values, suffix, name
    django_shell(
        e2e_env,
        f"""
from core.models import DocumentType, FieldTemplate, KnowledgeArticle, PersonalListColumns, SavedListFilter
from core.services.saved_list_filters import saved_filter_name
for saved in SavedListFilter.objects.filter(owner_id={values["editor"]!r}, list_kind="knowledge"):
    if saved_filter_name(saved) == {name!r}:
        saved.delete()
PersonalListColumns.objects.filter(owner_id={values["editor"]!r}, list_kind="knowledge").delete()
KnowledgeArticle.objects.filter(document_type_id={values["type"]!r}).delete()
DocumentType.objects.filter(pk={values["type"]!r}).delete()
FieldTemplate.objects.filter(slug={values["slug"]!r}, facility__name="Hauptstelle").delete()
""",
    )


def test_personal_editorial_view_retains_fields_and_reviews_bulk_actions(lead_page, base_url, editorial_articles):
    page = lead_page
    data, suffix, view_name = editorial_articles
    editorial = f"{base_url}/knowledge/redaktion/"
    query = urlencode({"doc_type": data["type"], f"f.{data['slug']}": "1"})
    page.goto(f"{editorial}?{query}")
    table = page.get_by_role("table", name="Redaktion")
    alpha = table.get_by_role("row").filter(has_text=f"Alpha {suffix}")
    beta = table.get_by_role("row").filter(has_text=f"Beta {suffix}")
    expect(alpha).to_be_visible()
    expect(beta).to_have_count(0)

    views_menu(page)
    page.get_by_test_id("configure-list-columns").click()
    page.locator('[data-catalogue-key="own:base:created_by"] button').click()
    page.get_by_role("button", name="Speichern", exact=True).click()
    expect(table.get_by_role("columnheader", name="Erstellt von")).to_be_visible()

    views_menu(page).get_by_role("link", name="Ansicht speichern").click()
    page.get_by_label("Name").fill(view_name)
    page.get_by_role("button", name="Ansicht speichern", exact=True).click()
    expect(page.get_by_test_id("saved-active-name")).to_contain_text(view_name)

    page.goto(f"{editorial}?no_default=1")
    expect(beta).to_be_visible()
    views_menu(page).get_by_role("link", name=view_name).click()
    expect(alpha).to_be_visible()
    expect(beta).to_have_count(0)
    expect(table.get_by_role("columnheader", name="Erstellt von")).to_be_visible()

    for action, label, expected in (
        ("archive", "Ausgewählte Artikel archivieren", "Archiviert"),
        ("reactivate", "Ausgewählte Artikel reaktivieren", "Veröffentlicht"),
    ):
        alpha.locator("input[data-list-bulk-item]").check()
        page.locator("#bulk-knowledge-action").select_option(action)
        page.get_by_role("button", name="Auswahl prüfen", exact=True).click()
        page.get_by_role("button", name=label, exact=True).click()
        expect(page.get_by_role("status").filter(has_text="ausgeführt")).to_contain_text("1 ausgeführt")
        page.get_by_role("link", name="Zurück zur Liste", exact=True).click()
        expect(alpha).to_contain_text(expected)
