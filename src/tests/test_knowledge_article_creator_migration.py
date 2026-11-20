"""Recover the creator of existing articles from their first retained revision."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.services.knowledge import save_article


@pytest.mark.django_db(transaction=True)
def test_article_creator_backfill_uses_first_revision_and_preserves_unknown_author(facility, lead_user, admin_user):
    values = {"artikel-titel": "Ablauf", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Text"}
    article = save_article(facility, lead_user, values, publish=True)
    article = save_article(
        facility, admin_user, values, article=article, expected_revision=article.latest_revision_id, publish=True
    )
    unknown = save_article(facility, lead_user, values, publish=True)
    unknown.revisions.update(created_by=None)

    target = ("core", "0214_knowledge_article_creator")
    loader = MigrationExecutor(connection).loader
    previous = loader.get_migration(*target).dependencies
    leaves = loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate(previous)
        state = MigrationExecutor(connection).migrate([target])
        Article = state.apps.get_model("core", "KnowledgeArticle")
        assert Article.objects.get(pk=article.pk).created_by_id == lead_user.pk
        assert Article.objects.get(pk=unknown.pk).created_by_id is None
    finally:
        MigrationExecutor(connection).migrate(leaves)
