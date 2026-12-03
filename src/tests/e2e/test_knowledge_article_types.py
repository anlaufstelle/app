"""Changing an article's type before saving requires confirmation for lost fields."""

from uuid import uuid4

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell

pytestmark = pytest.mark.e2e


@pytest.fixture
def article_types(e2e_env):
    suffix = uuid4().hex[:8]
    script = f"""
from core.models import DocumentType, DocumentTypeField, Facility, FieldTemplate
from core.services.knowledge_schema import assign_knowledge_core_fields, ensure_knowledge_schema
facility = Facility.objects.get(name="Hauptstelle")
first = ensure_knowledge_schema(facility)
second = DocumentType.objects.create(facility=facility, entity_type="knowledge", name="Neuer Typ {suffix}")
assign_knowledge_core_fields(second)
for article_type, label in [(first, "Alte Angabe {suffix}"), (second, "Neue Angabe {suffix}")]:
    field = FieldTemplate.objects.create(facility=facility, name=label)
    DocumentTypeField.objects.create(document_type=article_type, field_template=field)
print(f"TYPES|{{first.pk}}|{{second.pk}}")
"""
    _, first, second = next(line for line in django_shell(e2e_env, script) if line.startswith("TYPES|")).split("|")
    yield suffix, first, second
    django_shell(
        e2e_env,
        f"""
from core.models import DocumentType, DocumentTypeField, FieldTemplate, KnowledgeArticle
KnowledgeArticle.objects.filter(document_type_id={second!r}).delete()
DocumentType.objects.filter(pk={second!r}).delete()
fields = FieldTemplate.objects.filter(name__in=["Alte Angabe {suffix}", "Neue Angabe {suffix}"])
DocumentTypeField.objects.filter(field_template__in=fields).delete()
fields.delete()
""",
    )


def test_switching_article_type_retains_shared_fields_and_names_lost_values(lead_page, article_types):
    suffix, first, second = article_types
    lead_page.get_by_test_id("nav-knowledge").click()
    lead_page.get_by_role("link", name="Artikel anlegen").click()
    lead_page.wait_for_url("**/knowledge/neu/", wait_until="load")
    selector = lead_page.locator('select[name="document_type"]')
    with lead_page.expect_response(lambda r: r.request.method == "GET" and f"document_type={first}" in r.url):
        selector.select_option(first)

    old_label = f"Alte Angabe {suffix}"
    lead_page.get_by_label(old_label, exact=True).fill("Eingabe der ersten Auswahl")
    lead_page.locator('[name="artikel-titel"]').fill("Typwechsel im Formular")
    lead_page.locator('[name="artikel-kategorie"]').select_option("ablaeufe")
    lead_page.locator('[name="artikel-inhalt"]').fill("Gemeinsame Beschreibung")
    selector.select_option(second)
    # With JavaScript the shared type-switch dialog names the lost field (#3043).
    dialog = lead_page.locator("#document-type-switch")
    expect(dialog).to_be_visible()
    expect(dialog.locator("li")).to_have_text([old_label])
    dialog.get_by_role("button", name="Typ wechseln").click()

    expect(lead_page.get_by_label(old_label, exact=True)).to_have_count(0)
    expect(lead_page.locator('[name="artikel-titel"]')).to_have_value("Typwechsel im Formular")
    expect(lead_page.locator('[name="artikel-inhalt"]')).to_have_value("Gemeinsame Beschreibung")
    lead_page.get_by_label(f"Neue Angabe {suffix}", exact=True).fill("Zusatzangabe des neuen Typs")
    lead_page.get_by_role("button", name="Veröffentlichen").click()
    expect(lead_page.get_by_role("heading", name="Typwechsel im Formular")).to_be_visible()
    expect(lead_page.get_by_text("Zusatzangabe des neuen Typs")).to_be_visible()
