"""The confirmation page must describe the action and each selected row before a write."""

import re
from html import unescape

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils.translation import gettext

from core.models import AuditLog, Case, DeletionRequest, KnowledgeArticle, User
from core.services.knowledge import archive_article
from core.services.list_bulk_actions import ASSIGN_NOBODY, perform_bulk_action
from tests.test_list_bulk_actions import request_for, selection

pytestmark = pytest.mark.django_db


def _user(facility, username, role):
    return User.objects.create_user(username=username, role=role, facility=facility)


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


def _open_assignment(client, user, cases):
    client.force_login(user)
    return client.post(
        reverse("core:list_bulk_review", kwargs={"list_kind": "cases"}),
        {"action": "assign", "selected": [str(case.pk) for case in cases]},
    )


def _confirm_assignment(client, review, **data):
    return client.post(
        reverse("core:list_bulk_execute", kwargs={"list_kind": "cases"}),
        {"token": review.context["bulk"]["token"], **data},
    )


def _choice(response):
    """The opening tag of the case lead select, its labels by value, and the value a browser would submit."""
    tag, body = re.search(r'(<select name="assignee"[^>]*>)(.*?)</select>', response.content.decode(), re.S).groups()
    options = re.findall(r'<option value="([^"]*)"([^>]*)>([^<]*)</option>', body)
    marked = [value for value, attrs, _label in options if "selected" in attrs]
    return tag, {value: unescape(label) for value, _attrs, label in options}, (marked or [options[0][0]])[0]


def test_case_lead_choice_opens_without_a_default(client, staff_user, lead_user, case_open):
    """Refs #3356: neither a person nor "nobody" is preselected; both are explicit options."""
    review = _open_assignment(client, staff_user, [case_open])

    tag, labels, submitted = _choice(review)

    assert submitted == ""
    assert labels[""] == gettext("— Bitte auswählen —")
    assert labels[ASSIGN_NOBODY] == gettext("— Niemand —")
    assert str(lead_user.pk) in labels
    assert 'aria-required="true"' in tag


@pytest.mark.parametrize("data", [{}, {"assignee": ""}], ids=["absent", "empty"])
def test_missing_case_lead_choice_changes_nothing(client, staff_user, lead_user, case_open, data):
    Case.objects.filter(pk=case_open.pk).update(lead_user=lead_user)
    review = _open_assignment(client, staff_user, [case_open])
    audits = AuditLog.objects.count()

    response = _confirm_assignment(client, review, **data)

    assert "rows" not in response.context
    assert response.context["form"].errors["assignee"] == [gettext("Bitte eine Fachkraft oder „Niemand“ auswählen.")]
    assert _choice(response)[2] == ""
    case_open.refresh_from_db()
    assert case_open.lead_user_id == lead_user.pk
    assert AuditLog.objects.count() == audits


def test_confirming_again_after_an_unavailable_choice_keeps_the_leads(client, staff_user, lead_user, case_open):
    """Refs #3356: the refused person left "nobody" selected, so a second click cleared every selected case."""
    Case.objects.filter(pk=case_open.pk).update(lead_user=lead_user)
    chosen = _user(staff_user.facility, "chosen-lead", User.Role.STAFF)
    review = _open_assignment(client, staff_user, [case_open])
    User.objects.filter(pk=chosen.pk).update(is_active=False)

    refused = _confirm_assignment(client, review, assignee=str(chosen.pk))
    again = _confirm_assignment(client, refused, assignee=_choice(refused)[2])

    assert "assignee" in refused.context["form"].errors
    assert "rows" not in again.context
    case_open.refresh_from_db()
    assert case_open.lead_user_id == lead_user.pk


def test_explicit_nobody_clears_the_lead(client, staff_user, lead_user, case_open):
    Case.objects.filter(pk=case_open.pk).update(lead_user=lead_user)
    review = _open_assignment(client, staff_user, [case_open])

    response = _confirm_assignment(client, review, assignee=ASSIGN_NOBODY)

    assert [row["status"] for row in response.context["rows"]] == ["done"]
    case_open.refresh_from_db()
    assert case_open.lead_user_id is None


def test_service_refuses_a_missing_case_lead_choice_before_any_row(staff_user, lead_user, case_open):
    Case.objects.filter(pk=case_open.pk).update(lead_user=lead_user)
    token = selection(staff_user, "cases", "assign", [case_open])["token"]

    with pytest.raises(ValidationError) as refused:
        perform_bulk_action(request_for(staff_user), token)

    assert refused.value.messages == [gettext("Bitte eine Fachkraft oder „Niemand“ auswählen.")]
    case_open.refresh_from_db()
    assert case_open.lead_user_id == lead_user.pk
