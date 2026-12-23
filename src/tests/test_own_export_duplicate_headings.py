"""A field template named like another column keeps the own event list importable (#3353).

The export numbers such a heading. The six fixed columns and every heading that
stands alone keep their text, so a file without a clash does not change.
"""

import csv
import io
from datetime import UTC, date, datetime

import pytest
from django.conf import settings as django_settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import translation

from core.models import DocumentTypeField, Event, FieldTemplate, ImportJob
from core.services import import_engine
from core.services.system import export_events_csv

DAY = date(2026, 12, 1)
MOMENT = datetime(2026, 12, 1, 13, 30, tzinfo=UTC)
FIXED = {
    "de": ["Datum", "Uhrzeit", "Dokumentationstyp", "Person", "Kontaktstufe", "Altersgruppe"],
    "en": ["Date", "Time", "Document type", "Person", "Contact stage", "Age group"],
}

pytestmark = pytest.mark.django_db


@pytest.fixture
def add_field(facility, doc_type_contact):
    def _add(name, **kwargs):
        template = FieldTemplate.objects.create(
            facility=facility, name=name, field_type=FieldTemplate.FieldType.TEXT, **kwargs
        )
        DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=template, sort_order=9)
        return template

    return _add


@pytest.fixture
def export(facility, admin_user):
    """The file as text and its header row."""

    def _export(language="de", user=admin_user):
        with translation.override(language):
            content = "".join(export_events_csv(facility, DAY, DAY, user=user))
        return content, list(csv.reader(io.StringIO(content)))[1]

    return _export


@pytest.fixture
def upload(facility, admin_user, doc_type_contact, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)

    def _upload(content):
        return import_engine.store_import_upload(
            facility,
            admin_user,
            SimpleUploadedFile("export.csv", content.encode()),
            target_type=ImportJob.TargetType.EVENT,
            document_type=doc_type_contact,
        )

    return _upload


@pytest.mark.parametrize("language", [code for code, _name in django_settings.LANGUAGES])
def test_fields_named_like_every_fixed_column_return_through_the_import(
    export, upload, add_field, facility, admin_user, doc_type_contact, client_identified, language
):
    fixed = FIXED[language]
    templates = {name: add_field(name) for name in fixed}
    Event.objects.create(
        facility=facility,
        document_type=doc_type_contact,
        client=client_identified,
        occurred_at=MOMENT,
        data_json={template.slug: f"value of {name}" for name, template in templates.items()},
    )
    content, header = export(language)

    assert header[:6] == fixed
    assert sorted(header[6:]) == sorted([*(f"{name} (2)" for name in fixed), "Dauer", "Notiz"])

    job = upload(content)
    preselected = import_engine.suggested_mapping(job, header)
    assert preselected == {fixed[0]: "occurred_at", fixed[1]: "occurred_time", fixed[3]: "client_pseudonym"}
    fields = {f"{name} (2)": f"data_json.{template.slug}" for name, template in templates.items()}
    assert set(fields.values()) <= {target.key for target in import_engine.available_targets(job)}
    import_engine.apply_mapping(job, {**preselected, **fields})
    result = import_engine.run_import(job, admin_user, commit=True)

    assert result["errors"] == []
    first, second = Event.objects.order_by("created_at")
    assert (second.occurred_at, second.client, second.data_json) == (MOMENT, client_identified, first.data_json)


def test_a_number_that_is_already_a_name_is_skipped(export, upload, add_field):
    for name in ("Datum", "Datum (2)", "Datum (3)"):
        add_field(name)

    content, header = export()

    assert header[6:] == ["Datum (4)", "Datum (2)", "Datum (3)", "Dauer", "Notiz"]
    assert import_engine.parse_preview(upload(content))["columns"] == header


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        # The database refuses two equal names; these become equal in the file only.
        pytest.param(("Alter", "Alter "), {"Alter", "Alter (2)"}, id="outer-space"),
        pytest.param(("Datum ",), {"Datum (2)"}, id="outer-space-fixed"),
        pytest.param(("=A", "'=A"), {"'=A", "'=A (2)"}, id="formula-guard"),
    ],
)
def test_headings_that_only_the_file_makes_equal_are_numbered(export, upload, add_field, names, expected):
    for name in names:
        add_field(name)

    content, header = export()

    assert set(header[6:]) == {*expected, "Dauer", "Notiz"}
    assert import_engine.parse_preview(upload(content))["columns"] == header


@pytest.mark.parametrize("name", ["datum", "Datum der Aufnahme", "Date", "Zimmer (2)", " Raum"])
def test_headings_without_a_clash_stay_as_they_are(export, add_field, name):
    add_field(name)

    _content, header = export()

    assert header[:6] == FIXED["de"]
    assert sorted(header[6:]) == sorted([name, "Dauer", "Notiz"])


def test_a_field_the_role_may_not_see_does_not_change_the_numbers(export, add_field, assistant_user):
    add_field("Alter", sensitivity="high")
    add_field("Alter ")

    _content, header = export(user=assistant_user)

    assert header[6:] == ["Alter ", "Dauer", "Notiz"]


@pytest.mark.parametrize("header", ["Datum,Uhrzeit,Person,Datum", "Datum,Uhrzeit,Person,Datum "])
def test_other_files_with_equal_headings_are_still_refused(upload, header):
    with pytest.raises(ValidationError, match="doppelte Spaltenüberschriften"):
        upload(f"{header}\r\n01.12.2026,14:30,A,b\r\n")
