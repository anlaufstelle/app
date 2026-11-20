"""Facility-scoped article search and transactional publication."""

from django.contrib.postgres.search import SearchQuery, SearchVector
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models.fields.json import KeyTextTransform
from django.utils import timezone
from django.utils.translation import gettext as _

from core.forms.knowledge import KnowledgeArticleForm
from core.models import KnowledgeArticle, KnowledgeArticleRevision
from core.services.dynamic_protection import lock_dynamic_protection
from core.services.knowledge_schema import (
    KNOWLEDGE_BODY,
    KNOWLEDGE_CATEGORY,
    KNOWLEDGE_TITLE,
    ensure_knowledge_schema,
    knowledge_category_label,
    knowledge_field_templates,
)


class KnowledgeConflictError(ValidationError):
    """The edit is based on an outdated revision."""


def published_articles(facility, *, query=""):
    title = KeyTextTransform(KNOWLEDGE_TITLE, "published_revision__data_json")
    articles = (
        KnowledgeArticle.objects.for_facility(facility)
        .filter(archived_at__isnull=True, published_revision__published_at__isnull=False)
        .select_related("published_revision")
        .order_by(title, "pk")
    )
    if query := query.strip()[:200]:
        articles = articles.alias(
            terms=SearchVector(
                title,
                KeyTextTransform(KNOWLEDGE_BODY, "published_revision__data_json"),
                config="simple",
            )
        ).filter(terms=SearchQuery(query, config="simple"))
    return articles


def category_choices(facility):
    category = next(field for field in knowledge_field_templates(facility) if field.slug == KNOWLEDGE_CATEGORY)
    return {
        option["slug"]: knowledge_category_label(option["slug"], option["label"]) for option in category.options_json
    }


def _assert_editor(facility_id, user):
    if not getattr(user, "is_lead_or_admin", False) or user.facility_id != facility_id:
        raise PermissionDenied


def _locked_article(facility_id, article_id, expected_revision):
    article = (
        KnowledgeArticle.objects.for_facility(facility_id)
        .select_for_update()
        .filter(pk=article_id, archived_at__isnull=True)
        .first()
    )
    if article is None or article.latest_revision_id != expected_revision:
        raise KnowledgeConflictError(_("Der Artikel wurde inzwischen geändert. Öffnen Sie den aktuellen Stand erneut."))
    return article


@transaction.atomic
def save_article(facility, user, values, *, article=None, expected_revision=None, publish=False):
    _assert_editor(facility.pk, user)
    if article is None:
        if expected_revision is not None:
            raise KnowledgeConflictError(
                _("Der Artikel wurde inzwischen geändert. Öffnen Sie den aktuellen Stand erneut.")
            )
        document_type = ensure_knowledge_schema(facility)
        article = KnowledgeArticle(facility=facility, document_type=document_type)
    else:
        lock_dynamic_protection(facility.pk)
        article = _locked_article(facility.pk, article.pk, expected_revision)

    form = KnowledgeArticleForm(values, facility=facility, revision=article.latest_revision)
    if not form.is_valid():
        raise ValidationError(_("Die Artikelfelder haben sich geändert. Prüfen Sie Ihre Eingaben."))
    if article._state.adding:
        article.save()
    previous_draft_id = article.draft_revision_id
    revision = KnowledgeArticleRevision.objects.create(
        article=article,
        facility=facility,
        created_by=user,
        data_json=form.values,
        published_at=timezone.now() if publish else None,
    )
    if publish:
        article.draft_revision = None
        article.published_revision = revision
    else:
        article.draft_revision = revision
    article.save(update_fields=["draft_revision", "published_revision"])
    if previous_draft_id is not None:
        article.revisions.filter(pk=previous_draft_id, published_at__isnull=True).delete()
    return article


@transaction.atomic
def archive_article(article, user, *, expected_revision):
    _assert_editor(article.facility_id, user)
    article = _locked_article(article.facility_id, article.pk, expected_revision)
    article.archived_at = timezone.now()
    article.save(update_fields=["archived_at"])
    return article


@transaction.atomic
def reactivate_article(article, user, *, expected_archived_at):
    _assert_editor(article.facility_id, user)
    article = (
        KnowledgeArticle.objects.for_facility(article.facility_id)
        .select_for_update()
        .filter(pk=article.pk, archived_at=expected_archived_at)
        .first()
    )
    if article is None or article.archived_at is None:
        raise KnowledgeConflictError(_("Der Artikel wurde inzwischen geändert. Öffnen Sie den aktuellen Stand erneut."))
    article.archived_at = None
    article.save(update_fields=["archived_at"])
