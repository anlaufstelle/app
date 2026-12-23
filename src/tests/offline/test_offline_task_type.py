"""The document type of a task that was created offline (Refs #3350).

The device needs to know the types a person may choose, and whether the server
insists on one although the person may use none. A task is confirmed only with
the type it names; a type that went away in the meantime is refused without
naming it, and the corrected draft is stored exactly once.
"""

from urllib.parse import urlencode

import pytest
from django.core.cache import cache
from django.urls import reverse

from core.models import DocumentType, DocumentTypeField, FieldTemplate, WorkItem
from core.services.system.offline import build_facility_offline_bundle
from core.views._offline_replay import OFFLINE_REPLAY_RESULT_HEADER, OFFLINE_REPLAY_RESULT_SAVED

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("_encryption_key")]

KEY = "33333333-3333-4333-8333-333333333333"
NAME = "Confidential request"
VALUE = "Synthetic draft 4711"


def make_type(facility, name, *, slug=None, required=False, **options):
    document_type = DocumentType.objects.create(facility=facility, entity_type="workitem", name=name, **options)
    if slug:
        template = FieldTemplate.objects.create(facility=facility, name=slug, field_type="text", is_required=required)
        DocumentTypeField.objects.create(document_type=document_type, field_template=template)
    return document_type


@pytest.fixture
def request_type(facility):
    return make_type(facility, NAME, slug="code", required=True)


@pytest.fixture
def follow_up(facility):
    return make_type(facility, "Follow-up", slug="note")


@pytest.fixture
def replay(client, staff_user, client_identified):
    """Send what ``replayNewWorkItem`` sends for a task from the dossier."""
    client.force_login(staff_user)

    def send(**details):
        draft = {"item_type": "task", "title": "Offline task", "priority": "normal", "recurrence": "none"}
        return client.post(
            reverse("core:workitem_create"),
            urlencode({"client": client_identified.pk} | draft | details, doseq=True),
            content_type="application/x-www-form-urlencoded",
            HTTP_X_OFFLINE_REPLAY="2",
            HTTP_ACCEPT="application/json",
            HTTP_X_IDEMPOTENCY_KEY=KEY,
        )

    return send


def assert_saved(response):
    assert response.status_code == 200, response.content
    assert response[OFFLINE_REPLAY_RESULT_HEADER] == OFFLINE_REPLAY_RESULT_SAVED


def error_codes(response):
    assert response.status_code == 422, response.content
    assert OFFLINE_REPLAY_RESULT_HEADER not in response
    assert NAME not in response.content.decode()
    assert VALUE not in response.content.decode()
    return {name: [error["code"] for error in errors] for name, errors in response.json()["errors"].items()}


# --- what the device learns ----------------------------------------------


def catalogue(user, facility):
    bundle = build_facility_offline_bundle(user, facility)
    return [kind["name"] for kind in bundle["workitem_document_types"]], bundle["workitem_document_type_required"]


def test_bundle_requires_no_type_where_the_facility_uses_none(facility, staff_user, other_facility):
    make_type(facility, "Retired", is_active=False)
    make_type(other_facility, "Elsewhere")
    DocumentType.objects.create(facility=facility, name="Contact", entity_type="event")
    assert catalogue(staff_user, facility) == ([], False)


def test_bundle_requires_one_of_the_types_the_person_may_choose(facility, staff_user, request_type, follow_up):
    assert catalogue(staff_user, facility) == ([NAME, "Follow-up"], True)


def test_bundle_says_that_a_type_is_required_without_naming_a_locked_one(facility, staff_user, lead_user):
    make_type(facility, NAME, sensitivity=DocumentType.Sensitivity.HIGH)
    assert catalogue(staff_user, facility) == ([], True)
    assert NAME not in str(build_facility_offline_bundle(staff_user, facility))
    assert catalogue(lead_user, facility) == ([NAME], True)


def test_bundle_tells_a_role_without_task_creation_nothing_about_types(facility, assistant_user, request_type):
    assert catalogue(assistant_user, facility) == ([], False)


@pytest.mark.parametrize("locked", [True, False])
def test_the_requirement_matches_the_answer_to_a_task_without_a_type(facility, staff_user, replay, locked):
    """The device blocks exactly the case in which the server refuses."""
    if locked:
        make_type(facility, NAME, sensitivity=DocumentType.Sensitivity.HIGH)
    assert catalogue(staff_user, facility) == ([], locked)
    if locked:
        assert error_codes(replay()) == {"document_type": ["invalid_choice"]}
        assert not WorkItem.objects.exists()
    else:
        assert_saved(replay())


# --- the transfer -----------------------------------------------------------


@pytest.mark.parametrize("cache_lost", [False, True])
def test_task_arrives_once_with_person_type_and_details(replay, client_identified, request_type, follow_up, cache_lost):
    draft = {"document_type": request_type.pk, "code": VALUE}
    assert_saved(replay(**draft))
    if cache_lost:
        cache.clear()
    assert_saved(replay(**draft))
    task = WorkItem.objects.get()
    assert (task.client, task.document_type, task.data_json) == (client_identified, request_type, {"code": VALUE})


@pytest.mark.parametrize("types", [1, 2])
def test_entry_from_before_the_choice_is_stored_or_kept_for_correction(replay, facility, types):
    first = make_type(facility, NAME)
    if types == 2:
        make_type(facility, "Follow-up")
        assert error_codes(replay()) == {"document_type": ["required"]}
        assert not WorkItem.objects.exists()
    assert_saved(replay(**({"document_type": first.pk} if types == 2 else {})))
    assert WorkItem.objects.get().document_type == first


def deactivate(document_type):
    document_type.is_active = False
    document_type.save()


def delete(document_type):
    document_type.delete()


def lock(document_type):
    for assignment in document_type.fields.all():
        assignment.field_template.sensitivity = DocumentType.Sensitivity.HIGH
        assignment.field_template.save()
    document_type.sensitivity = DocumentType.Sensitivity.HIGH
    document_type.save()


@pytest.mark.parametrize("withdraw", [deactivate, delete, lock])
def test_withdrawn_type_is_refused_and_the_corrected_draft_stored_once(replay, request_type, follow_up, withdraw):
    draft = {"document_type": str(request_type.pk), "code": VALUE}
    withdraw(request_type)
    assert error_codes(replay(**draft)) == {"document_type": ["invalid_choice"]}
    assert not WorkItem.objects.exists()

    corrected = draft | {"document_type": follow_up.pk, "note": "Corrected"}
    assert error_codes(replay(**corrected)) == {"code": ["field_unavailable"]}
    assert not WorkItem.objects.exists()

    del corrected["code"]
    assert_saved(replay(**corrected))
    assert_saved(replay(**corrected))
    task = WorkItem.objects.get()
    assert (task.document_type, task.data_json) == (follow_up, {"note": "Corrected"})
