"""Personal editorial views and reviewable article actions in Chromium."""

import json
import re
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
from core.services.knowledge_schema import FIELD_TYPES, assign_knowledge_core_fields
facility = Facility.objects.get(name="Hauptstelle")
editor = User.objects.get(facility=facility, role="lead")
doc = DocumentType.objects.create(facility=facility, entity_type="knowledge", name="Ablauftyp {suffix}")
core_templates = FieldTemplate.objects.for_facility(facility).filter(slug__in=FIELD_TYPES)
existing_core_ids = list(core_templates.values_list("pk", flat=True))
assign_knowledge_core_fields(doc)
created_core_ids = [str(pk) for pk in core_templates.exclude(pk__in=existing_core_ids).values_list("pk", flat=True)]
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
print("EDITORIAL " + json.dumps({{
    "type": str(doc.pk), "slug": flag.slug, "editor": str(editor.pk), "core_ids": created_core_ids,
}}))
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
FieldTemplate.objects.filter(pk__in={values["core_ids"]!r}, document_type_fields__isnull=True).delete()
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


def test_editorial_column_links_and_mobile_open_action(lead_page, base_url, editorial_articles):
    page = lead_page
    _data, suffix, _view_name = editorial_articles
    title = f"Alpha {suffix}"
    page.goto(f"{base_url}/knowledge/redaktion/?{urlencode({'q': title})}")
    table = page.get_by_role("table", name="Redaktion")
    row = table.get_by_role("row").filter(has_text=title)
    expect(table.get_by_role("columnheader").last).to_have_text("Aktionen")
    expect(row.get_by_role("link", name=title, exact=True)).to_have_attribute("href", re.compile("/bearbeiten/$"))
    expect(row.get_by_role("link", name=f"Veröffentlichte Fassung · {title}")).to_be_visible()

    views_menu(page)
    page.get_by_test_id("configure-list-columns").click()
    title_link = page.get_by_role("checkbox", name="Artikel verlinken · Titel")
    category_link = page.get_by_role("checkbox", name="Artikel verlinken · Kategorie")
    expect(title_link).to_be_checked()
    expect(category_link).not_to_be_checked()
    title_link.uncheck()
    category_link.check()
    page.get_by_role("button", name="Speichern", exact=True).click()
    expect(row.get_by_test_id("editorial-column-link")).to_have_text("Abläufe")
    expect(row.get_by_test_id("editorial-open")).to_have_count(0)

    views_menu(page)
    page.get_by_test_id("configure-list-columns").click()
    expect(category_link).to_be_checked()
    category_link.uncheck()
    page.get_by_role("button", name="Speichern", exact=True).click()
    expect(row.get_by_test_id("editorial-column-link")).to_have_count(0)
    page.set_viewport_size({"width": 390, "height": 844})
    open_action = row.get_by_role("link", name=f"Öffnen · {title}")
    expect(open_action).to_be_visible()
    open_action.focus()
    open_action.press("Enter")
    expect(page).to_have_url(re.compile("/bearbeiten/$"))
