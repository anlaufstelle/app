"""The own event list can be uploaded to the import as it was downloaded (#3353).

The file starts with one information line above the header. The import skips
exactly this line; row numbers still count it, and every other file is read as
before.
"""

import csv
import io
from datetime import UTC, date, datetime

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import Event, ImportJob
from core.services import import_engine
from core.services.system import export_events_csv

DAY = date(2026, 12, 1)
INFO = "# Export: Teststelle | Admin Test | 2026-12-22T14:00:00.123456+00:00"
MAPPING = {"Datum": "occurred_at", "Person": "client_pseudonym"}


@pytest.fixture
def upload(facility, admin_user, doc_type_contact, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)

    def _upload(content, delimiter=""):
        return import_engine.store_import_upload(
            facility,
            admin_user,
            SimpleUploadedFile("export.csv", content.encode()),
            target_type=ImportJob.TargetType.EVENT,
            document_type=doc_type_contact,
            delimiter=delimiter,
        )

    return _upload


@pytest.fixture
def contact(facility, doc_type_contact, client_identified):
    return Event.objects.create(
        facility=facility,
        document_type=doc_type_contact,
        client=client_identified,
        occurred_at=datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
    )


def _export(facility, user):
    return "".join(export_events_csv(facility, DAY, DAY, user=user))


@pytest.mark.django_db
class TestOwnEventList:
    @pytest.mark.parametrize(
        "name", ["Teststelle", "Haus, Hof", "Haus; Hof", 'Haus "Nord"', "Haus | Hof", "Häuser am Fluß"]
    )
    @pytest.mark.parametrize("full_name", [("Ada", "Admin"), ("", "")], ids=["named", "unnamed"])
    def test_unchanged_file_is_read_from_its_header(
        self, upload, facility, admin_user, client_identified, contact, name, full_name
    ):
        facility.name = name
        facility.save()
        admin_user.first_name, admin_user.last_name = full_name
        admin_user.save()

        job = upload(_export(facility, admin_user))

        assert job.mapping_json["delimiter"] == ","
        preview = import_engine.parse_preview(job)
        assert preview["columns"][:4] == ["Datum", "Uhrzeit", "Dokumentationstyp", "Person"]
        assert preview["total_rows"] == 1
        assert preview["rows"][0][3] == client_identified.pseudonym

    def test_unchanged_file_can_be_mapped_and_committed(self, upload, facility, admin_user, client_identified, contact):
        job = upload(_export(facility, admin_user))
        import_engine.apply_mapping(job, MAPPING)

        result = import_engine.run_import(job, admin_user, commit=True)

        assert result == {"summary": {"rows": 1, "created": 1, "errors": 0, "committed": True}, "errors": []}
        # Date and time stand in two columns; a date alone means midnight.
        assert sorted(Event.objects.filter(client=client_identified).values_list("occurred_at", flat=True)) == [
            datetime(2026, 11, 30, 23, 0, tzinfo=UTC),
            contact.occurred_at,
        ]

    def test_file_without_contacts_has_no_rows(self, upload, facility, admin_user):
        preview = import_engine.parse_preview(upload(_export(facility, admin_user)))

        assert preview["columns"][0] == "Datum"
        assert preview["total_rows"] == 0

    def test_downloaded_file_passes_the_upload_page(
        self, client, facility, admin_user, doc_type_contact, contact, settings, tmp_path
    ):
        settings.MEDIA_ROOT = str(tmp_path)
        client.force_login(admin_user)
        period = {"period": "custom", "date_from": "2026-12-01", "date_to": "2026-12-01"}
        download = client.get(reverse("core:statistics_csv_export"), period)
        content = b"".join(download.streaming_content)
        assert content.startswith(b"# Export: ")

        response = client.post(
            reverse("core:import_create"),
            {
                "target_type": ImportJob.TargetType.EVENT,
                "document_type": str(doc_type_contact.pk),
                "source_file": SimpleUploadedFile("export.csv", content, content_type="text/csv"),
            },
            follow=True,
        )

        job = ImportJob.objects.get()
        assert response.status_code == 200
        assert response.redirect_chain
        assert import_engine.parse_preview(job)["columns"][0] == "Datum"


@pytest.mark.django_db
class TestPositions:
    def test_row_errors_count_the_information_line(self, upload, admin_user, client_identified):
        known = client_identified.pseudonym
        job = upload(f"{INFO}\r\nDatum,Person\r\n01.12.2026,{known}\r\n01.12.2026,Unknown-1\r\n")
        import_engine.apply_mapping(job, MAPPING)

        result = import_engine.run_import(job, admin_user)

        assert [(error["row"], error["code"]) for error in result["errors"]] == [(4, "unknown_client")]
        assert "Teststelle" not in str(result)

    @pytest.mark.parametrize(
        ("body", "position"),
        [
            ("Datum,Person\r\na,b\r\nc\r\n", "Zeile 4, Datensatz 4"),
            ('Datum,Person\r\n"a\r\nb",c\r\nd\r\n', "Zeile 5, Datensatz 4"),
            ('Datum,Person\r\na,b"\r\n', "Zeile 3, Datensatz 3"),
            ('Datum,"Person\r\n', "Zeile 2, Datensatz 2"),
        ],
        ids=["width", "multi-line-cell", "quote", "open-header"],
    )
    def test_structure_errors_name_the_line_in_the_file(self, body, position):
        with pytest.raises(ValidationError) as caught:
            import_engine._parse_csv(f"{INFO}\r\n{body}", ",")

        assert position in caught.value.messages[0]
        assert "Teststelle" not in caught.value.messages[0]

    def test_unreadable_header_is_record_two(self, monkeypatch):
        monkeypatch.setattr(import_engine, "_validate_csv_quote_positions", lambda *_args: None)

        with pytest.raises(ValidationError, match="Zeile 2, Datensatz 2"):
            import_engine._parse_csv(f'{INFO}\r\n"Datum"x,Person\r\n', ",")


def test_unsupported_line_ends_are_refused_like_in_other_files():
    with pytest.raises(ValidationError, match="konnte nicht als CSV gelesen werden"):
        import_engine._parse_csv(f"{INFO}\rDatum,Person\ra,b\r", ",")


@pytest.mark.parametrize("delimiter", [";", ",", "\t", "|"])
@pytest.mark.parametrize("line_end", ["\r\n", "\n"])
def test_line_padded_by_a_spreadsheet_is_recognised(delimiter, line_end):
    text = line_end.join([INFO + delimiter * 2, delimiter.join("ABC"), delimiter.join("123"), ""])

    used = import_engine._sniff_delimiter(text)

    assert used == delimiter
    assert import_engine._parse_csv(text, used) == (["A", "B", "C"], [(3, ["1", "2", "3"])])


FOREIGN_FIRST_LINES = [
    pytest.param("# Export: Teststelle", id="no-user-and-time"),
    pytest.param("# Export: Teststelle | 2026-12-22T14:00:00+00:00", id="no-user"),
    pytest.param("# Export: Teststelle | Admin Test | 22.12.2026", id="other-time"),
    pytest.param("# Export: Teststelle | Admin Test | 2026-12-22T14:00:00+01:00", id="other-offset"),
    pytest.param("# export: Teststelle | Admin Test | 2026-12-22T14:00:00+00:00", id="lower-case"),
    pytest.param(" " + INFO, id="leading-space"),
    pytest.param(INFO + " | more", id="more-text"),
    pytest.param("# Bericht: monthly | Teststelle | 2026-01-01–2026-01-31 | 2026-12-22T14:00:00+00:00", id="report"),
    pytest.param("# comment", id="comment"),
]


@pytest.mark.parametrize("line", FOREIGN_FIRST_LINES)
def test_other_first_lines_stay_the_header(line):
    header, rows = import_engine._parse_csv(f"{line}\r\nvalue\r\n", ",")

    assert header == [line.strip()]
    assert rows == [(2, ["value"])]


def test_line_with_another_filled_cell_stays_the_header():
    header, rows = import_engine._parse_csv(f"{INFO},Person\r\na,b\r\n", ",")

    assert header == [INFO, "Person"]
    assert rows == [(2, ["a", "b"])]


def test_line_further_down_stays_a_row():
    header, rows = import_engine._parse_csv(f"Person\r\n{INFO}\r\n", ",")

    assert header == ["Person"]
    assert rows == [(2, [INFO])]


def test_line_is_skipped_only_once():
    header, _rows = import_engine._parse_csv(f"{INFO}\r\n{INFO}\r\n", ",")

    assert header == [INFO]


def test_blank_first_line_of_another_file_is_still_refused():
    with pytest.raises(ValidationError, match="keine Kopfzeile"):
        import_engine._parse_csv("\r\nDatum,Person\r\n", ",")


@pytest.mark.django_db
def test_pattern_matches_what_the_export_writes(facility, admin_user):
    """The writer and the reader of the line live in different modules."""
    first = next(csv.reader(io.StringIO(_export(facility, admin_user))))

    assert len(first) == 1
    assert import_engine._own_info_line(first[0] + "\r\n")
