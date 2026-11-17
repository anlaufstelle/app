"""Personal saved filters: encrypted storage and complete, current revalidation."""

import json
from contextlib import suppress
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.utils.translation import gettext as _

from core.models import Case, Client, DocumentType, SavedListFilter
from core.services.events.list_filters import PERIOD_PRESETS
from core.services.field_filters import filterable_fields
from core.services.file_vault.encryption import encrypt_field, safe_decrypt


class SavedFilterConflictError(Exception):
    """The definition changed since the form was opened."""


def _check_access(facility, user, kind):
    if kind not in SavedListFilter.ListKind.values:
        raise Http404
    if not facility or user.facility_id != facility.pk:
        raise Http404
    if not user.is_assistant_or_above or (kind == "cases" and not user.is_staff_or_above):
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


def resolve_list_filter_state(kind, params, facility, user, *, today=None):
    _check_access(facility, user, kind)
    if kind == "events":
        from core.services.events.list_filters import resolve_event_list_filters

        return resolve_event_list_filters(params, facility, user, today=today)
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


def _canonical_values(state):
    return {key: sorted(value) if isinstance(value, list) else value for key, value in state.items()}


def _relative_params(state):
    result = _canonical_values(state)
    if result.get("range") in PERIOD_PRESETS:
        result.pop("date_from", None)
        result.pop("date_to", None)
    return result


def _field_blocks(params, facility, user):
    for prefix, type_key in [("f.", "doc_type"), ("e.f.", "e.doc_type")]:
        identifier = params.get(type_key)
        document_type = None
        if identifier:
            with suppress(ValidationError, ValueError):
                document_type = DocumentType.objects.for_facility(facility).filter(pk=identifier).first()
        yield prefix, filterable_fields(document_type, user)


def make_definition(kind, params, facility, user):
    if params.get("q", "").strip():
        raise ValidationError(_("Entfernen Sie die Freitextsuche, bevor Sie den Filter speichern."))
    state = _relative_params(resolve_list_filter_state(kind, params, facility, user))
    if any(params.get(key) and key not in state for key in ("stage", "age", "status")):
        raise ValidationError(_("Dieser Filter muss angepasst werden."))
    fields = []
    for prefix, available in _field_blocks(state, facility, user):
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
    _check_access(facility, user, kind)
    if (
        not isinstance(definition, dict)
        or definition.get("version") != 1
        or set(definition) != {"version", "params", "fields"}
        or not isinstance(definition["params"], dict)
        or not isinstance(definition["fields"], list)
    ):
        return {}, False
    params = definition["params"].copy()
    if any(not isinstance(key, str) or not isinstance(value, str) for key, value in params.items()):
        return {}, False
    if "q" in params or any(key.startswith(("f.", "e.f.")) for key in params):
        return {}, False
    available = {
        prefix: {str(field.pk): field for field in fields} for prefix, fields in _field_blocks(params, facility, user)
    }
    valid = True
    seen = set()
    for entry in definition["fields"]:
        if (
            not isinstance(entry, dict)
            or set(entry) != {"prefix", "id", "type", "conditions"}
            or not isinstance(entry["id"], str)
            or not isinstance(entry["prefix"], str)
            or not isinstance(entry["conditions"], dict)
        ):
            valid = False
            continue
        field = available.get(entry["prefix"], {}).get(entry["id"])
        identity = (entry["prefix"], entry["id"])
        if field is None or identity in seen or field.field_type != entry["type"] or not entry["conditions"]:
            valid = False
            continue
        seen.add(identity)
        for suffix, value in entry["conditions"].items():
            if suffix not in ("", ".min", ".max", ".from", ".to") or not (
                isinstance(value, str) or isinstance(value, list) and all(isinstance(item, str) for item in value)
            ):
                valid = False
                continue
            params[entry["prefix"] + field.slug + suffix] = value
    resolved = resolve_list_filter_state(kind, params, facility, user, today=today)
    for key, prefix in [("doc_type", "f."), ("e.doc_type", "e.")]:
        if (
            resolved.get(key)
            and not DocumentType.objects.for_facility(facility).filter(pk=resolved[key], is_active=True).exists()
        ):
            resolved = {name: value for name, value in resolved.items() if name != key and not name.startswith(prefix)}
    valid = valid and _relative_params(resolved) == _canonical_values(params)
    return resolved, valid


def mutate_saved_filter(facility, user, kind, operation, *, pk=None, revision=None, name=None, definition=None):
    _check_access(facility, user, kind)
    if operation not in ("create", "overwrite", "rename", "copy", "delete"):
        raise ValidationError(_("Ungültige Aktion."))
    if operation != "delete" and (not isinstance(name, str) or not name.strip() or len(name.strip()) > 120):
        raise ValidationError(_("Geben Sie einen Namen mit höchstens 120 Zeichen ein."))
    with transaction.atomic():
        saved = None
        if operation != "create":
            saved = read_saved_filter(facility, user, kind, pk)
            saved = personal_filters(facility, user, kind).select_for_update().filter(pk=saved.pk).first()
            if saved is None:
                raise Http404
            if saved.revision != revision:
                raise SavedFilterConflictError
        if operation == "copy":
            definition = decode_definition(saved)
        if operation in ("create", "overwrite", "copy") and not restore_definition(definition, kind, facility, user)[1]:
            raise ValidationError(_("Dieser Filter muss angepasst werden."))
        if operation == "delete":
            saved.delete()
            return saved
        if operation in ("create", "copy"):
            saved = SavedListFilter(facility=facility, owner=user, list_kind=kind)
        else:
            saved.revision += 1
        saved.name_encrypted = encrypt_field(name.strip())
        if operation in ("create", "overwrite", "copy"):
            saved.definition_encrypted = encrypt_field(json.dumps(definition, ensure_ascii=False, sort_keys=True))
        saved.save()
        return saved


def list_url(kind, filters=None, *, saved=None, revision=None):
    url = reverse("core:" + {"events": "event_list", "clients": "client_list", "cases": "case_list"}[kind])
    params = dict(filters or {})
    if saved:
        params.update(saved=str(saved), saved_revision=str(revision))
    return url + ("?" + urlencode(params, doseq=True) if params else "")


def saved_filter_guard(request, kind):
    """Call before any list query; stale saved queries must never broaden."""
    if not request.GET.get("saved"):
        return None
    saved = read_saved_filter(request.current_facility, request.user, kind, request.GET["saved"])
    if not restore_definition(decode_definition(saved), kind, request.current_facility, request.user)[1]:
        destination = reverse("core:saved_filter_detail", kwargs={"list_kind": kind, "pk": saved.pk})
        if request.headers.get("HX-Request") == "true":
            return HttpResponse(headers={"HX-Redirect": destination, "Cache-Control": "private, no-store"})
        return HttpResponseRedirect(destination)
    return None


def saved_filter_context(request, kind, filters):
    facility, user = request.current_facility, request.user
    selected = None
    selection_key = "adjust_saved" if request.GET.get("adjust_saved") else "saved"
    if request.GET.get(selection_key):
        selected = read_saved_filter(facility, user, kind, request.GET[selection_key])
    try:
        dirty = bool(
            selected
            and decode_definition(selected)
            != make_definition(kind, {key: value for key, value in filters.items() if key != "q"}, facility, user)
        )
    except ValidationError:
        dirty = True
    dirty = dirty or bool(selected and filters.get("q"))
    query = urlencode(filters, doseq=True)
    create_url = reverse("core:saved_filter_create", kwargs={"list_kind": kind}) + ("?" + query if query else "")
    revision = request.GET.get("saved_revision", str(selected.revision) if selected else "")
    ui = {
        "kind": kind,
        "choices": [
            {"id": item.pk, "name": saved_filter_name(item)} for item in personal_filters(facility, user, kind)
        ],
        "selected": selected,
        "name": saved_filter_name(selected) if selected else "",
        "dirty": dirty,
        "revision": revision,
        "create_url": create_url,
        "selection_key": selection_key,
        "manage_url": reverse("core:saved_filter_manage", kwargs={"list_kind": kind}) + ("?" + query if query else ""),
        "reset_url": list_url(kind),
    }
    if selected:
        ui["edit_url"] = (
            reverse("core:saved_filter_edit", kwargs={"list_kind": kind, "pk": selected.pk})
            + "?"
            + urlencode({**filters, "saved_revision": revision}, doseq=True)
        )
    return {"saved_filter_ui": ui}


def preserve_saved_selection(request, params):
    """Use for pagination and chip URLs; GET controls include the same pair."""
    result = dict(params)
    selection_key = "adjust_saved" if request.GET.get("adjust_saved") else "saved"
    if request.GET.get(selection_key):
        result[selection_key] = request.GET[selection_key]
        result["saved_revision"] = request.GET.get("saved_revision", "")
    return result


def preserve_saved_filter_chips(request, chips, *, url_key="remove_url"):
    """Keep the selected definition in URLs without altering audited filter state."""
    if request.GET.get("saved") or request.GET.get("adjust_saved"):
        for chip in chips:
            url = urlsplit(chip[url_key])
            params = preserve_saved_selection(request, parse_qs(url.query, keep_blank_values=True))
            chip[url_key] = urlunsplit(url._replace(query=urlencode(params, doseq=True)))
    return chips


def saved_filter_preview(kind, state, facility, user):
    if kind == "events":
        from core.services.events.list_filters import event_list_active_filters, event_list_options

        options = {key: list(value) for key, value in event_list_options(facility, user).items()}
        fields = next(iter(_field_blocks(state, facility, user)))[1]
        chips = event_list_active_filters(
            _relative_params(state), options, base_url=reverse("core:event_list"), fields=fields
        )
        return [{**chip, "label": chip["text"]} for chip in chips]
    from core.models import DocumentType
    from core.services.entity_list_filters import entity_list_active_filters, resolve_entity_list_filters

    entity = DocumentType.EntityType.CLIENT if kind == "clients" else DocumentType.EntityType.CASE
    return entity_list_active_filters(resolve_entity_list_filters(state, facility, user, entity))
