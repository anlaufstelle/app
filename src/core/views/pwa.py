"""PWA service worker, manifest and offline-fallback views."""

import json
import logging
import re
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles.storage import staticfiles_storage
from django.http import HttpResponse, HttpResponseNotFound
from django.template.loader import render_to_string
from django.utils.translation import get_language, gettext, override
from django.views import View

logger = logging.getLogger(__name__)

# Refs #1413: /static/-String-Literale (in doppelten Anführungszeichen) innerhalb
# des APP_SHELL-Arrays. Bewusst eng gefasst, damit nur Precache-Eintraege
# ersetzt werden — HTML-Routen (/, /clients/, /manifest.json), bare Bezeichner
# (OFFLINE_FALLBACK_URL) und /static/-Vorkommen ausserhalb des Arrays
# (importScripts, fetch-Handler-Stringvergleich) bleiben unberuehrt.
_STATIC_LITERAL_RE = re.compile(r'"/static/(?P<path>[^"]+)"')


@lru_cache(maxsize=1)
def _read_service_worker():
    """Read and cache the service worker file content."""
    sw_path = Path(settings.BASE_DIR) / "static" / "js" / "sw.js"
    return sw_path.read_text()


def _resolve_app_shell(content: str) -> str:
    """Loest die /static/-Literale im APP_SHELL-Block auf die vom
    Staticfiles-Storage gelieferten URLs auf (Refs #1413).

    In Produktion (Manifest-Storage, DEBUG=False) werden daraus die GEHASHTEN
    URLs — exakt die, die ``{% static %}`` in den Templates erzeugt. Da
    ``caches.match`` URL-exakt vergleicht, wuerde der SW sonst die pre-cachten
    Assets der Offline-In-Place-Shell (/clients/<pk>/) offline nicht finden.

    Nur der APP_SHELL-Array-Block wird angefasst; HTML-Routen bleiben
    unberuehrt. Fehlt ein Eintrag im Manifest (``ValueError``), faellt die
    Aufloesung auf den ungehashten Original-Pfad zurueck — GET /sw.js darf nie
    500en (der finders-Guard-Test verhindert Drift an der Quelle). Die
    Aufloesung laeuft pro Request (16 Eintraege, billig) und wird bewusst NICHT
    gecacht: ein lru_cache ueber den aufgeloesten Inhalt wuerde Test-Overrides
    und Deploy-Zustaende (neue Hashes) einfrieren.
    """
    start = content.find("const APP_SHELL = [")
    if start == -1:
        return content
    end = content.find("];", start)
    if end == -1:
        return content

    def _replace(match: "re.Match[str]") -> str:
        path = match.group("path")
        try:
            return f'"{staticfiles_storage.url(path)}"'
        except ValueError:
            # Kein Manifest-Eintrag (z.B. Asset nicht collected) → ungehashter
            # Original-Pfad statt 500. Refs #1413.
            logger.warning("APP_SHELL: kein Manifest-Eintrag fuer '%s' — Fallback auf ungehashten Pfad.", path)
            return match.group(0)

    resolved_block = _STATIC_LITERAL_RE.sub(_replace, content[start:end])
    return content[:start] + resolved_block + content[end:]


# Refs #1412 (M17): SW-i18n. sw.js hat keinen Django-Template-Kontext; die
# user-sichtbaren Strings werden pro Request in einen markierten Block injiziert
# (analog _resolve_app_shell). Die DE-Quellstrings sind zugleich die
# gettext-msgids — makemessages nimmt sie aus DIESEM Code auf, nicht aus sw.js.
# Reihenfolge/Schluessel muessen zum SW_I18N-Default in sw.js passen.
_SW_I18N_START = "// __SW_I18N_START__"
_SW_I18N_END = "// __SW_I18N_END__"


def _sw_i18n_strings() -> dict[str, str]:
    """Die uebersetzten SW-Strings der aktiven Request-Sprache.

    ``{reason}`` bleibt als Platzhalter im String — der fetch-Handler in sw.js
    ersetzt ihn client-seitig (der konkrete Fehlergrund existiert nur im SW).
    """
    return {
        "uploadOffline": gettext(
            "Offline — Datei-Uploads erfordern eine Internetverbindung. Bitte erneut versuchen, sobald Sie online sind."
        ),
        "queuePersistFailed": gettext(
            "Offline — Ihre Eingaben konnten nicht lokal gespeichert werden ({reason}). "
            "Bitte erneut versuchen, sobald Sie online sind."
        ),
        "queuedOk": gettext(
            "Offline — Ihre Eingaben wurden lokal verschlüsselt und werden bei Verbindung automatisch gesendet."
        ),
        "partialBanner": gettext("Offline — dieser Inhalt kann gerade nicht aktualisiert werden."),
    }


def _inject_sw_i18n(content: str) -> str:
    """Ersetzt den markierten ``SW_I18N``-Default-Block durch die uebersetzten
    Strings der aktiven Sprache (Refs #1412).

    Nur der Bereich ZWISCHEN den Markern wird ersetzt; die Marker selbst bleiben
    stehen. Fehlt ein Marker (Quelldrift), bleibt der Inhalt unangetastet — GET
    /sw.js darf nie 500en (der DE-Default in sw.js greift dann weiter). Der
    ``json.dumps``-Output ist ein gueltiges JS-Objektliteral (JSON ⊂ JS);
    ``ensure_ascii=False`` haelt Umlaute/Gedankenstriche lesbar (sw.js wird als
    UTF-8 ausgeliefert und geparst).
    """
    start = content.find(_SW_I18N_START)
    end = content.find(_SW_I18N_END)
    if start == -1 or end == -1 or end < start:
        logger.warning("SW_I18N-Marker nicht gefunden — DE-Default in sw.js bleibt aktiv.")
        return content
    marker_end = start + len(_SW_I18N_START)
    literal = json.dumps(_sw_i18n_strings(), ensure_ascii=False)
    shell_errors = {}
    for language in ("de", "en"):
        with override(language):
            shell_errors[language] = gettext("Offline — dieser Inhalt kann gerade nicht aktualisiert werden.")
    errors_literal = json.dumps(shell_errors, ensure_ascii=False)
    injected = f"\nconst SW_I18N = {literal};\nconst SW_SHELL_ERRORS = {errors_literal};\n"
    return content[:marker_end] + injected + content[end:]


@lru_cache(maxsize=1)
def _read_manifest():
    """Read and cache the manifest file content."""
    manifest_path = Path(settings.BASE_DIR) / "static" / "manifest.json"
    return manifest_path.read_text()


class ServiceWorkerView(View):
    """GET /sw.js — Service Worker mit Root-Scope."""

    def get(self, request):
        try:
            content = _read_service_worker()
        except FileNotFoundError:
            return HttpResponseNotFound("Service worker not found.")
        # Refs #1413: APP_SHELL-/static/-Eintraege pro Request auf die (in Prod
        # gehashten) Staticfiles-URLs aufloesen, damit der Precache exakt die
        # von {% static %} referenzierten Assets trifft.
        content = _resolve_app_shell(content)
        # Refs #1412: user-sichtbare SW-Strings in der Request-Sprache injizieren.
        content = _inject_sw_i18n(content)
        return HttpResponse(
            content,
            content_type="application/javascript",
            # Refs #1575: no-cache (nicht no-store) — der Browser darf /sw.js
            # weiter cachen, muss ihn aber vor JEDER Verwendung revalidieren.
            # Ohne diesen Header erkennt Chrome ein geaendertes SW-Skript sonst
            # erst bei einer Online-Navigation nach bis zu 24h (Standard-SW-
            # Update-Intervall) statt sofort bei der naechsten Navigation.
            headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache, max-age=0"},
        )


def offline_shell_language(request):
    """Select only supported, explicit public shell variants."""
    language = request.GET.get("shell_language", get_language())
    return language if language in {"de", "en"} else "de"


class OfflineFallbackView(View):
    """GET /offline/ — Statisches Offline-Fallback-Template (Refs #701).

    Wird vom Service-Worker (sw.js) als App-Shell pre-cached und bei
    Navigation-Requests ohne Cache- und Netz-Hit als Fallback geliefert.
    Das Template enthaelt Inline-CSS — der Service-Worker hat keinen
    Zugriff auf das Static-Asset-Pipeline, wenn das Netz weg ist.
    """

    suppress_demo_analytics = True

    def get(self, request):
        with override(offline_shell_language(request)):
            return HttpResponse(
                render_to_string("offline.html"),
                content_type="text/html; charset=utf-8",
            )


class ManifestView(View):
    """GET /manifest.json -- PWA manifest served from root.

    Android Chrome checks whether the manifest scope is within the URL path
    of the manifest file. If the manifest is served from /static/manifest.json,
    Chrome does not accept scope '/'. Therefore the manifest must be served
    from /manifest.json.
    """

    def get(self, request):
        try:
            content = _read_manifest()
        except FileNotFoundError:
            return HttpResponseNotFound("Manifest not found.")
        return HttpResponse(
            content,
            content_type="application/manifest+json",
        )
