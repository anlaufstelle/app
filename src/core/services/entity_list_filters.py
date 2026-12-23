"""Structured filters shared by person and case lists."""

import json
from urllib.parse import urlencode
from uuid import UUID

from django.db.models import Exists, OuterRef
from django.urls import reverse
from django.utils.translation import gettext as _

from core.models import AuditLog, Case, Client, DocumentType, Event
from core.services.audit import hmac_hash_value, log_audit_event
from core.services.compliance import allowed_sensitivities_for_user
from core.services.events.feed import get_time_range
from core.services.field_filters import (
    apply_field_filters,
    field_filter_chips,
    field_filter_controls,
    filterable_fields,
    resolve_field_filters,
    without_chip,
)
from core.services.list_periods import is_reversed_period, reversed_period_reasons
from core.services.list_periods import period_date as _date_value
from core.services.system.bans import active_ban_client_ids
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
    # The sole entity type is submitted by a hidden control only to qualify field conditions.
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


def resolve_entity_list_filters(params, facility, user, entity_type):
    own = _field_block(params, _visible_types(facility, user, entity_type), user)
    event = _field_block(
        params,
        _visible_types(facility, user, DocumentType.EntityType.EVENT),
        user,
        type_key="e.doc_type",
        prefix="e.f.",
    )
    if event["selected_type"] or not params.get("e.doc_type"):
        if params.get("e.not") == "1":
            event["filters"]["e.not"] = "1"
        start, end = _date_value(params.get("e.date_from")), _date_value(params.get("e.date_to"))
        if start:
            event["filters"]["e.date_from"] = start.isoformat()
        if end:
            event["filters"]["e.date_to"] = end.isoformat()
    filters = {**own["filters"], **event["filters"]}
    query = params.get("q", "").strip()
    if query:
        filters["q"] = query
    if entity_type == DocumentType.EntityType.CLIENT:
        metadata = [
            ("stage", _("Kontaktstufe filtern"), Client.ContactStage.choices, _("Alle Stufen")),
            ("age", _("Altersgruppe filtern"), Client.AgeCluster.choices, _("Alle Altersgruppen")),
        ]
        has_ban_types = DocumentType.objects.for_facility(facility).filter(system_type="ban", is_active=True).exists()
        if has_ban_types and params.get("active_bans") == "1":
            filters["active_bans"] = "1"
        placeholder = _("Pseudonym oder Angaben suchen...")
    else:
        metadata = [("status", _("Status filtern"), Case.Status.choices, _("Alle Status"))]
        has_ban_types = False
        placeholder = _("Titel oder Angaben suchen...")
    for name, _label, _choices, _empty in metadata:
        if params.get(name):
            filters[name] = params[name]
    return {
        "entity_type": entity_type,
        "list_url": reverse(f"core:{entity_type}_list"),
        "filter_target": f"#{entity_type}-table",
        "spinner_id": f"{entity_type}-table-spinner",
        "q_placeholder": placeholder,
        "metadata_controls": [
            {"name": name, "label": label, "choices": choices, "empty_label": empty, "value": filters.get(name, "")}
            for name, label, choices, empty in metadata
        ],
        "can_filter_active_bans": has_ban_types,
        "own": own,
        "event": event,
        "filters": filters,
        "event_negative": filters.get("e.not") == "1",
        "event_date_from": filters.get("e.date_from", ""),
        "event_date_to": filters.get("e.date_to", ""),
    }


def entity_empty_list_reasons(context):
    """Why the list is empty although nothing was searched for, in the words of the activity list."""
    filters = context["filters"]
    # Own fields and the fields of a contact can both be reversed; the same sentence is said once.
    return list(dict.fromkeys(reversed_period_reasons(filters) + reversed_period_reasons(filters, "e.")))


def apply_entity_list_filters(queryset, facility, user, context):
    filters = context["filters"]
    own, event = context["own"], context["event"]
    if own["selected_type"]:
        queryset = queryset.filter(
            document_type_id=own["selected_type"].pk,
            document_type__is_active=True,
            document_type__facility=facility,
            document_type__entity_type=context["entity_type"],
            document_type__sensitivity__in=allowed_sensitivities_for_user(user),
        )
        queryset = apply_field_filters(queryset, own["selected_type"], user, filters)
    if event["filters"]:
        matching = (
            Event.objects.for_facility(facility)
            .visible_to(user)
            .filter(
                readable_person_filter(facility),
                is_deleted=False,
                **{f"{context['entity_type']}_id": OuterRef("pk")},
            )
        )
        if event["selected_type"]:
            matching = matching.filter(document_type_id=event["selected_type"].pk, document_type__is_active=True)
            matching = apply_field_filters(matching, event["selected_type"], user, filters, prefix="e.f.")
        if filters.get("e.date_from"):
            matching = matching.filter(occurred_at__gte=get_time_range(_date_value(filters["e.date_from"]))[0])
        if filters.get("e.date_to"):
            matching = matching.filter(occurred_at__lte=get_time_range(_date_value(filters["e.date_to"]))[1])
        exists = Exists(matching)
        queryset = queryset.filter(~exists if context["event_negative"] else exists)
        if is_reversed_period(filters, "e."):
            # "No contact in this period", or between reversed bounds, would hold for every record.
            queryset = queryset.none()
    if filters.get("active_bans"):
        context["active_ban_client_ids"] = active_ban_client_ids(facility, queryset.only("pk"))
        queryset = queryset.filter(pk__in=context["active_ban_client_ids"])
    return queryset


def _url(path, filters):
    query = urlencode(filters, doseq=True)
    return path + ("?" + query if query else "")


def entity_list_active_filters(context):
    filters = context["filters"]
    chips = []
    labels = {"q": _("Suche"), "status": _("Status"), "stage": _("Stufe"), "age": _("Alter")}
    choices = {control["name"]: dict(control["choices"]) for control in context["metadata_controls"]}
    for key, label in labels.items():
        if filters.get(key):
            value = choices.get(key, {}).get(filters[key], filters[key])
            chips.append(
                {
                    "key": key,
                    "label": f"{label}: {value}",
                    "remove_url": _url(
                        context["list_url"], {name: value for name, value in filters.items() if name != key}
                    ),
                }
            )
    if context["event_negative"]:
        chips.append(
            {
                "key": "e.not",
                "label": _("Ohne sichtbaren passenden Kontakt"),
                "remove_url": _url(
                    context["list_url"], {key: value for key, value in filters.items() if key != "e.not"}
                ),
            }
        )
    for block_key, type_key, prefix, title in [
        ("own", "doc_type", "f.", _("Typ")),
        ("event", "e.doc_type", "e.f.", _("Kontakt-Eintrag")),
    ]:
        block = context[block_key]
        if not block["selected_type"]:
            continue
        type_removed = {key: value for key, value in filters.items() if key != type_key and not key.startswith(prefix)}
        chips.append(
            {
                "key": type_key,
                "label": f"{title}: {block['selected_type'].name}",
                "remove_url": _url(context["list_url"], type_removed),
            }
        )
        for chip in field_filter_chips(block["fields"], filters, prefix=prefix):
            remaining = without_chip(filters, chip["keys"], chip.get("value"))
            chips.append(
                {
                    "key": chip["keys"][0],
                    "label": f"{title} · {chip['label']}" if block_key == "event" else chip["label"],
                    "remove_url": _url(context["list_url"], remaining),
                }
            )
    for key, label in [("e.date_from", _("Kontakt ab")), ("e.date_to", _("Kontakt bis"))]:
        if filters.get(key):
            chips.append(
                {
                    "key": key,
                    "label": f"{label}: {filters[key]}",
                    "remove_url": _url(
                        context["list_url"], {name: value for name, value in filters.items() if name != key}
                    ),
                }
            )
    if filters.get("active_bans"):
        chips.append(
            {
                "key": "active_bans",
                "label": _("Nur mit gültigem Hausverbot"),
                "remove_url": _url(
                    context["list_url"], {key: value for key, value in filters.items() if key != "active_bans"}
                ),
            }
        )
    return chips


def audit_entity_list_filters(request, context, total):
    filters = context["filters"]
    own_chips = field_filter_chips(context["own"]["fields"], filters)
    if not own_chips and not context["event"]["filters"]:
        return
    # The header field searches while typing (#2946): the term stays out of the
    # fingerprint, or every intermediate term would write its own entry.
    conditions = {key: value for key, value in filters.items() if key != "q"}
    fingerprint = hmac_hash_value(
        json.dumps([str(request.current_facility.pk), request.user.pk, request.user.role, conditions], sort_keys=True)
    )
    session_key = f"{context['entity_type']}_field_filter_audits"
    seen = request.session.get(session_key, [])
    if fingerprint in seen:
        return
    detail = {
        "list": f"{context['entity_type']}s",
        "count": total,
        "field_slugs": sorted({key[2:].split(".")[0] for key in filters if key.startswith("f.")}),
    }
    if context["own"]["selected_type"]:
        detail["document_type"] = context["own"]["selected_type"].name
    if context["event"]["selected_type"]:
        detail["event_document_type"] = context["event"]["selected_type"].name
    if context["event"]["filters"]:
        detail["event_field_slugs"] = sorted({key[4:].split(".")[0] for key in filters if key.startswith("e.f.")})
    log_audit_event(request, AuditLog.Action.LIST_FIELD_FILTER, detail=detail)
    # shortcut: retain 256 recent states, use a server cache if longer deduplication is needed.
    request.session[session_key] = [*seen[-255:], fingerprint]
