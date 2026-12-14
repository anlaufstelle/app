"""The confirmation page must describe the action and each selected row before a write."""

import pytest
from django.urls import reverse
from django.utils.translation import gettext

from core.models import DeletionRequest, KnowledgeArticle
from core.services.knowledge import archive_article
from tests.test_list_bulk_actions import selection

pytestmark = pytest.mark.django_db


def test_approval_preview_explains_deletion_but_routes_downgrades_to_individual_review(
    staff_user, lead_user, client_identified, client_qualified
):
    ordinary = DeletionRequest.objects.create(
        facility=staff_user.facility,
        target_type=DeletionRequest.TargetType.CLIENT,
        target_id=client_identified.pk,
        requested_by=staff_user,
        reason="Doppelter Eintrag",
    )
    downgrade = DeletionRequest.objects.create(
        facility=staff_user.facility,
        target_type=DeletionRequest.TargetType.CLIENT,
        target_id=client_qualified.pk,
        requested_by=staff_user,
        stage_downgrade=True,
        reason="Kontaktstufe korrigieren",
    )

    review = selection(lead_user, "deletion_requests", "approve", [ordinary, downgrade])
    eligible, refused = review["rows"]

    assert review["action"] == "approve"
    assert review["action_label"] == gettext("Genehmigen")
    for row, application in [(eligible, ordinary), (refused, downgrade)]:
        assert row["reason"] == application.reason
        assert row["target_type"] == DeletionRequest.TargetType.CLIENT.label
        assert row["url"] == reverse("core:deletion_review", kwargs={"pk": application.pk})
    assert eligible["eligible"] and eligible["effect"] and not eligible["message"]
    assert not refused["eligible"] and refused["message"]
    assert refused["effect"] == ""


def test_archive_preview_refuses_already_archived_and_revisionless_articles(lead_user, authz_knowledge_article):
    article = authz_knowledge_article
    archived = archive_article(article, lead_user, expected_revision=article.latest_revision_id)
    empty = KnowledgeArticle.objects.create(facility=lead_user.facility, document_type=article.document_type)

    review = selection(lead_user, "knowledge", "archive", [archived, empty])

    assert [row["object_id"] for row in review["rows"]] == [str(archived.pk), str(empty.pk)]
    for row in review["rows"]:
        assert not row["eligible"]
        assert row["message"]
        assert row["effect"] == ""
        assert row["reason"] == row["target_type"] == ""


@pytest.mark.parametrize(
    ("kind", "action", "fixture", "visible_field"),
    [("events", "delete", "sample_event", "reason"), ("cases", "assign", "case_open", "assignee")],
)
def test_confirmation_offers_the_input_needed_for_the_action(
    request, client, staff_user, kind, action, fixture, visible_field
):
    target = request.getfixturevalue(fixture)
    client.force_login(staff_user)
    response = client.post(
        reverse("core:list_bulk_review", kwargs={"list_kind": kind}),
        {"action": action, "selected": [str(target.pk)]},
    )
    assert response.status_code == 200
    form = response.context["form"]
    assert [field.name for field in form.visible_fields()] == [visible_field]
    if visible_field == "reason":
        assert form.fields["reason"].required
    else:
        assert form.fields["assignee"].queryset.filter(pk=staff_user.pk).exists()
