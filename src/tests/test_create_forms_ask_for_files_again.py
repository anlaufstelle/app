"""A refused new case or person says which files have to be chosen again (Refs #3356).

Browsers never fill a file input again. The edit forms name the fields whose
files were lost; the two create forms dropped them without a word.
"""

from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError
from django.urls import reverse

from core.forms.clients import _PSEUDONYM_CONSTRAINT
from core.models import Case, Client, DocumentType, DocumentTypeField, FieldTemplate
from tests.test_attachment_lock_order import PDF_MINIMAL

pytestmark = pytest.mark.django_db

NOTICE = "Datei bitte erneut auswählen:"
LABEL = "Signed letter"


@pytest.fixture(autouse=True)
def _no_virus_scanner():
    with patch("core.services.file_vault.storage.run_virus_scan", lambda *args, **kwargs: None):
        yield


@pytest.fixture(params=["case", "client"])
def kind(request):
    return request.param


@pytest.fixture
def document_type(facility, kind):
    """One required text and two file fields."""
    document_type = DocumentType.objects.create(facility=facility, name="Letters", entity_type=kind)
    fields = [("Reason", "text", True), (LABEL, "file", False), ("Unused file", "file", False)]
    for position, (name, field_type, required) in enumerate(fields):
        field = FieldTemplate.objects.create(
            facility=facility, name=name, field_type=field_type, is_required=required, slug=name.lower().split()[0]
        )
        DocumentTypeField.objects.create(document_type=document_type, field_template=field, sort_order=position)
    return document_type


@pytest.fixture
def submit(client, staff_user, kind, document_type, client_identified):
    client.force_login(staff_user)

    def send(**changes):
        data = {"document_type": str(document_type.pk), "reason": "Given"}
        if kind == "case":
            data |= {"client": str(client_identified.pk), "title": "New case"}
        else:
            data |= {
                "pseudonym": "New-Person",
                "contact_stage": Client.ContactStage.IDENTIFIED,
                "age_cluster": Client.AgeCluster.UNKNOWN,
            }
        response = client.post(reverse(f"core:{kind}_create"), data | changes)
        assert response.status_code == 200
        assert not Case.objects.exists()
        assert list(Client.objects.all()) == [client_identified]
        return response.content.decode()

    return send


def _pdf(content=PDF_MINIMAL):
    return SimpleUploadedFile("letter.pdf", content, content_type="application/pdf")


def _label_missing(kind, monkeypatch):
    return {"title": ""} if kind == "case" else {"pseudonym": ""}


def _detail_missing(kind, monkeypatch):
    return {"reason": ""}


def _refused_by_the_service(kind, monkeypatch):
    def refuse(**fields):
        raise ValidationError("Refused by the service")

    monkeypatch.setattr(f"core.views.{kind}s.create_{kind}", refuse)
    return {}


all_refusals = pytest.mark.parametrize("refusal", [_label_missing, _detail_missing, _refused_by_the_service])


@all_refusals
def test_the_page_names_the_lost_file(submit, kind, monkeypatch, refusal):
    page = submit(signed=_pdf(), **refusal(kind, monkeypatch))

    assert page.count(NOTICE) == 1
    assert f"<p>{NOTICE} {LABEL}</p>" in page


@all_refusals
def test_without_a_file_the_page_asks_for_none(submit, kind, monkeypatch, refusal):
    assert NOTICE not in submit(**refusal(kind, monkeypatch))


def test_a_file_the_vault_refuses(submit):
    page = submit(signed=_pdf(b"no such format"))

    assert f"<p>{NOTICE} {LABEL}</p>" in page


@pytest.mark.parametrize("kind", ["client"], indirect=True)
@pytest.mark.parametrize("chosen", [True, False], ids=["with a file", "without a file"])
def test_a_pseudonym_that_was_taken_meanwhile(submit, monkeypatch, chosen):
    def taken(**fields):
        raise IntegrityError(_PSEUDONYM_CONSTRAINT)

    monkeypatch.setattr("core.views.clients.create_client", taken)

    page = submit(**({"signed": _pdf()} if chosen else {}))

    assert page.count(NOTICE) == chosen


@all_refusals
def test_a_field_the_role_may_not_see_is_not_named(submit, kind, document_type, monkeypatch, refusal):
    FieldTemplate.objects.filter(slug="signed").update(sensitivity=DocumentType.Sensitivity.HIGH)

    page = submit(signed=_pdf(), **refusal(kind, monkeypatch))

    assert NOTICE not in page
    assert LABEL not in page


def test_opening_the_form_asks_for_nothing(client, staff_user, kind, document_type):
    client.force_login(staff_user)

    response = client.get(reverse(f"core:{kind}_create"), {"document_type": str(document_type.pk)})

    assert NOTICE not in response.content.decode()
