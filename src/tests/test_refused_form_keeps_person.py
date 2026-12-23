"""A refused case or task form keeps the chosen person visible (Refs #3356).

The page kept the hidden key of the person but came back without the
pseudonym: the field looked empty although a person was chosen. The person
stays only as long as the form would accept them, as in the contact form
(Refs #2365).
"""

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import Case, Client, DocumentType, DocumentTypeField, FieldTemplate, User, WorkItem

pytestmark = pytest.mark.django_db


@pytest.fixture
def case_type(facility):
    """A case type with one required field."""
    document_type = DocumentType.objects.create(
        facility=facility, name="Intake", entity_type=DocumentType.EntityType.CASE
    )
    field = FieldTemplate.objects.create(facility=facility, name="Reason", field_type="text", is_required=True)
    DocumentTypeField.objects.create(document_type=document_type, field_template=field)
    return document_type


@pytest.fixture
def task(facility, staff_user):
    return WorkItem.objects.create(facility=facility, title="Without a person", created_by=staff_user)


def _case_without_a_title(case_type, task, monkeypatch):
    return reverse("core:case_create"), {"document_type": str(case_type.pk), "reason": "Given"}


def _case_without_a_required_detail(case_type, task, monkeypatch):
    return reverse("core:case_create"), {"document_type": str(case_type.pk), "title": "New case"}


def _case_refused_by_the_service(case_type, task, monkeypatch):
    def refuse(**fields):
        raise ValidationError("Refused by the service")

    monkeypatch.setattr("core.views.cases.create_case", refuse)
    data = {"document_type": str(case_type.pk), "title": "New case", "reason": "Given"}
    return reverse("core:case_create"), data


def _case_with_a_deactivated_lead(case_type, task, monkeypatch):
    """The account was deactivated before the submission, so the form itself refuses it."""
    lead = User.objects.create_user(
        username="former-lead", facility=case_type.facility, role=User.Role.STAFF, is_active=False
    )
    data = {"document_type": str(case_type.pk), "title": "New case", "reason": "Given", "lead_user": str(lead.pk)}
    return reverse("core:case_create"), data


def _task_without_a_title(case_type, task, monkeypatch):
    return reverse("core:workitem_create"), {"item_type": "task", "priority": "normal"}


def _task_that_gets_a_person(case_type, task, monkeypatch):
    return reverse("core:workitem_update", args=[task.pk]), {"item_type": "task", "priority": "normal"}


all_refusals = pytest.mark.parametrize(
    "refusal",
    [
        _case_without_a_title,
        _case_without_a_required_detail,
        _case_refused_by_the_service,
        _case_with_a_deactivated_lead,
        _task_without_a_title,
        _task_that_gets_a_person,
    ],
    ids=["case, title", "case, detail", "case, service", "case, lead", "task, title", "task without a person, title"],
)


@pytest.fixture
def submit(client, staff_user, case_type, task, monkeypatch):
    client.force_login(staff_user)

    def send(refusal, person_id):
        url, data = refusal(case_type, task, monkeypatch)
        response = client.post(url, data | {"client": str(person_id)})
        assert response.status_code == 200
        assert not Case.objects.exists()
        assert list(WorkItem.objects.values_list("title", "client")) == [("Without a person", None)]
        return response.content.decode()

    return send


@all_refusals
def test_the_person_stays_visible(submit, client_identified, refusal):
    page = submit(refusal, client_identified.pk)

    assert f'data-initial-client-id="{client_identified.pk}"' in page
    assert f'data-initial-pseudonym="{client_identified.pseudonym}"' in page


def _of_another_facility(person, other_facility):
    Client.objects.filter(pk=person.pk).update(facility=other_facility)


def _in_the_trash(person, other_facility):
    Client.objects.filter(pk=person.pk).update(is_deleted=True, deleted_at=timezone.now())


def _anonymized(person, other_facility):
    Client.objects.filter(pk=person.pk).update(is_active=False)


@all_refusals
@pytest.mark.parametrize(
    "hide", [_of_another_facility, _in_the_trash, _anonymized], ids=["other facility", "trash", "anonymized"]
)
def test_a_person_the_account_may_not_see_is_not_named(submit, client_identified, other_facility, refusal, hide):
    hide(client_identified, other_facility)

    page = submit(refusal, client_identified.pk)

    assert client_identified.pseudonym not in page
    assert 'data-initial-pseudonym=""' in page
    assert 'data-initial-client-id=""' in page


@all_refusals
@pytest.mark.parametrize("person_id", ["", "not-a-key"], ids=["none", "malformed"])
def test_no_person_stays_no_person(submit, refusal, person_id):
    page = submit(refusal, person_id)

    assert 'data-initial-pseudonym=""' in page
    assert 'data-initial-client-id=""' in page
