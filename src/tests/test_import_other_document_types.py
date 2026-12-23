"""The dry run says when the own event list holds contacts of other document types (Refs #3353)."""

import csv
import io
import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone, translation

from core.models import DocumentType, Event, ImportJob
from core.services import import_engine
from core.services.system import export_events_csv

pytestmark = pytest.mark.django_db

HEADER = ["Datum", "Uhrzeit", "Dokumentationstyp", "Person", "Kontaktstufe", "Altersgruppe"]
MAPPING = {"Datum": "occurred_at", "Uhrzeit": "occurred_time", "Person": "client_pseudonym"}
HINT = 'data-testid="import-other-types-hint"'


@pytest.fixture
def make_job(facility, admin_user, doc_type_contact, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)

    def _make(content):
        return import_engine.store_import_upload(
            facility,
            admin_user,
            SimpleUploadedFile("contacts.csv", content.encode()),
            target_type=ImportJob.TargetType.EVENT,
            document_type=doc_type_contact,
        )

    return _make


@pytest.fixture
def event_file(client_identified):
    """A file in the form of the own event list with one line per document type name."""

    def _content(*types, header=HEADER):
        output = io.StringIO()
        writer = csv.writer(output, delimiter=";")
        writer.writerow(header)
        writer.writerows(["01.12.2026", "14:30", name, client_identified.pseudonym, "", ""] for name in types)
        return output.getvalue()

    return _content


@pytest.fixture
def preview(client, admin_user, make_job):
    """Run the dry run through the wizard and return the job with the preview page."""

    def _preview(content, mapping=None):
        client.force_login(admin_user)
        job = make_job(content)
        header = import_engine.parse_preview(job)["columns"]
        targets = mapping or MAPPING
        data = {f"column-{header.index(column)}": target for column, target in targets.items()}
        response = client.post(reverse("core:import_mapping", kwargs={"pk": job.pk}), data, follow=True)
        return ImportJob.objects.get(pk=job.pk), response.content.decode()

    return _preview


def test_own_export_with_two_types_is_announced_and_can_be_imported(
    client, facility, admin_user, client_identified, doc_type_contact, doc_type_crisis, preview
):
    """The export of two types ends up under the chosen one; the dry run says so before."""
    for document_type in (doc_type_contact, doc_type_crisis, doc_type_crisis):
        Event.objects.create(
            facility=facility,
            client=client_identified,
            document_type=document_type,
            occurred_at=timezone.now(),
            created_by=admin_user,
        )
    today = timezone.localdate()
    exported = "".join(export_events_csv(facility, today, today, user=admin_user))
    before = set(Event.objects.values_list("pk", flat=True))

    job, page = preview(exported)

    assert HINT in page
    assert "2 Datenzeilen gehören laut Spalte „Dokumentationstyp“ zu anderen Typen." in page
    assert f"Dazu gehören: {doc_type_crisis.name}." in page
    assert 'data-testid="import-commit-submit"' in page
    import_engine.commit_import(job, admin_user)
    created = Event.objects.exclude(pk__in=before)
    assert [event.document_type_id for event in created] == [doc_type_contact.pk] * 3


@pytest.mark.parametrize(
    ("language", "text"),
    [
        ("de", "1 Datenzeile gehört laut Spalte „Dokumentationstyp“ zu einem anderen Typ."),
        ("en", "According to the column “Document type”, 1 data row belongs to another type."),
    ],
)
def test_one_row_of_another_type(admin_user, doc_type_contact, doc_type_crisis, event_file, preview, language, text):
    admin_user.preferred_language = language
    admin_user.save()

    _job, page = preview(event_file(doc_type_contact.name, doc_type_crisis.name))

    assert text in page


def test_english_list_is_read_as_well(doc_type_contact, doc_type_crisis, event_file, preview):
    header = ["Date", "Time", "Document type", "Person", "Contact stage", "Age group"]
    mapping = {"Date": "occurred_at", "Time": "occurred_time", "Person": "client_pseudonym"}

    job, page = preview(event_file(doc_type_contact.name, doc_type_crisis.name, header=header), mapping)

    assert job.result_json["other_types"] == {"rows": 1, "ids": [str(doc_type_crisis.pk)]}
    assert HINT in page


@pytest.mark.parametrize("case", ["chosen type only", "empty cells", "other file", "without the column"])
def test_no_hint_without_another_type(doc_type_contact, doc_type_crisis, event_file, preview, case):
    mapping = MAPPING
    if case == "chosen type only":
        content = event_file(doc_type_contact.name, f" {doc_type_contact.name} ")
    elif case == "empty cells":
        content = event_file(doc_type_contact.name, "", "  ")
    elif case == "without the column":
        content = event_file(doc_type_crisis.name, header=["Datum", "Uhrzeit", "Art", *HEADER[3:]])
    else:
        # In a file of another origin the column may mean something else, such as an identity card.
        content = event_file("Reisepass", header=["Tag", "Uhrzeit", "Dokumentationstyp", *HEADER[3:]])
        mapping = {"Tag": "occurred_at", "Uhrzeit": "occurred_time", "Person": "client_pseudonym"}

    job, page = preview(content, mapping)

    assert job.status == ImportJob.Status.VALIDATED
    assert "other_types" not in job.result_json
    assert HINT not in page


def test_exported_name_with_a_formula_sign_is_the_chosen_type(doc_type_contact, event_file, preview):
    """The export puts an apostrophe before such a name; the type is still the same."""
    doc_type_contact.name = "+Contact"
    doc_type_contact.save()

    job, _page = preview(event_file("'+Contact"))

    assert "other_types" not in job.result_json


def test_only_types_the_account_may_see_are_named(
    monkeypatch, second_facility, doc_type_contact, doc_type_crisis, event_file, preview
):
    """Unknown, foreign and hidden names count as rows, but neither page nor stored result repeats them."""
    foreign = DocumentType.objects.create(facility=second_facility, name="Foreign type")
    hidden = DocumentType.objects.create(
        facility=doc_type_contact.facility, name="Hidden type", sensitivity=DocumentType.Sensitivity.HIGH
    )
    monkeypatch.setattr(
        "core.services.import_engine.allowed_sensitivities_for_user",
        lambda user: [DocumentType.Sensitivity.NORMAL, DocumentType.Sensitivity.ELEVATED],
        raising=False,
    )

    job, page = preview(
        event_file(doc_type_contact.name, doc_type_crisis.name, foreign.name, hidden.name, "Unknown type")
    )

    assert "4 Datenzeilen gehören" in page
    assert f"Dazu gehören: {doc_type_crisis.name}." in page
    assert job.result_json["other_types"]["rows"] == 4
    stored = json.dumps(job.result_json, ensure_ascii=False)
    for name in (foreign.name, hidden.name, "Unknown type"):
        assert name not in page
        assert name not in stored
    assert doc_type_crisis.name not in stored


def test_hint_without_a_known_name_has_no_list(doc_type_contact, event_file, preview):
    _job, page = preview(event_file(doc_type_contact.name, "Unknown type"))

    assert HINT in page
    assert "Dazu gehören:" not in page


def test_the_header_names_are_those_of_the_export():
    for targets, language in zip(import_engine._OWN_LIST_TYPE_COLUMNS, ("de", "en"), strict=True):
        with translation.override(language):
            assert targets == translation.gettext("Dokumentationstyp")
