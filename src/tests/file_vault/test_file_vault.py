"""Tests for file vault service + views."""

import struct
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

# ``store_encrypted_file`` ruft seit #610 libmagic für die Magic-Bytes-Prüfung
# auf. Ohne libmagic (Host ohne ``libmagic1``) sind diese Tests nicht lauffähig
# — im Docker-Image bzw. CI ist die Bibliothek installiert.
try:
    import magic

    magic.from_buffer(b"%PDF-1.4\n", mime=True)
except Exception as _libmagic_exc:  # noqa: BLE001 — libmagic-Shared-Library fehlt
    pytest.skip(
        f"libmagic nicht lauffähig ({_libmagic_exc}) — Tests erfordern libmagic1.",
        allow_module_level=True,
    )

from core.models import AuditLog, DocumentType, DocumentTypeField, Event, FieldTemplate, Settings  # noqa: E402
from core.models.attachment import Attachment  # noqa: E402
from core.services.audit.hash import hmac_hash_value  # noqa: E402
from core.services.file_vault import (  # noqa: E402  # noqa: E402
    EncryptionError,
    ScanResult,
    VirusScannerUnavailableError,
    delete_attachment_file,
    delete_attachments_for,
    get_attachment_path,
    get_decrypted_file_stream,
    get_original_filename,
    store_encrypted_file,
)

# Echte Magic-Bytes für MIME-Prüfung (Refs #610).
# ``store_encrypted_file`` lehnt seit #610 Dateien ab, deren Bytes nicht zum
# deklarierten ``content_type`` passen — Tests brauchen daher echte Header.
PDF_HEADER = (
    b"%PDF-1.4\n"
    b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Count 0/Kids[]>>endobj\n"
    b"xref\n0 3\n0000000000 65535 f\n"
    b"trailer<</Size 3/Root 1 0 R>>\n"
    b"startxref\n9\n%%EOF\n"
)
PNG_HEADER = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    b"\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4"
    b"\x89\x00\x00\x00\rIDATx\x9cc````"
    b"\x00\x00\x00\x05\x00\x01\xa5\xf6E@\x00\x00\x00\x00IE"
    b"ND\xaeB`\x82"
)
ZIP_HEADER = b"PK\x03\x04" + b"\x00" * 26  # Minimaler ZIP-Local-File-Header.
HTML_HEADER = b"<!DOCTYPE html>\n<html><body>"


@pytest.fixture
def doc_type_with_file(facility):
    dt = DocumentType.objects.create(
        facility=facility,
        name="DocWithFile",
        sensitivity=DocumentType.Sensitivity.NORMAL,
    )
    ft_text = FieldTemplate.objects.create(
        facility=facility,
        name="Notiz",
        field_type=FieldTemplate.FieldType.TEXT,
    )
    ft_file = FieldTemplate.objects.create(
        facility=facility,
        name="Scan",
        field_type=FieldTemplate.FieldType.FILE,
    )
    DocumentTypeField.objects.create(document_type=dt, field_template=ft_text, sort_order=0)
    DocumentTypeField.objects.create(document_type=dt, field_template=ft_file, sort_order=1)
    return dt, ft_text, ft_file


@pytest.fixture
def event_with_file(facility, staff_user, doc_type_with_file, _encryption_key, settings):
    dt, ft_text, ft_file = doc_type_with_file
    event = Event.objects.create(
        facility=facility,
        document_type=dt,
        occurred_at=timezone.now(),
        data_json={"notiz": "Test"},
        created_by=staff_user,
    )
    uploaded = SimpleUploadedFile("testfile.pdf", PDF_HEADER, content_type="application/pdf")
    settings.MEDIA_ROOT = str(settings.MEDIA_ROOT)  # ensure it's a string path
    attachment = store_encrypted_file(facility, uploaded, ft_file, event, staff_user)
    event.data_json["scan"] = {"__file__": True, "attachment_id": str(attachment.pk)}
    event.save(update_fields=["data_json"])
    return event, attachment


@pytest.mark.django_db
@pytest.mark.usefixtures("_encryption_key")
class TestFileVaultService:
    def test_store_and_retrieve(self, facility, staff_user, doc_type_with_file):
        dt, _, ft_file = doc_type_with_file
        event = Event.objects.create(
            facility=facility,
            document_type=dt,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        content = PDF_HEADER
        uploaded = SimpleUploadedFile("test.pdf", content, content_type="application/pdf")

        attachment = store_encrypted_file(facility, uploaded, ft_file, event, staff_user)

        assert attachment.pk is not None
        assert attachment.event == event
        assert attachment.field_template == ft_file
        assert attachment.file_size == len(content)
        assert attachment.mime_type == "application/pdf"
        assert attachment.storage_filename.endswith(".enc")

        # Physical file exists
        path = get_attachment_path(attachment)
        assert path.exists()

        # Original filename is encrypted and decryptable
        assert get_original_filename(attachment) == "test.pdf"

    def test_store_persists_verified_detected_mime(self, facility, staff_user, doc_type_with_file):
        """Refs #1274 (T10): der per libmagic verifizierte MIME wird beim Upload
        persistiert (nicht nur für den Gleichheits-Check berechnet und verworfen)."""
        dt, _, ft_file = doc_type_with_file
        event = Event.objects.create(
            facility=facility,
            document_type=dt,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        uploaded = SimpleUploadedFile("verify.pdf", PDF_HEADER, content_type="application/pdf")

        attachment = store_encrypted_file(facility, uploaded, ft_file, event, staff_user)

        assert attachment.detected_mime == "application/pdf"

    def test_stored_file_is_v2_bound_and_roundtrips(self, facility, staff_user, doc_type_with_file):
        """A4.5 (Refs #1016): produktiv gespeicherte Dateien sind v2 (an die
        Storage-ID gebunden) und werden über genau diese Bindung wieder
        entschlüsselt. Regression-Guard gegen ein stilles Zurückfallen auf das
        ungebundene v1-Format."""
        dt, _, ft_file = doc_type_with_file
        event = Event.objects.create(
            facility=facility,
            document_type=dt,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        uploaded = SimpleUploadedFile("test.pdf", PDF_HEADER, content_type="application/pdf")
        attachment = store_encrypted_file(facility, uploaded, ft_file, event, staff_user)

        with open(get_attachment_path(attachment), "rb") as f:
            (version,) = struct.unpack(">B", f.read(1))
        assert version == 2, "Produktiv gespeicherte Datei muss v2-gebunden sein."
        assert b"".join(get_decrypted_file_stream(attachment)) == PDF_HEADER

    def test_stored_v2_file_resists_header_tampering(self, facility, staff_user, doc_type_with_file):
        """A4.5/PR-Review bug_002: ein auf der Disk manipulierter v2-Header
        (Downgrade auf v1 ODER count=0-Blanking) fuehrt auf dem Download-Pfad
        (get_decrypted_file_stream) zu EncryptionError statt stiller Korruption
        bzw. stillem Leeren der Datei."""
        dt, _, ft_file = doc_type_with_file
        event = Event.objects.create(
            facility=facility,
            document_type=dt,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        uploaded = SimpleUploadedFile("test.pdf", PDF_HEADER, content_type="application/pdf")
        attachment = store_encrypted_file(facility, uploaded, ft_file, event, staff_user)
        path = get_attachment_path(attachment)
        original = path.read_bytes()
        assert original[0] == 2

        # 1. Downgrade: Header-Byte 0x02 -> 0x01.
        path.write_bytes(b"\x01" + original[1:])
        with pytest.raises(EncryptionError, match="binding"):
            list(get_decrypted_file_stream(attachment))

        # 2. Blanking: [v2][count=0] (5-Byte-Overwrite).
        path.write_bytes(struct.pack(">B", 2) + struct.pack(">I", 0))
        with pytest.raises(EncryptionError, match="binding"):
            list(get_decrypted_file_stream(attachment))

    def test_uuid_filename_no_leakage(self, facility, staff_user, doc_type_with_file):
        dt, _, ft_file = doc_type_with_file
        event = Event.objects.create(
            facility=facility,
            document_type=dt,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        uploaded = SimpleUploadedFile("geheim_bescheid.pdf", PDF_HEADER, content_type="application/pdf")
        attachment = store_encrypted_file(facility, uploaded, ft_file, event, staff_user)

        # Storage filename must not contain original name
        assert "geheim" not in attachment.storage_filename
        assert "bescheid" not in attachment.storage_filename

    def test_facility_directory_isolation(self, organization, staff_user, doc_type_with_file):
        from core.models import Facility

        dt, _, ft_file = doc_type_with_file
        facility_a = dt.facility
        facility_b = Facility.objects.create(organization=organization, name="Other")

        event = Event.objects.create(
            facility=facility_a,
            document_type=dt,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        uploaded = SimpleUploadedFile("test.pdf", PDF_HEADER, content_type="application/pdf")
        attachment = store_encrypted_file(facility_a, uploaded, ft_file, event, staff_user)

        path = get_attachment_path(attachment)
        assert str(facility_a.pk) in str(path)
        assert str(facility_b.pk) not in str(path)

    def test_delete_attachment_file(self, event_with_file):
        _, attachment = event_with_file
        path = get_attachment_path(attachment)
        assert path.exists()

        delete_attachment_file(attachment)
        assert not path.exists()

    def test_delete_attachments_for(self, event_with_file):
        event, attachment = event_with_file
        path = get_attachment_path(attachment)
        assert path.exists()

        delete_attachments_for(event)
        assert not path.exists()
        assert Attachment.objects.filter(event=event).count() == 0

    def test_file_field_forces_encrypted(self, facility):
        ft = FieldTemplate.objects.create(
            facility=facility,
            name="FileTest",
            field_type=FieldTemplate.FieldType.FILE,
            is_encrypted=False,  # should be overridden
        )
        ft.refresh_from_db()
        assert ft.is_encrypted is True


@pytest.mark.django_db
@pytest.mark.usefixtures("_encryption_key")
class TestFileUploadView:
    def test_create_event_with_file(self, client, staff_user, facility, doc_type_with_file):
        dt, ft_text, ft_file = doc_type_with_file
        Settings.objects.get_or_create(facility=facility)

        client.force_login(staff_user)
        uploaded = SimpleUploadedFile("bescheid.pdf", PDF_HEADER, content_type="application/pdf")

        response = client.post(
            reverse("core:event_create"),
            {
                "document_type": str(dt.pk),
                "occurred_at": timezone.now().strftime("%Y-%m-%dT%H:%M"),
                "notiz": "Test text",
                "scan": uploaded,
            },
        )
        assert response.status_code == 302  # redirect to detail

        event = Event.objects.filter(document_type=dt).latest("created_at")
        assert "scan" in event.data_json
        # Stufe B (#622): Neue Events nutzen __files__-Format.
        marker = event.data_json["scan"]
        assert marker.get("__files__") is True
        assert len(marker["entries"]) == 1

        attachment = Attachment.objects.get(event=event)
        assert attachment.field_template == ft_file
        assert attachment.file_size == len(PDF_HEADER)

    def test_download_requires_auth(self, client, event_with_file):
        event, attachment = event_with_file
        url = reverse("core:attachment_download", kwargs={"pk": event.pk, "attachment_pk": attachment.pk})
        response = client.get(url)
        assert response.status_code == 302  # redirect to login

    def test_download_works_for_staff(self, client, staff_user, event_with_file):
        event, attachment = event_with_file
        client.force_login(staff_user)
        url = reverse("core:attachment_download", kwargs={"pk": event.pk, "attachment_pk": attachment.pk})
        response = client.get(url)
        assert response.status_code == 200
        # PDFs are now served inline by default (#508 — MIME-Whitelist)
        assert response["Content-Disposition"] == 'inline; filename="testfile.pdf"'

        # Verify content is decrypted correctly
        content = b"".join(response.streaming_content)
        assert content == PDF_HEADER

    def test_download_serves_verified_mime_not_browser_mime(self, client, staff_user, event_with_file):
        """Refs #1274 (T10): Der Download liefert den verifizierten (libmagic)
        MIME aus, nicht den vom Browser gemeldeten ``content_type``.

        Wir verbiegen den browser-gemeldeten ``mime_type`` auf einen gefährlichen
        Wert (``text/html`` — würde sonst aktiv gerendert), während der beim
        Upload verifizierte ``detected_mime`` weiterhin ``application/pdf`` ist.
        Der Download muss den verifizierten Typ verwenden → sicheres Inline-PDF.
        """
        event, attachment = event_with_file
        # Beim Upload als application/pdf verifiziert (Refs #1274).
        assert attachment.detected_mime == "application/pdf"
        # Browser-gemeldeten Typ auf einen aktiv-renderbaren Wert verbiegen
        # (lügender Client / Bestandsdaten) — der Download darf ihn ignorieren.
        Attachment.objects.filter(pk=attachment.pk).update(mime_type="text/html")

        client.force_login(staff_user)
        url = reverse("core:attachment_download", kwargs={"pk": event.pk, "attachment_pk": attachment.pk})
        response = client.get(url)
        assert response.status_code == 200
        # Verifizierter Typ ist maßgeblich: Content-Type + Inline-Disposition.
        assert response["Content-Type"] == "application/pdf"
        assert response["Content-Disposition"] == 'inline; filename="testfile.pdf"'

    def test_download_force_attachment_with_query_param(self, client, staff_user, event_with_file):
        """?download=1 forces Content-Disposition: attachment even for whitelisted MIME types."""
        event, attachment = event_with_file
        client.force_login(staff_user)
        url = reverse("core:attachment_download", kwargs={"pk": event.pk, "attachment_pk": attachment.pk})
        response = client.get(url + "?download=1")
        assert response.status_code == 200
        assert response["Content-Disposition"] == 'attachment; filename="testfile.pdf"'

    def test_download_image_inline_by_default(self, client, staff_user, facility, doc_type_with_file):
        """Images are served inline by default (#508)."""
        dt, _, ft_file = doc_type_with_file
        event = Event.objects.create(
            facility=facility,
            document_type=dt,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        uploaded = SimpleUploadedFile("photo.png", PNG_HEADER, content_type="image/png")
        attachment = store_encrypted_file(facility, uploaded, ft_file, event, staff_user)

        client.force_login(staff_user)
        url = reverse("core:attachment_download", kwargs={"pk": event.pk, "attachment_pk": attachment.pk})
        response = client.get(url)
        assert response.status_code == 200
        assert response["Content-Disposition"] == 'inline; filename="photo.png"'

    def test_download_zip_falls_back_to_attachment(self, client, staff_user, facility, doc_type_with_file):
        """Non-whitelisted MIME types are served as attachment (#508)."""
        dt, _, ft_file = doc_type_with_file
        # ``zip`` ist nicht in der Default-Whitelist (Refs #771); explizit
        # zulassen, damit der Download-Pfad geprueft werden kann.
        Settings.objects.update_or_create(
            facility=facility,
            defaults={"allowed_file_types": "pdf,zip", "max_file_size_mb": 10},
        )
        event = Event.objects.create(
            facility=facility,
            document_type=dt,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        uploaded = SimpleUploadedFile("archive.zip", ZIP_HEADER, content_type="application/zip")
        attachment = store_encrypted_file(facility, uploaded, ft_file, event, staff_user)

        client.force_login(staff_user)
        url = reverse("core:attachment_download", kwargs={"pk": event.pk, "attachment_pk": attachment.pk})
        response = client.get(url)
        assert response.status_code == 200
        assert response["Content-Disposition"] == 'attachment; filename="archive.zip"'

    def test_download_html_does_not_render_inline(self, client, staff_user, facility, doc_type_with_file):
        """text/html is NOT inline-renderable — XSS risk (#508)."""
        dt, _, ft_file = doc_type_with_file
        # ``html`` ist nicht in der Default-Whitelist (Refs #771); explizit
        # zulassen, damit der Download-Pfad geprueft werden kann.
        Settings.objects.update_or_create(
            facility=facility,
            defaults={"allowed_file_types": "pdf,html", "max_file_size_mb": 10},
        )
        event = Event.objects.create(
            facility=facility,
            document_type=dt,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        uploaded = SimpleUploadedFile("evil.html", HTML_HEADER, content_type="text/html")
        attachment = store_encrypted_file(facility, uploaded, ft_file, event, staff_user)

        client.force_login(staff_user)
        url = reverse("core:attachment_download", kwargs={"pk": event.pk, "attachment_pk": attachment.pk})
        response = client.get(url)
        assert response.status_code == 200
        assert response["Content-Disposition"] == 'attachment; filename="evil.html"'

    def test_download_returns_404_when_file_missing_on_disk(self, client, staff_user, event_with_file):
        """If the encrypted file is missing on disk, the view returns 404
        instead of crashing the streaming response (which would manifest as
        a connection reset / "Secure Connection Failed" in the browser).
        """
        from core.services.file_vault import get_attachment_path

        event, attachment = event_with_file
        get_attachment_path(attachment).unlink()

        client.force_login(staff_user)
        url = reverse("core:attachment_download", kwargs={"pk": event.pk, "attachment_pk": attachment.pk})
        response = client.get(url)
        assert response.status_code == 404

    def test_download_creates_audit_log(self, client, staff_user, event_with_file):
        from core.models import AuditLog

        event, attachment = event_with_file
        client.force_login(staff_user)
        url = reverse("core:attachment_download", kwargs={"pk": event.pk, "attachment_pk": attachment.pk})
        client.get(url)

        log = AuditLog.objects.filter(action=AuditLog.Action.DOWNLOAD).latest("timestamp")
        assert log.target_type == "Attachment"
        assert log.target_id == str(attachment.pk)

    def test_download_rate_limited_after_120_requests(self, client, staff_user, event_with_file, ratelimit_enabled):
        """S3 (Refs #1084): AttachmentDownloadView entschluesselt pro Request —
        RATELIMIT_FREQUENT (120/h/User) drosselt Massen-Downloads.

        Tests laufen mit ``RATELIMIT_ENABLE = False``; ``ratelimit_enabled``
        schaltet es an und haelt das Zaehlfenster fest (Refs #1900 — ohne das
        konnte die Stundengrenze mitten in die Schleife fallen und der 121.
        Request kam mit 200 zurueck). django-ratelimit mit ``block=True``
        antwortet via ``handler403`` mit 429 (Refs #1354).
        """
        event, attachment = event_with_file
        client.force_login(staff_user)
        url = reverse("core:attachment_download", kwargs={"pk": event.pk, "attachment_pk": attachment.pk})
        for _ in range(120):
            assert client.get(url).status_code == 200
        assert client.get(url).status_code == 429

    def test_detail_view_shows_file_info(self, client, staff_user, event_with_file):
        event, attachment = event_with_file
        client.force_login(staff_user)
        response = client.get(reverse("core:event_detail", kwargs={"pk": event.pk}))
        content = response.content.decode()
        assert "testfile.pdf" in content

    def test_attachment_list_view(self, client, staff_user, event_with_file, facility):
        client.force_login(staff_user)
        response = client.get(reverse("core:attachment_list"))
        assert response.status_code == 200
        content = response.content.decode()
        assert "testfile.pdf" in content


@pytest.mark.django_db
@pytest.mark.usefixtures("_encryption_key")
class TestAttachmentListSensitivityFiltering:
    """Verify that the attachment list filters by sensitivity BEFORE slicing."""

    def test_attachments_list_filters_before_slicing(self, client, staff_user, facility, settings):
        """Staff (max ELEVATED) must see NORMAL attachments even if many HIGH
        attachments exist — the sensitivity filter must run before the [:200]
        slice so that invisible HIGH records do not push visible NORMAL records
        out of the result window.
        """
        settings.ENCRYPTION_KEYS = Fernet.generate_key().decode("utf-8")

        ft_file = FieldTemplate.objects.create(
            facility=facility,
            name="Datei",
            field_type=FieldTemplate.FieldType.FILE,
            sensitivity=DocumentType.Sensitivity.NORMAL,
        )

        # HIGH doc type — invisible to STAFF
        dt_high = DocumentType.objects.create(
            facility=facility,
            name="Geheim",
            sensitivity=DocumentType.Sensitivity.HIGH,
        )
        DocumentTypeField.objects.create(document_type=dt_high, field_template=ft_file, sort_order=0)

        # NORMAL doc type — visible to STAFF
        dt_normal = DocumentType.objects.create(
            facility=facility,
            name="Offen",
            sensitivity=DocumentType.Sensitivity.NORMAL,
        )
        DocumentTypeField.objects.create(document_type=dt_normal, field_template=ft_file, sort_order=0)

        # Create 5 HIGH events with attachments (newer, would fill the slice)
        for i in range(5):
            ev = Event.objects.create(
                facility=facility,
                document_type=dt_high,
                occurred_at=timezone.now(),
                data_json={},
                created_by=staff_user,
            )
            uploaded = SimpleUploadedFile(f"secret_{i}.pdf", PDF_HEADER, content_type="application/pdf")
            store_encrypted_file(facility, uploaded, ft_file, ev, staff_user)

        # Create 2 NORMAL events with attachments (older, would be pushed out)
        for i in range(2):
            ev = Event.objects.create(
                facility=facility,
                document_type=dt_normal,
                occurred_at=timezone.now(),
                data_json={},
                created_by=staff_user,
            )
            uploaded = SimpleUploadedFile(f"open_{i}.pdf", PDF_HEADER, content_type="application/pdf")
            store_encrypted_file(facility, uploaded, ft_file, ev, staff_user)

        client.force_login(staff_user)
        response = client.get(reverse("core:attachment_list"))
        assert response.status_code == 200
        content = response.content.decode()

        # NORMAL attachments must be visible
        assert "open_0.pdf" in content
        assert "open_1.pdf" in content

        # HIGH attachments must NOT be visible to staff
        assert "secret_0.pdf" not in content

    def test_attachments_list_field_level_sensitivity_filtered(self, client, staff_user, facility, settings):
        """Attachments whose field_template has HIGH sensitivity are hidden
        from STAFF even when the doc_type is NORMAL.
        """
        settings.ENCRYPTION_KEYS = Fernet.generate_key().decode("utf-8")

        ft_normal = FieldTemplate.objects.create(
            facility=facility,
            name="NormalFile",
            field_type=FieldTemplate.FieldType.FILE,
        )
        ft_high = FieldTemplate.objects.create(
            facility=facility,
            name="HighFile",
            field_type=FieldTemplate.FieldType.FILE,
            sensitivity=DocumentType.Sensitivity.HIGH,
        )

        dt = DocumentType.objects.create(
            facility=facility,
            name="Mischtyp",
            sensitivity=DocumentType.Sensitivity.NORMAL,
        )
        DocumentTypeField.objects.create(document_type=dt, field_template=ft_normal, sort_order=0)
        DocumentTypeField.objects.create(document_type=dt, field_template=ft_high, sort_order=1)

        ev = Event.objects.create(
            facility=facility,
            document_type=dt,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        uploaded_normal = SimpleUploadedFile("visible.pdf", PDF_HEADER, content_type="application/pdf")
        store_encrypted_file(facility, uploaded_normal, ft_normal, ev, staff_user)

        uploaded_high = SimpleUploadedFile("hidden.pdf", PDF_HEADER, content_type="application/pdf")
        store_encrypted_file(facility, uploaded_high, ft_high, ev, staff_user)

        client.force_login(staff_user)
        response = client.get(reverse("core:attachment_list"))
        assert response.status_code == 200
        content = response.content.decode()

        assert "visible.pdf" in content
        assert "hidden.pdf" not in content


@pytest.mark.django_db
@pytest.mark.usefixtures("_encryption_key")
class TestFileValidation:
    def test_invalid_extension_rejected(self, client, staff_user, facility, doc_type_with_file):
        dt, _, _ = doc_type_with_file
        Settings.objects.get_or_create(
            facility=facility, defaults={"allowed_file_types": "pdf,jpg", "max_file_size_mb": 10}
        )

        client.force_login(staff_user)
        uploaded = SimpleUploadedFile("virus.exe", b"bad content", content_type="application/octet-stream")

        response = client.post(
            reverse("core:event_create"),
            {
                "document_type": str(dt.pk),
                "occurred_at": timezone.now().strftime("%Y-%m-%dT%H:%M"),
                "notiz": "test",
                "scan": uploaded,
            },
        )
        # Should stay on the form (not redirect)
        assert response.status_code == 200
        assert Attachment.objects.count() == 0

    def test_oversized_file_rejected(self, client, staff_user, facility, doc_type_with_file):
        dt, _, _ = doc_type_with_file
        Settings.objects.get_or_create(facility=facility, defaults={"allowed_file_types": "pdf", "max_file_size_mb": 1})

        client.force_login(staff_user)
        # 2 MB file exceeds 1 MB limit
        uploaded = SimpleUploadedFile("big.pdf", b"X" * (2 * 1024 * 1024), content_type="application/pdf")

        response = client.post(
            reverse("core:event_create"),
            {
                "document_type": str(dt.pk),
                "occurred_at": timezone.now().strftime("%Y-%m-%dT%H:%M"),
                "notiz": "test",
                "scan": uploaded,
            },
        )
        assert response.status_code == 200
        assert Attachment.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.usefixtures("_encryption_key")
class TestVirusScanIntegration:
    """``store_encrypted_file`` darf infizierte Dateien niemals verschlüsseln
    und muss jeden Fund als ``SECURITY_VIOLATION`` protokollieren (Issue #524)."""

    def _event(self, facility, staff_user, doc_type_with_file):
        dt, _, ft_file = doc_type_with_file
        event = Event.objects.create(
            facility=facility,
            document_type=dt,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        return event, ft_file

    def test_infected_file_raises_validation_error(self, facility, staff_user, doc_type_with_file):
        event, ft_file = self._event(facility, staff_user, doc_type_with_file)
        uploaded = SimpleUploadedFile("malware.pdf", b"bad", content_type="application/pdf")

        with (
            patch(
                "core.services.file_vault.policy.scan_file",
                return_value=ScanResult(clean=False, infected=True, signature="Eicar-Test-Signature"),
            ),
            pytest.raises(ValidationError) as exc_info,
        ):
            store_encrypted_file(facility, uploaded, ft_file, event, staff_user)

        assert "Eicar-Test-Signature" in str(exc_info.value)
        # Keine Attachment-Zeile, keine verschlüsselte Datei auf Platte.
        assert Attachment.objects.filter(event=event).count() == 0

    def test_infected_file_creates_security_violation_audit_log(self, facility, staff_user, doc_type_with_file):
        event, ft_file = self._event(facility, staff_user, doc_type_with_file)
        uploaded = SimpleUploadedFile("malware.pdf", b"bad", content_type="application/pdf")

        with (
            patch(
                "core.services.file_vault.policy.scan_file",
                return_value=ScanResult(clean=False, infected=True, signature="Eicar-Test-Signature"),
            ),
            pytest.raises(ValidationError),
        ):
            store_encrypted_file(facility, uploaded, ft_file, event, staff_user)

        log = AuditLog.objects.filter(action=AuditLog.Action.SECURITY_VIOLATION).latest("timestamp")
        assert log.user == staff_user
        assert log.facility == facility
        assert log.detail["reason"] == "virus_detected"
        assert log.detail["signature"] == "Eicar-Test-Signature"
        assert "filename" not in log.detail  # Refs #1751: write-time minimiert
        assert log.detail["filename_hash"] == hmac_hash_value("malware.pdf")
        assert log.detail["filename_ext"] == "pdf"

    def test_scanner_unavailable_fails_closed(self, facility, staff_user, doc_type_with_file):
        event, ft_file = self._event(facility, staff_user, doc_type_with_file)
        uploaded = SimpleUploadedFile("ok.pdf", b"ok", content_type="application/pdf")

        with (
            patch(
                "core.services.file_vault.policy.scan_file",
                side_effect=VirusScannerUnavailableError("connection refused"),
            ),
            pytest.raises(ValidationError),
        ):
            store_encrypted_file(facility, uploaded, ft_file, event, staff_user)

        assert Attachment.objects.filter(event=event).count() == 0
        log = AuditLog.objects.filter(action=AuditLog.Action.SECURITY_VIOLATION).latest("timestamp")
        assert log.detail["reason"] == "virus_scanner_unavailable"

    def test_clean_file_is_stored(self, facility, staff_user, doc_type_with_file):
        event, ft_file = self._event(facility, staff_user, doc_type_with_file)
        uploaded = SimpleUploadedFile("ok.pdf", PDF_HEADER, content_type="application/pdf")

        with patch(
            "core.services.file_vault.policy.scan_file",
            return_value=ScanResult(clean=True, infected=False),
        ):
            attachment = store_encrypted_file(facility, uploaded, ft_file, event, staff_user)

        assert attachment.pk is not None
        assert Attachment.objects.filter(event=event).count() == 1


@pytest.mark.django_db
@pytest.mark.usefixtures("_encryption_key")
class TestAttachmentAtomicity:
    """Event-ORM und Dateioperationen müssen atomar sein (Refs #584).

    Scheitert `store_encrypted_file`, darf weder das Event noch der
    Attachment-Record in der DB verbleiben — und im Update-Pfad darf die
    alte Datei nicht gelöscht werden.
    """

    def test_create_rolls_back_event_when_file_store_fails(self, client, staff_user, facility, doc_type_with_file):
        """Virus/Upload-Fehler im Create-Pfad legt kein Event an.

        Refs #1345: Der Create-Pfad zieht Scan + Verschlüsselung als
        ``prepare_encrypted_upload`` VOR die ``transaction.atomic()`` (der
        AuditLog-Advisory-Lock soll nicht über den Scan gehalten werden). Ein
        Virus-/Policy-Reject scheitert daher, BEVOR ``create_event`` läuft — es
        entsteht gar kein Event, das zurückgerollt werden müsste. Wir mocken
        genau diese pre-tx Stufe (seit #1831 laeuft sie in ``stage_uploads``;
        Patch-Ziel ist der Paket-Alias ``core.services.file_vault``, aus dem
        der funktionslokale Import zur Aufrufzeit aufloest — Patch-Vertrag im
        Modul-Docstring von ``services/attachments/crud.py``) mit einem
        gültigen PDF-Upload, damit der Reject
        nachweislich aus dem Mock und nicht aus einer beiläufig fehlgeschlagenen
        Magic-Bytes-Prüfung stammt.
        """
        dt, _, _ = doc_type_with_file
        Settings.objects.get_or_create(facility=facility)

        client.force_login(staff_user)
        uploaded = SimpleUploadedFile("infected.pdf", PDF_HEADER, content_type="application/pdf")

        events_before = Event.objects.count()
        attachments_before = Attachment.objects.count()

        with patch(
            "core.services.file_vault.prepare_encrypted_upload",
            side_effect=ValidationError("virus"),
        ):
            response = client.post(
                reverse("core:event_create"),
                {
                    "document_type": str(dt.pk),
                    "occurred_at": timezone.now().strftime("%Y-%m-%dT%H:%M"),
                    "notiz": "x",
                    "scan": uploaded,
                },
            )

        # Formular rendert, Event- und Attachment-Zählung unverändert.
        assert response.status_code == 200
        assert Event.objects.count() == events_before
        assert Attachment.objects.count() == attachments_before

    def test_update_preserves_old_file_when_new_upload_fails(
        self, client, staff_user, event_with_file, doc_type_with_file
    ):
        """Scheitert die neue Datei im Update-Pfad, bleibt die alte vollständig
        erhalten (DB + Filesystem).

        Refs #1956: Der Update-Pfad staged Scan + Verschlüsselung wie der
        Anlage-Pfad VOR der ``transaction.atomic()``. Die maßgebliche Naht ist
        damit ``prepare_encrypted_upload`` — gemockt über den Paket-Alias, den
        ``stage_attachment_uploads`` funktionslokal auflöst (Patch-Vertrag in
        ``services/attachments/crud.py``). Das frühere Ziel
        ``store_encrypted_file`` liegt nicht mehr in diesem Pfad.
        """
        event, old_attachment = event_with_file
        dt, _, ft_file = doc_type_with_file
        old_path = get_attachment_path(old_attachment)
        assert old_path.exists()

        client.force_login(staff_user)
        # Gueltiger PDF-Header: der Reject muss nachweislich aus dem Mock
        # kommen und nicht beilaeufig aus der Magic-Bytes-Pruefung — sonst
        # waere der Patch tot und der Test bewiese nichts (Refs #1956).
        new_upload = SimpleUploadedFile("new.pdf", PDF_HEADER, content_type="application/pdf")

        with patch(
            "core.services.file_vault.prepare_encrypted_upload",
            side_effect=ValidationError("virus"),
        ):
            response = client.post(
                reverse("core:event_update", kwargs={"pk": event.pk}),
                {
                    "document_type": str(dt.pk),
                    "occurred_at": event.occurred_at.strftime("%Y-%m-%dT%H:%M"),
                    "notiz": event.data_json.get("notiz", ""),
                    "scan": new_upload,
                    "expected_updated_at": event.updated_at.isoformat(),
                },
            )

        # Alter Attachment-Record unverändert, alte Datei noch auf Platte.
        assert Attachment.objects.filter(pk=old_attachment.pk).exists()
        assert old_path.exists()
        # Kein neuer Attachment-Record (Rollback).
        assert Attachment.objects.filter(event=event).count() == 1
        # Response: Redirect oder Form-Rerender, nie 500 — das Formular muss
        # in jedem Fall gnadenvoll wieder ins UI kommen.
        assert response.status_code in (200, 302)


@pytest.mark.django_db
@pytest.mark.usefixtures("_encryption_key")
class TestStorageOrphanCleanup:
    """Direct-Cleanup beim Service + periodisches Orphan-Cleanup (#662)."""

    def test_db_save_failure_removes_just_written_file(self, facility, staff_user, doc_type_with_file):
        """Schlaegt Attachment.objects.create fehl, wird die ``.enc``-Datei
        in derselben Service-Funktion wieder geloescht — kein Orphan."""
        dt, _, ft_file = doc_type_with_file
        event = Event.objects.create(
            facility=facility,
            document_type=dt,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        uploaded = SimpleUploadedFile("test.pdf", PDF_HEADER, content_type="application/pdf")

        from core.services import file_vault as fv

        before = (
            {p.name for p in fv._facility_dir(facility).glob("*.enc")} if fv._facility_dir(facility).exists() else set()
        )

        with patch.object(Attachment.objects, "create", side_effect=RuntimeError("DB down")):
            with pytest.raises(RuntimeError):
                store_encrypted_file(facility, uploaded, ft_file, event, staff_user)

        after = (
            {p.name for p in fv._facility_dir(facility).glob("*.enc")} if fv._facility_dir(facility).exists() else set()
        )
        assert after == before, f"Service hat Orphan zurueckgelassen: {after - before}"

    def test_cleanup_orphan_storage_files_removes_unreferenced(
        self, facility, staff_user, doc_type_with_file, settings, tmp_path
    ):
        """Eine ``.enc``-Datei ohne ``Attachment``-Record und aelter als
        ``min_age_seconds`` wird vom Cleanup-Helper entfernt."""
        from core.services.file_vault import cleanup_orphan_storage_files

        # Own media root: a cursor or old files of another run must not decide the result (Refs #3121).
        settings.MEDIA_ROOT = tmp_path

        # Echte Attachment-Datei legen (referenziert)
        dt, _, ft_file = doc_type_with_file
        event = Event.objects.create(
            facility=facility,
            document_type=dt,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        uploaded = SimpleUploadedFile("ref.pdf", PDF_HEADER, content_type="application/pdf")
        ref_attachment = store_encrypted_file(facility, uploaded, ft_file, event, staff_user)
        ref_path = get_attachment_path(ref_attachment)

        # Orphan: eine .enc-Datei ohne DB-Record
        from core.services import file_vault as fv

        orphan_path = fv._facility_dir(facility) / "00000000-deadbeef-cafe-babe-000000000000.enc"
        orphan_path.write_bytes(b"orphan-bytes")
        # Mtime in die Vergangenheit setzen (>min_age_seconds)
        import os

        old = orphan_path.stat().st_mtime - 7200
        os.utime(orphan_path, (old, old))

        # Cleanup mit min_age_seconds=3600 — Orphan ist 2h alt, wird geloescht.
        # Referenz-File: gerade frisch, also unter cutoff aber referenziert -> bleibt.
        deleted = cleanup_orphan_storage_files(min_age_seconds=3600)
        assert deleted >= 1
        assert not orphan_path.exists()
        assert ref_path.exists()

    def test_cleanup_resumes_after_an_existing_cursor(
        self, facility, staff_user, doc_type_with_file, settings, tmp_path
    ):
        """Refs #3121: a stored cursor past the facility directory defers its orphan to the next sweep.

        This is the state a shared media root carried into the cleanup test during the 0.99.12
        mutation run. The first call continues after the cursor, removes only the later old file
        and resets the cursor at the end of the tree; the second call starts from the beginning
        and removes the orphan. The referenced file survives both calls.
        """
        import json
        import os

        from core.services import file_vault as fv
        from core.services.file_vault import cleanup_orphan_storage_files

        settings.MEDIA_ROOT = tmp_path
        dt, _, ft_file = doc_type_with_file
        event = Event.objects.create(
            facility=facility,
            document_type=dt,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        uploaded = SimpleUploadedFile("ref.pdf", PDF_HEADER, content_type="application/pdf")
        ref_path = get_attachment_path(store_encrypted_file(facility, uploaded, ft_file, event, staff_user))

        orphan_path = fv._facility_dir(facility) / "00000000-deadbeef-cafe-babe-000000000000.enc"
        later_path = tmp_path / "zz" / "old.enc"
        later_path.parent.mkdir()
        for path in (orphan_path, later_path):
            path.write_bytes(b"orphan-bytes")
            old = path.stat().st_mtime - 7200
            os.utime(path, (old, old))
        state_path = tmp_path / ".cleanup-orphan-storage-files-state.json"
        state_path.write_text(json.dumps({"after": "zz"}), encoding="utf-8")

        first = cleanup_orphan_storage_files(min_age_seconds=3600)

        assert first.continued_at == "zz/old.enc"
        assert first.checked_paths == ("zz/old.enc",)
        assert first.tree_complete is True
        assert not later_path.exists()
        assert orphan_path.exists()
        assert json.loads(state_path.read_text(encoding="utf-8")) == {"after": None}

        second = cleanup_orphan_storage_files(min_age_seconds=3600)

        assert second.deleted == 1
        assert not orphan_path.exists()
        assert ref_path.exists()

    def test_cleanup_spares_the_upload_of_an_open_import_job(self, facility, admin_user, settings, tmp_path):
        """Refs #1060: Import-Uploads liegen unter ``MEDIA_ROOT/<fac>/imports/``
        und haben bewusst KEINEN ``Attachment``-Record — der Abgleich muss sie
        ueber ``ImportJob.storage_filename`` kennen.

        Ohne diesen Zweig raeumte der naechtliche Cron-Lauf (taeglich 04:30) die
        Quelldatei jedes offenen Wizard-Laufs ab; der Mehr-Request-Wizard und
        ``STALE_DAYS=7`` waeren in Produktion wirkungslos.
        """
        import os

        from core.models import ImportJob
        from core.services.file_vault import cleanup_orphan_storage_files
        from core.services.import_engine import _import_dir

        settings.MEDIA_ROOT = str(tmp_path)
        import_dir = _import_dir(facility)
        import_dir.mkdir(parents=True, exist_ok=True)
        job = ImportJob.objects.create(
            facility=facility,
            created_by=admin_user,
            target_type=ImportJob.TargetType.CLIENT,
            storage_filename="11111111-2222-3333-4444-555555555555.enc",
        )
        upload_path = import_dir / job.storage_filename
        upload_path.write_bytes(b"ciphertext")
        old = upload_path.stat().st_mtime - 7200
        os.utime(upload_path, (old, old))

        assert cleanup_orphan_storage_files(min_age_seconds=3600) == 0
        assert upload_path.exists()

    def test_cleanup_removes_an_import_upload_without_job_reference(self, facility, admin_user, settings, tmp_path):
        """Gegenprobe: echte Import-Waisen bleiben abraeumbar.

        ``commit_import``/``abort_import`` leeren ``storage_filename`` — bleibt
        die Datei durch einen fehlgeschlagenen ``unlink`` liegen, ist sie ab
        dann referenzlos und muss fallen. Bewusst KEINE Verzeichnis-Ausnahme.
        """
        import os

        from core.models import ImportJob
        from core.services.file_vault import cleanup_orphan_storage_files
        from core.services.import_engine import _import_dir

        settings.MEDIA_ROOT = str(tmp_path)
        import_dir = _import_dir(facility)
        import_dir.mkdir(parents=True, exist_ok=True)
        ImportJob.objects.create(
            facility=facility,
            created_by=admin_user,
            target_type=ImportJob.TargetType.CLIENT,
            storage_filename="",
        )
        upload_path = import_dir / "99999999-8888-7777-6666-555555555555.enc"
        upload_path.write_bytes(b"ciphertext")
        old = upload_path.stat().st_mtime - 7200
        os.utime(upload_path, (old, old))

        assert cleanup_orphan_storage_files(min_age_seconds=3600) == 1

    def test_cleanup_removes_upload_of_a_final_job_with_leftover_filename(
        self, facility, admin_user, settings, tmp_path
    ):
        """S5-Restluecke N1 (Refs #1060): stirbt der Prozess zwischen
        Datei-Loeschung und ``save()`` des Uebergangs, traegt eine COMMITTED-/
        ABORTED-Zeile noch ihren ``storage_filename``. Finale Laeufe duerfen
        die referenzlose PII-Datei nicht dauerhaft vor dem Sweep schuetzen."""
        import os

        from core.models import ImportJob
        from core.services.file_vault import cleanup_orphan_storage_files
        from core.services.import_engine import _import_dir

        settings.MEDIA_ROOT = str(tmp_path)
        import_dir = _import_dir(facility)
        import_dir.mkdir(parents=True, exist_ok=True)
        job = ImportJob.objects.create(
            facility=facility,
            created_by=admin_user,
            target_type=ImportJob.TargetType.CLIENT,
            status=ImportJob.Status.COMMITTED,
            storage_filename="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee.enc",
        )
        upload_path = import_dir / job.storage_filename
        upload_path.write_bytes(b"ciphertext")
        old = upload_path.stat().st_mtime - 7200
        os.utime(upload_path, (old, old))

        assert cleanup_orphan_storage_files(min_age_seconds=3600) == 1
        assert not upload_path.exists()
        assert not upload_path.exists()
        assert ImportJob.objects.filter(pk=job.pk).exists()
