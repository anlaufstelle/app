"""Shared JSON-response contracts for optimistic-locking mutation views.

Extrahiert aus :mod:`core.views.events` (Refs #1338, #1351 Task 7), sobald
eine zweite View (``WorkItemUpdateView``) dieselbe Format-Weiche und dieselbe
409-Conflict-JSON-*Hülle* brauchte. Hierher gehört nur der wirklich
domänen-neutrale Teil: die Entscheidung "will der Caller JSON?" und die
äußere ``{"error": …, "server_state": …, "client_expected": …}``-Form. Das
Zusammenbauen des eigentlichen ``server_state``-Payloads bleibt bei jeder
View/jedem Service, weil die Felder je Ressource verschieden sind (Event:
``data_json``/``document_type_name``, sensitivitätsgefiltert; WorkItem:
task metadata ``title``/``status``/``updated_at`` without dynamic details; no
Filterung nötig) — ein generischer Payload-Builder wäre hier unnötige
Abstraktion (YAGNI).

Erweiterung (Refs #1351 Task 8, #1387): ``_wants_raw_json_response`` und
``_invalid_form_response`` bündeln den 422-Invalid-Zweig, den vier Views
(``EventUpdateView``, ``WorkItemUpdateView``, ``EventCreateView``,
``WorkItemCreateView``) inzwischen wortgleich brauchen. Rein
verhaltensneutraler Refactor an den beiden bestehenden Update-Views (das
Inline-``accept = (...).lower(); if "application/json" in accept: …`` wird
1:1 durch den Aufruf ersetzt) — die zwei Create-Views bekommen den 422-Zweig
in diesem Task neu.
"""

from django import forms
from django.core.exceptions import NON_FIELD_ERRORS
from django.http import JsonResponse
from django.utils.translation import gettext_lazy as _

from core.services.dynamic_data import OFFERED_FIELDS_INPUT
from core.services.submitted_values import CHECKED, SubmittedValue

#: Inputs any queued form can carry beside its fields (Refs #3352). A new hidden
#: input belongs here or in the list of its view, otherwise its transfer is refused.
TRANSPORT_INPUTS = frozenset(
    {
        "csrfmiddlewaretoken",
        "next",
        "idempotency_key",
        "expected_updated_at",
        "expected_form_state",
        OFFERED_FIELDS_INPUT,
    }
)
_ATTACHMENT_REMOVE_SUFFIX = "__remove"
_ATTACHMENT_REMOVE_PREFIX = "__remove_checkbox__"
_ATTACHMENT_REPLACE_INFIX = "__replace__"


def _wants_json_response(request) -> bool:
    """Return True if the caller prefers a JSON response (HTMX/fetch).

    Used by optimistic-locking views (``EventUpdateView``,
    ``WorkItemUpdateView``) to decide whether a version conflict should emit
    a 409 JSON body (Stage 3, Refs #575) or the classic HTML redirect+flash
    fallback for normal form submissions.
    """
    accept = (request.headers.get("Accept") or "").lower()
    if "application/json" in accept:
        return True
    # HTMX requests implicitly want a partial/data response, not a full redirect.
    return bool(request.headers.get("HX-Request"))


def _wants_raw_json_response(request) -> bool:
    """Return True only for a raw ``Accept: application/json`` header.

    Deliberately narrower than :func:`_wants_json_response`: an
    ``HX-Request`` header does NOT count here. The 422-invalid contract
    (Refs #1111, #1338, #1351 Task 8) exists for the offline-replay/fetch
    queue, which sets ``Accept: application/json`` explicitly (Refs #1351
    HTTP-Replay-Contract). A normal HTMX form submit (``HX-Request: true``
    without that Accept header) must keep its existing 200-HTML re-render
    with inline field errors — only true JSON/fetch clients switch to the
    422 body. Used by all four mutation views (Event-/WorkItem-Create und
    -Update) for their "form is invalid" branch.
    """
    accept = (request.headers.get("Accept") or "").lower()
    return "application/json" in accept


def _invalid_form_response(form):
    """Build the shared 422 JSON envelope for an invalid form (Refs #1351 Task 8, #1387).

    ``form`` is whichever form object carries the errors to report — Django's
    ``form.errors.get_json_data()`` already returns the field-keyed structure
    the offline-replay contract expects (``{"<feld>": [{"message":…,
    "code":…}], …}``); non-field errors (``form.add_error(None, …)``) surface
    under the ``"__all__"`` key. No resource-specific shape here (unlike
    :func:`_conflict_response`'s ``server_state``) — form errors are already
    uniform across Event/WorkItem forms.
    """
    return JsonResponse(
        {"error": "invalid", "errors": form.errors.get_json_data()},
        status=422,
    )


def submitted_values(request, data_form, *, controls=()) -> tuple[SubmittedValue, ...]:
    """List the filled inputs of a raw JSON request beside its ``controls`` (Refs #3352).

    Returns nothing for any other caller: only a device deletes its copy after
    the answer. Empty text, blanks and an unset checkbox (``false``) carry no
    input. An input counts as read only if ``data_form`` takes over all of it; a
    field that was recreated with another type can keep its key and still drop
    the value.
    """
    if not _wants_raw_json_response(request):
        return ()
    fields = {data_form.add_prefix(slug): field for slug, field in data_form.fields.items()}
    controls = TRANSPORT_INPUTS | set(controls)
    submitted = []
    for name, raw in request.POST.lists():
        values = tuple(value for value in raw if value.strip() not in ("", "false"))
        if not values or (name in controls and name not in fields):
            continue
        owner = name.removeprefix(_ATTACHMENT_REMOVE_PREFIX).removesuffix(_ATTACHMENT_REMOVE_SUFFIX)
        read = _reads_text(fields.get(name), raw, values) if owner == name else owner in fields
        submitted.append(SubmittedValue(name, owner, values, read))
    for name in request.FILES:
        owner = name.partition(_ATTACHMENT_REPLACE_INFIX)[0]
        read = isinstance(fields.get(owner), forms.FileField) and name in data_form.files
        submitted.append(SubmittedValue(name, owner, (), read))
    return tuple(submitted)


def _reads_text(field, raw, values) -> bool:
    if field is None or isinstance(field, forms.FileField):
        return False
    if getattr(field.widget, "allow_multiple_selected", False):
        return True
    if isinstance(field, forms.BooleanField) and not {value.strip().lower() for value in values} <= CHECKED:
        # A checkbox turns any other text into "yes".
        return False
    # A single-valued field takes the last input only.
    return set(values) == {raw[-1]}


def values_not_stored_response(error):
    """Refuse a transfer whose values have no field any more (Refs #3352).

    The same 422 envelope as an invalid form, keyed by the submitted names. It
    names no reason and never repeats a value: a removed, a restricted and an
    unknown field look the same.
    """
    message = _("Dieses Feld steht nicht mehr zur Verfügung. Der Eintrag wurde nicht gespeichert.")
    return JsonResponse(
        {
            "error": "invalid",
            "errors": {name: [{"message": message, "code": "field_unavailable"}] for name in error.names},
        },
        status=422,
    )


def _idempotency_mismatch_response():
    """Build the 422 JSON envelope for an idempotency-key payload mismatch (N14, Refs #1424).

    Ein Cache-Treffer des ``X-Idempotency-Key``, dessen gespeicherter
    Payload-Hash NICHT zum aktuellen Request-Fingerprint passt, ist eine
    Key-Kollision — der Request darf weder den gecachten Erfolg (Redirect aufs
    Original) noch ein zweites Objekt liefern.

    Bewusst **422, nicht 409**: :file:`offline-queue.js` mappt 409 auf
    ``localStatus: "conflict"`` (User-Retry-Semantik des Optimistic-Locking-
    Konflikts) — ein Payload-Mismatch kann aber nie durch einen Retry
    erfolgreich werden, derselbe Key bleibt verbrannt. 422 landet dort als
    ``dead``/``invalid`` in der sichtbaren Dead-Letter-UI, wo der Fall hingehört.

    Dieselbe Body-Shape wie :func:`_invalid_form_response` (Fehler unter
    Djangos ``NON_FIELD_ERRORS``-Key ``"__all__"``), damit der Replay-Client
    sie wie jeden Invalid-Fall rendert — nur ohne ein Form zu faken.
    """
    message = _("Idempotenz-Schlüssel wurde bereits mit anderem Inhalt verwendet.")  # pragma: no mutate
    code = "idempotency_payload_mismatch"  # pragma: no mutate
    return JsonResponse(
        {"error": "invalid", "errors": {NON_FIELD_ERRORS: [{"message": message, "code": code}]}},
        status=422,
    )


def _conflict_response(server_state, client_expected, *, error="conflict"):
    """Build the shared 409-Conflict JSON envelope for a stale optimistic-concurrency edit.

    ``server_state`` ist der bereits fertig gebaute, ressourcenspezifische
    Payload (siehe Modul-Docstring) — diese Funktion umschließt ihn nur mit
    der Hülle, die :file:`conflict-resolver.js` erwartet: ``error``,
    ``server_state``, ``client_expected`` (der rohe Wert, den der Client
    gesendet hat, fürs Diff-Rendering).

    ``error`` (Refs #1338) unterscheidet die beiden JSON-Fehlerformen, die
    der Offline-Sync-Contract kennt: das Standard-``"conflict"`` für einen
    echten Versions-Mismatch (auch defensiv für einen korrupten/nicht
    parsebaren Token verwendet — der Server-Stand wird dann zur Review
    gezeigt statt einen 500 zu werfen) und ``"missing-token"``, wenn der
    Caller ``expected_updated_at`` bei einem JSON-/HTMX-Edit komplett
    weggelassen hat. Beide teilen sich dieselbe Body-Form, damit
    :file:`conflict-resolver.js` nur einen Parser braucht.
    """
    return JsonResponse(
        {
            "error": error,
            "server_state": server_state,
            "client_expected": client_expected,
        },
        status=409,
    )
