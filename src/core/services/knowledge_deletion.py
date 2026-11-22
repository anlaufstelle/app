"""Facility-scoped article trash and four-eyes deletion workflow."""

from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.utils.translation import gettext as _

from core.models import AuditLog, DeletionRequest, KnowledgeArticle
from core.services.audit import audit_event
from core.services.deletion import eligible_deletion_confirmers
from core.services.dynamic_protection import lock_dynamic_protection
from core.services.knowledge import KnowledgeConflictError
from core.services.knowledge_holds import articles_without_hold, assert_article_unheld
from core.services.system.settings import lock_current_settings


def pending_article_request(article):
    return (
        DeletionRequest.objects.for_facility(article.facility_id)
        .filter(
            target_type=DeletionRequest.TargetType.ARTICLE,
            target_id=article.pk,
            status=DeletionRequest.Status.PENDING,
        )
        .first()
    )


def _request_audit(deletion_request, user, action):
    audit_event(
        action=action,
        user=user,
        facility=deletion_request.facility,
        target_type="DeletionRequest",
        target_id=str(deletion_request.pk),
        detail={"target_article": str(deletion_request.target_id)},
    )


def _article_audit(article, user, action, trigger):
    audit_event(
        action=action,
        user=user,
        facility=article.facility,
        target_type=DeletionRequest.TargetType.ARTICLE,
        target_id=str(article.pk),
        detail={"trigger": trigger},
    )


def _move_to_trash(article, user, trigger):
    assert_article_unheld(article)
    article.deleted_at = timezone.now()
    article.deleted_by = user
    article.save(update_fields=["deleted_at", "deleted_by"])
    _article_audit(article, user, AuditLog.Action.KNOWLEDGE_TRASHED, trigger)


@transaction.atomic
def delete_article(article, user, *, requires_approval, reason=""):
    if not user.is_lead_or_admin or user.facility_id != article.facility_id:
        raise PermissionDenied

    settings = lock_current_settings(article.facility)
    locked = (
        KnowledgeArticle.objects.for_facility(article.facility_id)
        .select_for_update()
        .filter(pk=article.pk, deleted_at__isnull=True)
        .first()
    )
    if (
        locked is None
        or locked.latest_revision_id != article.latest_revision_id
        or locked.archived_at != article.archived_at
        or settings is None
        or settings.knowledge_deletion_requires_approval != requires_approval
    ):
        raise KnowledgeConflictError(_("Die Löschbedingungen haben sich geändert. Öffnen Sie den Artikel erneut."))
    if pending_article_request(locked):
        raise ValidationError(_("Für diesen Artikel ist bereits ein Löschantrag offen."))
    if not requires_approval:
        _move_to_trash(locked, user, "manual")
        return

    assert_article_unheld(locked)
    reason = reason.strip()
    if not reason or len(reason) > 4000:
        raise ValidationError(_("Bitte eine Begründung mit höchstens 4000 Zeichen angeben."))
    if not eligible_deletion_confirmers(locked.facility_id, exclude_user=user).exists():
        raise ValidationError(_("Für diesen Löschantrag fehlt eine zweite Person mit Löschbestätigung."))
    deletion_request = DeletionRequest.objects.create(
        facility_id=locked.facility_id,
        target_type=DeletionRequest.TargetType.ARTICLE,
        target_id=locked.pk,
        requested_by=user,
        reason=reason,
    )
    _request_audit(deletion_request, user, AuditLog.Action.DELETION_REQUESTED)


def lock_article_then_deletion_request(deletion_request):
    facility_id = deletion_request.facility_id
    lock_dynamic_protection(facility_id)
    article = (
        KnowledgeArticle.objects.for_facility(facility_id)
        .select_for_update()
        .filter(pk=deletion_request.target_id, deleted_at__isnull=True)
        .first()
    )
    request = DeletionRequest.objects.for_facility(facility_id).select_for_update().get(pk=deletion_request.pk)
    return article, request


def article_review_version(article, deletion_request_id):
    snapshot = (
        deletion_request_id,
        article.pk,
        article.draft_revision_id,
        article.published_revision_id,
        article.archived_at,
    )
    return salted_hmac("article-deletion-review", str(snapshot), algorithm="sha256").hexdigest()


@transaction.atomic
def review_article_deletion(deletion_request, reviewer, *, approve, expected_version=None):
    if not reviewer.can_confirm_deletion or reviewer.facility_id != deletion_request.facility_id:
        raise PermissionDenied
    if deletion_request.target_type != DeletionRequest.TargetType.ARTICLE:
        raise ValidationError(_("Dieser Antrag betrifft keinen Artikel."))
    article, deletion_request = lock_article_then_deletion_request(deletion_request)
    if deletion_request.requested_by_id == reviewer.pk:
        raise ValidationError(_("Eigene Anträge benötigen eine andere berechtigte Person."))
    if deletion_request.status != DeletionRequest.Status.PENDING:
        raise ValidationError(_("Dieser Antrag ist nicht mehr offen."))
    if approve:
        if article is None:
            raise ValidationError(_("Der Artikel ist nicht mehr verfügbar."))
        # Bulk approval has already compared its preview under the same lock.
        if expected_version is not None and expected_version != article_review_version(article, deletion_request.pk):
            raise KnowledgeConflictError(_("Der Eintrag wurde inzwischen geändert. Bitte erneut prüfen."))
        _move_to_trash(article, reviewer, "deletion_approved")
    deletion_request.status = DeletionRequest.Status.APPROVED if approve else DeletionRequest.Status.REJECTED
    deletion_request.reviewed_by = reviewer
    deletion_request.reviewed_at = timezone.now()
    deletion_request.save(update_fields=["status", "reviewed_by", "reviewed_at"])
    action = AuditLog.Action.DELETION_APPROVED if approve else AuditLog.Action.DELETION_REJECTED
    _request_audit(deletion_request, reviewer, action)


def _locked_trash_entry(article, user, expected_deleted_at):
    if not user.is_facility_admin or user.facility_id != article.facility_id:
        raise PermissionDenied
    lock_dynamic_protection(article.facility_id)
    locked = (
        KnowledgeArticle.objects.for_facility(article.facility_id)
        .select_for_update()
        .filter(pk=article.pk, deleted_at=expected_deleted_at, deleted_at__isnull=False)
        .first()
    )
    if locked is None:
        raise KnowledgeConflictError(_("Der Papierkorbeintrag hat sich geändert. Öffnen Sie den Papierkorb erneut."))
    assert_article_unheld(locked)
    return locked


@transaction.atomic
def restore_article(article, user, *, expected_deleted_at):
    locked = _locked_trash_entry(article, user, expected_deleted_at)
    locked.deleted_at = None
    locked.deleted_by = None
    locked.save(update_fields=["deleted_at", "deleted_by"])
    _article_audit(locked, user, AuditLog.Action.KNOWLEDGE_RESTORED, "manual")
    return locked


def _purge(article, user, trigger):
    _article_audit(article, user, AuditLog.Action.KNOWLEDGE_PURGED, trigger)
    article.delete()


@transaction.atomic
def purge_article(article, user, *, expected_deleted_at):
    locked = _locked_trash_entry(article, user, expected_deleted_at)
    _purge(locked, user, "manual")


def _expired_articles(facility, now, days):
    articles = articles_without_hold(facility)
    if not 1 <= days < now.toordinal():
        return articles.none()
    return articles.filter(deleted_at__lte=now - timedelta(days=days))


@transaction.atomic
def _purge_expired_article(facility, article_id, now):
    settings = lock_current_settings(facility)
    if settings is None:
        return False
    article = (
        _expired_articles(facility, now, settings.knowledge_trash_days)
        .select_for_update()
        .filter(pk=article_id)
        .first()
    )
    if article is None:
        return False
    _purge(article, None, "trash_days_expired")
    return True


def purge_expired_articles(facility, settings, now, dry_run):
    candidates = _expired_articles(facility, now, settings.knowledge_trash_days)
    if dry_run:
        return candidates.count()
    ids = list(candidates.order_by("pk").values_list("pk", flat=True))
    return sum(_purge_expired_article(facility, article_id, now) for article_id in ids)
