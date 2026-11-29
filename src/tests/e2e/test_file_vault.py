"""E2E-Tests: Encrypted File Vault — Datei-Upload, Download, Übersicht."""

import os

import pytest
from playwright.sync_api import expect

from ._helpers import SHELL_TIMEOUT_SECONDS, run_child, set_facility_module

pytestmark = pytest.mark.e2e


# Minimaler gültiger PDF-Header, damit der Magic-Bytes-Check des Services
# (libmagic) den Upload als application/pdf erkennt (Refs #610).
_VALID_PDF_BYTES = (
    b"%PDF-1.4\n"
    b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Count 0/Kids[]>>endobj\n"
    b"xref\n0 3\n0000000000 65535 f\n"
    b"trailer<</Size 3/Root 1 0 R>>\n"
    b"startxref\n9\n%%EOF\n"
)


@pytest.fixture
def _test_pdf(tmp_path):
    """Create a test PDF file for upload."""
    path = tmp_path / "e2e-test.pdf"
    path.write_bytes(_VALID_PDF_BYTES)
    return str(path)


def select_doc_type_and_wait(page, label, ready_selector):
    """Dokumenttyp wählen und auf den FRISCH geswappten Feldblock warten.

    ``/events/new/`` rendert die Felder des Default-Dokumenttyps bereits
    server-seitig, und innerhalb eines Tests kann ein zweiter Wechsel auf
    denselben Typ treffen — ein nacktes ``wait_for_selector`` nach dem
    ``select_option`` matcht dann den VOR-Swap-Knoten. Chooser/``set_files``
    landen auf einem DOM-Knoten, den der eintreffende Swap ersetzt, und das
    Ereignis geht ohne Datei raus (Restbefund zu Refs #1797, unter CPU-Last
    deterministisch reproduziert). Deshalb: Alt-Bestand stempeln und nur den
    ungestempelten Nachfolger akzeptieren.
    """
    page.evaluate(
        "() => document.querySelectorAll('#dynamic-fields > *').forEach((el) => el.setAttribute('data-pre-swap', '1'))"
    )
    page.select_option('select[name="document_type"]', label=label)
    page.wait_for_selector(
        f"css=#dynamic-fields > :not([data-pre-swap]) >> {ready_selector}",
        timeout=10000,
    )


def set_files_on_swapped_input(page, selector, path):
    """Datei über den echten File-Chooser setzen — Repo-Konvention für
    HTMX-eingeswappte Datei-Felder (vgl. ``test_import_wizard.py``).

    Historie (Refs #1060, #1797): Hier stand bis #1797 eine Retry-Schleife mit
    Nachprüfung von ``input.files.length``. Die Race hatte zwei Mechanismen
    (forensisch belegt): zwei ``change``-EVENTS erzeugten zwei parallele
    Feld-Requests (der Alpine-``@change`` selbst hat nie einen ausgelöst) —
    dagegen ``hx-sync="this:replace"`` — und Interaktion mit den ALTEN
    Feld-Knoten während des laufenden Swaps (Default-Typ-Server-Render) —
    dagegen ``hx-disabled-elt`` im Template plus ``select_doc_type_and_wait``
    hier in der Suite. Der Retry-Workaround ist damit gegenstandslos.
    """
    with page.expect_file_chooser() as fc_info:
        page.click(selector)
    fc_info.value.set_files(path)


def _select_qualified_client(page, base_url, e2e_env):
    """Select the first qualified client via hidden input (bypasses autocomplete)."""
    import sys

    python = ".venv/bin/python" if os.path.exists(".venv/bin/python") else sys.executable
    result = run_child(
        [
            python,
            "src/manage.py",
            "shell",
            # --no-imports: unterdrückt die Django-6-Auto-Import-Banner-Zeile,
            # die sonst in stdout landet und client_pk korrumpiert.
            "--no-imports",
            "-c",
            "from core.models import Client; "
            + "c = Client.objects.filter(facility__name='Hauptstelle', contact_stage='qualified', "
            + "is_active=True, is_deleted=False).first(); "
            + "print(c.pk if c else '')",
        ],
        env=e2e_env,
        check=False,
        timeout=SHELL_TIMEOUT_SECONDS,
    )
    client_pk = result.stdout.strip()
    if client_pk:
        page.evaluate(f"document.querySelector('input[name=\"client\"]').value = '{client_pk}'")
    return client_pk


class TestFileUploadAndDownload:
    """Upload a file via event form, verify on detail page, download it."""

    @pytest.mark.smoke
    def test_lead_uploads_file_and_downloads(self, lead_page, base_url, e2e_env, _test_pdf):
        """Lead creates event with file upload, sees it on detail, downloads it."""
        page = lead_page

        # Navigate to new event form
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")

        # Select Beratungsgespräch (has FILE field for Lead)
        select_doc_type_and_wait(page, "Beratungsgespräch", "text=Scan/Bescheid")

        # Select a qualified client (required for Beratungsgespräch)
        _select_qualified_client(page, base_url, e2e_env)

        # Fill text fields
        page.fill('input[name="thema"]', "E2E Wohngeld-Test")

        # Upload file
        page.set_input_files('input[name="scan-bescheid"]', _test_pdf)

        # Submit
        page.click('button:has-text("Speichern")')
        page.wait_for_url(lambda url: "/events/" in url and "/new/" not in url, timeout=10000)

        # Verify success message
        assert page.locator("text=Kontakt wurde dokumentiert").count() >= 1

        # Verify file is shown on detail page
        assert page.locator("text=e2e-test.pdf").count() >= 1

        # Download file
        with page.expect_download() as download_info:
            page.locator("a:has-text('e2e-test.pdf')").click()
        download = download_info.value
        assert download.suggested_filename == "e2e-test.pdf"

        # Verify content
        download_path = download.path()
        with open(download_path, "rb") as f:
            content = f.read()
        assert content == _VALID_PDF_BYTES

    def test_download_content_matches_upload(self, lead_page, base_url, e2e_env, _test_pdf):
        """Downloaded file content matches the original upload."""
        page = lead_page

        # Create event with file
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")
        select_doc_type_and_wait(page, "Beratungsgespräch", "text=Scan/Bescheid")
        _select_qualified_client(page, base_url, e2e_env)
        page.fill('input[name="thema"]', "E2E Content-Check")
        page.set_input_files('input[name="scan-bescheid"]', _test_pdf)
        page.click('button:has-text("Speichern")')
        page.wait_for_url(lambda url: "/events/" in url and "/new/" not in url, timeout=10000)

        # Download and verify content byte-for-byte
        with page.expect_download() as download_info:
            page.locator("a:has-text('e2e-test.pdf')").click()
        download = download_info.value
        with open(download.path(), "rb") as f:
            assert f.read() == _VALID_PDF_BYTES

    def test_switching_files_off_hides_the_form_and_existing_download(
        self, authenticated_page, lead_page, base_url, e2e_env, _test_pdf
    ):
        lead_page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")
        select_doc_type_and_wait(lead_page, "Beratungsgespräch", "text=Scan/Bescheid")
        _select_qualified_client(lead_page, base_url, e2e_env)
        lead_page.fill('input[name="thema"]', "E2E Dateimodul")
        lead_page.set_input_files('input[name="scan-bescheid"]', _test_pdf)
        lead_page.get_by_role("button", name="Speichern", exact=True).click()
        link = lead_page.get_by_role("link", name="e2e-test.pdf")
        expect(link).to_be_visible()
        detail, download = lead_page.url, link.get_attribute("href")

        set_facility_module(authenticated_page, base_url, "feature_file_vault", False)
        try:
            lead_page.goto(detail, wait_until="domcontentloaded")
            expect(link).to_have_count(0)
            expect(lead_page.get_by_text("Datei (Modul ausgeschaltet)")).to_be_visible()
            assert lead_page.request.get(f"{base_url}{download}").status == 404
            assert lead_page.request.get(f"{base_url}/attachments/").status == 404
            lead_page.goto(f"{detail}edit/", wait_until="domcontentloaded")
            expect(lead_page.locator('input[name="scan-bescheid"]')).to_have_count(0)
        finally:
            set_facility_module(authenticated_page, base_url, "feature_file_vault", True)
        assert lead_page.request.get(f"{base_url}{download}").body() == _VALID_PDF_BYTES

    def test_download_creates_audit_log(self, lead_page, base_url, e2e_env, _test_pdf):
        """Downloading a file creates an AuditLog entry."""
        import sys

        page = lead_page
        python = ".venv/bin/python" if os.path.exists(".venv/bin/python") else sys.executable

        # Create event with file
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")
        select_doc_type_and_wait(page, "Beratungsgespräch", "text=Scan/Bescheid")
        _select_qualified_client(page, base_url, e2e_env)
        page.fill('input[name="thema"]', "E2E Audit-Check")
        page.set_input_files('input[name="scan-bescheid"]', _test_pdf)
        page.click('button:has-text("Speichern")')
        page.wait_for_url(lambda url: "/events/" in url and "/new/" not in url, timeout=10000)

        # Download
        with page.expect_download():
            page.locator("a:has-text('e2e-test.pdf')").click()

        # Check AuditLog via manage.py shell
        result = run_child(
            [
                python,
                "src/manage.py",
                "shell",
                "--no-imports",
                "-c",
                "from core.models import AuditLog; "
                + "log = AuditLog.objects.filter(action='download').order_by('-timestamp').first(); "
                + "print(f'{log.action}|{log.target_type}' if log else 'NONE')",
            ],
            env=e2e_env,
            check=False,
            timeout=SHELL_TIMEOUT_SECONDS,
        )
        assert "download|Attachment" in result.stdout.strip()


class TestFileEdit:
    """File replacement on event edit."""

    def test_replace_file_on_edit(self, lead_page, base_url, e2e_env, _test_pdf, tmp_path):
        """Replacing a file on edit keeps the old version as a superseded predecessor (Refs #587 + #622).

        Stufe B (#622): Replace läuft jetzt über den per-Entry „Ersetzen"-File-
        Input, nicht mehr durch erneuten Upload in das Haupt-File-Feld.
        """
        page = lead_page

        # Create event with file
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")
        select_doc_type_and_wait(page, "Beratungsgespräch", "text=Scan/Bescheid")
        _select_qualified_client(page, base_url, e2e_env)
        page.fill('input[name="thema"]', "E2E Edit-Test")
        page.set_input_files('input[name="scan-bescheid"]', _test_pdf)
        page.click('button:has-text("Speichern")')
        page.wait_for_url(lambda url: "/events/" in url and "/new/" not in url, timeout=10000)

        # Go to edit
        page.click('a:has-text("Bearbeiten")')
        page.wait_for_load_state("domcontentloaded")

        # Upload replacement via per-Entry Replace-Input (Stufe B).
        replacement = tmp_path / "replacement.pdf"
        replacement.write_bytes(_VALID_PDF_BYTES)
        replace_input = page.locator('input[type="file"][name^="scan-bescheid__replace__"]').first
        replace_input.set_input_files(str(replacement))
        page.click('button:has-text("Speichern")')
        page.wait_for_url(lambda url: "/edit/" not in url, timeout=10000)

        # Aktuelle Version ist „replacement.pdf"; die alte „e2e-test.pdf" wandert
        # in den Vorversionen-Akkordeon. Das Top-Level-Label zeigt nur noch die
        # aktuelle Version.
        assert page.locator("text=replacement.pdf").count() >= 1
        prior_container = page.locator("[data-testid='attachment-prior-versions']")
        assert prior_container.count() == 1
        # Akkordeon aufklappen, damit die Vorversion sichtbar wird.
        prior_container.locator("summary").click()
        assert "e2e-test.pdf" in prior_container.inner_text()

        # Download current version and verify content
        with page.expect_download() as download_info:
            page.locator("a:has-text('replacement.pdf')").click()
        download = download_info.value
        with open(download.path(), "rb") as f:
            assert f.read() == _VALID_PDF_BYTES

    def test_prior_version_stays_downloadable(self, lead_page, base_url, e2e_env, _test_pdf, tmp_path):
        """Nach Ersetzen muss die Vorversion weiterhin herunterladbar sein (Refs #587)."""
        page = lead_page

        # Original anlegen
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")
        select_doc_type_and_wait(page, "Beratungsgespräch", "text=Scan/Bescheid")
        _select_qualified_client(page, base_url, e2e_env)
        page.fill('input[name="thema"]', "E2E Vorversion-Download")
        page.set_input_files('input[name="scan-bescheid"]', _test_pdf)
        page.click('button:has-text("Speichern")')
        page.wait_for_url(lambda url: "/events/" in url and "/new/" not in url, timeout=10000)

        # Ersetzen — Stufe B via per-Entry Replace-Input.
        page.click('a:has-text("Bearbeiten")')
        page.wait_for_load_state("domcontentloaded")
        replacement = tmp_path / "replacement.pdf"
        replacement.write_bytes(_VALID_PDF_BYTES)
        replace_input = page.locator('input[type="file"][name^="scan-bescheid__replace__"]').first
        replace_input.set_input_files(str(replacement))
        page.click('button:has-text("Speichern")')
        page.wait_for_url(lambda url: "/edit/" not in url, timeout=10000)

        # Vorversion-Akkordeon aufklappen und Vorversion herunterladen
        prior_container = page.locator("[data-testid='attachment-prior-versions']")
        prior_container.locator("summary").click()
        with page.expect_download() as download_info:
            prior_container.locator("a:has-text('e2e-test.pdf')").click()
        download = download_info.value
        with open(download.path(), "rb") as f:
            assert f.read() == _VALID_PDF_BYTES


class TestFileOverview:
    """Central attachment list view."""

    def test_attachment_list_shows_uploaded_files(self, lead_page, base_url, e2e_env, _test_pdf):
        """After uploading a file, it appears in the Dateien overview."""
        page = lead_page

        # First create an event with a file
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")
        select_doc_type_and_wait(page, "Beratungsgespräch", "text=Scan/Bescheid")
        _select_qualified_client(page, base_url, e2e_env)
        page.fill('input[name="thema"]', "E2E Datei-Übersicht")
        page.set_input_files('input[name="scan-bescheid"]', _test_pdf)
        page.click('button:has-text("Speichern")')
        page.wait_for_url(lambda url: "/events/" in url and "/new/" not in url, timeout=10000)

        # Navigate to attachments list
        page.goto(f"{base_url}/attachments/")
        page.wait_for_load_state("domcontentloaded")

        # Verify file appears in the table
        assert page.locator("text=e2e-test.pdf").count() >= 1
        assert page.locator("text=Beratungsgespräch").count() >= 1

    def test_attachment_list_filter_by_document_type(self, lead_page, base_url, e2e_env, _test_pdf):
        """Refs Matrix ENT-ATT-09 — Filter ``?document_type=<id>`` reduziert die Liste.

        Lädt eine Datei an einem „Beratungsgespräch"-Event hoch, ruft die
        Übersicht mit dem entsprechenden DocumentType-Filter auf und
        prüft, dass die Datei sichtbar bleibt sowie dass *kein* anderer
        DocumentType-Name in der Tabelle auftaucht.
        """
        page = lead_page

        # Upload an einem Event mit DocumentType "Beratungsgespräch".
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")
        select_doc_type_and_wait(page, "Beratungsgespräch", "text=Scan/Bescheid")
        _select_qualified_client(page, base_url, e2e_env)
        page.fill('input[name="thema"]', "E2E ATT-09 DocType-Filter")
        page.set_input_files('input[name="scan-bescheid"]', _test_pdf)
        page.click('button:has-text("Speichern")')
        page.wait_for_url(lambda url: "/events/" in url and "/new/" not in url, timeout=10000)

        # DocumentType-ID aus dem Filter-Select der Übersicht abgreifen.
        page.goto(f"{base_url}/attachments/")
        page.wait_for_load_state("domcontentloaded")
        beratung_option = page.locator("select[name='document_type'] option:has-text('Beratungsgespräch')").first
        assert beratung_option.count() == 1, "Beratungsgespräch-Option fehlt im Filter-Select."
        doc_type_id = beratung_option.get_attribute("value")
        assert doc_type_id, "DocumentType-Option hat keinen Wert."

        # Filter setzen via URL-Param (entspricht dem HTMX-Submit).
        page.goto(f"{base_url}/attachments/?document_type={doc_type_id}")
        page.wait_for_load_state("domcontentloaded")

        # Mind. eine Beratungsgespräch-Zeile sichtbar.
        assert page.locator("text=Beratungsgespräch").count() >= 1
        # Andere DocumentTypes dürfen unter dem Filter nicht in der TABLE auftauchen.
        # (Der Select hat sie weiterhin als Options; wir prüfen nur den
        # ``#attachment-table``-Container.)
        table = page.locator("#attachment-table")
        if page.locator("select[name='document_type'] option:has-text('Kontakt')").count() > 0:
            assert "Kontakt" not in table.inner_text(), (
                "Filter document_type ist undicht — andere DocumentTypes erscheinen in der Tabelle."
            )

    def test_attachment_list_htmx_returns_partial_only(self, lead_page, base_url):
        """Refs Matrix ENT-ATT-09 — ``HX-Request: true`` liefert nur das Table-Partial.

        Das Partial enthält weder ``<html>`` noch das Base-Layout (kein
        ``<nav>``, kein ``<title>``).
        """
        page = lead_page

        # In bestehender Session per fetch() ohne CSRF (GET) HTMX-Request senden.
        page.goto(f"{base_url}/attachments/", wait_until="domcontentloaded")
        partial_html = page.evaluate(
            "async (url) => {"
            "  const r = await fetch(url, {credentials: 'same-origin', headers: {'HX-Request': 'true'}});"
            "  return {status: r.status, body: await r.text()};"
            "}",
            f"{base_url}/attachments/",
        )
        assert partial_html["status"] == 200
        body = partial_html["body"].lower()
        assert "<html" not in body, "HTMX-Partial darf kein <html>-Element enthalten."
        assert "hauptnavigation" not in body, "HTMX-Partial darf das Navigations-Layout nicht enthalten."

    def test_sidebar_has_dateien_link(self, lead_page, base_url):
        """Sidebar shows 'Dateien' navigation link."""
        page = lead_page
        page.goto(f"{base_url}/")
        page.wait_for_load_state("domcontentloaded")
        link = page.locator('[data-testid="nav-attachments"]')
        assert link.count() == 1
        assert link.get_attribute("href") == "/attachments/"


class TestFileSensitivity:
    """Sensitivity-based access control for file fields."""

    def test_staff_cannot_see_high_sensitivity_file_field(self, staff_page, base_url):
        """Staff cannot see FILE field with sensitivity='high' in form."""
        page = staff_page
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")

        select_doc_type_and_wait(page, "Beratungsgespräch", "text=Dauer")

        # Scan/Bescheid has sensitivity="high" — staff should NOT see it
        assert page.locator("text=Scan/Bescheid").count() == 0

    def test_lead_can_see_high_sensitivity_file_field(self, lead_page, base_url):
        """Lead can see FILE field with sensitivity='high' in form."""
        page = lead_page
        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")

        select_doc_type_and_wait(page, "Beratungsgespräch", "text=Scan/Bescheid")

        assert page.locator("text=Scan/Bescheid").count() >= 1


class TestStaffAttachmentReachable:
    """Refs #1142: Verschlüsselte Anhänge müssen im Default-Flow für Fachkraft
    erreichbar sein — der Kontakt-Typ (NORMAL) trägt dafür das ``anhang``-Feld.
    """

    @pytest.mark.smoke
    def test_staff_uploads_file_via_kontakt_anhang(self, staff_page, base_url, _test_pdf):
        """Fachkraft lädt am Kontakt eine Datei hoch und kann sie wieder
        herunterladen (Encrypt-Roundtrip) — vor #1142 gab es kein erreichbares
        Datei-Feld für Fachkraft/Assistenz."""
        page = staff_page

        page.goto(f"{base_url}/events/new/")
        page.wait_for_load_state("domcontentloaded")

        # Kontakt ist NORMAL → für Fachkraft erstellbar; das anhang-Feld ist
        # NORMAL-sichtbar (anders als Scan/Bescheid mit sensitivity='high').
        select_doc_type_and_wait(page, "Kontakt", 'input[name="anhang"]')

        # Datei über den echten File-Chooser setzen (wie ein realer Nutzer).
        # ``set_input_files`` direkt auf das frisch via HTMX eingeswappte Feld ist
        # zeitkritisch und verwirft die Auswahl gelegentlich; der Chooser-Weg ist
        # deterministisch. Kontakt erlaubt anonyme Erfassung — keine Person nötig.
        set_files_on_swapped_input(page, 'input[name="anhang"]', _test_pdf)
        page.click('button:has-text("Speichern")')
        page.wait_for_url(lambda url: "/events/" in url and "/new/" not in url, timeout=10000)

        # Datei erscheint auf der Detailseite und ist byte-genau herunterladbar.
        # Wartendes ``expect`` statt ``.count()`` (Refs #1606): Unter Last (``-n 2``)
        # ist der Anhang beim Assert noch nicht gerendert; ``.count()`` wartet nicht
        # und liefert dann ``0`` (``AssertionError: assert 0 >= 1``), ``expect`` pollt.
        expect(page.locator("text=e2e-test.pdf").first).to_be_visible()
        with page.expect_download() as download_info:
            page.locator("a:has-text('e2e-test.pdf')").click()
        download = download_info.value
        with open(download.path(), "rb") as f:
            assert f.read() == _VALID_PDF_BYTES
