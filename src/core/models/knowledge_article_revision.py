"""A draft or published snapshot of article field values."""

import uuid

from django.conf import settings
from django.db import models

from core.models.managers import FacilityScopedManager


class KnowledgeArticleRevision(models.Model):
    objects = FacilityScopedManager()

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    facility = models.ForeignKey("core.Facility", on_delete=models.CASCADE, related_name="+")
    article = models.ForeignKey("core.KnowledgeArticle", on_delete=models.CASCADE, related_name="revisions")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True)
    data_json = models.JSONField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["article", "id"], name="knowledge_revision_article_id_uq"),
        ]

    @property
    def title(self):
        from core.services.knowledge_schema import KNOWLEDGE_TITLE

        return self.data_json[KNOWLEDGE_TITLE]

    @property
    def category(self):
        from core.services.knowledge_schema import KNOWLEDGE_CATEGORY

        return self.data_json[KNOWLEDGE_CATEGORY]

    @property
    def category_label(self):
        from core.services.knowledge import category_choices

        return category_choices(self.facility).get(self.category, self.category)

    @property
    def body(self):
        from core.services.knowledge_schema import KNOWLEDGE_BODY

        return self.data_json[KNOWLEDGE_BODY]
