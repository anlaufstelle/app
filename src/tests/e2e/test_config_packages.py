from uuid import uuid4

import pytest
from playwright.sync_api import expect

from core.packages.schema import parse_package
from core.packages.yaml_io import safe_load_unique

from ._helpers import SEED_PASSWORD, django_shell, enter_sudo_mode
from .conftest import login_as

pytestmark = pytest.mark.e2e


def test_admin_reviews_backup_before_importing_configuration(browser, base_url, e2e_env):
    page, context = login_as(browser, base_url, "admin")
    page.set_viewport_size({"width": 390, "height": 844})
    slug = f"e2e-package-{uuid4().hex[:8]}"
    name = f"E2E Paket {slug[-8:]}"
    package = f"schema_version: 2\ndocument_types:\n  - slug: {slug}\n    name: {name}\n".encode()

    try:
        page.goto(f"{base_url}/config/packages/import/")
        assert "/sudo/" in page.url
        page.get_by_label("Passwort", exact=True).fill(SEED_PASSWORD)
        page.get_by_role("button", name="Bestätigen und fortfahren").click()
        page.locator('input[name="file"]').set_input_files(
            {"name": "konfiguration.yaml", "mimeType": "application/x-yaml", "buffer": package}
        )
        page.get_by_role("button", name="Paket prüfen").click()
        expect(page.get_by_role("heading", name="Import auswählen")).to_be_visible()
        page.get_by_role("button", name="Vorschau erstellen").click()
        expect(page.get_by_role("heading", name="Importvorschau")).to_be_visible()
        expect(page.get_by_text("1 neu", exact=False)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
        assert (
            django_shell(
                e2e_env,
                f"from core.models import DocumentType; print(DocumentType.objects.filter(slug={slug!r}).exists())",
            )[-1]
            == "False"
        )

        with page.expect_download() as download:
            page.get_by_role("button", name="Sicherung herunterladen").click()
        assert download.value.suggested_filename.endswith(".yaml")
        assert slug not in download.value.path().read_text()
        page.get_by_role("button", name="Paket anwenden").click()
        expect(page.get_by_role("heading", name="Paket angewendet")).to_be_visible()
        expect(page.get_by_role("link", name=name)).to_be_visible()
    finally:
        context.close()
        django_shell(
            e2e_env, f"from core.models import DocumentType; DocumentType.objects.filter(slug={slug!r}).delete()"
        )


def test_admin_adopts_one_type_from_youth_catalog(authenticated_page, base_url, e2e_env):
    page = authenticated_page
    page.set_viewport_size({"width": 390, "height": 844})
    entered_slugs = ("thema", "vereinbarungen", "sorgeberechtigte-informiert")
    models = (
        "from core.models import DocumentType, FieldTemplate, User; "
        "facility = User.objects.get(username='admin').facility; "
    )
    existing = django_shell(
        e2e_env,
        models + f"fields = FieldTemplate.objects.for_facility(facility).filter(slug__in={entered_slugs!r}); "
        "print(*fields.values_list('slug', flat=True))",
    )
    new_fields = set(entered_slugs) - set(" ".join(existing).split())
    try:
        enter_sudo_mode(page, base_url)
        page.goto(f"{base_url}/config/packages/catalog/")
        expect(page.get_by_role("heading", name="Aus dem Katalog übernehmen")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
        youth = page.get_by_role("listitem").filter(has=page.get_by_role("heading", name="Jugendarbeit", exact=True))
        youth.get_by_role("button", name="Auswählen").click()
        expect(page.get_by_text("bereits vorhanden", exact=False).first).to_be_visible()
        page.get_by_label("Einzelne Typen und Feldvorlagen").check()
        page.locator('input[name="document_types"][value="beratung-jugend"]').check()
        page.get_by_role("button", name="Vorschau erstellen").click()
        expect(page.get_by_role("heading", name="Importvorschau")).to_be_visible()
        page.get_by_role("button", name="Paket anwenden").click()
        expect(page.get_by_role("heading", name="Paket angewendet")).to_be_visible()
        expect(page.get_by_role("link", name="Beratung", exact=True)).to_be_visible()
    finally:
        django_shell(
            e2e_env,
            models
            + "DocumentType.objects.for_facility(facility).filter(slug='beratung-jugend').delete(); "
            + f"FieldTemplate.objects.for_facility(facility).filter(slug__in={sorted(new_fields)!r}).delete()",
        )


def test_admin_imports_changed_definition_as_an_inactive_copy(authenticated_page, base_url, e2e_env):
    page = authenticated_page
    slug = f"e2e-copy-{uuid4().hex[:8]}"
    changed = f"E2E Geändert {slug[-8:]}"
    models = "from core.models import DocumentType, User; facility = User.objects.get(username='admin').facility; "
    django_shell(e2e_env, models + f"DocumentType.objects.create(facility=facility, slug={slug!r}, name={slug!r})")
    try:
        enter_sudo_mode(page, base_url)
        page.goto(f"{base_url}/config/packages/import/")
        package = f"schema_version: 2\ndocument_types:\n  - slug: {slug}\n    name: {changed}\n".encode()
        page.locator('input[name="file"]').set_input_files(
            {"name": "copy.yaml", "mimeType": "application/x-yaml", "buffer": package}
        )
        page.get_by_role("button", name="Paket prüfen").click()
        page.get_by_label("Als Kopie importieren").check()
        page.get_by_role("button", name="Vorschau erstellen").click()
        expect(page.get_by_text("getrennt ausgewertet", exact=False)).to_be_visible()
        page.get_by_role("button", name="Paket anwenden").click()
        expect(page.get_by_role("link", name=f"{changed} (Kopie)")).to_be_visible()
        assert (
            django_shell(
                e2e_env,
                models + f"print(DocumentType.objects.for_facility(facility).get(slug={slug + '-2'!r}).is_active)",
            )[-1]
            == "False"
        )
    finally:
        django_shell(
            e2e_env,
            models + f"DocumentType.objects.for_facility(facility).filter(slug__in={(slug, slug + '-2')!r}).delete()",
        )


def test_export_specific_document_type_downloads_its_field_templates(base_url, authenticated_page):
    page = authenticated_page
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"{base_url}/config/document-types/?q=Kontakt", wait_until="domcontentloaded")
    row = page.get_by_test_id("doctype-row").filter(
        has=page.get_by_test_id("doctype-name").get_by_text("Kontakt", exact=True)
    )
    row.get_by_role("link", name="Als Paket exportieren").click()
    expect(page.get_by_test_id("subnav-tab-config-packages")).to_have_attribute("aria-current", "page")
    expect(page.locator('input[name="document_types"][value="kontakt"]')).to_be_checked()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("checkbox", name="Vorbelegte Werte mitnehmen").uncheck()
    with page.expect_download() as result:
        page.get_by_role("button", name="YAML herunterladen").click()
    download = result.value
    assert download.suggested_filename.endswith(".yaml")
    raw = safe_load_unique(download.path().read_bytes())
    package = parse_package(raw)
    assert [entry.slug for entry in package.document_types] == ["kontakt"]
    assert "dauer" in {entry.slug for entry in package.field_templates}
    assert all("prefilled_data" not in template for template in raw.get("quick_templates", []))


def test_copy_doctype_keeps_source_and_opens_new_field_board(config_editor_page, base_url, e2e_env):
    page = config_editor_page
    page.set_viewport_size({"width": 390, "height": 844})
    name = f"E2E Typkopie {uuid4().hex[:8]}"
    try:
        page.goto(f"{base_url}/config/document-types/?q=Kontakt", wait_until="domcontentloaded")
        source = page.get_by_test_id("doctype-row").filter(
            has=page.get_by_test_id("doctype-name").get_by_text("Kontakt", exact=True)
        )
        source.get_by_test_id("doctype-copy-link").click()
        expect(page.get_by_role("heading", name="Dokumentationstyp kopieren")).to_be_visible()
        input_name = page.get_by_role("textbox", name="Name")
        expect(input_name).to_have_value("Kontakt (Kopie)")
        input_name.fill(name)
        page.get_by_role("checkbox", name="Feldvorlagen als eigene Kopien").check()
        page.get_by_role("button", name="Kopie anlegen").click()
        expect(page.get_by_role("heading", name=name)).to_be_visible()
        expect(page.get_by_text("Inaktive Kopie mit", exact=False)).to_be_visible()
        expect(page.locator("#field-board")).to_contain_text("Dauer")
        expect(page.locator("#field-board")).to_contain_text("(Kopie)")
    finally:
        django_shell(
            e2e_env,
            "from core.models import DocumentType, FieldTemplate, User; "
            "facility = User.objects.get(username='admin').facility; "
            f"copies = DocumentType.objects.for_facility(facility).filter(name={name!r}); "
            "field_ids = list(copies.values_list('fields__field_template_id', flat=True)); "
            "copies.delete(); FieldTemplate.objects.for_facility(facility).filter(pk__in=field_ids).delete()",
        )


def test_admin_can_create_time_window_and_quick_template(authenticated_page, base_url, e2e_env):
    page = authenticated_page
    tag = uuid4().hex[:8]
    window = f"E2E Nacht {tag}"
    template = f"E2E Schnellvorlage {tag}"
    models = (
        "from core.models import DocumentType, QuickTemplate, TimeFilter, User; "
        "facility = User.objects.get(username='admin').facility; "
    )
    kind_id = django_shell(
        e2e_env, models + "print(DocumentType.objects.for_facility(facility).get(slug='kontakt').pk)"
    )[-1]
    try:
        page.goto(f"{base_url}/config/time-filters/", wait_until="domcontentloaded")
        page.get_by_role("link", name="Neues Zeitfenster").click()
        page.locator("#id_label").fill(window)
        page.locator("#id_start_time").fill("22:15")
        page.locator("#id_end_time").fill("07:45")
        page.get_by_role("button", name="Speichern").click()
        expect(page.get_by_text(window, exact=True)).to_be_visible()

        page.goto(f"{base_url}/config/quick-templates/", wait_until="domcontentloaded")
        page.get_by_role("link", name="Neue Schnellvorlage").click()
        page.locator("#id_document_type").select_option(kind_id)
        page.get_by_role("button", name="Weiter", exact=True).click()
        page.locator("#id_name").fill(template)
        page.locator('[name="value-dauer"]').fill("35")
        page.get_by_role("button", name="Anlegen").click()
        expect(page.get_by_text(template, exact=True)).to_be_visible()
        assert (
            django_shell(
                e2e_env,
                models
                + f"print(QuickTemplate.objects.for_facility(facility).get(name={template!r}).prefilled_data['dauer'])",
            )[-1]
            == "35"
        )
    finally:
        django_shell(
            e2e_env,
            models
            + f"QuickTemplate.objects.for_facility(facility).filter(name={template!r}).delete(); "
            + f"TimeFilter.objects.for_facility(facility).filter(label={window!r}).delete()",
        )
