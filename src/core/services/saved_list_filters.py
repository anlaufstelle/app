"""Personal saved filters: encrypted storage and complete, current revalidation."""

import hashlib
import json
from contextlib import suppress
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from uuid import UUID

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from core import nav
from core.models import Case, Client, DocumentType, FieldTemplate, SavedListFilter
from core.modules import LIST_KIND_MODULES
from core.services.extended_list_tables import EXTENDED_LISTS, list_facility, table_layout
from core.services.field_filters import _values, filterable_fields
from core.services.file_vault.encryption import encrypt_field, safe_decrypt
from core.services.list_columns import IDENTIFIER_COLUMN, RECORD_LINK_LISTS, record_link_layout
from core.services.list_periods import PERIOD_KEYS, PERIOD_PRESETS, is_reversed_period, period_url_params

DASHBOARD_PINNABLE_KINDS = ("events", "clients", "cases")
DASHBOARD_PIN_ACTIONS = ("pin_dashboard", "unpin_dashboard")
# The start page shows the oldest pins first; the rest stays reachable through
# the saved-view management pages linked below the list.
DASHBOARD_PINNED_VIEWS_LIMIT = 10


# Request parameters a list does not evaluate itself but hands on through the links and pages
# of the views menu. Empty for every list not named here. They are never part of a stored
# definition and never count in the comparison with a saved view.
CARRIED_PARAMS: dict[str, tuple[str, ...]] = {"report_releases": nav.section("statistik").carry}


def carried_params(request, kind):
    return {key: request.GET[key] for key in CARRIED_PARAMS.get(kind, ()) if request.GET.get(key)}


def with_query(url, params):
    return url + ("&" if "?" in url else "?") + urlencode(params, doseq=True) if params else url


# What the refusal calls a missing condition, in the order of the message. A name tells the
# kind only: a title or an ID would show a record the person may not read.
CONDITION_LABELS = {
    "stage": gettext_lazy("Kontaktstufe"),
    "age": gettext_lazy("Altersgruppe"),
    "status": gettext_lazy("Status"),
    "category": gettext_lazy("Kategorie"),
    "field_type": gettext_lazy("Feldtyp"),
    "is_active": gettext_lazy("Status"),
    "range": gettext_lazy("Zeitraum"),
    "date_from": gettext_lazy("Zeitraum"),
    "date_to": gettext_lazy("Zeitraum"),
    "doc_type": gettext_lazy("Dokumentationstyp"),
    "client": gettext_lazy("Person"),
    "case": gettext_lazy("Fall"),
    "time_filter": gettext_lazy("Schicht"),
    "created_by": gettext_lazy("Erfassendes Konto"),
    "doc_type.not": gettext_lazy("Ausgeschlossener Dokumentationstyp"),
    "created_by.not": gettext_lazy("Ausgeschlossenes Konto"),
    "anonymous": gettext_lazy("Anonym"),
    "created_via": gettext_lazy("Erfassungsweg"),
    "active_bans": gettext_lazy("Gültiges Hausverbot"),
    "e.doc_type": gettext_lazy("Kontakt-Eintrag"),
    "e.not": gettext_lazy("Kontakt-Eintrag"),
    "e.date_from": gettext_lazy("Kontakt-Eintrag"),
    "e.date_to": gettext_lazy("Kontakt-Eintrag"),
}
PERSON_AND_CASE_CONDITIONS = ("doc_type", "e.doc_type", "e.not", "e.date_from", "e.date_to")
LIST_CONDITIONS = {
    "events": (
        *PERIOD_KEYS,
        *("doc_type", "client", "case", "time_filter", "created_by", "doc_type.not", "created_by.not"),
        *("anonymous", "created_via", "active_bans"),
    ),
    "clients": ("stage", "age", "active_bans", *PERSON_AND_CASE_CONDITIONS),
    "cases": ("status", *PERSON_AND_CASE_CONDITIONS),
    "knowledge": (*PERIOD_KEYS, "status", "category", "doc_type"),
    "field_templates": ("field_type", "is_active"),
}
# Field conditions of a list and the type they belong to.
FIELD_TYPE_KEYS = {"f.": "doc_type", "e.f.": "e.doc_type"}
FIELD_PREFIXES = tuple(FIELD_TYPE_KEYS)


class SavedFilterConflictError(Exception):
    """The definition changed since the form was opened."""


class MissingConditionsError(ValidationError):
    """Chosen conditions cannot be resolved; ``missing`` maps their parameters to the lost values.

    Deleted, foreign and unreadable records get the same answer (#3354). *view_parts* names what a
    view loses besides its conditions, see ``lost_view_parts``.
    """

    def __init__(self, kind, missing, view_parts=()):
        self.missing = missing
        names = missing_condition_names(kind, missing)
        if view_parts:
            message = _("Nicht mehr verfügbare Angaben: %(names)s. Es wurde nichts gespeichert.") % {
                "names": ", ".join([*filter(None, [names]), *view_parts])
            }
        else:
            message = _("Nicht mehr verfügbare Bedingungen: %(conditions)s. Es wurde nichts gespeichert.") % {
                "conditions": names
            }
        super().__init__(message)


def missing_condition_names(kind, missing):
    labels = CONDITION_LABELS
    if kind in EXTENDED_LISTS:
        labels = {
            key: _("Zeitraum") if field.date else field.label
            for key, field in EXTENDED_LISTS[kind].saved_filters.items()
        }
    names = [str(label) for key, label in labels.items() if key in missing]
    if any(key.startswith(FIELD_PREFIXES) for key in missing):
        names.append(_("Feld"))
    return ", ".join(dict.fromkeys(names))


def merge_missing(first, second):
    return {key: first.get(key, set()) | second.get(key, set()) for key in {**first, **second}}


def _refusal(kind, missing):
    if missing:
        return MissingConditionsError(kind, missing)
    return ValidationError(_("Dieser Filter muss angepasst werden."))


def _missing_conditions(params, state, keys):
    missing = {}
    for key in keys:
        lost = set(_values(params, key)) - {""}
        kept = state.get(key)
        # Several choices are kept one by one; a single value may be stored in a normalized form.
        lost = lost - set(kept) if isinstance(kept, list) else set() if kept else lost
        if lost:
            missing[key] = lost
    return missing


def without_conditions(query, missing):
    """The query of the same list without the values of *missing*."""
    query = query.copy()
    for key, lost in missing.items():
        if rest := [value for value in query.pop(key, []) if value and value not in lost]:
            query.setlist(key, rest)
    return query


def _check_access(facility, user, kind):
    if kind in LIST_KIND_MODULES and LIST_KIND_MODULES[kind] not in user.facility_features:
        raise Http404
    if kind in EXTENDED_LISTS:
        EXTENDED_LISTS[kind].check_access(facility, user)
        return
    if kind not in SavedListFilter.ListKind.values:
        raise Http404
    if not facility or user.facility_id != facility.pk:
        raise Http404
    if (
        not user.is_assistant_or_above
        or (kind == "cases" and not user.is_staff_or_above)
        or (kind == "field_templates" and not user.is_facility_admin)
        or (kind == "knowledge" and not user.is_lead_or_admin)
    ):
        raise PermissionDenied


def personal_filters(facility, user, kind):
    _check_access(facility, user, kind)
    return SavedListFilter.objects.for_facility(facility).filter(owner=user, list_kind=kind)


def read_saved_filter(facility, user, kind, pk):
    try:
        pk = UUID(str(pk))
    except (ValueError, TypeError, AttributeError):
        raise Http404 from None
    saved = personal_filters(facility, user, kind).filter(pk=pk).first()
    if saved is None:
        raise Http404
    return saved


def saved_filter_name(saved):
    value = safe_decrypt(saved.name_encrypted, default=None)
    return value if isinstance(value, str) and value else _("Nicht lesbarer Filter")


def decode_definition(saved):
    try:
        return json.loads(safe_decrypt(saved.definition_encrypted, default=None))
    except (TypeError, ValueError):
        return None


def restore_saved_definition(saved, kind, facility, user):
    return check_saved_definition(saved, kind, facility, user)[:2]


def check_saved_definition(saved, kind, facility, user):
    definition = decode_definition(saved)
    state, valid, missing = check_definition(definition, kind, facility, user)
    is_view = isinstance(definition, dict) and definition.get("version") == 2
    if saved.is_view != is_view:
        return state, False, {}
    return state, valid, missing


def lost_saved_conditions(request, kind):
    """What the loaded filter lost and the request does not replace; None while it is complete.

    The list leaves such a condition out of its links. Without this check, saving from there
    would silently cover more records.
    """
    if not request.GET.get("saved"):
        return None
    facility, user = list_facility(request, kind), request.user
    saved = read_saved_filter(facility, user, kind, request.GET["saved"])
    _state, valid, missing = check_saved_definition(saved, kind, facility, user)
    if valid or not missing:
        return None
    definition = decode_definition(saved)
    stored = (definition["filters"] if saved.is_view else definition)["params"]
    chosen = resolve_list_filter_state(kind, request.GET, facility, user)

    def replaced(key):
        if prefix := next((prefix for prefix in FIELD_PREFIXES if key.startswith(prefix)), None):
            type_key = FIELD_TYPE_KEYS[prefix]
            return chosen.get(type_key) not in (None, stored.get(type_key))
        return key in chosen and not isinstance(chosen[key], list)

    return {key: lost for key, lost in missing.items() if not replaced(key)}


def dashboard_pinned_views(facility, user):
    """Return the owned shortcuts of the lists *user* may open, capped at the limit.

    The saved definition is revalidated when a pin is opened
    (``saved_filter_load``), not here: a stale pin leads to its detail page,
    where it can be repaired or unpinned. This keeps the start page at one
    query regardless of the number of pins.
    """
    kinds = []
    for kind in DASHBOARD_PINNABLE_KINDS:
        with suppress(Http404, PermissionDenied):
            _check_access(facility, user, kind)
            kinds.append(kind)
    if not kinds:
        return []
    pins = SavedListFilter.objects.for_facility(facility).filter(
        owner=user, list_kind__in=kinds, is_dashboard_pinned=True
    )[:DASHBOARD_PINNED_VIEWS_LIMIT]
    return [
        {
            "name": saved_filter_name(saved),
            "kind": saved.list_kind,
            "kind_label": saved.get_list_kind_display(),
            "url": reverse("core:saved_filter_load", kwargs={"list_kind": saved.list_kind, "pk": saved.pk}),
        }
        for saved in pins
    ]


def resolve_list_filter_state(kind, params, facility, user, *, today=None):
    _check_access(facility, user, kind)
    if kind in EXTENDED_LISTS:
        state = {
            key: value
            for key, field in EXTENDED_LISTS[kind].saved_filters.items()
            if (value := field.normalize(params.get(key), facility, user))
        }
        if kind == "activities":
            from core.services.day_window import selected_list_day

            if not selected_list_day(state):
                state.pop("day_window", None)
        return state
    if kind == "field_templates":
        choices = {"field_type": FieldTemplate.FieldType.values, "is_active": ("true", "false")}
        return {key: params[key] for key, values in choices.items() if params.get(key) in values}
    if kind == "events":
        from core.services.events.list_filters import resolve_event_list_filters

        return resolve_event_list_filters(params, facility, user, today=today)
    if kind == "knowledge":
        from core.services.knowledge import editorial_filter_state

        state, _categories, _document_type, _scopes = editorial_filter_state(facility, params, user, today=today)
        state.pop("q", None)
        return state
    from core.services.entity_list_filters import resolve_entity_list_filters

    entity_type = DocumentType.EntityType.CLIENT if kind == "clients" else DocumentType.EntityType.CASE
    state = resolve_entity_list_filters(params, facility, user, entity_type)["filters"]
    choices = (
        {"stage": Client.ContactStage.values, "age": Client.AgeCluster.values}
        if kind == "clients"
        else {"status": Case.Status.values}
    )
    for key, values in choices.items():
        if state.get(key) not in values:
            state.pop(key, None)
    return state


def _has_reversed_period(state):
    """Such a list is always empty: it opens from a link, but is no filter to keep (#3354)."""
    return is_reversed_period(state) or is_reversed_period(state, "e.")


def _canonical_values(state):
    return {key: sorted(value) if isinstance(value, list) else value for key, value in state.items()}


def _relative_params(state):
    result = _canonical_values(state)
    if result.get("range") in PERIOD_PRESETS:
        result.pop("date_from", None)
        result.pop("date_to", None)
    return result


def _field_blocks(params, facility, user, *, kind=None):
    if kind == "knowledge":
        from core.services.knowledge import editorial_field_scopes, editorial_scope_fields, editorial_type

        identifier = params.get("doc_type")
        document_type = editorial_type(facility, identifier) if identifier else None
        valid_type = document_type or not identifier
        yield "f.", editorial_scope_fields(editorial_field_scopes(facility, user, document_type)) if valid_type else []
        return
    for prefix, type_key in [("f.", "doc_type"), ("e.f.", "e.doc_type")]:
        identifier = params.get(type_key)
        document_type = None
        if identifier:
            with suppress(ValidationError, ValueError):
                document_type = DocumentType.objects.for_facility(facility).filter(pk=identifier).first()
        yield prefix, filterable_fields(document_type, user)


def _without_inactive_types(state, facility):
    for key, prefix in [("doc_type", "f."), ("e.doc_type", "e.")]:
        if (
            state.get(key)
            and not DocumentType.objects.for_facility(facility).filter(pk=state[key], is_active=True).exists()
        ):
            state = {name: value for name, value in state.items() if name != key and not name.startswith(prefix)}
    return state


def make_definition(kind, params, facility, user):
    if params.get("q", "").strip():
        raise ValidationError(_("Entfernen Sie die Freitextsuche, bevor Sie den Filter speichern."))
    resolved = resolve_list_filter_state(kind, params, facility, user)
    if _has_reversed_period(resolved):
        raise ValidationError(_("Dieser Filter muss angepasst werden."))
    if kind == "events":
        # The contacts list still filters by a deactivated type, a saved filter does not.
        resolved = _without_inactive_types(resolved, facility)
    state = _relative_params(resolved)
    if kind in EXTENDED_LISTS:
        fields = EXTENDED_LISTS[kind].saved_filters
        meta = {"q", "sort", "saved", "adjust_saved", "saved_revision", "no_default", "page", "definition_kind", "cols"}
        if any(params.get(key) and key not in fields for key in set(params) - meta):
            raise ValidationError(_("Dieser Filter muss angepasst werden."))
        if missing := _missing_conditions(params, state, fields):
            raise MissingConditionsError(kind, missing)
        return {"version": 1, "params": state, "fields": []}
    keys = [*LIST_CONDITIONS[kind]]
    keys += [
        key
        for key in params
        if key.startswith(FIELD_PREFIXES) and key not in ("f.doc_type_origin", "e.f.doc_type_origin")
    ]
    marker = params.get("f.doc_type_origin")
    if (
        kind in ("clients", "cases")
        and marker
        and marker == params.get("doc_type")
        and "doc_type" not in state
        and resolve_list_filter_state(kind, {"doc_type": marker}, facility, user).get("doc_type") == marker
    ):
        keys.remove("doc_type")
    # Without a condition that is gone the filter would silently cover more records (#3354).
    if missing := _missing_conditions(params, resolved, keys):
        raise MissingConditionsError(kind, missing)
    fields = []
    for prefix, available in _field_blocks(state, facility, user, kind=kind):
        for field in available:
            name = prefix + field.slug
            conditions = {
                key[len(name) :]: value for key, value in state.items() if key == name or key.startswith(name + ".")
            }
            if conditions:
                fields.append(
                    {"prefix": prefix, "id": str(field.pk), "type": field.field_type, "conditions": conditions}
                )
    return {
        "version": 1,
        "params": {key: value for key, value in state.items() if not key.startswith(("f.", "e.f."))},
        "fields": sorted(fields, key=lambda field: (field["prefix"], field["id"])),
    }


def restore_definition(definition, kind, facility, user, *, today=None):
    """Return only readable conditions, and separately whether ALL survived."""
    return check_definition(definition, kind, facility, user, today=today)[:2]


def check_definition(definition, kind, facility, user, *, today=None):
    """Like ``restore_definition``, and also the missing conditions (see ``MissingConditionsError``).

    These stay empty for a definition that is broken in any other way.
    """
    _check_access(facility, user, kind)
    if isinstance(definition, dict) and definition.get("version") == 2:
        if not isinstance(definition.get("filters"), dict) or definition["filters"].get("version") != 1:
            return {}, False, {}
        state, valid, missing = check_definition(definition["filters"], kind, facility, user, today=today)
        return state, valid and valid_view_definition(definition, kind, facility, user), missing
    if (
        not isinstance(definition, dict)
        or definition.get("version") != 1
        or set(definition) != {"version", "params", "fields"}
        or not isinstance(definition["params"], dict)
        or not isinstance(definition["fields"], list)
    ):
        return {}, False, {}
    params = definition["params"].copy()
    if any(
        not isinstance(key, str)
        or (
            not isinstance(value, str)
            and not (
                kind == "events"
                and key in ("doc_type.not", "created_by.not")
                and isinstance(value, list)
                and all(isinstance(item, str) for item in value)
            )
        )
        for key, value in params.items()
    ):
        return {}, False, {}
    if "q" in params or any(key.startswith(("f.", "e.f.")) for key in params):
        return {}, False, {}
    if kind in EXTENDED_LISTS:
        resolved = resolve_list_filter_state(kind, params, facility, user)
        fields = EXTENDED_LISTS[kind].saved_filters
        if definition["fields"] or set(params) - set(fields):
            return resolved, False, {}
        valid = resolved == params and not _has_reversed_period(resolved)
        return resolved, valid, _missing_conditions(params, resolved, fields)
    available = {
        prefix: {str(field.pk): field for field in fields}
        for prefix, fields in _field_blocks(params, facility, user, kind=kind)
    }
    broken = False
    missing = {}
    seen = set()
    for entry in definition["fields"]:
        if (
            not isinstance(entry, dict)
            or set(entry) != {"prefix", "id", "type", "conditions"}
            or not isinstance(entry["id"], str)
            or not isinstance(entry["prefix"], str)
            or not isinstance(entry["conditions"], dict)
        ):
            broken = True
            continue
        field = available.get(entry["prefix"], {}).get(entry["id"])
        identity = (entry["prefix"], entry["id"])
        if entry["prefix"] not in FIELD_PREFIXES or identity in seen or not entry["conditions"]:
            broken = True
            continue
        if field is None or field.field_type != entry["type"]:
            # Its name in the query is unknown now; the prefix is enough to call it a field.
            missing[entry["prefix"]] = set()
            continue
        seen.add(identity)
        for suffix, value in entry["conditions"].items():
            if suffix not in ("", ".min", ".max", ".from", ".to", ".not") or not (
                isinstance(value, str) or isinstance(value, list) and all(isinstance(item, str) for item in value)
            ):
                broken = True
                continue
            params[entry["prefix"] + field.slug + suffix] = value
    resolved = resolve_list_filter_state(kind, params, facility, user, today=today)
    resolved = _without_inactive_types(resolved, facility)
    valid = not broken and not missing and _relative_params(resolved) == _canonical_values(params)
    valid = valid and not _has_reversed_period(resolved)
    if broken:
        return resolved, False, {}
    keys = [*LIST_CONDITIONS[kind], *(key for key in params if key.startswith(FIELD_PREFIXES))]
    return resolved, valid, missing | _missing_conditions(params, resolved, keys)


def mutate_saved_filter(facility, user, kind, operation, *, pk=None, revision=None, name=None, definition=None):
    _check_access(facility, user, kind)
    default_action = operation in ("set_default", "unset_default")
    pin_action = operation in ("set_pin", "unset_pin")
    dashboard_pin_action = operation in DASHBOARD_PIN_ACTIONS
    if operation not in (
        "create",
        "overwrite",
        "rename",
        "copy",
        "delete",
        "set_default",
        "unset_default",
        "set_pin",
        "unset_pin",
        *DASHBOARD_PIN_ACTIONS,
    ) or (dashboard_pin_action and kind not in DASHBOARD_PINNABLE_KINDS):
        raise ValidationError(_("Ungültige Aktion."))
    if operation in ("create", "overwrite", "rename", "copy") and (
        not isinstance(name, str) or not name.strip() or len(name.strip()) > 120
    ):
        raise ValidationError(_("Geben Sie einen Namen mit höchstens 120 Zeichen ein."))
    with transaction.atomic():
        if default_action:
            # Serialize the first default too, without blocking concurrent FK references to the owner.
            get_user_model().objects.select_for_update(no_key=True).get(pk=user.pk)
        saved = None
        if operation != "create":
            saved = read_saved_filter(facility, user, kind, pk)
            saved = personal_filters(facility, user, kind).select_for_update().filter(pk=saved.pk).first()
            if saved is None:
                raise Http404
            if saved.revision != revision:
                raise SavedFilterConflictError
        if default_action:
            if not saved.is_view or (
                operation == "set_default" and not restore_saved_definition(saved, kind, facility, user)[1]
            ):
                raise ValidationError(_("Diese Ansicht muss angepasst werden."))
            is_default = operation == "set_default"
            if saved.is_default == is_default:
                return saved
            if operation == "set_default":
                personal_filters(facility, user, kind).filter(is_default=True).exclude(pk=saved.pk).update(
                    is_default=False, revision=F("revision") + 1
                )
            saved.is_default = is_default
            saved.revision += 1
            saved.save(update_fields=["is_default", "revision", "updated_at"])
            return saved
        if pin_action:
            if kind != "knowledge" or saved.is_view:
                raise ValidationError(_("Ungültige Aktion."))
            is_pinned = operation == "set_pin"
            if is_pinned:
                state, valid = restore_saved_definition(saved, kind, facility, user)
                if not valid or not state:
                    raise ValidationError(_("Nur gültige Filter mit Bedingungen können angeheftet werden."))
            if saved.is_pinned != is_pinned:
                saved.is_pinned = is_pinned
                saved.revision += 1
                saved.save(update_fields=["is_pinned", "revision", "updated_at"])
            return saved
        if dashboard_pin_action:
            is_pinned = operation == "pin_dashboard"
            if is_pinned and not restore_saved_definition(saved, kind, facility, user)[1]:
                raise ValidationError(
                    _("Diese Ansicht muss angepasst werden.")
                    if saved.is_view
                    else _("Dieser Filter muss angepasst werden.")
                )
            if saved.is_dashboard_pinned != is_pinned:
                saved.is_dashboard_pinned = is_pinned
                saved.revision += 1
                saved.save(update_fields=["is_dashboard_pinned", "revision", "updated_at"])
            return saved
        if operation == "copy":
            definition = decode_definition(saved)
        is_view = isinstance(definition, dict) and definition.get("version") == 2
        if operation in ("overwrite", "copy") and saved.is_view != is_view:
            raise ValidationError(_("Filter und Ansichten müssen getrennt gespeichert werden."))
        if operation in ("create", "overwrite", "copy"):
            _state, valid, missing = check_definition(definition, kind, facility, user)
            if not valid:
                raise _refusal(kind, missing)
        if operation == "delete":
            saved.delete()
            return saved
        if operation in ("create", "copy"):
            saved = SavedListFilter(facility=facility, owner=user, list_kind=kind, is_view=is_view)
        else:
            saved.revision += 1
        saved.name_encrypted = encrypt_field(name.strip())
        if operation in ("create", "overwrite", "copy"):
            saved.definition_encrypted = encrypt_field(json.dumps(definition, ensure_ascii=False, sort_keys=True))
        saved.save()
        return saved


def list_url(kind, filters=None, *, saved=None, revision=None, carry=None):
    from core.services.list_columns import LIST_ROUTES

    url = reverse("core:" + LIST_ROUTES[kind])
    params = period_url_params(filters or {})
    if saved:
        params.update(saved=str(saved), saved_revision=str(revision))
    if not params:
        params["no_default"] = "1"
    params.update(carry or {})
    return url + ("?" + urlencode(params, doseq=True) if params else "")


def saved_filter_guard(request, kind, *, load_default=False, names_missing=False):
    """Call before any list query; stale saved queries must never broaden.

    *names_missing* is for the save form alone: it refuses missing conditions itself, by name,
    and keeps what was entered (see ``lost_saved_conditions``).
    """
    identifier = request.GET.get("saved") or request.GET.get("adjust_saved")
    if not identifier:
        if load_default and not request.GET:
            request.personal_saved_filters = list(personal_filters(list_facility(request, kind), request.user, kind))
            saved = next((item for item in request.personal_saved_filters if item.is_default), None)
            if saved:
                destination = reverse("core:saved_filter_load", kwargs={"list_kind": kind, "pk": saved.pk})
                if request.headers.get("HX-Request") == "true":
                    return HttpResponse(headers={"HX-Redirect": destination, "Cache-Control": "private, no-store"})
                return HttpResponseRedirect(destination)
        return None
    saved = read_saved_filter(list_facility(request, kind), request.user, kind, identifier)
    changed = saved.is_view and request.GET.get("saved_revision", str(saved.revision)) != str(saved.revision)
    invalid = False
    if request.GET.get("saved"):
        _state, valid, missing = check_saved_definition(saved, kind, list_facility(request, kind), request.user)
        invalid = not valid and not (names_missing and missing)
    stale_draft = False
    if saved.is_view and not changed and not invalid:
        try:
            _view_draft(request, kind, saved)
        except ValidationError:
            stale_draft = True
    if changed or invalid or stale_draft:
        if hasattr(request, "_messages"):
            if changed:
                messages.warning(request, _("Diese Ansicht wurde inzwischen geändert. Laden Sie den aktuellen Stand."))
            elif stale_draft:
                messages.warning(
                    request,
                    _("Der Spaltenentwurf ist nicht mehr verfügbar. Laden Sie die gespeicherte Ansicht erneut."),
                )
        destination = with_query(
            reverse("core:saved_filter_detail", kwargs={"list_kind": kind, "pk": saved.pk}),
            carried_params(request, kind),
        )
        if request.headers.get("HX-Request") == "true":
            return HttpResponse(headers={"HX-Redirect": destination, "Cache-Control": "private, no-store"})
        return HttpResponseRedirect(destination)
    return None


def saved_filter_context(request, kind, filters, *, configuration=None):
    facility, user = list_facility(request, kind), request.user
    selected = None
    selection_key = "adjust_saved" if request.GET.get("adjust_saved") else "saved"
    if request.GET.get(selection_key):
        selected = read_saved_filter(facility, user, kind, request.GET[selection_key])
    state = {key: value for key, value in filters.items() if key != "q"}
    state["sort"] = request.GET.get("sort", "")
    try:
        if selected and selected.is_view:
            from core.services.list_columns import column_configuration

            config = configuration or column_configuration(request, kind, editor=True)
            current = make_view_definition(
                kind,
                state,
                facility,
                user,
                config["column_keys"],
                linked_columns=config["linked_columns"],
                layout=config["layout"],
            )
        elif selected:
            current = make_definition(kind, state, facility, user)
        stored = decode_definition(selected) if selected else None
        if (
            kind in RECORD_LINK_LISTS
            and selected
            and selected.is_view
            and isinstance(stored, dict)
            and "layout" not in stored
            and IDENTIFIER_COLUMN not in (stored.get("columns") or [])
            and current.get("columns", [None])[0:1] == [IDENTIFIER_COLUMN]
        ):
            current["columns"] = current["columns"][1:]
        dirty = bool(selected and stored != current)
    except ValidationError:
        dirty = True
    dirty = dirty or bool(selected and filters.get("q"))
    carry = carried_params(request, kind)
    params = preserve_saved_selection(request, period_url_params(filters))
    if request.GET.get("sort"):
        params["sort"] = request.GET["sort"]
    params.update(carry)
    query = urlencode(params, doseq=True)
    create_url = reverse("core:saved_filter_create", kwargs={"list_kind": kind}) + ("?" + query if query else "")
    revision = request.GET.get("saved_revision", str(selected.revision) if selected else "")
    personal = getattr(request, "personal_saved_filters", None)
    if personal is None:
        personal = personal_filters(facility, user, kind)
    choices = [
        {
            "id": item.pk,
            "name": saved_filter_name(item),
            "is_view": item.is_view,
            "is_default": item.is_default,
            "is_pinned": item.is_pinned,
        }
        for item in personal
    ]
    ui = {
        "kind": kind,
        "view_create_url": create_url + ("&" if "?" in create_url else "?") + "definition_kind=view",
        "choices": choices,
        "pins": [item for item in choices if item["is_pinned"]] if kind == "knowledge" else [],
        "selected": selected,
        "name": saved_filter_name(selected) if selected else "",
        "dirty": dirty,
        "revision": revision,
        "create_url": create_url,
        "selection_key": selection_key,
        "manage_url": reverse("core:saved_filter_manage", kwargs={"list_kind": kind}) + ("?" + query if query else ""),
        "reset_url": list_url(kind, {"no_default": "1"}, carry=carry),
        "load_query": with_query("", carry),
    }
    if kind in EXTENDED_LISTS and configuration is not None:
        by_id = {str(item.pk): item for item in personal if not item.is_view}
        ui["pins"] = [
            {
                "id": item.pk,
                "name": saved_filter_name(item),
                "url": with_query(reverse("core:saved_filter_load", kwargs={"list_kind": kind, "pk": item.pk}), carry),
            }
            for identifier in configuration["layout"]["pinned_filters"]
            if (item := by_id.get(identifier)) is not None and restore_saved_definition(item, kind, facility, user)[1]
        ]
    if selected:
        ui["edit_url"] = (
            reverse("core:saved_filter_edit", kwargs={"list_kind": kind, "pk": selected.pk})
            + "?"
            + urlencode({**params, "saved_revision": revision}, doseq=True)
        )
    return {"saved_filter_ui": ui}


def preserve_saved_selection(request, params):
    """Use for pagination and chip URLs; GET controls include the same pair."""
    result = dict(params)
    if (
        request.GET.get("no_default") == "1"
        or not result
        and not (request.GET.get("saved") or request.GET.get("adjust_saved"))
    ):
        result["no_default"] = "1"
    selection_key = "adjust_saved" if request.GET.get("adjust_saved") else "saved"
    if request.GET.get(selection_key):
        result[selection_key] = request.GET[selection_key]
        if "saved_revision" in request.GET:
            result["saved_revision"] = request.GET["saved_revision"]
    return result


def preserve_saved_filter_chips(request, chips, *, url_key="remove_url"):
    """Keep the selected definition in URLs without altering audited filter state."""
    for chip in chips:
        url = urlsplit(chip[url_key])
        params = preserve_saved_selection(request, parse_qs(url.query, keep_blank_values=True))
        chip[url_key] = urlunsplit(url._replace(query=urlencode(params, doseq=True)))
    return chips


def saved_filter_preview(kind, state, facility, user):
    if kind in EXTENDED_LISTS:
        return [
            {"label": f"{item.label} · {item.value_label(state[key], facility, user)}"}
            for key, item in EXTENDED_LISTS[kind].saved_filters.items()
            if key in state
        ]
    if kind == "knowledge":
        from core.services.knowledge import editorial_filter_chips, editorial_filter_state, editorial_scope_fields

        filters, categories, document_type, scopes = editorial_filter_state(facility, state, user)
        return editorial_filter_chips(filters, categories, document_type, editorial_scope_fields(scopes))
    if kind == "field_templates":
        chips = []
        if state.get("field_type"):
            chips.append(
                {"label": _("Typ: %(type)s") % {"type": dict(FieldTemplate.FieldType.choices)[state["field_type"]]}}
            )
        if state.get("is_active"):
            chips.append({"label": _("Aktiv") if state["is_active"] == "true" else _("Inaktiv")})
        return chips
    if kind == "events":
        from core.services.events.list_filters import event_list_active_filters, event_list_options

        options = {key: list(value) for key, value in event_list_options(facility, user, state).items()}
        fields = next(iter(_field_blocks(state, facility, user)))[1]
        chips = event_list_active_filters(
            _relative_params(state), options, base_url=reverse("core:event_list"), fields=fields
        )
        return [{**chip, "label": chip["text"]} for chip in chips]
    from core.models import DocumentType
    from core.services.entity_list_filters import entity_list_active_filters, resolve_entity_list_filters

    entity = DocumentType.EntityType.CLIENT if kind == "clients" else DocumentType.EntityType.CASE
    return entity_list_active_filters(resolve_entity_list_filters(state, facility, user, entity))


def _view_field_schema(keys, catalogue, facility):
    """Record stable identity, type and assignments, never labels or values."""
    from core.models import DocumentTypeField

    fields = {column["field"].pk for key in keys if (column := catalogue.get(key)) and column["kind"] == "field"}
    assignments = {}
    for field_id, document_id, entity in DocumentTypeField.objects.filter(
        field_template_id__in=fields,
        document_type__facility=facility,
    ).values_list("field_template_id", "document_type_id", "document_type__entity_type"):
        assignments.setdefault((field_id, entity), []).append(str(document_id))
    result = {}
    for key in keys:
        column = catalogue.get(key)
        if column is None:
            raise ValidationError(_("Eine gewählte Angabe ist nicht verfügbar."))
        if column["kind"] != "field":
            continue
        field = column["field"]
        assigned = assignments.get((field.pk, column["entity"]), [])
        if column["type_id"]:
            assigned = [identifier for identifier in assigned if identifier == str(column["type_id"])]
        result[key] = {
            "type": field.field_type,
            "encrypted": field.is_encrypted,
            "assignments": sorted(assigned),
        }
    return result


def make_view_definition(kind, params, facility, user, columns, *, linked_columns=None, layout=None):
    from core.services.list_columns import column_catalogue, editorial_linked_columns
    from core.services.list_ordering import catalogue_ordering

    filters = make_definition(kind, params, facility, user)
    _restored, valid, missing = check_definition(filters, kind, facility, user)
    if not valid:
        raise _refusal(kind, missing)
    if (
        not isinstance(columns, list)
        or len(columns) > 100
        or any(not isinstance(key, str) or len(key) > 300 for key in columns)
        or len(columns) != len(set(columns))
    ):
        raise ValidationError(_("Wählen Sie höchstens 100 unterschiedliche Spalten."))
    catalogue = column_catalogue(facility, user, kind, include_hidden_budget=True)
    sort = catalogue_ordering(catalogue, params.get("sort", ""), strict=True)
    schema = _view_field_schema([*columns, *([sort.lstrip("-")] if sort else [])], catalogue, facility)
    definition = {"version": 2, "filters": filters, "columns": columns, "sort": sort, "schema": schema}
    if kind == "knowledge" and linked_columns is not None:
        if not isinstance(linked_columns, list) or any(not isinstance(key, str) for key in linked_columns):
            raise ValidationError(_("Ungültige Spaltenauswahl."))
        selection = editorial_linked_columns(columns, linked_columns)
        # Omit the default so existing snapshots keep their original identity.
        if selection != editorial_linked_columns(columns):
            definition["linked_columns"] = selection
    if layout is not None and kind in EXTENDED_LISTS:
        definition["layout"] = table_layout(kind, layout)
        definition["layout"]["pinned_filters"] = []
    elif kind in RECORD_LINK_LISTS and layout is not None:
        normalized = record_link_layout(layout)
        if normalized != record_link_layout():
            definition["layout"] = normalized
    return definition


def valid_view_definition(definition, kind, facility, user):
    keys = {"version", "filters", "columns", "sort", "schema"}
    if "layout" in definition and kind in EXTENDED_LISTS:
        if definition["layout"] != table_layout(kind, definition["layout"]) or definition["layout"]["pinned_filters"]:
            return False
        keys.add("layout")
    if "linked_columns" in definition and kind == "knowledge":
        keys.add("linked_columns")
    if kind in RECORD_LINK_LISTS and "layout" in definition:
        if definition["layout"] != record_link_layout(definition["layout"]):
            return False
        keys.add("layout")
    if set(definition) != keys:
        return False
    try:
        candidate = make_view_definition(
            kind,
            {"sort": definition["sort"]},
            facility,
            user,
            definition["columns"],
            linked_columns=definition.get("linked_columns"),
            layout=definition.get("layout"),
        )
    except (ValidationError, TypeError, AttributeError):
        return False
    return (
        set(candidate) == set(definition)
        and candidate["schema"] == definition["schema"]
        and candidate.get("linked_columns") == definition.get("linked_columns")
        and candidate.get("layout") == definition.get("layout")
    )


def view_column_configuration(request, kind):
    """An active view overlays the personal fallback without writing it."""
    identifier = request.GET.get("saved") or request.GET.get("adjust_saved")
    if not identifier:
        return None
    saved = read_saved_filter(list_facility(request, kind), request.user, kind, identifier)
    if not saved.is_view:
        return None
    definition = decode_definition(saved)
    valid = restore_saved_definition(saved, kind, list_facility(request, kind), request.user)[1]
    if not valid and not request.GET.get("adjust_saved"):
        return None
    draft = _view_draft(request, kind, saved)
    if draft is not None:
        return draft
    columns = (
        definition["columns"]
        if valid
        else repair_view_columns(definition, kind, list_facility(request, kind), request.user)
    )
    result = {
        "columns": columns,
        "linked_columns": definition.get("linked_columns") if isinstance(definition, dict) else None,
    }
    if kind in EXTENDED_LISTS:
        stored_layout = definition.get("layout") if isinstance(definition, dict) else None
        result["layout"] = table_layout(kind, stored_layout)
    elif kind in RECORD_LINK_LISTS:
        stored_layout = definition.get("layout") if isinstance(definition, dict) else None
        result["layout"] = record_link_layout(stored_layout) if stored_layout is not None else None
    return result


def repair_view_columns(definition, kind, facility, user):
    from core.services.list_columns import column_catalogue

    catalogue = column_catalogue(facility, user, kind, include_hidden_budget=True)
    if not isinstance(definition, dict) or not isinstance(definition.get("columns"), list):
        return []
    schema = definition.get("schema")
    schema = schema if isinstance(schema, dict) else {}
    result = []
    for key in definition["columns"]:
        if not isinstance(key, str) or key not in catalogue:
            continue
        current = _view_field_schema([key], catalogue, facility)
        if current and current.get(key) != schema.get(key):
            continue
        result.append(key)
    return result[:100]


def _lost_column_names(columns, kept, kind, facility, user):
    """Names of the *columns* that are not *kept*.

    A name comes from the current catalogue alone: a column that the person cannot choose any
    more, because it is gone or hidden from the role, is only called a column (#3354).
    """
    from core.services.list_columns import column_catalogue

    catalogue = column_catalogue(facility, user, kind)
    names = [
        _("Spalte „%(column)s“") % {"column": catalogue[key]["label"]}
        if isinstance(key, str) and key in catalogue
        else _("Spalte")
        for key in columns
        if key not in kept
    ]
    return list(dict.fromkeys(names))


def lost_view_parts(saved, kind, facility, user):
    """Names of the columns that repairing the view leaves out."""
    definition = decode_definition(saved)
    if not saved.is_view or not isinstance(definition, dict) or not isinstance(definition.get("columns"), list):
        return []
    kept = repair_view_columns(definition, kind, facility, user)
    return _lost_column_names(definition["columns"], kept, kind, facility, user)


def lost_columns(request, kind, definition):
    """Names of the columns of the view *definition* that saving the same request again leaves out."""
    from core.services.list_columns import column_catalogue, column_configuration

    facility, user = list_facility(request, kind), request.user
    kept = column_catalogue(facility, user, kind, include_hidden_budget=True)
    # A draft that became unusable is refused with a message of its own.
    with suppress(ValidationError):
        kept = [key for key in column_configuration(request, kind, editor=True)["column_keys"] if key in kept]
    return _lost_column_names(definition["columns"], kept, kind, facility, user)


def lost_saved_view_parts(request, kind):
    """``lost_view_parts`` of the loaded view; columns chosen since then have replaced its own."""
    facility, user = list_facility(request, kind), request.user
    saved = read_saved_filter(facility, user, kind, request.GET["saved"])
    # A draft that became unusable is refused with a message of its own.
    with suppress(ValidationError):
        if _view_draft(request, kind, saved) is not None:
            return []
    return lost_view_parts(saved, kind, facility, user)


def repair_view_sort(definition, kind, facility, user):
    from core.services.list_columns import column_catalogue
    from core.services.list_ordering import resolve_ordering

    if not isinstance(definition, dict) or not isinstance(definition.get("sort"), str):
        return ""
    sort = resolve_ordering(facility, user, kind, definition["sort"])
    if not sort:
        return ""
    current = _view_field_schema([sort.lstrip("-")], column_catalogue(facility, user, kind), facility)
    schema = definition.get("schema")
    if current and (not isinstance(schema, dict) or current.get(sort.lstrip("-")) != schema.get(sort.lstrip("-"))):
        return ""
    return sort


def _schema_fingerprint(definition):
    return hashlib.sha256(json.dumps(definition["schema"], sort_keys=True).encode()).hexdigest()


def _view_draft(request, kind, saved):
    draft = getattr(request, "session", {}).get("list_view_columns", {}).get(kind, {})
    identity = [str(saved.facility_id), str(saved.pk), str(saved.revision)]
    if draft.get("identity") != identity:
        return None
    definition = make_view_definition(kind, {}, list_facility(request, kind), request.user, draft.get("columns"))
    if draft.get("schema") != _schema_fingerprint(definition):
        raise ValidationError(_("Der Spaltenentwurf muss neu geladen werden."))
    if kind in EXTENDED_LISTS and "layout" in draft and draft["layout"] != table_layout(kind, draft["layout"]):
        raise ValidationError(_("Der Spaltenentwurf muss neu geladen werden."))
    if kind in RECORD_LINK_LISTS and "layout" in draft and draft["layout"] != record_link_layout(draft["layout"]):
        raise ValidationError(_("Der Spaltenentwurf muss neu geladen werden."))
    return draft


def set_view_columns(request, kind, columns, revision, *, linked_columns=None, layout=None):
    from core.services.list_columns import hidden_budget_columns, preserve_hidden_budget_columns

    saved = read_saved_filter(
        list_facility(request, kind), request.user, kind, request.GET.get("saved") or request.GET.get("adjust_saved")
    )
    if not saved.is_view or saved.revision != revision:
        raise SavedFilterConflictError
    if hidden := hidden_budget_columns(kind, request.user):
        previous = view_column_configuration(request, kind) or {}
        columns = preserve_hidden_budget_columns(columns, previous.get("columns", []), hidden)
    definition = make_view_definition(
        kind, {}, list_facility(request, kind), request.user, columns, linked_columns=linked_columns, layout=layout
    )
    drafts = request.session.get("list_view_columns", {})
    drafts[kind] = {
        "identity": [str(saved.facility_id), str(saved.pk), str(saved.revision)],
        "columns": columns,
        "schema": _schema_fingerprint(definition),
    }
    if "linked_columns" in definition:
        drafts[kind]["linked_columns"] = definition["linked_columns"]
    if "layout" in definition:
        drafts[kind]["layout"] = definition["layout"]
    request.session["list_view_columns"] = drafts
    return saved
