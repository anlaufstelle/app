"""Identity and publication metadata for a knowledge article."""

import uuid

from django.conf import settings
from django.db import models

from core.models.managers import FacilityScopedManager


class KnowledgeArticle(models.Model):
    objects = FacilityScopedManager()

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    facility = models.ForeignKey("core.Facility", on_delete=models.CASCADE, related_name="knowledge_articles")
    document_type = models.ForeignKey("core.DocumentType", on_delete=models.RESTRICT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    draft_revision = models.ForeignKey(
        "core.KnowledgeArticleRevision", on_delete=models.SET_NULL, null=True, related_name="+"
    )
    published_revision = models.ForeignKey(
        "core.KnowledgeArticleRevision", on_delete=models.SET_NULL, null=True, related_name="+"
    )
    archived_at = models.DateTimeField(null=True)
    deleted_at = models.DateTimeField(null=True)
    deleted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")

    class Meta:
        indexes = [
            models.Index(
                fields=["facility", "deleted_at"],
                condition=models.Q(deleted_at__isnull=False),
                name="knowledge_article_trash_idx",
            ),
        ]
        constraints = [
            models.UniqueConstraint(fields=["id", "facility"], name="knowledge_article_id_facility_uq"),
            models.CheckConstraint(
                condition=~models.Q(draft_revision=models.F("published_revision")),
                name="knowledge_distinct_revisions",
            ),
        ]

    @property
    def latest_revision_id(self):
        return self.draft_revision_id or self.published_revision_id

    @property
    def latest_revision(self):
        return self.draft_revision or self.published_revision
