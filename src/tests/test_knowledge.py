"""Knowledgebase storage, publication and facility isolation (Refs #94)."""

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction

from core.forms.knowledge import KnowledgeArticleForm
from core.models import KnowledgeArticle, KnowledgeArticleRevision
from core.services.knowledge import KnowledgeConflictError, archive_article, published_articles, save_article
from core.services.knowledge_schema import ensure_knowledge_schema
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = pytest.mark.django_db


def _values(title="Checkliste", body="Eine Anleitung für den Empfang"):
    return {
        "artikel-titel": title,
        "artikel-kategorie": "ablaeufe",
        "artikel-inhalt": body,
    }


def test_only_current_published_revision_is_listed_and_searchable(facility, lead_user):
    article = save_article(facility, lead_user, _values("Erste"), publish=True)
    first = article.published_revision
    article = save_article(
        facility, lead_user, _values("Überarbeitet", "Sitzungsraum"), article=article, expected_revision=first.pk
    )

    assert article.draft_revision.data_json == _values("Überarbeitet", "Sitzungsraum")
    assert published_articles(facility, lead_user, query="Empfang").get().published_revision_id == first.pk
    assert not published_articles(facility, lead_user, query="Sitzungsraum").exists()

    article = save_article(
        facility,
        lead_user,
        article.latest_revision.data_json,
        article=article,
        expected_revision=article.latest_revision.pk,
        publish=True,
    )
    assert article.draft_revision is None
    assert (
        published_articles(facility, lead_user, query="Sitzungsraum").get().published_revision.title == "Überarbeitet"
    )
    assert not published_articles(facility, lead_user, query="Empfang").exists()
    assert list(article.revisions.order_by("created_at").values_list("data_json", flat=True)) == [
        _values("Erste"),
        _values("Überarbeitet", "Sitzungsraum"),
    ]


def test_article_creator_survives_replacing_the_first_draft(facility, lead_user, admin_user):
    article = save_article(facility, lead_user, _values())
    first_draft = article.draft_revision_id
    article = save_article(
        facility, admin_user, _values(), article=article, expected_revision=first_draft, publish=True
    )
    article.refresh_from_db()

    assert article.created_by_id == lead_user.pk
    assert article.published_revision.created_by_id == admin_user.pk
    assert not article.revisions.filter(pk=first_draft).exists()


def test_stale_edit_and_archive_preserve_latest_revision(facility, lead_user):
    article = save_article(facility, lead_user, _values(), publish=True)
    first = article.latest_revision.pk
    updated = save_article(facility, lead_user, _values("Neuer Titel"), article=article, expected_revision=first)
    with pytest.raises(KnowledgeConflictError):
        save_article(facility, lead_user, _values("Veraltet"), article=article, expected_revision=first)
    with pytest.raises(KnowledgeConflictError):
        archive_article(article, lead_user, expected_revision=first)
    article.refresh_from_db()
    assert article.latest_revision_id == updated.latest_revision_id

    archive_article(article, lead_user, expected_revision=updated.latest_revision_id)
    assert not published_articles(facility, lead_user).exists()
    with pytest.raises(KnowledgeConflictError):
        save_article(
            facility, lead_user, _values(), article=article, expected_revision=updated.latest_revision_id, publish=True
        )


def test_other_facility_and_non_editors_are_refused(facility, other_facility, lead_user, staff_user):
    article = save_article(facility, lead_user, _values(), publish=True)
    assert not published_articles(other_facility, lead_user).exists()
    with pytest.raises(PermissionDenied):
        save_article(other_facility, lead_user, _values())
    with pytest.raises(PermissionDenied):
        archive_article(article, staff_user, expected_revision=article.latest_revision_id)


def test_forms_read_core_templates_and_validate_values(facility, lead_user):
    assert not facility.document_types.exists()
    empty = KnowledgeArticleForm(facility=facility)
    assert tuple(empty.fields) == ("revision", "artikel-titel", "artikel-kategorie", "artikel-inhalt")
    assert not facility.document_types.exists()
    invalid = KnowledgeArticleForm({**_values(), "artikel-kategorie": "unknown"}, facility=facility)
    assert not invalid.is_valid()
    form = KnowledgeArticleForm({**_values(), "facility": "untrusted"}, facility=facility)
    assert form.is_valid()
    assert form.values == _values()
    article = save_article(facility, lead_user, form.values)
    assert not published_articles(facility, lead_user).exists()
    form = KnowledgeArticleForm(facility=facility, revision=article.draft_revision)
    assert form["artikel-titel"].value() == "Checkliste"
    assert form["revision"].value() == str(article.draft_revision_id)


def test_markdown_keeps_indentation(facility):
    values = _values(body="    Beispiel\n")
    form = KnowledgeArticleForm(values, facility=facility)
    assert form.is_valid()
    assert form.values == values
    assert not KnowledgeArticleForm(_values(body=" "), facility=facility).is_valid()


def test_seed_flush_removes_articles_and_their_protected_schema(facility, lead_user, settings):
    from core.models import DocumentType, FieldTemplate
    from core.seed.flush import flush_seed_data

    settings.AUDIT_HWM_PATH = ""
    article = save_article(facility, lead_user, _values(), publish=True)

    flush_seed_data()

    assert not KnowledgeArticle.objects.filter(pk=article.pk).exists()
    assert not KnowledgeArticleRevision.objects.filter(article=article).exists()
    assert not DocumentType.objects.filter(pk=article.document_type_id).exists()
    assert not FieldTemplate.objects.filter(facility=facility, slug__in=_values()).exists()


def test_revision_cannot_be_assigned_to_another_article(facility, lead_user):
    first = save_article(facility, lead_user, _values("Erste"), publish=True)
    second = save_article(facility, lead_user, _values("Zweite"), publish=True)
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        KnowledgeArticle.objects.filter(pk=second.pk).update(published_revision=first.published_revision)
        cursor.execute("SET CONSTRAINTS knowledge_published_revision_owner IMMEDIATE")
    assert second.revisions.get() == second.published_revision


def test_revision_cannot_use_another_facility(facility, other_facility, lead_user):
    article = save_article(facility, lead_user, _values())
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        KnowledgeArticleRevision.objects.filter(pk=article.draft_revision_id).update(facility=other_facility)
        cursor.execute("SET CONSTRAINTS knowledge_revision_article_facility IMMEDIATE")


def test_article_cannot_use_another_facility_document_type(facility, other_facility, lead_user):
    article = save_article(facility, lead_user, _values())
    wrong_type = ensure_knowledge_schema(other_facility)
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        KnowledgeArticle.objects.filter(pk=article.pk).update(document_type=wrong_type)
        cursor.execute("SET CONSTRAINTS knowledge_document_type_facility IMMEDIATE")


def test_both_tables_enforce_facility_rls(facility, other_facility, lead_user, rls_test_role):  # noqa: F811
    with as_rls_role(rls_test_role, facility.pk):
        article = save_article(facility, lead_user, _values(), publish=True)
        assert published_articles(facility, lead_user).get().published_revision.title == "Checkliste"

    with as_rls_role(rls_test_role, other_facility.pk):
        assert not KnowledgeArticle.objects.filter(pk=article.pk).exists()
        assert not KnowledgeArticleRevision.objects.filter(article=article).exists()
