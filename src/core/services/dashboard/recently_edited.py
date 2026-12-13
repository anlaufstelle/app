"""Recent own edits projected onto currently readable records."""

from collections import defaultdict
from itertools import chain

from django.contrib.contenttypes.models import ContentType
from django.db.models import Case as CaseExpression
from django.db.models import Max, Q, UUIDField, When
from django.db.models.functions import Cast
from django.urls import reverse

from core.models import Activity, AuditLog, Case, Client, Event, EventHistory
from core.retention.legal_holds import active_hold_targets
from core.services.case.cases import cases_with_live_client
from core.services.events.feed import events_for_feed_read

_LIMIT = 5
_UUID = r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$"
_AUDIT_ACTIONS = {
    Client: (AuditLog.Action.CLIENT_CREATE, AuditLog.Action.CLIENT_UPDATE),
    Case: (AuditLog.Action.CASE_CREATE, AuditLog.Action.CASE_UPDATE),
    Event: (AuditLog.Action.EVENT_CREATE, AuditLog.Action.EVENT_UPDATE),
}
_LABEL_FIELDS = {Client: "pseudonym", Case: "title", Event: "document_type__name"}


def _recent_rows(queryset, *keys, date_field):
    return queryset.values(*keys).annotate(edited_at=Max(date_field)).order_by("-edited_at", *keys)[:_LIMIT]


def _own_changes(facility, user, targets):
    content_types = ContentType.objects.get_for_models(*targets)
    activity_models = {content_type.pk: model for model, content_type in content_types.items()}
    audit_models = {model.__name__: model for model in targets}
    activity_targets, audit_targets = Q(), Q()
    for model, visible in targets.items():
        visible_ids = visible.order_by().values("pk")
        activity_targets |= Q(target_type=content_types[model], target_id__in=visible_ids)
        audit_targets |= Q(target_type=model.__name__, action__in=_AUDIT_ACTIONS[model], target_uuid__in=visible_ids)

    activities = Activity.objects.for_facility(facility).filter(
        activity_targets, actor=user, verb__in=(Activity.Verb.CREATED, Activity.Verb.UPDATED)
    )
    # Audit IDs predate typed references. Cast only UUID-shaped values and project no audit details.
    audits = (
        AuditLog.objects.for_facility(facility)
        .annotate(target_uuid=CaseExpression(When(target_id__regex=_UUID, then=Cast("target_id", UUIDField()))))
        .filter(audit_targets, Q(actor=user) | Q(actor__isnull=True, user=user))
    )
    history = EventHistory.objects.filter(
        event_id__in=targets[Event].order_by().values("pk"),
        changed_by=user,
        action__in=(EventHistory.Action.CREATE, EventHistory.Action.UPDATE),
        redacted_at__isnull=True,
    )

    # Any higher-ranked row beyond a source's cap already has five distinct targets ahead of it.
    return chain(
        (
            (activity_models[row["target_type_id"]], row["target_id"], row["edited_at"])
            for row in _recent_rows(activities, "target_type_id", "target_id", date_field="occurred_at")
        ),
        (
            (audit_models[row["target_type"]], row["target_uuid"], row["edited_at"])
            for row in _recent_rows(audits, "target_type", "target_uuid", date_field="timestamp")
        ),
        (
            (Event, row["event_id"], row["edited_at"])
            for row in _recent_rows(history, "event_id", date_field="changed_at")
        ),
    )


def dashboard_recently_edited(facility, user):
    """Return up to five accessible detail links in the user's own edit order."""
    if facility is None or user.facility_id != facility.pk or not user.is_assistant_or_above:
        return []

    targets = {Event: events_for_feed_read(facility, user)}
    if "clients" in user.facility_features:
        targets[Client] = Client.objects.for_facility(facility).filter(is_deleted=False, is_active=True)
    if user.is_staff_or_above and "cases" in user.facility_features:
        targets[Case] = cases_with_live_client().for_facility(facility)

    edits = {}
    for model, pk, edited_at in _own_changes(facility, user, targets):
        edits[model, pk] = max(edited_at, edits.get((model, pk), edited_at))
    newest = sorted(edits, key=edits.__getitem__, reverse=True)[:_LIMIT]

    ids_by_model = defaultdict(list)
    for model, pk in newest:
        ids_by_model[model].append(pk)
    labels = {
        (model, pk): label
        for model, ids in ids_by_model.items()
        for pk, label in targets[model].filter(pk__in=ids).order_by().values_list("pk", _LABEL_FIELDS[model])
    }
    # Refs #3169: the effective legal hold of each shown record, one read per type.
    held = active_hold_targets(facility, {(model.__name__, pk) for model, pk in labels})
    return [
        {
            "kind": model._meta.verbose_name,
            "label": labels[model, pk],
            "url": reverse(f"core:{model._meta.model_name}_detail", args=[pk]),
            "edited_at": edits[model, pk],
            "legal_hold": (model.__name__, pk) in held,
        }
        for model, pk in newest
        if (model, pk) in labels
    ]
