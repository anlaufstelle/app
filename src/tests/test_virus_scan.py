"""Tests für den ClamAV-Virenscan-Service (Issue #524)."""

from __future__ import annotations

import socket
import socketserver
import struct
import threading
import time
from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.models import Attachment, AuditLog, DocumentType, DocumentTypeField, Event, FieldTemplate
from core.services.file_vault import (
    ScanResult,
    VirusScannerUnavailableError,
    ping,
    scan_file,
    signature_info,
)

# EICAR-Test-String — harmloses Standard-Artefakt, das von jedem AV-Scanner
# als Testvirus erkannt wird. Wir mocken ClamAV, daher reicht eine konstante
# Kennzeichnung dieser Bytes als „infiziert".
EICAR = (
    rb"X5O!P%@AP[4\PZX54(P^)7CC)7}"
    rb"$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
)


class TestScanBypass:
    """Deaktivierter Scanner darf ohne ClamAV-Kontakt als clean zurückgeben."""

    def test_returns_clean_when_disabled(self, settings):
        settings.CLAMAV_ENABLED = False
        uploaded = SimpleUploadedFile("foo.pdf", b"harmless", content_type="application/pdf")

        with patch("core.services.file_vault.virus_scan._build_client") as build:
            result = scan_file(uploaded)

        assert result == ScanResult(clean=True, infected=False)
        # Kein Client-Aufbau, wenn Scan deaktiviert.
        build.assert_not_called()


class TestScanResults:
    """Mock pyclamd and verify ScanResult mapping."""

    def _mock_client(self, scan_stream_return):
        client = MagicMock()
        client.ping.return_value = True
        client.scan_stream.return_value = scan_stream_return
        return client

    def test_clean_file_is_reported_clean(self, settings):
        settings.CLAMAV_ENABLED = True
        uploaded = SimpleUploadedFile("ok.pdf", b"PDF bytes", content_type="application/pdf")

        with patch(
            "core.services.file_vault.virus_scan._build_client",
            return_value=self._mock_client(scan_stream_return=None),
        ):
            result = scan_file(uploaded)

        assert result.clean is True
        assert result.infected is False
        assert result.signature is None

    def test_eicar_is_reported_infected(self, settings):
        settings.CLAMAV_ENABLED = True
        uploaded = SimpleUploadedFile("eicar.com", EICAR, content_type="application/octet-stream")

        mock_response = {"stream": ("FOUND", "Eicar-Signature")}
        with patch(
            "core.services.file_vault.virus_scan._build_client",
            return_value=self._mock_client(scan_stream_return=mock_response),
        ):
            result = scan_file(uploaded)

        assert result.clean is False
        assert result.infected is True
        assert result.signature == "Eicar-Signature"

    def test_legacy_string_response_is_parsed(self, settings):
        """Historische pyclamd-Versionen lieferten 'NAME FOUND' als String."""
        settings.CLAMAV_ENABLED = True
        uploaded = SimpleUploadedFile("x.bin", b"data", content_type="application/octet-stream")

        mock_response = {"stream": "Some-Signature FOUND"}
        with patch(
            "core.services.file_vault.virus_scan._build_client",
            return_value=self._mock_client(scan_stream_return=mock_response),
        ):
            result = scan_file(uploaded)

        assert result.infected is True
        assert result.signature == "Some-Signature"

    def test_file_pointer_is_reset_after_scan(self, settings):
        """Nach dem Scan muss der Upload-Stream für die Verschlüsselung wieder
        an Position 0 stehen — sonst wird eine leere Datei verschlüsselt."""
        settings.CLAMAV_ENABLED = True
        payload = b"PDF content for encryption"
        uploaded = SimpleUploadedFile("ok.pdf", payload, content_type="application/pdf")

        with patch(
            "core.services.file_vault.virus_scan._build_client",
            return_value=self._mock_client(scan_stream_return=None),
        ):
            scan_file(uploaded)

        assert uploaded.read() == payload


class TestScannerErrors:
    """Verbindungsfehler müssen als VirusScannerUnavailableError propagieren."""

    def test_ping_failure_raises_unavailable(self, settings):
        settings.CLAMAV_ENABLED = True
        uploaded = SimpleUploadedFile("ok.pdf", b"x", content_type="application/pdf")

        client = MagicMock()
        client.ping.return_value = False

        with patch("core.services.file_vault.virus_scan._build_client", return_value=client):
            with pytest.raises(VirusScannerUnavailableError):
                scan_file(uploaded)
        # scan_stream darf bei nicht erreichbarem Daemon nicht aufgerufen werden.
        client.scan_stream.assert_not_called()

    def test_connection_error_during_scan_is_wrapped(self, settings):
        settings.CLAMAV_ENABLED = True
        uploaded = SimpleUploadedFile("ok.pdf", b"x", content_type="application/pdf")

        client = MagicMock()
        client.ping.return_value = True
        client.scan_stream.side_effect = ConnectionError("refused")

        with patch("core.services.file_vault.virus_scan._build_client", return_value=client):
            with pytest.raises(VirusScannerUnavailableError):
                scan_file(uploaded)

    def test_build_client_failure_is_wrapped(self, settings):
        settings.CLAMAV_ENABLED = True
        uploaded = SimpleUploadedFile("ok.pdf", b"x", content_type="application/pdf")

        with (
            patch(
                "core.services.file_vault.virus_scan._build_client",
                side_effect=OSError("cannot resolve clamav"),
            ),
            pytest.raises(VirusScannerUnavailableError),
        ):
            scan_file(uploaded)


class TestStreamlikeObjects:
    """scan_file muss auch mit BytesIO-Objekten klarkommen (z.B. Tests)."""

    def test_bytesio_is_scanned(self, settings):
        settings.CLAMAV_ENABLED = True
        buf = BytesIO(b"some bytes")

        client = MagicMock()
        client.ping.return_value = True
        client.scan_stream.return_value = None

        with patch("core.services.file_vault.virus_scan._build_client", return_value=client):
            result = scan_file(buf)

        assert result.clean is True
        # scan_stream wurde mit den Bytes aufgerufen.
        assert client.scan_stream.call_args[0][0] == b"some bytes"


class TestScannerNetworkFailures:
    """Fail-closed-Verhalten bei Netzwerk-Ausfällen (WP5 Gap-Analyse).

    Das Upload-Contract sagt: bei aktivem CLAMAV_ENABLED ist der Scanner
    Pflicht — ist er unerreichbar, muss der Upload mit
    ``VirusScannerUnavailableError`` abgelehnt werden, *bevor* irgendein
    ``scan_stream``-Aufruf passiert. Kein „silent allow".
    """

    def test_socket_timeout_on_ping_fails_closed(self, settings):
        """``socket.timeout`` während ``ping()`` muss als unavailable propagieren."""
        settings.CLAMAV_ENABLED = True
        uploaded = SimpleUploadedFile("x.pdf", b"payload", content_type="application/pdf")

        client = MagicMock()
        client.ping.side_effect = TimeoutError("clamav ping timeout")

        with patch("core.services.file_vault.virus_scan._build_client", return_value=client):
            with pytest.raises(VirusScannerUnavailableError) as exc_info:
                scan_file(uploaded)
        assert "nicht erreichbar" in str(exc_info.value) or "ping" in str(exc_info.value).lower()
        client.scan_stream.assert_not_called()

    def test_socket_timeout_during_scan_stream_is_wrapped(self, settings):
        """Timeout erst beim ``scan_stream``-Aufruf (Daemon hängt mitten im Transfer)."""
        settings.CLAMAV_ENABLED = True
        uploaded = SimpleUploadedFile("x.pdf", b"payload", content_type="application/pdf")

        client = MagicMock()
        client.ping.return_value = True
        client.scan_stream.side_effect = TimeoutError("clamav scan timeout")

        with patch("core.services.file_vault.virus_scan._build_client", return_value=client):
            with pytest.raises(VirusScannerUnavailableError):
                scan_file(uploaded)

    def test_connection_refused_on_build_fails_closed(self, settings):
        """``ConnectionRefusedError`` bereits beim Clientaufbau → unavailable."""
        settings.CLAMAV_ENABLED = True
        uploaded = SimpleUploadedFile("x.pdf", b"payload", content_type="application/pdf")

        with (
            patch(
                "core.services.file_vault.virus_scan._build_client",
                side_effect=ConnectionRefusedError("clamd: connection refused"),
            ),
            pytest.raises(VirusScannerUnavailableError) as exc_info,
        ):
            scan_file(uploaded)
        assert "refused" in str(exc_info.value).lower() or "initialis" in str(exc_info.value)

    def test_connection_refused_during_scan_stream_is_wrapped(self, settings):
        """``ConnectionRefusedError`` erst beim ``scan_stream``-Aufruf."""
        settings.CLAMAV_ENABLED = True
        uploaded = SimpleUploadedFile("x.pdf", b"payload", content_type="application/pdf")

        client = MagicMock()
        client.ping.return_value = True
        client.scan_stream.side_effect = ConnectionRefusedError("clamd closed during scan")

        with patch("core.services.file_vault.virus_scan._build_client", return_value=client):
            with pytest.raises(VirusScannerUnavailableError):
                scan_file(uploaded)

    def test_unavailable_scanner_produces_clean_exception_not_scanresult(self, settings):
        """Regression: bei unavailable darf ``scan_file`` kein ScanResult(clean=True)
        zurückgeben — sonst würde der Aufrufer den Upload fälschlich akzeptieren.
        """
        settings.CLAMAV_ENABLED = True
        uploaded = SimpleUploadedFile("x.pdf", b"payload", content_type="application/pdf")

        with (
            patch(
                "core.services.file_vault.virus_scan._build_client",
                side_effect=TimeoutError("clamav socket timeout"),
            ),
            pytest.raises(VirusScannerUnavailableError),
        ):
            result = scan_file(uploaded)
            # Darf nicht erreicht werden.
            assert False, f"Expected exception, got {result!r}"


class TestPing:
    """Healthcheck-Ping darf nie werfen."""

    def test_returns_false_when_disabled(self, settings):
        settings.CLAMAV_ENABLED = False
        assert ping() is False

    def test_returns_true_when_enabled_and_reachable(self, settings):
        settings.CLAMAV_ENABLED = True
        client = MagicMock()
        client.ping.return_value = True
        with patch("core.services.file_vault.virus_scan._build_client", return_value=client):
            assert ping() is True

    def test_returns_false_on_error(self, settings):
        settings.CLAMAV_ENABLED = True
        with patch(
            "core.services.file_vault.virus_scan._build_client",
            side_effect=ConnectionError("unreachable"),
        ):
            assert ping() is False


class TestSignatureInfo:
    """Refs #919: ClamAV-Signatur-Aktualitaet fuer das Compliance-Dashboard."""

    def test_returns_none_when_disabled(self, settings):
        settings.CLAMAV_ENABLED = False
        assert signature_info() is None

    def test_returns_none_on_connection_error(self, settings):
        settings.CLAMAV_ENABLED = True
        with patch(
            "core.services.file_vault.virus_scan._build_client",
            side_effect=ConnectionError("unreachable"),
        ):
            assert signature_info() is None

    def test_parses_build_time_from_stats(self, settings):
        """``stats()`` liefert ein Mehrzeilen-Format mit ``Build time:``-Zeilen."""
        settings.CLAMAV_ENABLED = True
        stats_text = (
            "POOLS: 1\n"
            "STATE: VALID PRIMARY\n"
            "DATABASE STATUS\n"
            "  daily.cvd\n"
            "    Build time: 16 May 2026 10-43 +0000\n"
            "    Version: 27500\n"
            "  main.cvd\n"
            "    Build time: 12 March 2024 08-15 +0000\n"
            "  bytecode.cvd\n"
            "    Build time: 01 January 2025 12-00 +0000\n"
            "END\n"
        )
        client = MagicMock()
        client.stats.return_value = stats_text
        client.version.return_value = "ClamAV 1.4.0/27500/Fri May 16 10:43:00 2026"

        with patch("core.services.file_vault.virus_scan._build_client", return_value=client):
            info = signature_info()

        assert info is not None
        assert info["version"] and "1.4.0" in info["version"]
        # Juengstes Datum aus dem Stats-Block — 2026-05-16
        assert info["signature_date"] is not None
        assert info["signature_date"].year == 2026
        assert info["signature_date"].month == 5
        assert info["signature_date"].day == 16
        # age_days ist ein nicht-negativer Integer
        assert isinstance(info["age_days"], int)
        assert info["age_days"] >= 0

    def test_returns_partial_info_when_build_time_missing(self, settings):
        """Wenn ``stats()`` keine parsbare Build-Time hat, bleibt
        ``signature_date`` / ``age_days`` ``None``, aber Version wird
        weiter ausgewertet."""
        settings.CLAMAV_ENABLED = True
        client = MagicMock()
        client.stats.return_value = "POOLS: 1\nSTATE: VALID PRIMARY\nEND\n"
        client.version.return_value = "ClamAV 1.4.0"

        with patch("core.services.file_vault.virus_scan._build_client", return_value=client):
            info = signature_info()

        assert info == {"version": "ClamAV 1.4.0", "signature_date": None, "age_days": None}

    def test_falls_back_to_version_string_date(self, settings):
        """Refs #979: ``stats()`` ohne parsbare Build-Time, aber ``version()``
        enthaelt das Signatur-Datum (``ClamAV X/NNNNN/<date>``). Das Datum
        muss daraus geparst werden statt ``unknown`` zu liefern."""
        settings.CLAMAV_ENABLED = True
        client = MagicMock()
        client.stats.return_value = "POOLS: 1\nSTATE: VALID PRIMARY\nEND\n"
        client.version.return_value = "ClamAV 1.5.2/28010/Sun May 24 06:24:46 2026"

        with patch("core.services.file_vault.virus_scan._build_client", return_value=client):
            info = signature_info()

        assert info is not None
        assert info["signature_date"] is not None
        assert info["signature_date"].year == 2026
        assert info["signature_date"].month == 5
        assert info["signature_date"].day == 24
        assert isinstance(info["age_days"], int)
        assert info["age_days"] >= 0

    def test_returns_none_when_stats_is_empty(self, settings):
        settings.CLAMAV_ENABLED = True
        client = MagicMock()
        client.stats.return_value = ""
        with patch("core.services.file_vault.virus_scan._build_client", return_value=client):
            assert signature_info() is None


class TestScanDeadline:
    """Refs #1283: harte Wall-Clock-Deadline um den ClamAV-Scan.

    pyclamds Per-Socket-Timeout ist ein Per-``recv``-Inaktivitäts-Timer. Ein
    clamd, der die Verbindung annimmt und den INSTREAM-Datenstrom schluckt, aber
    den Verdict nicht (rechtzeitig) zurückliefert, kann ``scan_stream`` über das
    Gunicorn-Worker-Timeout hinaus blocken — der Worker wird gekillt → 500 statt
    der fail-closed ``VirusScannerUnavailableError``. ``scan_file`` MUSS daher
    spätestens nach ~``CLAMAV_TIMEOUT`` Sekunden abbrechen.
    """

    def test_hanging_scan_stream_aborts_within_deadline(self, settings):
        """Hängender ``scan_stream`` → Abbruch mit ``VirusScannerUnavailableError``
        innerhalb der Deadline, statt unbegrenzt zu blocken."""
        import time

        settings.CLAMAV_ENABLED = True
        settings.CLAMAV_TIMEOUT = 1
        uploaded = SimpleUploadedFile("x.pdf", b"payload", content_type="application/pdf")

        client = MagicMock()
        client.ping.return_value = True

        def _hang(_data):
            time.sleep(5)  # simuliert einen clamd, der den Verdict nicht zurückgibt
            return None

        client.scan_stream.side_effect = _hang

        start = time.monotonic()
        with patch("core.services.file_vault.virus_scan._build_client", return_value=client):
            with pytest.raises(VirusScannerUnavailableError):
                scan_file(uploaded)
        elapsed = time.monotonic() - start
        assert elapsed < 3, f"scan_file blockierte {elapsed:.1f}s — Deadline nicht erzwungen"


class _FakeScannerConnection(socketserver.StreamRequestHandler):
    """One connection of the scanner: reachability test, ``PING`` or ``INSTREAM``."""

    timeout = 10

    def handle(self):
        command = self.rfile.readline()
        if command == b"nPING\n":
            self.wfile.write(b"PONG\n")
        elif command == b"nINSTREAM\n":
            data = b""
            while size := struct.unpack("!L", self.rfile.read(4))[0]:
                data += self.rfile.read(size)
            self.server.received.append(data)
            for part in self.server.answer:
                self.wfile.write(part)
                time.sleep(0.05)
            if self.server.reset:
                # Closing without lingering sends a reset instead of a regular end.
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                self.rfile.close()
                self.wfile.close()
                self.connection.close()


class _FakeScanner(socketserver.ThreadingTCPServer):
    """Answers ``PING`` and sends ``answer`` once a file has arrived completely."""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _FakeScannerConnection)
        self.answer = [b"stream: OK\n"]
        self.reset = False
        self.received = []


@pytest.fixture
def fake_scanner(settings):
    with _FakeScanner() as scanner:
        thread = threading.Thread(target=scanner.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        settings.CLAMAV_ENABLED = True
        settings.CLAMAV_HOST, settings.CLAMAV_PORT = scanner.server_address
        settings.CLAMAV_TIMEOUT = 5
        yield scanner
        scanner.shutdown()
        thread.join()


# Name -> (answer after the complete file, connection is reset afterwards)
NO_VERDICT = {
    "closed without an answer": ([], False),
    "reset without an answer": ([], True),
    "empty line": ([b"\n"], False),
    "cut off before the verdict": ([b"stream: "], False),
    "cut off after a word that reads OK": ([b"stream: OK"], False),
    "cut off signature": ([b"stream: Eicar-Test-Signature"], False),
    "unknown verdict": ([b"stream: MAYBE\n"], False),
    "unknown verdict ending in OK": ([b"stream: NOT OK\n"], False),
    "verdict on something else": ([b"other: OK\n"], False),
    "found without a signature": ([b"stream: FOUND\n"], False),
    "scanner error": ([b"stream: Can't allocate memory ERROR\n"], False),
    "size limit": ([b"INSTREAM size limit exceeded. ERROR\n"], False),
}


@pytest.fixture(params=NO_VERDICT.values(), ids=NO_VERDICT.keys())
def scanner_without_verdict(request, fake_scanner):
    fake_scanner.answer, fake_scanner.reset = request.param
    return fake_scanner


class TestScannerAnswers:
    """Only an explicit verdict counts; anything else means "scanner unavailable" (Refs #3462)."""

    def test_missing_verdict_is_unavailable(self, scanner_without_verdict):
        with pytest.raises(VirusScannerUnavailableError):
            scan_file(BytesIO(b"content"))
        # The scanner failed after the reachability check and the whole transfer.
        assert scanner_without_verdict.received == [b"content"]

    def test_ok_is_clean(self, fake_scanner):
        assert scan_file(BytesIO(b"content")) == ScanResult(clean=True, infected=False)

    def test_found_is_infected(self, fake_scanner):
        fake_scanner.answer = [b"stream: Eicar-Test-Signature FOUND\n"]
        assert scan_file(BytesIO(EICAR)) == ScanResult(clean=False, infected=True, signature="Eicar-Test-Signature")

    def test_verdict_in_two_parts_is_read_completely(self, fake_scanner):
        fake_scanner.answer = [b"stream: O", b"K\n"]
        assert scan_file(BytesIO(b"content")).clean is True

    def test_answer_without_an_end_stops_at_the_deadline(self, fake_scanner, settings):
        """Every byte restarts the socket timeout; only the limit for the whole scan ends this."""
        settings.CLAMAV_TIMEOUT = 1
        fake_scanner.answer = [b"s"] * 40
        with pytest.raises(VirusScannerUnavailableError, match="Zeitlimit"):
            scan_file(BytesIO(b"content"))

    def test_endless_line_is_unavailable(self, fake_scanner):
        fake_scanner.answer = [b"s" * 5000, b" FOUND\n"]
        with pytest.raises(VirusScannerUnavailableError, match="no verdict"):
            scan_file(BytesIO(b"content"))

    @pytest.mark.parametrize("size", [0, 1, 4095, 4096, 4097, 300_000])
    def test_scanner_receives_the_whole_file(self, fake_scanner, size):
        content = (bytes(range(251)) * (size // 251 + 1))[:size]
        assert scan_file(BytesIO(content)).clean is True
        assert fake_scanner.received == [content]


@pytest.mark.django_db
@pytest.mark.usefixtures("_encryption_key")
class TestUploadWithFailingScanner:
    """The whole upload through the contact form, against a scanner on a real socket (Refs #3462)."""

    @pytest.fixture
    def upload(self, client, staff_user, facility, settings, tmp_path):
        settings.MEDIA_ROOT = tmp_path
        document_type = DocumentType.objects.create(facility=facility, name="Letters")
        field = FieldTemplate.objects.create(
            facility=facility, name="Letter", slug="letter", field_type=FieldTemplate.FieldType.FILE
        )
        DocumentTypeField.objects.create(document_type=document_type, field_template=field, sort_order=0)
        client.force_login(staff_user)

        def send():
            content = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"
            return client.post(
                reverse("core:event_create"),
                {
                    "document_type": str(document_type.pk),
                    "occurred_at": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
                    "letter": SimpleUploadedFile("letter.pdf", content, content_type="application/pdf"),
                },
            )

        return send

    @staticmethod
    def _stored_files(directory):
        return [path for path in directory.rglob("*") if path.is_file()]

    @staticmethod
    def _violations():
        entries = AuditLog.objects.filter(action=AuditLog.Action.SECURITY_VIOLATION)
        return [entry.detail["reason"] for entry in entries]

    def test_missing_verdict_leaves_nothing_behind(self, upload, scanner_without_verdict, tmp_path):
        response = upload()

        assert len(scanner_without_verdict.received) == 1
        assert self._violations() == ["virus_scanner_unavailable"]
        assert response.status_code == 200
        assert "Virenscanner ist nicht erreichbar" in response.content.decode()
        assert not Event.objects.exists()
        assert not Attachment.objects.exists()
        assert self._stored_files(tmp_path) == []

    def test_infected_file_leaves_nothing_behind(self, upload, fake_scanner, tmp_path):
        fake_scanner.answer = [b"stream: Eicar-Test-Signature FOUND\n"]
        response = upload()

        assert self._violations() == ["virus_detected"]
        assert "Eicar-Test-Signature" in response.content.decode()
        assert not Event.objects.exists()
        assert not Attachment.objects.exists()
        assert self._stored_files(tmp_path) == []

    def test_clean_file_is_stored(self, upload, fake_scanner, tmp_path):
        assert upload().status_code == 302

        assert self._violations() == []
        assert Attachment.objects.get().event == Event.objects.get()
        assert len(self._stored_files(tmp_path)) == 1
