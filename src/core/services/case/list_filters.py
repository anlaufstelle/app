"""Case-list structured filters; field eligibility stays in the shared service."""

import json
from urllib.parse import urlencode
from uuid import UUID

from django.db.models import Exists, OuterRef
from django.urls import reverse
from django.utils.translation import gettext as _

from core.models import AuditLog, Case, DocumentType, Event
from core.services.audit import hmac_hash_value, log_audit_event
from core.services.compliance import allowed_sensitivities_for_user
from core.services.events.feed import get_time_range
from core.services.events.list_filters import _date_value
from core.services.field_filters import (
    apply_field_filters,
    field_filter_chips,
    field_filter_controls,
    filterable_fields,
    resolve_field_filters,
)
from core.services.workitem_visibility import readable_person_filter


def _visible_types(facility, user, entity_type):
    return list(
        DocumentType.objects.for_facility(facility).filter(
            entity_type=entity_type, is_active=True, sensitivity__in=allowed_sensitivities_for_user(user)
        )
    )


def _selected_type(params, key, types):
    try:
        identifier = UUID(params.get(key, ""))
    except (ValueError, TypeError, AttributeError):
        return None
    return next((document_type for document_type in types if document_type.pk == identifier), None)


def _field_block(params, types, user, *, type_key="doc_type", prefix="f."):
    selected = _selected_type(params, type_key, types)
    displayed = selected or (types[0] if len(types) == 1 else None)
    fields = filterable_fields(displayed, user) if displayed else []
    filters = resolve_field_filters(params, selected, user, prefix=prefix, fields=fields) if selected else {}
    # The sole case type is submitted by a hidden control only to qualify field conditions.
    if (
        type_key == "doc_type"
        and len(types) == 1
        and selected
        and not filters
        and params.get(prefix + "doc_type_origin") == str(selected.pk)
    ):
        selected = None
    if selected:
        filters[type_key] = str(selected.pk)
    return {
        "document_types": types,
        "document_type": displayed,
        "selected_type": selected,
        "fields": fields,
        "filters": filters,
        "field_controls": field_filter_controls(fields, filters, prefix=prefix),
        "type_key": type_key,
        "type_marker_name": prefix + "doc_type_origin",
        "type_marker_value": str(displayed.pk) if displayed else "",
    }


def resolve_case_list_filters(params, facility, user):
    own = _field_block(params, _visible_types(facility, user, DocumentType.EntityType.CASE), user)
    event = _field_block(
        params,
        _visible_types(facility, user, DocumentType.EntityType.EVENT),
        user,
        type_key="e.doc_type",
        prefix="e.f.",
    )
    if event["selected_type"]:
        start, end = _date_value(params.get("e.date_from")), _date_value(params.get("e.date_to"))
        if not (start and end and start > end):
            if start:
                event["filters"]["e.date_from"] = start.isoformat()
            if end:
                event["filters"]["e.date_to"] = end.isoformat()
    filters = {**own["filters"], **event["filters"]}
    query = params.get("q", "").strip()
    if query:
        filters["q"] = query
    if params.get("status"):
        filters["status"] = params["status"]
    return {
        "own": own,
        "event": event,
        "filters": filters,
        "event_date_from": filters.get("e.date_from", ""),
        "event_date_to": filters.get("e.date_to", ""),
    }


def apply_case_list_filters(queryset, facility, user, context):
    filters = context["filters"]
    own, event = context["own"], context["event"]
    if own["selected_type"]:
        queryset = queryset.filter(
            document_type_id=own["selected_type"].pk,
            document_type__is_active=True,
            document_type__facility=facility,
            document_type__entity_type=DocumentType.EntityType.CASE,
            document_type__sensitivity__in=allowed_sensitivities_for_user(user),
        )
        queryset = apply_field_filters(queryset, own["selected_type"], user, filters)
    if event["selected_type"]:
        matching = (
            Event.objects.for_facility(facility)
            .visible_to(user)
            .filter(
                readable_person_filter(),
                case_id=OuterRef("pk"),
                is_deleted=False,
                document_type_id=event["selected_type"].pk,
                document_type__is_active=True,
            )
        )
        matching = apply_field_filters(matching, event["selected_type"], user, filters, prefix="e.f.")
        if filters.get("e.date_from"):
            matching = matching.filter(occurred_at__gte=get_time_range(_date_value(filters["e.date_from"]))[0])
        if filters.get("e.date_to"):
            matching = matching.filter(occurred_at__lte=get_time_range(_date_value(filters["e.date_to"]))[1])
        queryset = queryset.filter(Exists(matching))
    return queryset


def _url(filters):
    query = urlencode(filters, doseq=True)
    return reverse("core:case_list") + ("?" + query if query else "")


def case_list_active_filters(context):
    filters = context["filters"]
    chips = []
    for key, label in [("q", _("Suche")), ("status", _("Status"))]:
        if filters.get(key):
            value = dict(Case.Status.choices).get(filters[key], filters[key]) if key == "status" else filters[key]
            chips.append(
                {
                    "key": key,
                    "label": f"{label}: {value}",
                    "remove_url": _url({name: value for name, value in filters.items() if name != key}),
                }
            )
    for block_key, type_key, prefix, title in [
        ("own", "doc_type", "f.", _("Typ")),
        ("event", "e.doc_type", "e.f.", _("Kontakt-Eintrag")),
    ]:
        block = context[block_key]
        if not block["selected_type"]:
            continue
        type_removed = {
            key: value
            for key, value in filters.items()
            if key != type_key
            and not key.startswith(prefix)
            and not (block_key == "event" and key in {"e.date_from", "e.date_to"})
        }
        chips.append(
            {"key": type_key, "label": f"{title}: {block['selected_type'].name}", "remove_url": _url(type_removed)}
        )
        for chip in field_filter_chips(block["fields"], filters, prefix=prefix):
            remaining = {key: value for key, value in filters.items() if key not in chip["keys"]}
            chips.append({"key": chip["keys"][0], "label": chip["label"], "remove_url": _url(remaining)})
    for key, label in [("e.date_from", _("Kontakt ab")), ("e.date_to", _("Kontakt bis"))]:
        if filters.get(key):
            chips.append(
                {
                    "key": key,
                    "label": f"{label}: {filters[key]}",
                    "remove_url": _url({name: value for name, value in filters.items() if name != key}),
                }
            )
    return chips


def audit_case_list_filters(request, context, total):
    filters = context["filters"]
    own_chips = field_filter_chips(context["own"]["fields"], filters)
    if not own_chips and not context["event"]["selected_type"]:
        return
    fingerprint = hmac_hash_value(
        json.dumps([str(request.current_facility.pk), request.user.pk, request.user.role, filters], sort_keys=True)
    )
    if request.session.get("case_field_filter_audit") == fingerprint:
        return
    detail = {
        "list": "cases",
        "count": total,
        "field_slugs": sorted({key[2:].split(".")[0] for key in filters if key.startswith("f.")}),
    }
    if context["own"]["selected_type"]:
        detail["document_type"] = context["own"]["selected_type"].name
    if context["event"]["selected_type"]:
        detail["event_document_type"] = context["event"]["selected_type"].name
        detail["event_field_slugs"] = sorted({key[4:].split(".")[0] for key in filters if key.startswith("e.f.")})
    log_audit_event(request, AuditLog.Action.LIST_FIELD_FILTER, detail=detail)
    request.session["case_field_filter_audit"] = fingerprint
