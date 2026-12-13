"""Legal hold on request lists and reviews (Refs #3169).

Rectification, deletion, merge and article requests show the shared text
status when their target is under an effective hold, direct or inherited, and
no longer offer the approval that the service refuses; rejection stays.
"""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Client, DeletionRequest, LegalHold, Settings
from core.retention.legal_holds import create_hold_for_target
from core.services.knowledge import save_article
from tests.test_legal_hold_list_marking import EXPECTED, MARKER, SECRET, get, hold, markers

pytestmark = pytest.mark.django_db

ARTICLE_VALUES = {"artikel-titel": "Rufbereitschaft", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Ablauf"}


def _held(kind, client_identified, case_event):
    return {"Client": client_identified, "Case": case_event.case, "Event": case_event}[kind]


def _person(facility, user, pseudonym):
    return Client.objects.create(
        facility=facility, contact_stage=Client.ContactStage.IDENTIFIED, pseudonym=pseudonym, created_by=user
    )


# --- Berichtigung -------------------------------------------------------------


@pytest.mark.parametrize("kind", ["Client", "Case", "Event"])
@pytest.mark.parametrize("role", ["lead_user", "admin_user"])
def test_rectification_review_marks_the_hold_and_offers_only_rejection(
    client, request, facility, admin_user, client_identified, case_event, rectification_request, kind, role
):
    user = request.getfixturevalue(role)
    url = reverse("core:rectification_review", kwargs={"pk": rectification_request.pk})
    before = get(client, user, url)
    assert MARKER not in before
    assert 'value="approve"' in before and 'value="reject"' in before

    held = hold(facility, admin_user, _held(kind, client_identified, case_event))
    content = get(client, user, url)
    assert "Aufbewahrungssperre (Legal Hold)" in content and "Schreibgeschützt" in content
    assert 'value="approve"' not in content
    assert 'value="reject"' in content

    LegalHold.objects.filter(pk=held.pk).update(dismissed_at=timezone.now())
    assert 'value="approve"' in get(client, user, url)


def test_rectification_review_ignores_a_hold_of_another_facility(
    client, facility, second_facility, admin_user, lead_user, client_identified, rectification_request
):
    LegalHold.objects.create(
        facility=second_facility, target_type="Client", target_id=client_identified.pk, created_by=admin_user
    )
    content = get(client, lead_user, reverse("core:rectification_review", kwargs={"pk": rectification_request.pk}))
    assert MARKER not in content
    assert 'value="approve"' in content


@pytest.mark.parametrize("kind", ["Client", "Case", "Event"])
def test_rectification_list_marks_only_held_targets(
    client, facility, admin_user, lead_user, staff_user, client_identified, case_event, rectification_request, kind
):
    from core.services.client.rectification import request_rectification
    from tests._standard_text import text_path

    other = _person(facility, staff_user, "Frei-3169")
    request_rectification(other, staff_user, text_path(other), "Neuer Wert", "Begründung")
    url = reverse("core:rectification_list")
    before = get(client, lead_user, url)
    assert markers(before) == []
    assert other.pseudonym in before

    hold(facility, admin_user, _held(kind, client_identified, case_event))
    assert markers(get(client, lead_user, url)) == [EXPECTED]


# --- Löschantragsliste ----------------------------------------------------------


@pytest.mark.parametrize(
    ("target", "held"),
    [
        ("client", "client"),
        ("client", "case"),
        ("client", "event"),
        ("case", "case"),
        ("case", "client"),
        ("event", "event"),
        ("event", "case"),
        ("merge", "merge_target"),
    ],
)
def test_deletion_request_list_marks_held_targets(
    client, facility, admin_user, staff_user, client_identified, case_open, case_event, target, held
):
    merge_target = _person(facility, staff_user, "Ziel-3169")
    free = _person(facility, staff_user, "Frei-3169")
    record = {"client": client_identified, "case": case_open, "event": case_event}.get(target, client_identified)
    DeletionRequest.objects.create(
        facility=facility,
        target_type=type(record).__name__,
        target_id=record.pk,
        reason="Antrag",
        requested_by=staff_user,
        merge_into=merge_target if target == "merge" else None,
    )
    DeletionRequest.objects.create(
        facility=facility, target_type="Client", target_id=free.pk, reason="Antrag", requested_by=staff_user
    )
    url = reverse("core:deletion_request_list")
    before = get(client, admin_user, url)
    assert markers(before) == []
    assert free.pseudonym in before

    held_record = {"client": client_identified, "case": case_open, "event": case_event}.get(held, merge_target)
    hold(facility, admin_user, held_record)
    content = get(client, admin_user, url)
    assert markers(content) == [EXPECTED]
    assert free.pseudonym in content


def test_deletion_request_list_ignores_a_hold_of_another_facility(
    client, facility, second_facility, admin_user, staff_user, client_identified
):
    DeletionRequest.objects.create(
        facility=facility, target_type="Client", target_id=client_identified.pk, reason="A", requested_by=staff_user
    )
    LegalHold.objects.create(
        facility=second_facility, target_type="Client", target_id=client_identified.pk, created_by=admin_user
    )
    assert markers(get(client, admin_user, reverse("core:deletion_request_list"))) == []


# --- Artikel-Löschantrag und geschützte Artikelliste ----------------------------


def _article_hold(facility, admin_user, article):
    Settings.objects.for_facility(facility).update(legal_hold_article_enabled=True)
    return create_hold_for_target(
        facility,
        target_type=DeletionRequest.TargetType.ARTICLE,
        target_id=article.pk,
        user=admin_user,
        reason=SECRET,
        review_on=timezone.localdate(),
    )


def test_article_review_marks_the_hold_and_offers_only_rejection(client, facility, admin_user, lead_user, settings_obj):
    article = save_article(facility, lead_user, ARTICLE_VALUES)
    request = DeletionRequest.objects.create(
        facility=facility,
        target_type=DeletionRequest.TargetType.ARTICLE,
        target_id=article.pk,
        requested_by=lead_user,
        reason="Veraltet",
    )
    url = reverse("core:deletion_review", args=[request.pk])
    before = get(client, admin_user, url)
    assert MARKER not in before
    assert 'value="approve"' in before

    _article_hold(facility, admin_user, article)
    content = get(client, admin_user, url)
    assert "Aufbewahrungssperre (Legal Hold)" in content and "Schreibgeschützt" in content
    assert 'value="approve"' not in content
    assert 'value="reject"' in content


def test_article_hold_list_marks_every_held_article(client, facility, admin_user, lead_user, settings_obj):
    first = save_article(facility, lead_user, ARTICLE_VALUES)
    second = save_article(facility, lead_user, {**ARTICLE_VALUES, "artikel-titel": "Schichtwechsel"})
    _article_hold(facility, admin_user, first)
    _article_hold(facility, admin_user, second)
    assert markers(get(client, admin_user, reverse("core:knowledge_hold_list"))) == [EXPECTED] * 2


# --- Zusammenführung ----------------------------------------------------------


@pytest.mark.parametrize("held", ["source", "target", "target_case", None])
@pytest.mark.parametrize(
    ("role", "submit"), [("lead_user", "merge-direct-submit"), ("staff_user", "merge-request-submit")]
)
def test_merge_confirmation_marks_a_held_person_and_offers_no_submit(
    client, request, facility, admin_user, staff_user, client_identified, held, role, submit
):
    from core.models import Case

    target = _person(facility, staff_user, "Ziel-3169")
    record = {
        "source": client_identified,
        "target": target,
        "target_case": Case.objects.create(facility=facility, client=target, title="Z", created_by=staff_user),
    }.get(held)
    if record is not None:
        hold(facility, admin_user, record)
    url = reverse("core:client_merge", kwargs={"pk": client_identified.pk}) + f"?target={target.pk}"
    content = get(client, request.getfixturevalue(role), url)
    assert (MARKER in content) is (held is not None)
    assert (f'data-testid="{submit}"' in content) is (held is None)


def test_merge_search_marks_held_candidates(client, facility, admin_user, staff_user, client_identified):
    held = _person(facility, staff_user, "Kandidat-Gesperrt")
    free = _person(facility, staff_user, "Kandidat-Frei")
    hold(facility, admin_user, held)
    url = reverse("core:client_merge", kwargs={"pk": client_identified.pk}) + "?q=Kandidat"
    content = get(client, staff_user, url, HTTP_HX_REQUEST="true")
    assert held.pseudonym in content and free.pseudonym in content
    assert markers(content) == [EXPECTED]
