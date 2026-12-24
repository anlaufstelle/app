"""Bestätigungsmarker des Offline-Replays (Refs #2289).

Der Offline-Client (``offline-edit.js``/``offline-queue.js``) markiert jeden
Replay-Request mit ``X-Offline-Replay: 1``. Bis 0.99.1 galt für ihn die
Antwort-*Form* als Erfolgsbeleg: ein gefolgter Redirect auf ein beliebiges
Ziel außer ``/login/``. Das ist kein Beleg — ``fetch`` folgt einer
Weiterleitung transparent, und Middleware kann eine Schreibanfrage **vor**
der View auf die Zwei-Faktor-Abfrage (``/mfa/setup/``, ``/mfa/verify/``) oder
den Passwortwechsel umleiten. Die Speicherung fand dann nie statt, die
Antwort sah aber aus wie ein Erfolg, und der Client verwarf die lokale,
serverseitig nirgends existierende Arbeit.

Dieses Modul liefert die *positive* Bestätigung: eine ``200``-Antwort mit dem
Header ``X-Offline-Replay-Result: saved``, die ausschließlich **nach** einem
festgeschriebenen Schreibvorgang (oder bei einem Idempotenz-Treffer auf einen
bereits festgeschriebenen) entsteht. Nur markierte Requests bekommen sie —
jeder andere Aufrufer behält unverändert seinen Redirect samt Flash-Meldung.

Bewusst **statt** des Redirects, nicht zusätzlich: ``fetch`` legt einem
Aufrufer nur die Header der *End*antwort offen, ein Header auf dem ``302``
wäre für den Replay unsichtbar. Die Antwort ist deshalb zugleich die Stelle,
an der der Replay-Pfad keine ``messages``-Flash-Meldung mehr erzeugt — sie
würde sonst erst bei der nächsten echten Seitenansicht der Nutzerin
auftauchen, obwohl dort nie jemand etwas gespeichert hat.

**Der Request-Marker ist versioniert, weil der Rollout schnittfrei sein muss.**
Neue Service-Worker-Fassungen übernehmen erst nach einer Nutzerbestätigung
(Update-Gate, ADR-030 §4); nach dem Deploy läuft auf Bestandsgeräten also
weiterhin das alte, aus dem Precache servierte Skript gegen den **neuen**
Server. Das alte Skript kennt die Bestätigung nicht und würde die
``200``-Antwort als „ungültiges Formular" bzw. transienten Fehler deuten —
tatsächlich gespeicherte Arbeit erschiene dauerhaft als „nicht synchronisiert",
und ein Edit-Retry liefe in einen Phantom-Konflikt (der Versions-Token ist
nach dem ersten, erfolgreichen Schreibvorgang stale). Deshalb: nur Requests
mit ``X-Offline-Replay: 2`` bekommen die Bestätigung; jeder andere Wert
(insbesondere das ``1`` der Vorgängerfassung) bekommt **byte-gleich** den
bisherigen Redirect-Kontrakt.

Die verbleibende Gegenrichtung (neues Skript, alter Server nach einem
Rollback) ist fail-safe: ohne Marker gilt der Replay als *unbestätigt*, der
lokale Datensatz bleibt liegen und wird beim nächsten Kontakt erneut gespielt —
der Idempotenz-Schlüssel (F-09, Refs #1109) verhindert dabei eine Doppelanlage.
"""

from django.core.exceptions import NON_FIELD_ERRORS
from django.http import JsonResponse
from django.utils.translation import gettext_lazy as _

#: Marker, mit dem der Offline-Client seine Replay-Requests kennzeichnet
#: (gesetzt in ``offline-edit.js``/``offline-queue.js``, vom Service Worker
#: network-only durchgereicht).
OFFLINE_REPLAY_HEADER = "X-Offline-Replay"

#: Bestätigungs-Header der Schreib-Endpunkte.
OFFLINE_REPLAY_RESULT_HEADER = "X-Offline-Replay-Result"

#: Einziger Wert des Bestätigungs-Headers, den der Client als Erfolg akzeptiert.
OFFLINE_REPLAY_RESULT_SAVED = "saved"

#: Refs #3361: the entry waits for the account that wrote it.
OFFLINE_REPLAY_RESULT_OTHER_ACCOUNT = "other-account"

#: Protokollversion des Replay-Requests, die die Bestätigung versteht.
#: ``"1"`` ist die Fassung vor 0.99.2 (Redirect-Kontrakt).
OFFLINE_REPLAY_PROTOCOL_CONFIRMED = "2"

#: The facility the entry was written in, stated by the device (Refs #3361).
OFFLINE_FACILITY_HEADER = "X-Offline-Facility"

#: Refs #3361: the mark of the account that wrote the entry
#: (``core.services.security.offline_keys.offline_account_mark``).
OFFLINE_ACCOUNT_HEADER = "X-Offline-Account"

#: The entry was written in another facility than the one of the account now.
OTHER_FACILITY = "other_facility"

#: Nothing tells which facility the entry was written in; the person decides.
FACILITY_UNKNOWN = "facility_unknown"

_REFUSALS = {
    OTHER_FACILITY: _("Dieser Eintrag wurde in einer anderen Einrichtung erfasst."),
    FACILITY_UNKNOWN: _("Für diesen Eintrag ist nicht bekannt, in welcher Einrichtung er erfasst wurde."),
}


def refused_transfer(code):
    """Refuse a transfer because of its facility, without naming one (Refs #3361)."""
    errors = {NON_FIELD_ERRORS: [{"message": str(_REFUSALS[code]), "code": code}]}
    return JsonResponse({"error": "invalid", "errors": errors}, status=422)


def other_account_transfer():
    """Refuse the entry of another account on a shared device (Refs #3361).

    Unlike :func:`refused_transfer` nothing is wrong with the entry: it waits
    for its own account. The device recognises the header, leaves the entry as
    it is and stops, like after a redirect to the sign-in.
    """
    response = JsonResponse({"error": "other_account"}, status=401)
    response.headers[OFFLINE_REPLAY_RESULT_HEADER] = OFFLINE_REPLAY_RESULT_OTHER_ACCOUNT
    return response


def wants_saved_confirmation(request) -> bool:
    """True nur für Replays, die die Bestätigung verstehen (Version ``2``)."""
    return request.headers.get(OFFLINE_REPLAY_HEADER) == OFFLINE_REPLAY_PROTOCOL_CONFIRMED


def replay_has_person_selection(request) -> bool:
    return request.headers.get(OFFLINE_REPLAY_HEADER) in ("1", OFFLINE_REPLAY_PROTOCOL_CONFIRMED) and any(
        request.POST.get(key) for key in ("client", "case")
    )


def replay_has_case_selection(request) -> bool:
    """The replay names a case; the form drops that field while Cases is off (Refs #2793)."""
    return request.headers.get(OFFLINE_REPLAY_HEADER) in ("1", OFFLINE_REPLAY_PROTOCOL_CONFIRMED) and bool(
        request.POST.get("case")
    )


def saved_confirmation(request, result_pk, *, updated_at=None, workitem_status=None):
    """Bestätigte Erfolgsantwort für einen Offline-Replay — sonst ``None``.

    Aufrufstelle ist jeweils der Punkt, an dem der Schreibvorgang
    festgeschrieben ist und die View sonst auf die Detail-/Listenseite
    umleiten würde. ``None`` bedeutet „kein Replay der Version 2" — die View
    macht dann unverändert weiter (Flash-Meldung + Redirect). Das gilt
    ausdrücklich auch für Replays der Vorgängerfassung (``1``).
    """
    if not wants_saved_confirmation(request):
        return None
    body = {"status": OFFLINE_REPLAY_RESULT_SAVED, "pk": str(result_pk)}
    if updated_at is not None:
        body["updated_at"] = updated_at.isoformat()
    if workitem_status is not None:
        body["workitem_status"] = workitem_status
    response = JsonResponse(body, status=200)
    response[OFFLINE_REPLAY_RESULT_HEADER] = OFFLINE_REPLAY_RESULT_SAVED
    return response
