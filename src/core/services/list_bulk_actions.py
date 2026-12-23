"""Bounded, reviewed list actions; each object uses its existing workflow.

Valid objects commit independently. Refused or changed objects stay untouched and
receive an individual result; one refusal never hides a successful action.
"""

from uuid import UUID

from django.core import signing
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import formats, timezone
from django.utils.crypto import salted_hmac
from django.utils.translation import gettext as _

from core.constants import WORKITEM_BULK_MAX_IDS
from core.models import Case, Client, DeletionRequest, Event, KnowledgeArticle
from core.retention.legal_holds import (
    ActiveLegalHoldError,
    active_hold_case_ids,
    active_hold_event_ids,
    case_has_active_hold,
)
from core.services.case import (
    approve_case_deletion,
    cases_with_live_client,
    close_case,
    reject_case_deletion,
    reopen_case,
    update_case,
)
from core.services.case.cases import assignable_case_leads
from core.services.case.deletion import _lock_person_and_case_then_request
from core.services.case.state_contract import CASE_CLOSED_MESSAGE, lock_case_for_status_change
from core.services.client import approve_client_deletion, create_or_get_client_deletion_request, reject_client_deletion
from core.services.client.main import _lock_client_then_deletion_request
from core.services.deletion import annotate_deletion_targets, held_deletion_request_ids
from core.services.dynamic_protection import lock_dynamic_protection_gate
from core.services.events import (
    approve_deletion,
    create_or_get_event_deletion_request,
    reject_deletion,
    soft_delete_event,
)
from core.services.events.crud import _lock_client_row, _lock_event_row
from core.services.events.deletion import _lock_person_and_event_then_request
from core.services.knowledge import archive_article, reactivate_article
from core.services.knowledge_deletion import lock_article_then_deletion_request, review_article_deletion
from core.services.knowledge_holds import articles_without_hold
from core.services.workitem_visibility import readable_person_filter

LIST_ROUTES = {
    "clients": "client_list",
    "events": "event_list",
    "cases": "case_list",
    "knowledge": "knowledge_editorial",
    "deletion_requests": "deletion_request_list",
}
_SIGNING_NAMESPACE = "core.list-bulk-actions"
# Explicit choice to leave the cases without a responsible person. An empty value is no decision (Refs #3356).
ASSIGN_NOBODY = "nobody"


def bulk_actions(user, list_kind):
    if list_kind == "deletion_requests" and user.can_confirm_deletion:
        return [("approve", _("Genehmigen")), ("reject", _("Ablehnen"))]
    if not user.is_staff_or_above:
        return []
    if list_kind == "clients" and "clients" in user.facility_features:
        return [("request_delete", _("Löschantrag stellen"))]
    if list_kind == "events":
        return [("delete", _("Löschen oder Löschantrag stellen"))]
    if list_kind == "cases" and "cases" in user.facility_features:
        actions = [("assign", _("Fallverantwortliche Fachkraft ändern"))]
        if user.is_lead_or_admin:
            actions += [("close", _("Fälle schließen")), ("reopen", _("Fälle wiedereröffnen"))]
        return actions
    if list_kind == "knowledge" and user.is_lead_or_admin:
        return [
            ("archive", _("Ausgewählte Artikel archivieren")),
            ("reactivate", _("Ausgewählte Artikel reaktivieren")),
        ]
    return []


def _authorize(request, kind, action):
    if (
        request.current_facility is None
        or request.user.facility_id != request.current_facility.pk
        or action not in dict(bulk_actions(request.user, kind))
    ):
        raise PermissionDenied


def _ids(raw):
    if not raw or len(raw) > WORKITEM_BULK_MAX_IDS:
        raise ValidationError(_("Bitte zwischen 1 und %(max)s Einträgen auswählen.") % {"max": WORKITEM_BULK_MAX_IDS})
    try:
        return list(dict.fromkeys(UUID(str(value)) for value in raw))
    except (ValueError, TypeError, AttributeError) as error:
        raise ValidationError(_("Die Auswahl ist ungültig.")) from error


def _objects(request, kind, ids):
    facility, user = request.current_facility, request.user
    if kind == "clients":
        objects = Client.objects.for_facility(facility).filter(is_deleted=False, is_active=True)
    elif kind == "events":
        objects = (
            Event.objects.for_facility(facility)
            .visible_to(user)
            .filter(readable_person_filter(facility), is_deleted=False)
            .select_related("document_type", "client")
        )
    elif kind == "cases":
        objects = cases_with_live_client().for_facility(facility).select_related("client")
    elif kind == "knowledge":
        objects = (
            articles_without_hold(facility)
            .filter(deleted_at__isnull=True)
            .select_related("draft_revision", "published_revision")
        )
    else:
        objects = DeletionRequest.objects.for_facility(facility).select_related("requested_by")
    found = list(objects.filter(pk__in=ids))
    if kind == "deletion_requests":
        annotate_deletion_targets(found, facility, user)
    return {obj.pk: obj for obj in found}


def _version(obj):
    if isinstance(obj, DeletionRequest):
        target_model = {
            DeletionRequest.TargetType.CLIENT: Client,
            DeletionRequest.TargetType.CASE: Case,
            DeletionRequest.TargetType.EVENT: Event,
        }.get(obj.target_type)
        if obj.target_type == DeletionRequest.TargetType.ARTICLE:
            target_version = (
                KnowledgeArticle.objects.for_facility(obj.facility_id)
                .filter(pk=obj.target_id)
                .values_list("deleted_at", "archived_at", "draft_revision_id", "published_revision_id")
                .first()
            )
        else:
            target_version = (
                target_model.objects.for_facility(obj.facility_id)
                .filter(pk=obj.target_id)
                .values_list("updated_at", "is_deleted")
                .first()
                if target_model
                else None
            )
        value = (
            obj.status,
            obj.reason,
            str(obj.target_id),
            obj.target_type,
            obj.requested_by_id,
            str(obj.reviewed_at),
            str(obj.merge_into_id),
            obj.stage_downgrade,
            target_version,
        )
    elif isinstance(obj, Event):
        value = (str(obj.updated_at), obj.client_id, obj.client.contact_stage if obj.client else None)
    elif isinstance(obj, Client):
        value = (str(obj.updated_at), obj.is_deleted, obj.is_active, obj.merged_into_id)
    elif isinstance(obj, KnowledgeArticle):
        value = (obj.archived_at, obj.draft_revision_id, obj.published_revision_id)
    else:
        value = str(obj.updated_at)
    return salted_hmac("list-bulk-version", str(value), algorithm="sha256").hexdigest()


def _label(obj):
    if isinstance(obj, Client):
        return obj.pseudonym
    if isinstance(obj, Case):
        return obj.title
    if isinstance(obj, KnowledgeArticle):
        return obj.latest_revision.title if obj.latest_revision_id else _("Nicht verfügbar")
    if isinstance(obj, Event):
        occurred_at = formats.date_format(timezone.localtime(obj.occurred_at), "SHORT_DATETIME_FORMAT")
        return f"{obj.document_type.name} · {occurred_at}"
    return obj.target_label


def _requires_request(obj):
    return isinstance(obj, Client) or (
        isinstance(obj, Event) and obj.client and obj.client.contact_stage == Client.ContactStage.QUALIFIED
    )


def _effect(obj, action):
    if isinstance(obj, KnowledgeArticle):
        if action == "archive":
            return _("Der Artikel verschwindet aus der Wissensübersicht und bleibt in der Redaktion erhalten.")
        if obj.published_revision_id:
            return _("Die veröffentlichte Fassung wird wieder für das Team sichtbar.")
        return _("Der Artikel steht wieder als Entwurf in der Redaktion bereit.")
    if _requires_request(obj):
        return _("Löschantrag stellen; eine andere berechtigte Person muss entscheiden.")
    if isinstance(obj, Event) or (
        isinstance(obj, DeletionRequest) and action == "approve" and obj.target_type == DeletionRequest.TargetType.EVENT
    ):
        return _("Kontakt unwiderruflich löschen, einschließlich Nutzdaten und Anhängen.")
    if isinstance(obj, DeletionRequest) and action == "approve":
        if obj.target_type == DeletionRequest.TargetType.ARTICLE:
            return _("Artikel in den Papierkorb verschieben.")
        return _("Person oder Fall in den Papierkorb legen; die endgültige Tilgung folgt dem Aufbewahrungsweg.")
    return ""


def _object_url(kind, obj):
    if obj is None or (kind == "deletion_requests" and obj.status != DeletionRequest.Status.PENDING):
        return ""
    route = {
        "clients": "client_detail",
        "events": "event_detail",
        "cases": "case_detail",
        "knowledge": "knowledge_detail" if getattr(obj, "archived_at", None) else "knowledge_edit",
        "deletion_requests": "deletion_review",
    }[kind]
    return reverse("core:" + route, kwargs={"pk": obj.pk})


def _completion_message(obj, action):
    if _requires_request(obj):
        return _("Löschantrag gestellt; eine andere berechtigte Person muss entscheiden.")
    return {
        "delete": _("Kontakt unwiderruflich gelöscht."),
        "assign": _("Fallverantwortliche Fachkraft geändert."),
        "close": _("Fall geschlossen."),
        "reopen": _("Fall wiedereröffnet."),
        "archive": _("Artikel archiviert."),
        "reactivate": _("Artikel reaktiviert."),
        "approve": _("Löschantrag genehmigt."),
        "reject": _("Löschantrag abgelehnt."),
    }[action]


def _held_ids(request, kind, action, objects):
    """Objects whose action the service refuses under an effective legal hold (Refs #3169).

    Every case action is a status or assignment write; a contact is refused
    only where it is deleted directly, a deletion request only on approval.
    Requests and their rejection stay possible. One query per page.
    """
    facility, objects = request.current_facility, [obj for obj in objects if obj is not None]
    if kind == "cases":
        return active_hold_case_ids(facility, objects)
    if kind == "events" and action == "delete":
        return active_hold_event_ids(facility, [obj for obj in objects if not _requires_request(obj)])
    if kind == "deletion_requests" and action == "approve":
        return held_deletion_request_ids(facility, objects)
    return set()


def _refusal(user, obj, action, held=None):
    if obj is None:
        return _("Eintrag nicht verfügbar.")
    if isinstance(obj, KnowledgeArticle):
        if not obj.latest_revision_id:
            return _("Eintrag nicht verfügbar.")
        if action == "archive" and obj.archived_at:
            return _("Der Artikel ist bereits archiviert.")
        if action == "reactivate" and not obj.archived_at:
            return _("Der Artikel ist bereits aktiv.")
    if isinstance(obj, Case) and action == "assign" and obj.status != Case.Status.OPEN:
        # The preview already knows the effective holds. During execution,
        # a direct read keeps the hold refusal first on the current row.
        held_case = obj.pk in held if held is not None else case_has_active_hold(obj)
        return ActiveLegalHoldError().messages[0] if held_case else CASE_CLOSED_MESSAGE
    if isinstance(obj, Event) and not user.is_lead_or_admin and obj.created_by_id != user.pk:
        return _("Sie dürfen nur eigene Kontakte löschen.")
    if isinstance(obj, DeletionRequest):
        if obj.target_type not in DeletionRequest.TargetType.values:
            return _("Diese Antragsart muss einzeln geprüft werden.")
        if obj.requested_by_id == user.pk:
            return _("Eigene Anträge benötigen eine andere berechtigte Person.")
        if obj.status != DeletionRequest.Status.PENDING:
            return _("Dieser Antrag ist nicht mehr offen.")
        if obj.merge_into_id or obj.stage_downgrade:
            return _("Zusammenführungen und Herabstufungen bitte einzeln prüfen.")
    if held is not None and obj.pk in held:
        return ActiveLegalHoldError().messages[0]
    return ""


def prepare_bulk_action(request, list_kind, action, raw_ids, *, return_to=""):
    """Prepare an explicit confirmation; the signature never grants new rights."""
    _authorize(request, list_kind, action)
    ids = _ids(raw_ids)
    objects = _objects(request, list_kind, ids)
    held = _held_ids(request, list_kind, action, objects.values())
    rows, versions = [], {}
    for identifier in ids:
        obj = objects.get(identifier)
        refusal = _refusal(request.user, obj, action, held)
        rows.append(
            {
                "object_id": str(identifier),
                "label": _label(obj) if obj else _("Nicht verfügbar"),
                "message": refusal,
                "eligible": not refusal,
                "effect": _effect(obj, action) if obj is not None and not refusal else "",
                "url": _object_url(list_kind, obj),
                "reason": obj.reason if isinstance(obj, DeletionRequest) else "",
                "target_type": obj.get_target_type_display() if isinstance(obj, DeletionRequest) else "",
            }
        )
        if obj:
            versions[str(identifier)] = _version(obj)
    route = reverse("core:" + LIST_ROUTES[list_kind])
    # Only a query on this same list is a valid return destination.
    if return_to != route and not return_to.startswith(route + "?"):
        return_to = route
    payload = {
        "kind": list_kind,
        "action": action,
        "ids": [str(identifier) for identifier in ids],
        "versions": versions,
        "actor": request.user.pk,
        "facility": str(request.current_facility.pk),
        "return_to": return_to,
    }
    return {
        "rows": rows,
        "token": signing.dumps(payload, salt=_SIGNING_NAMESPACE, compress=True),
        "action": action,
        "list_kind": list_kind,
        "action_label": dict(bulk_actions(request.user, list_kind))[action],
        "return_to": return_to,
        "needs_reason": action in ("request_delete", "delete"),
        "needs_assignee": action == "assign",
    }


def _payload(request, token):
    try:
        payload = signing.loads(token, salt=_SIGNING_NAMESPACE, max_age=900)
        _ids(payload["ids"])
    except (signing.BadSignature, KeyError, TypeError, ValueError) as error:
        raise ValidationError(_("Die Auswahl ist ungültig oder abgelaufen. Bitte erneut auswählen.")) from error
    if (
        request.current_facility is None
        or payload["actor"] != request.user.pk
        or payload["facility"] != str(request.current_facility.pk)
    ):
        raise PermissionDenied
    _authorize(request, payload["kind"], payload["action"])
    return payload


def review_bulk_action(request, token):
    payload = _payload(request, token)
    prepared = prepare_bulk_action(
        request, payload["kind"], payload["action"], payload["ids"], return_to=payload["return_to"]
    )
    # Keep the reviewed snapshot; re-rendering an invalid form must not approve a newer state.
    prepared["token"] = token
    return prepared


def _lock_object(request, kind, obj):
    lock_dynamic_protection_gate(request.current_facility.pk)
    if kind == "clients":
        return Client.objects.for_facility(request.current_facility).select_for_update().filter(pk=obj.pk).first()
    if kind == "cases":
        return lock_case_for_status_change(obj)
    if kind == "knowledge":
        return (
            KnowledgeArticle.objects.for_facility(request.current_facility)
            .select_related("draft_revision", "published_revision")
            .select_for_update(of=("self",))
            .filter(pk=obj.pk, deleted_at__isnull=True)
            .first()
        )
    if kind == "events":
        _lock_client_row(obj.client_id)
        binding = _lock_event_row(obj)
        if binding is None or binding[1] != obj.client_id:
            raise ValidationError(_("Die Zuordnung hat sich geändert. Bitte erneut auswählen."))
        return _objects(request, kind, [obj.pk]).get(obj.pk)
    if obj.target_type == DeletionRequest.TargetType.CLIENT:
        return _lock_client_then_deletion_request(obj)
    if obj.target_type == DeletionRequest.TargetType.CASE:
        return _lock_person_and_case_then_request(obj)[0]
    if obj.target_type == DeletionRequest.TargetType.ARTICLE:
        return lock_article_then_deletion_request(obj)[1]
    return _lock_person_and_event_then_request(obj)[0]


def _perform(request, kind, action, obj, reason, assignee):
    user = request.user
    if kind == "clients":
        return create_or_get_client_deletion_request(obj, user, reason)[1]
    if kind == "events":
        if obj.client and obj.client.contact_stage == Client.ContactStage.QUALIFIED:
            return create_or_get_event_deletion_request(obj, user, reason)[1]
        soft_delete_event(obj, user)
    elif kind == "cases":
        if action == "assign":
            if obj.lead_user_id == (assignee.pk if assignee else None):
                return False
            update_case(obj, user, lead_user=assignee)
        elif action == "close":
            if obj.status == Case.Status.CLOSED:
                return False
            close_case(obj, user)
        else:
            if obj.status == Case.Status.OPEN:
                return False
            reopen_case(obj, user)
    elif kind == "knowledge":
        if action == "archive":
            archive_article(obj, user, expected_revision=obj.latest_revision_id)
        else:
            reactivate_article(obj, user, expected_archived_at=obj.archived_at)
    elif obj.target_type == DeletionRequest.TargetType.ARTICLE:
        review_article_deletion(obj, user, approve=action == "approve")
    else:
        workflows = {
            DeletionRequest.TargetType.CLIENT: (approve_client_deletion, reject_client_deletion),
            DeletionRequest.TargetType.CASE: (approve_case_deletion, reject_case_deletion),
            DeletionRequest.TargetType.EVENT: (approve_deletion, reject_deletion),
        }
        workflows[obj.target_type][0 if action == "approve" else 1](obj, user)
    return True


def perform_bulk_action(request, token, *, reason="", assignee_id=""):
    payload = _payload(request, token)
    kind, action = payload["kind"], payload["action"]
    reason = (reason or "").strip()
    if action in ("request_delete", "delete") and (not reason or len(reason) > 4000):
        raise ValidationError(_("Bitte eine Begründung mit höchstens 4000 Zeichen angeben."))
    assignee = None
    if action == "assign" and not assignee_id:
        raise ValidationError(_("Bitte eine Fachkraft oder „Niemand“ auswählen."))
    if action == "assign" and assignee_id != ASSIGN_NOBODY:
        try:
            assignee_id = int(assignee_id)
        except (ValueError, TypeError) as error:
            raise ValidationError(_("Bitte eine verfügbare Fachkraft auswählen.")) from error
        assignee = assignable_case_leads(request.current_facility).filter(pk=assignee_id).first()
        if assignee is None:
            raise ValidationError(_("Bitte eine verfügbare Fachkraft auswählen."))
    results = []
    for raw_id in payload["ids"]:
        identifier = UUID(raw_id)
        row = {"object_id": raw_id, "label": _("Nicht verfügbar"), "status": "error", "message": "", "url": ""}
        try:
            with transaction.atomic():
                obj = _objects(request, kind, [identifier]).get(identifier)
                if obj is not None:
                    row["label"] = _label(obj)
                    row["url"] = _object_url(kind, obj)
                refusal = _refusal(request.user, obj, action)
                if refusal:
                    raise ValidationError(refusal)
                obj = _lock_object(request, kind, obj)
                if kind == "deletion_requests" and obj is not None:
                    annotate_deletion_targets([obj], request.current_facility, request.user)
                row["label"] = _label(obj) if obj is not None else _("Nicht verfügbar")
                row["url"] = _object_url(kind, obj)
                refusal = _refusal(request.user, obj, action)
                if refusal:
                    raise ValidationError(refusal)
                if _version(obj) != payload["versions"].get(raw_id):
                    raise ValidationError(_("Der Eintrag wurde inzwischen geändert. Bitte erneut prüfen."))
                changed = _perform(request, kind, action, obj, reason, assignee)
                if changed and kind == "knowledge":
                    route = "core:knowledge_detail" if action == "archive" else "core:knowledge_edit"
                    row["url"] = reverse(route, kwargs={"pk": obj.pk})
                row.update(
                    status="done" if changed else "skipped",
                    message=_completion_message(obj, action) if changed else _("Bereits erledigt; nichts geändert."),
                )
        except ValidationError as error:
            row["message"] = "; ".join(error.messages)
        except ObjectDoesNotExist:
            row["message"] = _("Eintrag oder Antragsziel nicht mehr verfügbar. Bitte einzeln prüfen.")
        results.append(row)
    return results
