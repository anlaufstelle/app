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

import re

from django import forms
from django.core.exceptions import NON_FIELD_ERRORS
from django.http import JsonResponse
from django.utils.translation import gettext_lazy as _

from core.forms.entity_details import DETAILS_INVALID
from core.services.dynamic_data import OFFERED_FIELDS_INPUT
from core.services.submitted_values import CHECKED, SubmittedValue
from core.services.system.field_types import (
    BOOLEAN,
    DATE,
    FIELD_TYPE_REGISTRY,
    LINK,
    MULTI_SELECT,
    NUMBER,
    SELECT,
    TEXT,
    TEXTAREA,
    TIME,
)

#: What a page with the question about removed fields sends beside their values
#: (Refs #3386): the fields it asks about, those whose value it does not show, and
#: those the person agrees to save without.
REMOVED_FIELDS_INPUT = "_removed_fields"
WITHHELD_FIELDS_INPUT = "_withheld_fields"
DISCARDED_FIELDS_INPUT = "_discarded_fields"
#: A device names the type each value was entered in as "<input>:<type>" (Refs #3350).
FIELD_TYPES_INPUT = "_field_types"

#: Inputs any queued form can carry beside its fields (Refs #3352). A new hidden
#: input belongs here or in the list of its view, otherwise its transfer is refused.
TRANSPORT_INPUTS = frozenset(
    {
        "csrfmiddlewaretoken",
        "idempotency_key",
        "expected_updated_at",
        "expected_form_state",
        OFFERED_FIELDS_INPUT,
        REMOVED_FIELDS_INPUT,
        WITHHELD_FIELDS_INPUT,
        DISCARDED_FIELDS_INPUT,
        FIELD_TYPES_INPUT,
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

    A task keeps its additional fields in a form of their own. The answer names
    them under the submitted names instead of the note above the form (Refs #3386).
    """
    errors = form.errors.get_json_data()
    details = getattr(form, "data_form", None)
    if details is not None and details.errors:
        notes = [item for item in errors.pop(NON_FIELD_ERRORS, []) if item["code"] != DETAILS_INVALID]
        for name, items in details.errors.get_json_data().items():
            if name == NON_FIELD_ERRORS:
                notes += items
            else:
                errors[details.add_prefix(name)] = items
        if notes:
            errors[NON_FIELD_ERRORS] = notes
    return JsonResponse({"error": "invalid", "errors": errors}, status=422)


def submitted_values(request, data_form, *, controls=()) -> tuple[SubmittedValue, ...]:
    """List what the person entered into the fields of a request (Refs #3352, #3386).

    A device sends every input it stored, so each one beside the ``controls`` counts;
    its copy is deleted after the answer. A page names the fields it offered, and only
    these count. Without that list the page is older than it, and nothing is known.

    An input counts as read only if ``data_form`` takes over all of it; a field that
    was recreated with another type can keep its key and still drop the value. A field
    that came with nothing filled in is listed as emptied. What the person agreed to
    save without is left out; the agreement of a page does not reach a later transfer
    from the device, which asks again.
    """
    post, from_device = request.POST, _wants_raw_json_response(request)
    fields = {data_form.add_prefix(slug): field for slug, field in data_form.fields.items()}
    controls = TRANSPORT_INPUTS | set(controls)
    agreed = set() if from_device else discarded_fields(request)
    offered = {name for name in post.getlist(OFFERED_FIELDS_INPUT) if name and name not in agreed}
    entered_as = _recorded_types(request) if from_device else {}
    taken_as = data_form.input_types if entered_as else {}

    def counts(name, owner):
        return (name in fields or name not in controls) and (from_device or owner in offered)

    submitted, empty = [], {name for name in offered if counts(name, name)}
    for name, raw in post.lists():
        owner = name.removeprefix(_ATTACHMENT_REMOVE_PREFIX).removesuffix(_ATTACHMENT_REMOVE_SUFFIX)
        if not counts(name, owner):
            continue
        field, source = fields.get(name), entered_as.get(name)
        values = tuple(value for value in raw if value.strip())
        # A device sends "false" for an unset checkbox. Without a type it can also be a text.
        unset = from_device and source in (None, BOOLEAN) and {value.strip() for value in values} == {"false"}
        if not values or (unset and (isinstance(field, forms.BooleanField) or (source and field is None))):
            empty.add(name)
            continue
        read = _reads_text(field, raw, values) if owner == name else owner in fields
        if source and name in taken_as:
            read = read and _carries(values, source, taken_as[name])
        submitted.append(SubmittedValue(name, owner, values, read, unset=unset and field is None))
    for name in request.FILES:
        owner = name.partition(_ATTACHMENT_REPLACE_INFIX)[0]
        if counts(name, owner):
            read = isinstance(fields.get(owner), forms.FileField) and name in data_form.files
            submitted.append(SubmittedValue(name, owner, (), read))
    filled = {item.field for item in submitted}
    # The page did not show these values again, so it cannot send them; the question is still open.
    withheld = set(post.getlist(WITHHELD_FIELDS_INPUT)) - set(post.getlist(DISCARDED_FIELDS_INPUT)) - filled
    submitted += [
        SubmittedValue(name, name, (), False) for name in post.getlist(WITHHELD_FIELDS_INPUT) if name in withheld
    ]
    submitted += [SubmittedValue(name, name, (), True, emptied=True) for name in sorted(empty - filled - withheld)]
    return tuple(submitted)


def discarded_fields(request) -> set[str]:
    """The fields a page asked about and the person agreed to save without."""
    return set(request.POST.getlist(DISCARDED_FIELDS_INPUT)) & set(request.POST.getlist(REMOVED_FIELDS_INPUT))


def _recorded_types(request) -> dict[str, str]:
    """The type each value was entered in; an unknown type leaves the plain reading of the form in place."""
    recorded = (item.rpartition(":")[::2] for item in request.POST.getlist(FIELD_TYPES_INPUT))
    return {name: field_type for name, field_type in recorded if field_type in FIELD_TYPE_REGISTRY}


_PLAIN_TYPES = frozenset({TEXT, TEXTAREA, LINK, NUMBER, DATE, TIME})
#: How the special fields write their own values; the form checks the rest.
_WRITTEN_BY = {
    LINK: re.compile(r"https?://\S+", re.IGNORECASE),
    NUMBER: re.compile(r"0|-?[1-9][0-9]*"),
    DATE: re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}"),
    TIME: re.compile(r"[0-9]{2}:[0-9]{2}(:[0-9]{2})?"),
}


def _carries(values, source, target) -> bool:
    """Whether a field of type ``target`` stores a value entered as ``source`` unchanged.

    A field can change its type while an entry waits on a device. The form would then
    store a tick as the text "true" or drop a leading zero, and the device would delete
    its copy (Refs #3350). Mirrors ``carriesValue`` in offline-form-fields.js.
    """
    if source == target or {source, target} == {SELECT, MULTI_SELECT}:
        return True
    if not {source, target} <= _PLAIN_TYPES:
        return False
    if target == TEXTAREA:
        return True
    if target == TEXT:
        return not any("\n" in value or "\r" in value for value in values)
    return source in (TEXT, TEXTAREA) and all(_WRITTEN_BY[target].fullmatch(value) for value in values)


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
