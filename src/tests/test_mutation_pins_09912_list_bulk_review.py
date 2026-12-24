"""Pins for changes between review and execution of a bulk action.

Source: surviving variants of the release-0.99.12 checkpoint in
``core.services.list_bulk_actions`` (Refs #3100). Each refused row is compared
as a whole, so a lost label, address or message is visible. Covered:

* a deletion request, its target, a person or a contact changed after the
  review is refused and stays untouched, a second valid row still succeeds;
* the review names the exact effect of a deletion, a request or a rejection;
* a deletion without a usable reason is refused before any row;
* foreign, missing and other people's records give a fixed, neutral row;
* the row locks name person, record and request in the canonical order.
"""

from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from core.models import Client, DeletionRequest, Event, KnowledgeArticle, KnowledgeArticleRevision
from core.services import list_bulk_actions
from core.services.knowledge import save_article
from core.services.list_bulk_actions import perform_bulk_action, prepare_bulk_action
from tests._row_lock_helpers import mitschnitt
from tests.test_list_bulk_actions import request_for, selection

pytestmark = pytest.mark.django_db

UNAVAILABLE = "Nicht verfügbar"
ENTRY_UNAVAILABLE = "Eintrag nicht verfügbar."
CHANGED = "Der Eintrag wurde inzwischen geändert. Bitte erneut prüfen."
BINDING_CHANGED = "Die Zuordnung hat sich geändert. Bitte erneut auswählen."
REVIEW_SINGLY = "Diese Antragsart muss einzeln geprüft werden."
REASON_REQUIRED = "Bitte eine Begründung mit höchstens 4000 Zeichen angeben."
REQUEST_EFFECT = "Löschantrag stellen; eine andere berechtigte Person muss entscheiden."
CONTACT_EFFECT = "Kontakt unwiderruflich löschen, einschließlich Nutzdaten und Anhängen."
TRASH_EFFECT = "Person oder Fall in den Papierkorb legen; die endgültige Tilgung folgt dem Aufbewahrungsweg."
ARTICLE_EFFECT = "Artikel in den Papierkorb verschieben."


def _request(user, target_type, target_id, **extra):
    return DeletionRequest.objects.create(
        facility=user.facility,
        target_type=target_type,
        target_id=target_id,
        requested_by=user,
        reason="Antrag",
        **extra,
    )


def _article(user, title, *, publish=True):
    values = {"artikel-titel": title, "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Ablauf"}
    return save_article(user.facility, user, values, publish=publish)


def _refused(obj, label, message, url):
    return {"object_id": str(obj.pk), "label": label, "status": "error", "message": message, "url": url}


def _review_url(deletion_request):
    return reverse("core:deletion_review", kwargs={"pk": deletion_request.pk})


def _other_revision(article):
    return KnowledgeArticleRevision.objects.create(
        article=article, facility=article.facility, data_json=dict(article.latest_revision.data_json)
    )


@pytest.mark.parametrize("change", ["trashed", "archived", "new_draft", "other_publication"])
def test_article_changed_after_the_review_is_not_deleted(staff_user, lead_user, client_identified, change):
    """``_version`` 4, 9–14 drop a part of the article state; ``perform_bulk_action`` 125, 140–142, 144, 160–163."""
    article = _article(lead_user, "Dienstübergabe")
    changed = _request(staff_user, "KnowledgeArticle", article.pk)
    valid = _request(staff_user, "Client", client_identified.pk)
    token = selection(lead_user, "deletion_requests", "approve", [changed, valid])["token"]
    now = timezone.now()
    update = {
        "trashed": lambda: {"deleted_at": now},
        "archived": lambda: {"archived_at": now},
        "new_draft": lambda: {"draft_revision": _other_revision(article)},
        "other_publication": lambda: {"published_revision": _other_revision(article)},
    }[change]()
    KnowledgeArticle.objects.filter(pk=article.pk).update(**update)

    refused, done = perform_bulk_action(request_for(lead_user), token)

    label = "Artikel" if change == "trashed" else "Dienstübergabe"
    assert refused == _refused(changed, label, CHANGED, _review_url(changed))
    # ``perform_bulk_action`` 178 replaces the address of every finished row.
    assert (done["status"], done["url"]) == ("done", _review_url(valid))
    changed.refresh_from_db()
    article.refresh_from_db()
    assert changed.status == DeletionRequest.Status.PENDING
    assert (article.deleted_at is None) == (change != "trashed")


@pytest.mark.parametrize("change", ["target_trashed", "other_target", "merge_removed"])
def test_person_request_changed_after_the_review_is_not_approved(
    staff_user, lead_user, client_identified, client_qualified, change
):
    """``_version`` 29 drops the trash state, 37 the target, 39 the merge target of the request."""
    # Equal timestamps: only the changed value itself can tell the states apart.
    Client.objects.filter(pk=client_qualified.pk).update(updated_at=client_identified.updated_at)
    merge = {"merge_into": client_qualified} if change == "merge_removed" else {}
    deletion_request = _request(staff_user, "Client", client_identified.pk, **merge)
    token = selection(lead_user, "deletion_requests", "approve", [deletion_request])["token"]
    rows = DeletionRequest.objects.filter(pk=deletion_request.pk)
    if change == "target_trashed":
        Client.objects.filter(pk=client_identified.pk).update(is_deleted=True)
    elif change == "other_target":
        rows.update(target_id=client_qualified.pk)
    else:
        rows.update(merge_into=None)
    people = Client.objects.filter(pk__in=[client_identified.pk, client_qualified.pk]).order_by("pk")
    before = list(people.values_list("pk", "is_deleted"))

    (row,) = perform_bulk_action(request_for(lead_user), token)

    assert (row["status"], row["message"]) == ("error", CHANGED)
    assert rows.get().status == DeletionRequest.Status.PENDING
    assert list(people.values_list("pk", "is_deleted")) == before


def test_contact_edited_after_the_review_is_not_deleted(staff_user, sample_event):
    """``_version`` 41 ignores the time of the last change."""
    token = selection(staff_user, "events", "delete", [sample_event])["token"]
    sample_event.data_json = {"dauer": 45}
    sample_event.save()

    (row,) = perform_bulk_action(request_for(staff_user), token, reason="Fehleintrag")

    sample_event.refresh_from_db()
    assert (row["status"], row["message"]) == ("error", CHANGED)
    assert not sample_event.is_deleted


def test_person_edited_after_the_review_gets_no_deletion_request(staff_user, client_identified):
    """``_version`` 44 and 45 ignore the time of the last change."""
    token = selection(staff_user, "clients", "request_delete", [client_identified])["token"]
    client_identified.pseudonym = "Nach der Prüfung"
    client_identified.save()

    (row,) = perform_bulk_action(request_for(staff_user), token, reason="Auf Wunsch")

    url = reverse("core:client_detail", kwargs={"pk": client_identified.pk})
    assert row == _refused(client_identified, "Nach der Prüfung", CHANGED, url)
    assert not DeletionRequest.objects.exists()


def test_unknown_request_type_is_left_to_the_individual_review(staff_user, lead_user):
    """``_version`` 25 reads a missing target model, ``_refusal`` 37–40 alter the message."""
    unknown = _request(staff_user, "Unknown", uuid4())
    prepared = selection(lead_user, "deletion_requests", "approve", [unknown])

    (preview,) = prepared["rows"]
    assert (preview["eligible"], preview["message"], preview["effect"]) == (False, REVIEW_SINGLY, "")
    (row,) = perform_bulk_action(request_for(lead_user), prepared["token"])
    assert (row["status"], row["message"], row["url"]) == ("error", REVIEW_SINGLY, _review_url(unknown))
    unknown.refresh_from_db()
    assert unknown.status == DeletionRequest.Status.PENDING


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_request_review_names_the_effect_for_each_target(
    staff_user, lead_user, client_identified, case_open, sample_event, authz_knowledge_article, action
):
    """``_effect`` 23–27, 29–36, 38–40, 42–45 mix up or alter the effect of an approval."""
    requests = [
        _request(staff_user, "Client", client_identified.pk),
        _request(staff_user, "Case", case_open.pk),
        _request(staff_user, "Event", sample_event.pk),
        _request(staff_user, "KnowledgeArticle", authz_knowledge_article.pk),
    ]

    rows = selection(lead_user, "deletion_requests", action, requests)["rows"]

    assert all(row["eligible"] for row in rows)
    expected = [TRASH_EFFECT, TRASH_EFFECT, CONTACT_EFFECT, ARTICLE_EFFECT] if action == "approve" else [""] * 4
    assert [row["effect"] for row in rows] == expected


def test_contact_and_person_review_tell_deletion_from_request(
    staff_user, client_identified, client_qualified, doc_type_contact, sample_event
):
    """``_effect`` 18–21, 29–31."""
    needs_request = Event.objects.create(
        facility=staff_user.facility,
        client=client_qualified,
        document_type=doc_type_contact,
        created_by=staff_user,
        occurred_at=timezone.now(),
    )

    contacts = selection(staff_user, "events", "delete", [sample_event, needs_request])["rows"]
    people = selection(staff_user, "clients", "request_delete", [client_identified])["rows"]

    assert [row["effect"] for row in contacts] == [CONTACT_EFFECT, REQUEST_EFFECT]
    assert [row["effect"] for row in people] == [REQUEST_EFFECT]


@pytest.mark.parametrize("reason", [None, "omitted", "x" * 4001], ids=["none", "omitted", "too_long"])
def test_deletion_without_a_usable_reason_is_refused_before_any_row(staff_user, client_identified, reason):
    """``perform_bulk_action`` 1 and 15 invent a reason, 26–30 alter the message."""
    token = selection(staff_user, "clients", "request_delete", [client_identified])["token"]
    arguments = {} if reason == "omitted" else {"reason": reason}

    with pytest.raises(ValidationError) as refused:
        perform_bulk_action(request_for(staff_user), token, **arguments)

    assert refused.value.messages == [REASON_REQUIRED]
    assert not DeletionRequest.objects.exists()


def test_foreign_and_missing_records_give_the_same_neutral_row(staff_user, foreign_client):
    """``perform_bulk_action`` 67, 68, 70–72, 77, 78 and 80–82 change the initial row."""
    ids = [str(foreign_client.pk), str(uuid4())]
    token = prepare_bulk_action(request_for(staff_user), "clients", "request_delete", ids)["token"]

    rows = perform_bulk_action(request_for(staff_user), token, reason="Auf Wunsch")

    neutral = {"label": UNAVAILABLE, "status": "error", "message": ENTRY_UNAVAILABLE, "url": ""}
    assert rows == [{"object_id": identifier, **neutral} for identifier in ids]
    assert not DeletionRequest.objects.exists()


def test_refused_contact_of_a_colleague_keeps_its_label_and_address(staff_user, admin_user, sample_event):
    """``perform_bulk_action`` 92–94, 96–98 and 100, ``_refusal`` 33–35."""
    Event.objects.filter(pk=sample_event.pk).update(created_by=admin_user)
    prepared = selection(staff_user, "events", "delete", [sample_event])

    (row,) = perform_bulk_action(request_for(staff_user), prepared["token"], reason="Fehleintrag")

    url = reverse("core:event_detail", kwargs={"pk": sample_event.pk})
    label = prepared["rows"][0]["label"]
    assert label.startswith(sample_event.document_type.name)
    assert row == _refused(sample_event, label, "Sie dürfen nur eigene Kontakte löschen.", url)
    sample_event.refresh_from_db()
    assert not sample_event.is_deleted


@pytest.mark.parametrize("change", ["other_person", "gone"])
def test_contact_moved_while_its_person_is_locked_is_refused(staff_user, client_qualified, sample_event, change):
    """``_lock_object`` 34 locks no person, 37 accepts the change or fails on the missing row, 41–45 the message."""
    token = selection(staff_user, "events", "delete", [sample_event])["token"]
    contact = Event.objects.filter(pk=sample_event.pk)

    def write():
        if change == "gone":
            contact.delete()
        else:
            contact.update(client=client_qualified, updated_at=F("updated_at"))

    with mitschnitt() as queries:
        queries.nach_sperre("core_client", write)
        (row,) = perform_bulk_action(request_for(staff_user), token, reason="Fehleintrag")

    assert queries.offene_schranken() == []
    assert (row["status"], row["message"]) == ("error", BINDING_CHANGED)
    assert not contact.get().is_deleted


@pytest.mark.parametrize(
    ("kind", "target_type", "fixture", "expected"),
    [
        ("events", None, "sample_event", ["core_client", "core_event"]),
        ("deletion_requests", "Client", "client_identified", ["core_client", "core_deletionrequest"]),
        ("deletion_requests", "Case", "case_open", ["core_client", "core_case", "core_deletionrequest"]),
        ("deletion_requests", "Event", "sample_event", ["core_client", "core_event", "core_deletionrequest"]),
        (
            "deletion_requests",
            "KnowledgeArticle",
            "authz_knowledge_article",
            ["core_knowledgearticle", "core_deletionrequest"],
        ),
    ],
)
def test_rows_are_locked_from_the_person_to_the_request(
    request, staff_user, lead_user, kind, target_type, fixture, expected
):
    """``_lock_object`` 34 skips the person, 53, 55 and 58 choose the locks of another target type."""
    target = request.getfixturevalue(fixture)
    if kind == "events":
        user, action, obj = staff_user, "delete", target
    else:
        user, action, obj = lead_user, "approve", _request(staff_user, target_type, target.pk)
    token = selection(user, kind, action, [obj])["token"]

    with mitschnitt() as queries:
        (row,) = perform_bulk_action(request_for(user), token, reason="Fehleintrag")

    assert row["status"] == "done"
    assert [table for table in queries.sperrfolge() if table in expected] == expected


def test_article_trashed_before_its_lock_is_reported_as_unavailable(lead_user, monkeypatch):
    """``_lock_object`` 17 locks an article in the trash, ``perform_bulk_action`` 154 loses the message."""
    article = _article(lead_user, "Dienstübergabe")
    token = selection(lead_user, "knowledge", "archive", [article])["token"]
    real_gate = list_bulk_actions.lock_dynamic_protection_gate

    def trashed_before_lock(facility_id):
        KnowledgeArticle.objects.filter(pk=article.pk).update(deleted_at=timezone.now())
        return real_gate(facility_id)

    monkeypatch.setattr(list_bulk_actions, "lock_dynamic_protection_gate", trashed_before_lock)
    (row,) = perform_bulk_action(request_for(lead_user), token)

    assert row == _refused(article, UNAVAILABLE, ENTRY_UNAVAILABLE, "")
    article.refresh_from_db()
    assert article.archived_at is None


def test_each_selected_article_is_locked_itself(lead_user):
    """``_lock_object`` 16 takes any article of the facility instead of the selected one."""
    articles = [_article(lead_user, "Erster"), _article(lead_user, "Zweiter")]
    token = selection(lead_user, "knowledge", "archive", articles)["token"]

    rows = perform_bulk_action(request_for(lead_user), token)

    assert [row["status"] for row in rows] == ["done", "done"]
    assert [row["label"] for row in rows] == ["Erster", "Zweiter"]
    assert KnowledgeArticle.objects.filter(archived_at__isnull=False).count() == 2
