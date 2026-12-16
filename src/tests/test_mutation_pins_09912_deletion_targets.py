"""Pins for the article branch of ``annotate_deletion_targets`` (``core.services.deletion``).

Source: historical survivors of the 0.99.12 checkpoint, review groups D3–D5
of ``3100-deletion/varianten.tsv`` (Refs #3100). The test classes group the
variants by scenario; 157 (review group D5) sits with the per-role titles and
64 (review group D4) with the editorial lookup of the lead. The existing
sensitivity test resolves one published article in one facility for four
roles. These pins add the cases it does not separate:

* no actor and an actor of another facility get the neutral label and no
  article, even for a lead (D3);
* the staff sees the published title, the lead the newer draft title; an
  archived article stays hidden from the staff (D4: 60, 168; D5: 157);
* a soft-deleted article and an article of an unknown protection level stay
  neutral for the lead, an unpublished draft gets the edit link, and the
  request after an article is still annotated (D5: 63, 172, 185; D4: 64).
"""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import DeletionRequest, DocumentType, KnowledgeArticle, User
from core.services.deletion import annotate_deletion_targets
from core.services.knowledge import archive_article, save_article

pytestmark = pytest.mark.django_db

PUBLISHED_TITLE = "Fachhandbuch"
DRAFT_TITLE = "Entwurf zur Dienstübergabe"
VALUES = {"artikel-titel": PUBLISHED_TITLE, "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Dienstplan"}


def _article_request(facility, article):
    return DeletionRequest(facility=facility, target_type=DeletionRequest.TargetType.ARTICLE, target_id=article.pk)


def _annotated(facility, article, user):
    request = _article_request(facility, article)
    annotate_deletion_targets([request], facility, user)
    return request


def _resolved(request):
    return request.target_label, request.target_url, request.target_article


@pytest.fixture
def published(facility, lead_user):
    return save_article(facility, lead_user, VALUES, publish=True)


@pytest.fixture
def foreign_lead(other_facility):
    return User.objects.create_user(username="foreign-lead-3100", role=User.Role.LEAD, facility=other_facility)


class TestActorOutsideTheFacility:
    """D3: ``annotate_deletion_targets`` 52 and 55."""

    def test_request_without_actor_stays_neutral(self, facility, published):
        """Mutant 52 (``articles = None``) fails on the lookup, 55 (``or``) on the
        role check of a missing actor."""
        assert _resolved(_annotated(facility, published, None)) == ("Artikel", "", None)

    def test_lead_of_another_facility_gets_no_title(self, facility, published, foreign_lead, lead_user):
        """Mutant 55 resolves the article for the foreign lead and leaks its title."""
        assert _resolved(_annotated(facility, published, foreign_lead)) == ("Artikel", "", None)
        detail = reverse("core:knowledge_detail", args=[published.pk])
        assert _resolved(_annotated(facility, published, lead_user)) == (PUBLISHED_TITLE, detail, published)


class TestRevisionPerRole:
    """``annotate_deletion_targets`` 60 and 168 (review group D4), 157 (review group D5)."""

    def test_staff_sees_published_title_and_lead_the_draft_title(self, facility, lead_user, staff_user, published):
        """Mutant 168 shows the draft title to the staff, 157 drops ``target_article``."""
        save_article(
            facility,
            lead_user,
            {**VALUES, "artikel-titel": DRAFT_TITLE},
            article=published,
            expected_revision=published.published_revision_id,
        )
        detail = reverse("core:knowledge_detail", args=[published.pk])

        staff_view = _annotated(facility, published, staff_user)
        lead_view = _annotated(facility, published, lead_user)

        assert (staff_view.target_label, staff_view.target_url) == (PUBLISHED_TITLE, detail)
        assert (lead_view.target_label, lead_view.target_url) == (DRAFT_TITLE, detail)
        assert staff_view.target_article.pk == published.pk
        assert lead_view.target_article.pk == published.pk

    def test_archived_article_is_hidden_from_the_staff(self, facility, lead_user, staff_user, published):
        """Mutant 60 sends the staff through the editorial query, which includes
        archived articles and their published title."""
        archive_article(published, lead_user, expected_revision=published.published_revision_id)
        detail = reverse("core:knowledge_detail", args=[published.pk])

        assert _resolved(_annotated(facility, published, staff_user)) == ("Artikel", "", None)
        lead_view = _annotated(facility, published, lead_user)
        assert (lead_view.target_label, lead_view.target_url) == (PUBLISHED_TITLE, detail)


class TestEditorialLookupOfTheLead:
    """``annotate_deletion_targets`` 63, 172 and 185 (review group D5), 64 (review group D4)."""

    def test_soft_deleted_article_stays_neutral_for_the_lead(self, facility, lead_user, published):
        """Mutant 63 drops ``deleted_at__isnull`` and resolves the trashed article."""
        KnowledgeArticle.objects.filter(pk=published.pk).update(deleted_at=timezone.now(), deleted_by=lead_user)

        assert _resolved(_annotated(facility, published, lead_user)) == ("Artikel", "", None)

    def test_unknown_protection_level_stays_neutral_for_the_lead(self, facility, lead_user, published):
        """Mutant 64 drops the sensitivity filter; an unknown level is fail-closed
        for every role (Refs #1991)."""
        DocumentType.objects.filter(pk=published.document_type_id).update(sensitivity="unknown")

        assert _resolved(_annotated(facility, published, lead_user)) == ("Artikel", "", None)

    def test_unpublished_draft_links_to_the_editor(self, facility, lead_user, staff_user):
        """Mutant 172 always links to the detail page."""
        draft = save_article(facility, lead_user, {**VALUES, "artikel-titel": DRAFT_TITLE})

        lead_view = _annotated(facility, draft, lead_user)

        assert (lead_view.target_label, lead_view.target_url) == (
            DRAFT_TITLE,
            reverse("core:knowledge_edit", args=[draft.pk]),
        )
        assert lead_view.target_article.pk == draft.pk
        assert _resolved(_annotated(facility, draft, staff_user)) == ("Artikel", "", None)

    def test_request_after_an_article_is_still_annotated(self, facility, lead_user, published, sample_event):
        """Mutant 185 (``break`` after the article branch) leaves the next row bare."""
        article_request = _article_request(facility, published)
        event_request = DeletionRequest(
            facility=facility, target_type=DeletionRequest.TargetType.EVENT, target_id=sample_event.pk
        )

        annotate_deletion_targets([article_request, event_request], facility, lead_user)

        assert article_request.target_label == PUBLISHED_TITLE
        assert event_request.target_label.startswith(f"{sample_event.document_type.name} — ")
        assert event_request.target_url == reverse("core:event_detail", args=[sample_event.pk])
