"""Virus scanning service (ClamAV, Issue #524).

Prüft hochgeladene Dateien VOR der Verschlüsselung gegen einen ClamAV-Daemon.
Fail-closed: Ist CLAMAV_ENABLED aktiv, aber der Daemon unerreichbar oder ohne
eindeutiges Urteil (Refs #3462), wird eine klare Exception erzeugt, die der
Aufrufer als abgewiesenen Upload behandelt.
"""

from __future__ import annotations

import contextlib
import logging
import re
import struct
import threading
from dataclasses import dataclass
from datetime import UTC
from typing import Any

from django.conf import settings

logger = logging.getLogger(__name__)

# Chunk size for reading the upload into memory. What goes to the scanner is cut
# into frames of ``_FRAME_SIZE``; 4096 bytes is the default of pyclamd.
_READ_CHUNK_SIZE = 64 * 1024

# Frame size towards the scanner, the same as pyclamd uses.
_FRAME_SIZE = 4096
# A verdict is one short line. The limit ends an answer that never closes its line.
_MAX_ANSWER_SIZE = 4096
_FOUND_ANSWER = re.compile(rb"stream: (.+) FOUND\n")


class VirusScannerUnavailableError(RuntimeError):
    """ClamAV-Daemon nicht erreichbar oder Protokollfehler.

    Fail-closed: Der Aufrufer MUSS den Upload abweisen, wenn diese Exception
    fliegt und CLAMAV_ENABLED=True ist.
    """


@dataclass(frozen=True)
class ScanResult:
    """Ergebnis eines Virenscans.

    - clean:     Keine Bedrohung gefunden (oder Scan deaktiviert / bypassed).
    - infected:  ClamAV hat eine Signatur gemeldet.
    - error:     Menschenlesbare Fehlermeldung (nur gesetzt, wenn der Scan
                 technisch nicht durchgeführt werden konnte).
    - signature: Von ClamAV gemeldete Signatur (z.B. "Eicar-Test-Signature").
    """

    clean: bool
    infected: bool
    error: str | None = None
    signature: str | None = None


def _request_verdict(connection: Any, data: bytes) -> bytes:
    """Send ``data`` with ``INSTREAM`` and return the raw answer up to its line end."""
    connection.sendall(b"nINSTREAM\n")
    for start in range(0, len(data), _FRAME_SIZE):
        frame = data[start : start + _FRAME_SIZE]
        connection.sendall(struct.pack("!L", len(frame)) + frame)
    connection.sendall(struct.pack("!L", 0))

    answer = b""
    while not answer.endswith(b"\n") and len(answer) < _MAX_ANSWER_SIZE:
        part = connection.recv(_MAX_ANSWER_SIZE)
        if not part:
            break
        answer += part
    return answer


def _parse_verdict(answer: bytes) -> dict | None:
    """Return ``None`` for ``OK`` and the signature for ``FOUND``, raise for anything else.

    The line end belongs to the verdict: without it the answer was cut off.
    """
    if answer == b"stream: OK\n":
        return None
    if found := _FOUND_ANSWER.fullmatch(answer):
        return {"stream": ("FOUND", found[1].decode(errors="replace"))}
    raise ConnectionError(f"no verdict from the scanner: {answer[:200]!r}")


def _build_client() -> Any:
    """ClamAV-Client-Instanz bauen (eigene Funktion → in Tests mockbar)."""
    import pyclamd  # Lazy import — pyclamd ist nur aktiv, wenn CLAMAV_ENABLED.

    class VerdictClient(pyclamd.ClamdNetworkSocket):
        """Reads the verdict itself (Refs #3462).

        The library returns ``None`` for ``OK`` as well as for a closed
        connection and an unknown verdict, and strips the line end that tells
        a complete answer from a cut-off one.
        """

        def scan_stream(self, stream: bytes) -> dict | None:
            self._init_socket()
            with contextlib.closing(self.clamd_socket) as connection:
                return _parse_verdict(_request_verdict(connection, stream))

    return VerdictClient(
        host=settings.CLAMAV_HOST,
        port=settings.CLAMAV_PORT,
        timeout=settings.CLAMAV_TIMEOUT,
    )


def _read_all_bytes(file_obj: Any) -> bytes:
    """Alle Bytes eines Django-UploadedFile lesen und den Zeiger zurücksetzen.

    ClamAV's ``scan_stream`` erwartet einen einzelnen Buffer. Wir puffern
    chunkweise, damit große In-Memory-Uploads nicht doppelt kopiert werden.
    """
    # Zuerst an den Anfang spulen, falls der Stream bereits konsumiert wurde.
    # Manche Streams sind nicht seekbar — akzeptieren, weiterlesen.
    if hasattr(file_obj, "seek"):
        with contextlib.suppress(OSError, ValueError):
            file_obj.seek(0)

    chunks: list[bytes] = []
    if hasattr(file_obj, "chunks"):
        for chunk in file_obj.chunks(chunk_size=_READ_CHUNK_SIZE):
            chunks.append(chunk)
    else:
        chunks.append(file_obj.read())

    data = b"".join(chunks)

    # Zeiger zurücksetzen, damit nachgelagerter Code (Verschlüsselung) wieder
    # von vorn lesen kann.
    if hasattr(file_obj, "seek"):
        with contextlib.suppress(OSError, ValueError):
            file_obj.seek(0)

    return data


def _run_with_deadline(func: Any, timeout: float) -> Any:
    """Führt ``func()`` in einem Daemon-Thread aus und bricht nach ``timeout``
    Sekunden mit ``TimeoutError`` ab (Refs #1283).

    Hintergrund: Der ClamAV-Scan läuft synchron im Request-Worker. pyclamds
    Socket-Timeout greift nur *pro* ``recv`` (Inaktivitäts-Timer) — ein clamd,
    der die Verbindung annimmt und den INSTREAM-Datenstrom schluckt, den Verdict
    aber nicht (rechtzeitig) zurückgibt, blockt sonst bis zum Gunicorn-Worker-
    Kill (→ 500 statt fail-closed). Diese Deadline ist ein harter Wall-Clock-
    Backstop. Der abgehängte Daemon-Thread ist harmlos: er wird vom Per-Socket-
    Timeout begrenzt, blockiert den Interpreter-Exit nicht und stirbt mit dem
    Prozess.
    """
    box: dict[str, Any] = {}

    def _target() -> None:
        try:
            box["result"] = func()
        except BaseException as exc:  # noqa: BLE001 — an den Aufrufer-Thread weiterreichen
            box["error"] = exc

    worker = threading.Thread(target=_target, name="clamav-scan", daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise TimeoutError(f"Vorgang überschritt {timeout}s-Deadline")
    if "error" in box:
        raise box["error"]
    return box.get("result")


def scan_file(file_obj: Any) -> ScanResult:
    """Scannt eine hochgeladene Datei auf Viren.

    Bei deaktiviertem Scanner (``CLAMAV_ENABLED=False``) wird ohne ClamAV-
    Kontakt ein sauberes Ergebnis zurückgegeben (Bypass für Dev/Test).

    Bei Verbindungs- oder Timeout-Fehlern und ohne eindeutiges Urteil des
    Scanners wird ``VirusScannerUnavailableError`` geworfen — der Aufrufer
    entscheidet, ob er den Upload ablehnt (default und von
    ``store_encrypted_file`` so umgesetzt).
    """
    if not getattr(settings, "CLAMAV_ENABLED", False):
        return ScanResult(clean=True, infected=False)

    try:
        client = _build_client()
    except Exception as exc:  # noqa: BLE001 — Import-/Konfigurationsfehler
        logger.error("ClamAV-Client konnte nicht initialisiert werden: %s", exc)
        raise VirusScannerUnavailableError(f"Virenscanner konnte nicht initialisiert werden: {exc}") from exc

    # Konnektivität vor dem Scan verifizieren — liefert klarere Fehler als
    # ein spät aus scan_stream geworfener ConnectionError.
    try:
        if not client.ping():
            raise VirusScannerUnavailableError("ClamAV-Daemon antwortet nicht auf PING.")
    except VirusScannerUnavailableError:
        raise
    except Exception as exc:  # pragma: no cover — netzwerkabhängig
        logger.error("ClamAV-Ping fehlgeschlagen: %s", exc)
        raise VirusScannerUnavailableError(f"Virenscanner nicht erreichbar: {exc}") from exc

    try:
        data = _read_all_bytes(file_obj)
    except Exception as exc:  # noqa: BLE001 — IO-Problem beim Lesen des Uploads
        logger.error("Upload konnte für Virenscan nicht gelesen werden: %s", exc)
        raise VirusScannerUnavailableError(f"Datei konnte für Virenscan nicht gelesen werden: {exc}") from exc

    # Refs #1283: harte Wall-Clock-Deadline um den Scan. pyclamds Per-Socket-
    # Timeout ist nur ein Per-``recv``-Inaktivitäts-Timer — ein clamd, der den
    # INSTREAM-Verdict nicht zurückgibt, würde ``scan_stream`` sonst über das
    # Gunicorn-Worker-Timeout hinaus blocken (→ Worker-Kill → 500). Die Deadline
    # erzwingt, dass stattdessen der fail-closed Pfad greift.
    try:
        result = _run_with_deadline(lambda: client.scan_stream(data), settings.CLAMAV_TIMEOUT)
    except TimeoutError as exc:
        logger.error("ClamAV-Scan-Zeitlimit (%ss) überschritten: %s", settings.CLAMAV_TIMEOUT, exc)
        raise VirusScannerUnavailableError(
            f"Virenscan-Zeitlimit überschritten ({settings.CLAMAV_TIMEOUT}s) — Daemon antwortet nicht."
        ) from exc
    except Exception as exc:  # noqa: BLE001 — BufferTooLong / ConnectionError / etc.
        logger.error("ClamAV-Scan fehlgeschlagen: %s", exc)
        raise VirusScannerUnavailableError(f"Virenscan fehlgeschlagen: {exc}") from exc

    # The client returns None only for an explicit OK, otherwise the finding as
    # {"stream": ("FOUND", "Signature-Name")}; without a verdict it has raised.
    if result is None:
        return ScanResult(clean=True, infected=False)

    signature = _extract_signature(result)
    logger.warning("ClamAV hat infizierte Datei abgewiesen: signature=%s", signature)
    return ScanResult(clean=False, infected=True, signature=signature)


def _extract_signature(scan_result: dict) -> str:
    """Zieht die Signatur aus einer pyclamd-Response.

    pyclamd liefert z.B. ``{"stream": ("FOUND", "Eicar-Test-Signature")}``.
    Historisch gab es auch ``{"stream": "Eicar-Test-Signature FOUND"}``, daher
    defensiv parsen.
    """
    for _key, value in scan_result.items():
        if isinstance(value, tuple) and len(value) >= 2:
            return str(value[1])
        if isinstance(value, str):
            # Format: "<Signature> FOUND"
            return value.replace(" FOUND", "").strip()
    return "unknown"


def ping() -> bool:
    """True, wenn der ClamAV-Daemon erreichbar ist (für Healthcheck)."""
    if not getattr(settings, "CLAMAV_ENABLED", False):
        return False
    try:
        client = _build_client()
        return bool(client.ping())
    except Exception as exc:  # noqa: BLE001 — healthcheck darf nie werfen
        logger.warning("ClamAV-Ping für Healthcheck fehlgeschlagen: %s", exc)
        return False


def _parse_version_date(version_raw: str):
    """Signatur-Build-Datum aus dem ClamAV-``version()``-String parsen (Refs #979).

    Format: ``ClamAV 1.5.2/28010/Sun May 24 06:24:46 2026`` — das dritte
    ``/``-getrennte Feld ist das Build-Datum der Signaturen (UTC, naiv).
    Liefert ein timezone-aware ``datetime`` (UTC) oder ``None``, wenn das
    Feld fehlt oder nicht parsbar ist.
    """
    from datetime import datetime

    if not version_raw:
        return None
    parts = version_raw.split("/")
    if len(parts) < 3:
        return None
    date_raw = parts[2].strip()
    with contextlib.suppress(ValueError):
        return datetime.strptime(date_raw, "%a %b %d %H:%M:%S %Y").replace(tzinfo=UTC)
    return None


def signature_info() -> dict | None:
    """ClamAV-Signaturversion + Datum aus ``stats()`` ableiten.

    Refs #919: Das Compliance-Dashboard zeigt, ob die ClamAV-Signaturen
    aktuell sind. ``stats()`` liefert eine Mehrzeilen-Antwort, in der
    pro Datenbank (``daily``, ``main``, ``bytecode``) Build-Time und
    Signature-Count enthalten sind. Wir parsen daraus konservativ:

    - ``version``: ClamAV-Version-String, falls verfuegbar.
    - ``signature_date``: juengstes Build-Datum als ``datetime`` (timezone-aware UTC).
    - ``age_days``: Tage zwischen heute und ``signature_date``.

    Bei deaktiviertem Scanner (``CLAMAV_ENABLED=False``) oder
    Verbindungsfehler liefert die Funktion ``None`` — das Dashboard
    soll daraus einen ``unknown``-Status ableiten, kein ``critical``.
    """
    if not getattr(settings, "CLAMAV_ENABLED", False):
        return None
    try:
        client = _build_client()
        # ``stats()`` ist eine pyclamd-Funktion, die das ``STATS``-
        # ClamAV-Kommando ausfuehrt. Die Antwort ist ein Mehrzeilen-String.
        stats_raw = client.stats()
        version_raw = ""
        with contextlib.suppress(Exception):
            version_raw = str(client.version() or "")
    except Exception as exc:  # noqa: BLE001 — healthcheck darf nie werfen
        logger.warning("ClamAV-stats fehlgeschlagen: %s", exc)
        return None

    if not stats_raw:
        return None

    # Antwort-Parsing: pro DB-Block die ``Build time``-Zeile finden.
    # Beispiel-Layout (gekuerzt):
    #
    #   POOLS: 1
    #   STATE: VALID PRIMARY
    #   THREADS: live 1  idle 0 max 12 idle-timeout 30
    #   QUEUE: 0 items
    #     STATS 0.000111
    #
    #   MEMSTATS: heap N/A mmap N/A used N/A free N/A releasable N/A pools 1 pools_used 1.131M pools_total 1.197M
    #   END
    #
    # Build-Time-Zeilen koennen in ``daily.cvd``/``main.cvd``/``bytecode.cvd``
    # Bloecke auftauchen — wir scannen alle ``Build time``-Zeilen und nehmen
    # die juengste.
    import re
    from datetime import datetime

    latest_build: datetime | None = None
    # Format aus pyclamd-Antwort: "Build time: 16 May 2026 10-43 +0000"
    build_pattern = re.compile(r"Build time:\s*([0-9]{1,2}\s+\w+\s+[0-9]{4}\s+[0-9]{2}-[0-9]{2}\s+[+-][0-9]{4})")
    for match in build_pattern.finditer(stats_raw):
        ts_raw = match.group(1).strip()
        # ClamAV nutzt "DD Mon YYYY HH-MM +ZZZZ" (Bindestrich statt Doppelpunkt).
        normalised = ts_raw.replace("-", ":", 1)
        # Achtung: der Tausch trifft nur das erste "-" in "HH-MM" — fuer Datumstage
        # mit "-" gibt es nichts zu schuetzen, da das Datum mit Leerzeichen
        # getrennt ist.
        with contextlib.suppress(ValueError):
            parsed = datetime.strptime(normalised, "%d %b %Y %H:%M %z")
            if latest_build is None or parsed > latest_build:
                latest_build = parsed

    if latest_build is None:
        # Fallback (Refs #979): manche ClamAV-Builds liefern in ``stats()``
        # keine parsbare ``Build time:``-Zeile, fuehren das Signatur-Datum
        # aber im ``version()``-String mit. Erst diesen Fallback versuchen,
        # bevor wir ``unknown`` zurueckgeben.
        latest_build = _parse_version_date(version_raw)

    if latest_build is None:
        # Konservative Variante: weder Stats-Build-Time noch Version-Datum
        # parsbar — aber wir haben ``version_raw`` und wissen, dass der
        # Daemon antwortet.
        return {"version": version_raw or None, "signature_date": None, "age_days": None}

    now_utc = datetime.now(tz=UTC)
    age_days = (now_utc - latest_build).days
    return {
        "version": version_raw or None,
        "signature_date": latest_build,
        "age_days": age_days,
    }
