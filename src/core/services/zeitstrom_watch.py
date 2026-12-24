"""User-visible revision projections for the Zeitstrom live watcher."""

from __future__ import annotations

import json
from dataclasses import dataclass

from django.db.models import BooleanField, IntegerField, Value, When
from django.db.models import Case as DBCase
from django.db.models.functions import Coalesce
from django.utils.crypto import constant_time_compare, salted_hmac

from core.constants import FEED_MAX_PER_TYPE
from core.models import Activity, DocumentTypeField, Event
from core.modules import facility_features, module_enabled
from core.services.account_labels import account_visible
from core.services.compliance import user_can_see_field
from core.services.events import build_tally_summary
from core.services.workitem_visibility import workitems_for_read
from core.services.zeitstrom_filters import ZeitstromState

WATCH_COMPONENTS = (
    "feed",
    "tally_counts",
    "tally_topology",
    "kpi",
    "focus_box",
    "bans",
    "handover_note",
)
_COMPONENT_STATE_KEYS = {
    "feed": ("date", "time_filter", "type", "doc_type", "view"),
    "tally_counts": ("date", "time_filter", "view"),
    "tally_topology": ("date", "time_filter", "view"),
    # The KPI row's links and counts depend on day, shift and document type.
    "kpi": ("date", "time_filter", "doc_type"),
    "focus_box": (),
    # Das Banner zeigt immer die JETZT aktiven Hausverbote — unabhängig von
    # Datum/Filter (Refs #1917).
    "bans": (),
    "handover_note": ("date", "time_filter", "view"),
}


@dataclass(frozen=True)
class ZeitstromWatchSnapshot:
    etag: str
    changed_components: tuple[str, ...]
    changed_validators: dict[str, str]


def _json(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _with_hold(queryset, condition):
    """Annotate the effective legal hold of each row (Refs #3169).

    The card shows the hold status, so a change of the effective hold alone
    must move the validator; the annotation rides on the projection read.
    """
    # A missing person or case can make SQL IN return NULL instead of
    # FALSE when the first unrelated hold appears. Both mean no visible hold.
    return queryset.annotate(legal_hold=Coalesce(condition, False, output_field=BooleanField()))


def build_zeitstrom_page_scope(user, facility) -> str:
    """Opaque binding for the authorization scope of one rendered page."""

    from core.services.compliance import allowed_sensitivities_for_user

    source = {
        "user": str(user.pk),
        "facility": str(facility.pk),
        "role": user.role,
        "active": user.is_active,
        # Every switch changes navigation, feed or boxes of the page (Refs #2789).
        "modules": sorted(facility_features(facility)),
        "sensitivities": sorted(allowed_sensitivities_for_user(user)),
    }
    return salted_hmac("core.zeitstrom.watch.scope.v1", _json(source), algorithm="sha256").hexdigest()


def zeitstrom_page_scope_matches(candidate: str, user, facility) -> bool:
    """Validate a page scope without exposing or timing-comparing identifiers."""

    if not isinstance(candidate, str) or len(candidate) != 64:
        # Keep malformed input on the same constant-time comparison path.
        candidate = "0" * 64
    return constant_time_compare(candidate, build_zeitstrom_page_scope(user, facility))


def _opaque_validator(*, user, facility, state: ZeitstromState, component: str, projection) -> str:
    component_state = {key: state.params[key] for key in _COMPONENT_STATE_KEYS[component]}
    source = {
        "user": str(user.pk),
        "facility": str(facility.pk),
        "state": component_state,
        "component": component,
        "projection": projection,
    }
    digest = salted_hmac("core.zeitstrom.watch.component.v1", _json(source), algorithm="sha256").hexdigest()
    return f'"{digest}"'


def _page_etag(*, user, facility, state: ZeitstromState, validators: dict[str, str]) -> str:
    source = {
        "user": str(user.pk),
        "facility": str(facility.pk),
        "state": state.params,
        "components": validators,
    }
    digest = salted_hmac("core.zeitstrom.watch.page.v1", _json(source), algorithm="sha256").hexdigest()
    return f'"{digest}"'


_EVENT_VALUES = (
    "id",
    "occurred_at",
    "created_at",
    "document_type_id",
    "document_type__name",
    "document_type__sensitivity",
    "is_anonymous",
    "client_id",
    "client__pseudonym",
    "facility_id",
    "created_by_id",
    "created_by__role",
    "created_by__facility_id",
    "created_by__username",
    "created_by__display_name",
    "created_by__first_name",
    "created_by__last_name",
    "data_json",
)

_WORKITEM_VALUES = (
    "id",
    "created_at",
    "updated_at",
    "completed_at",
    "title",
    "document_type_id",
    "data_json",
    "item_type",
    "status",
    "priority",
    "due_date",
    "due_time",
    "remind_at",
    "recurrence",
    "is_deleted",
    "client_id",
    "client__pseudonym",
    "facility_id",
    "assigned_to_id",
    "assigned_to__role",
    "assigned_to__facility_id",
    "assigned_to__username",
    "assigned_to__display_name",
    "assigned_to__first_name",
    "assigned_to__last_name",
)


def _related_user(row, prefix: str):
    user_id = row.get(f"{prefix}_id")
    if user_id is None:
        return None
    # One rule for every account in the stream: a role change refreshes the
    # card, renaming a hidden account does not (Refs #3316).
    if not account_visible(row[f"{prefix}__role"], row[f"{prefix}__facility_id"], row["facility_id"]):
        return "unavailable"
    return (
        str(user_id),
        row.get(f"{prefix}__username"),
        row.get(f"{prefix}__display_name"),
        row.get(f"{prefix}__first_name"),
        row.get(f"{prefix}__last_name"),
    )


def _visible_field_configs(event_rows, user):
    """One bounded metadata query, grouped by visible DocumentType."""

    doc_sensitivities = {row["document_type_id"]: row["document_type__sensitivity"] for row in event_rows}
    if not doc_sensitivities:
        return {}
    assignments = (
        DocumentTypeField.objects.filter(
            document_type_id__in=doc_sensitivities, field_template__show_in_read_views=True
        )
        .annotate(
            block_pos=Coalesce("field_group__sort_order", "sort_order"),
            block_is_free=DBCase(
                When(field_group__isnull=True, then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            ),
        )
        .values(
            "document_type_id",
            "field_template__slug",
            "field_template__name",
            "field_template__field_type",
            "field_template__sensitivity",
            "field_template__options_json",
            "block_pos",
            "block_is_free",
            "sort_order",
            "id",
        )
        .order_by("document_type_id", "block_pos", "block_is_free", "sort_order", "id")
    )
    result: dict = {doc_type_id: [] for doc_type_id in doc_sensitivities}
    for assignment in assignments:
        doc_type_id = assignment["document_type_id"]
        if not user_can_see_field(
            user,
            doc_sensitivities[doc_type_id],
            assignment["field_template__sensitivity"],
        ):
            continue
        result[doc_type_id].append(
            (
                assignment["field_template__slug"],
                assignment["field_template__name"],
                assignment["field_template__field_type"],
                assignment["field_template__options_json"],
            )
        )
    return result


def _dynamic_projection(row, field_configs):
    data = row["data_json"] or {}
    visible = []
    for slug, name, field_type, options in field_configs.get(row["document_type_id"], ()):
        value = data.get(slug)
        if value is None or value == "" or (isinstance(value, list) and not value):
            continue
        # An encrypted ``False`` is an envelope and passes this check, unlike in
        # the rendered preview. That is harmless here: the validator only has to
        # change whenever the rendered card can change. Any change of the stored
        # value writes a fresh, randomised ciphertext, so no visible change is
        # missed; the worst case is one refresh that renders the same card.
        # Decrypting here would add a decrypt per row to every watch poll.
        if field_type == "boolean" and not value:
            continue
        # Raw encrypted values are safe inside the server-side HMAC source.
        # Crucially, hidden slugs never enter this tuple, so changing a HIGH
        # field cannot alter a LOW user's validator.
        visible.append((slug, name, field_type, options, value))
    return tuple(visible)


def _event_projection(row, field_configs):
    return (
        str(row["id"]),
        row["occurred_at"],
        row["document_type__name"],
        row["is_anonymous"],
        (str(row["client_id"]), row["client__pseudonym"]) if row["client_id"] else None,
        _related_user(row, "created_by"),
        _dynamic_projection(row, field_configs),
    )


def _ban_card_projection(row):
    return (
        str(row["id"]),
        row["occurred_at"],
        (str(row["client_id"]), row["client__pseudonym"]) if row["client_id"] else None,
        _related_user(row, "created_by"),
    )


def _workitem_projection(row):
    shown = (name for name in _WORKITEM_VALUES if not name.startswith("assigned_to"))
    return (*(row.get(name) for name in shown), _related_user(row, "assigned_to"))


def _feed_projection(facility, user, state: ZeitstromState):
    """Mirror the capped feed and its complete hourly tally groups."""

    from core.retention.legal_holds import event_hold_condition, workitem_hold_condition
    from core.services.events.feed import (
        activities_for_feed_read,
        build_tally_feed_groups,
        cap_feed_items,
        events_for_feed_read,
        get_time_range,
        window_lookups,
    )

    start_dt, end_dt = get_time_range(state.target_date, state.time_filter, time_filters=state.time_filters)
    window = window_lookups(start_dt, end_dt, time_filter=state.time_filter)
    include_all = state.feed_type == ""
    items: list[dict] = []
    activities_by_id: dict = {}

    if state.feed_type == "events" or include_all:
        events = events_for_feed_read(facility, user).filter(**window)
        if include_all:
            events = events.exclude(document_type__system_type="ban")
        if state.doc_type_id:
            events = events.filter(document_type_id=state.doc_type_id)
        rows = list(
            _with_hold(events.exclude(created_via=Event.CreatedVia.TALLY), event_hold_condition(facility))
            .values(*_EVENT_VALUES, "legal_hold")
            .order_by("-occurred_at", "-created_at", "-pk")[:FEED_MAX_PER_TYPE]
        )
        groups = build_tally_feed_groups(
            facility, start_dt, end_dt, user, state.doc_type_id, time_filter=state.time_filter
        )
        items.extend({"type": "tally_group", "time": group["start"], "row": group} for group in groups)
        items.extend(
            {"type": "event", "time": row["occurred_at"], "recorded_at": row["created_at"], "row": row} for row in rows
        )

    if state.feed_type == "activities" or include_all:
        from core.services.dashboard.activity import activity_target_prefetch, render_activity_summary
        from core.services.events.feed import activity_person_label

        activities = activities_for_feed_read(facility, user).filter(**window)
        if include_all:
            activities = activities.exclude(verb=Activity.Verb.CREATED)
        activity_rows = (
            activities.select_related("actor", "target_type")
            .prefetch_related(activity_target_prefetch())
            .order_by("-occurred_at", "-pk")[:FEED_MAX_PER_TYPE]
        )
        activities_by_id = {activity.id: activity for activity in activity_rows}
        rows = [
            {
                "id": activity.id,
                "occurred_at": activity.occurred_at,
                "verb": activity.verb,
                "summary": render_activity_summary(activity),
                "person": activity_person_label(activity),
                "facility_id": activity.facility_id,
                "actor_id": activity.actor_id,
                "actor__role": activity.actor.role if activity.actor else None,
                "actor__facility_id": activity.actor.facility_id if activity.actor else None,
                "actor__username": activity.actor.username if activity.actor else None,
                "actor__display_name": activity.actor.display_name if activity.actor else None,
                "actor__first_name": activity.actor.first_name if activity.actor else None,
                "actor__last_name": activity.actor.last_name if activity.actor else None,
                "target_type_id": activity.target_type_id,
                "target_type__model": activity.target_type.model,
                "target_id": activity.target_id,
            }
            for activity in activities_by_id.values()
        ]
        items.extend({"type": "activity", "time": row["occurred_at"], "row": row} for row in rows)

    if state.feed_type == "workitems" or include_all:
        rows = (
            _with_hold(workitems_for_read(facility), workitem_hold_condition(facility))
            .filter(**window_lookups(start_dt, end_dt, "created_at", time_filter=state.time_filter))
            .values(*_WORKITEM_VALUES, "legal_hold")
            .order_by("-created_at", "-pk")[:FEED_MAX_PER_TYPE]
        )
        items.extend({"type": "workitem", "time": row["created_at"], "row": row} for row in rows)

    if state.feed_type == "bans" or include_all:
        bans = events_for_feed_read(facility, user)
        if include_all:
            bans = bans.exclude(created_via=Event.CreatedVia.TALLY)
        rows = (
            _with_hold(bans, event_hold_condition(facility))
            .filter(document_type__system_type="ban", **window)
            .values(*_EVENT_VALUES, "legal_hold")
            .order_by("-occurred_at", "-created_at", "-pk")[:FEED_MAX_PER_TYPE]
        )
        items.extend(
            {"type": "ban", "time": row["occurred_at"], "recorded_at": row["created_at"], "row": row} for row in rows
        )

    items = cap_feed_items(items, time_key="time")
    event_rows = [item["row"] for item in items if item["type"] == "event"]
    field_configs = _visible_field_configs(event_rows, user)

    held_activities = _held_activities(
        facility, [activities_by_id[item["row"]["id"]] for item in items if item["type"] == "activity"]
    )
    projection = []
    for item in items:
        row = item["row"]
        if item["type"] == "event":
            value = _event_projection(row, field_configs)
        elif item["type"] == "tally_group":
            value = row
        elif item["type"] == "ban":
            value = _ban_card_projection(row)
        elif item["type"] == "activity":
            value = (
                str(row["id"]),
                row["occurred_at"],
                row["verb"],
                row["summary"],
                _related_user(row, "actor"),
                row["target_type_id"],
                row["target_type__model"],
                str(row["target_id"]),
                row["person"],
            )
        else:
            value = _workitem_projection(row)
        if item["type"] == "activity":
            # The card carries the legal hold status (Refs #3169): a change of the
            # effective hold alone moves this validator.
            value = (*value, row["id"] in held_activities)
        elif item["type"] != "tally_group":
            value = (*value, row["legal_hold"])
        projection.append((item["type"], value))
    return tuple(projection)


def _held_activities(facility, activities):
    """Effective legal holds of the shown activities, read once (Refs #3169).

    The rule of the rendered activity card (``active_hold_activity_ids``); no
    read without an activity row.
    """
    if not activities:
        return set()
    from core.retention.legal_holds import active_hold_activity_ids

    return active_hold_activity_ids(facility, activities)


def _tally_counts_projection(facility, user, state: ZeitstromState, *, summary=None):
    if not state.is_live_tally_context:
        return ("hidden",)
    summary = summary or build_tally_summary(facility, user, context=state.live_context)
    return tuple((str(row["document_type"].pk), row["count"]) for row in summary["rows"])


def _tally_topology_projection(facility, user, state: ZeitstromState, *, summary=None):
    if not state.is_live_tally_context:
        return ("hidden",)
    summary = summary or build_tally_summary(facility, user, context=state.live_context)
    rows = []
    for row in summary["rows"]:
        document_type = row["document_type"]
        required_fields = []
        for assignment in getattr(document_type, "_tally_policy_assignments", ()):
            field = assignment.field_template
            if not field.is_required:
                continue
            required_fields.append(
                (
                    str(assignment.pk),
                    assignment.sort_order,
                    str(field.pk),
                    field.name,
                    field.slug,
                    field.field_type,
                    field.min_value,
                    field.max_value,
                    field.sensitivity,
                    field.is_active,
                    tuple(field.choices),
                )
            )
        rows.append(
            (
                str(document_type.pk),
                document_type.name,
                row["requires_form_input"],
                tuple(required_fields),
            )
        )
    return (
        str(summary["time_filter"].pk) if summary["time_filter"] else None,
        summary["time_filter"].label if summary["time_filter"] else None,
        summary["shift_date"],
        summary["window_start"],
        summary["window_end"],
        tuple(rows),
    )


def _kpi_projection(
    facility, user, state: ZeitstromState, *, tally_summary=None, ban_revision=None, workitem_counts=None
):
    """Values shown in the KPI row; ``None`` outside the feed mode.

    The ban chip is covered by the opaque ban revision, so a ban change moves
    this validator without a decrypting read in the poll path.
    """

    from core.services.zeitstrom_kpis import build_zeitstrom_kpis

    if state.is_handover:
        return None
    if ban_revision is None:
        ban_revision = _bans_projection(facility, user)
    if tally_summary is None and state.is_live_tally_context:
        tally_summary = build_tally_summary(facility, user, context=state.live_context)
    return {
        **build_zeitstrom_kpis(facility, user, state, tally_summary=tally_summary, workitem_counts=workitem_counts),
        "bans": ban_revision,
    }


def _focus_box_projection(facility, *, total_open_count=None):
    # Local import keeps this module's dependency surface projection-focused.
    from django.utils import timezone

    from core.retention.legal_holds import workitem_hold_condition
    from core.services.dashboard.focus_box import FOCUS_BOX_LIMIT, FOCUS_GROUPS, focus_items, open_workitems

    today = timezone.localdate()
    base = open_workitems(facility)
    total_open = base.count() if total_open_count is None else total_open_count
    rows = list(
        _with_hold(focus_items(base, today), workitem_hold_condition(facility)).values(
            *_WORKITEM_VALUES, "legal_hold", "due_date_bucket"
        )[:FOCUS_BOX_LIMIT]
    )
    groups = {key: [] for key, _label in FOCUS_GROUPS}
    for row in rows:
        key, _ = FOCUS_GROUPS[row["due_date_bucket"]]
        groups[key].append((*_workitem_projection(row), row["legal_hold"]))
    ordered = tuple((key, tuple(items)) for key, items in groups.items() if items)
    return (today, ordered, len(rows), total_open, total_open > len(rows))


def _bans_projection(facility, user):
    """Refs #1917: opake Hausverbots-Revision — eine Single-Row-SELECT.

    Bewusst KEIN Zugriff auf ``core_event`` und KEINE Entschlüsselung im
    Poll-Pfad; die Projektion enthält nur das rollen-sichtbare
    Revisions-Präfix (Seitenkanal-Argument in
    :mod:`core.services.system.ban_revision`). Das autoritative Banner
    rendert erst das Follow-up-Partial.
    """
    from core.services.system.ban_revision import ban_revision_projection

    return ban_revision_projection(facility, user)


def _handover_note_projection(facility, user, state: ZeitstromState):
    """Rendered note state; only its opaque HMAC leaves the watch endpoint."""

    from core.services.case.handover_note import Shift, build_handover_note_context

    displayed_shift = Shift(state.target_date, state.time_filter)
    context = build_handover_note_context(facility, user, displayed_shift, time_filters=state.time_filters)
    if context is None:
        return None
    return {
        "can_write": context["can_write"],
        "blocks": tuple(
            (
                block.kind,
                block.shift.shift_date,
                str(block.shift.time_filter_id or ""),
                block.label,
                block.range_label,
                block.text,
                block.author,
                block.updated_at,
                block.editable,
                block.editable_until,
            )
            for block in context["blocks"]
        ),
    }


def build_zeitstrom_component_validator(
    user,
    facility,
    state: ZeitstromState,
    component: str,
    *,
    tally_summary=None,
    ban_revision=None,
    workitem_counts=None,
) -> str:
    """Return the validator for the state rendered by one follow-up.

    *ban_revision* lets a caller that validates several components in one
    request read the opaque ban revision once for both ``bans`` and ``kpi``.
    """

    projections = {
        "feed": lambda: _feed_projection(facility, user, state),
        "tally_counts": lambda: _tally_counts_projection(facility, user, state, summary=tally_summary),
        # Only a reload renews the shift selection in the header, in the running shift as well (Refs #3355).
        "tally_topology": lambda: (
            _tally_topology_projection(facility, user, state, summary=tally_summary),
            state.shift_choices,
        ),
        "kpi": lambda: _kpi_projection(
            facility,
            user,
            state,
            tally_summary=tally_summary,
            ban_revision=ban_revision,
            workitem_counts=workitem_counts,
        ),
        "focus_box": lambda: (
            _focus_box_projection(facility, total_open_count=workitem_counts["total_open"])
            if workitem_counts is not None
            else _focus_box_projection(facility)
        ),
        "bans": lambda: ban_revision if ban_revision is not None else _bans_projection(facility, user),
        "handover_note": lambda: _handover_note_projection(facility, user, state),
    }
    if component not in projections:
        raise ValueError(f"Unknown Zeitstrom component: {component}")
    return _opaque_validator(
        user=user,
        facility=facility,
        state=state,
        component=component,
        projection=projections[component](),
    )


def build_zeitstrom_tally_topology_validator(user, facility, state, *, tally_summary=None) -> str:
    return build_zeitstrom_component_validator(
        user,
        facility,
        state,
        "tally_topology",
        tally_summary=tally_summary,
    )


def build_zeitstrom_watch_snapshot(
    user,
    facility,
    state: ZeitstromState,
    *,
    previous_validators: dict[str, str] | None = None,
) -> ZeitstromWatchSnapshot:
    """Compute fixed-query, user-visible component validators."""

    if state.is_handover:
        from core.services.case.handover_note import can_read_notes

        component_names: tuple[str, ...] = ()
        if "handover" in facility_features(facility):
            # A reload renews the shift selection in the header, as in the feed (Refs #3355).
            component_names = ("tally_topology", "handover_note") if can_read_notes(user) else ("tally_topology",)
    else:
        component_names = tuple(
            name
            for name in WATCH_COMPONENTS
            if name != "handover_note"
            and (name != "tally_counts" or state.is_live_tally_context)
            and (name != "focus_box" or module_enabled(facility, "workitems"))
        )

    tally_summary = None
    if state.is_live_tally_context and {"tally_counts", "tally_topology"}.intersection(component_names):
        tally_summary = build_tally_summary(facility, user, context=state.live_context)
    ban_revision = _bans_projection(facility, user) if {"bans", "kpi"}.intersection(component_names) else None
    # The focus box and KPI row share their counters instead of adding a read.
    workitem_counts = None
    if {"kpi", "focus_box"}.issubset(component_names):
        from core.services.dashboard.main import zeitstrom_workitem_counts

        workitem_counts = zeitstrom_workitem_counts(user, facility)
    validators = {
        name: build_zeitstrom_component_validator(
            user,
            facility,
            state,
            name,
            tally_summary=tally_summary,
            ban_revision=ban_revision,
            **({"workitem_counts": workitem_counts} if workitem_counts is not None else {}),
        )
        for name in component_names
    }
    previous_validators = previous_validators or {}
    changed = tuple(name for name in component_names if previous_validators.get(name) != validators[name])
    return ZeitstromWatchSnapshot(
        etag=_page_etag(user=user, facility=facility, state=state, validators=validators),
        changed_components=changed,
        changed_validators={name: validators[name] for name in changed},
    )
