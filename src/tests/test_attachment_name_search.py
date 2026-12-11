"""Search the file overview by original file name (Refs #2973).

The names are stored encrypted and no comparison value is indexed. The search
therefore decrypts the names of the selection the account may already see:
partial matches inside a person, case or event context, the complete name
across the whole facility. The term travels in the POST body only.
"""

from __future__ import annotations

import io
import logging
import re
import unicodedata
from urllib.parse import urlencode

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from core.models import (
    Attachment,
    AuditLog,
    Case,
    Client,
    DocumentType,
    DocumentTypeField,
    Event,
    FieldTemplate,
    SavedListFilter,
    Settings,
)
from core.services.file_vault import store_encrypted_file

pytestmark = pytest.mark.django_db

PDF = (
    b"%PDF-1.4\n"
    b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Count 0/Kids[]>>endobj\n"
    b"xref\n0 3\n0000000000 65535 f\n"
    b"trailer<</Size 3/Root 1 0 R>>\n"
    b"startxref\n9\n%%EOF\n"
)

# Upper bound for one search request, independent of the number of files.
QUERY_BUDGET = 27


def _file_type(facility, label, entity_type=DocumentType.EntityType.EVENT):
    template = FieldTemplate.objects.create(
        facility=facility, name=f"File {label}", field_type=FieldTemplate.FieldType.FILE
    )
    document_type = DocumentType.objects.create(facility=facility, name=f"Type {label}", entity_type=entity_type)
    DocumentTypeField.objects.create(document_type=document_type, field_template=template, sort_order=0)
    return document_type, template


def _event(facility, user, document_type, client=None, case=None):
    return Event.objects.create(
        facility=facility,
        client=client,
        case=case,
        document_type=document_type,
        occurred_at=timezone.now(),
        data_json={},
        created_by=user,
    )


def _attach(facility, owner, template, user, filename):
    upload = SimpleUploadedFile(filename, PDF + filename.encode(), content_type="application/pdf")
    return store_encrypted_file(facility, upload, template, owner, user)


def _make_client(facility, user, pseudonym):
    return Client.objects.create(
        facility=facility,
        contact_stage=Client.ContactStage.IDENTIFIED,
        pseudonym=pseudonym,
        created_by=user,
    )


@pytest.fixture
def event_type(facility):
    return _file_type(facility, "event")


@pytest.fixture
def add_file(facility, staff_user, client_identified, event_type):
    """Attach a file to a new event; the keyword arguments move it elsewhere."""

    def add(filename, *, client=client_identified, case=None, file_type=event_type):
        document_type, template = file_type
        owner = _event(facility, staff_user, document_type, client=client, case=case)
        return _attach(facility, owner, template, staff_user, filename)

    return add


def _search(web, user, term, **context):
    web.force_login(user)
    url = reverse("core:attachment_name_search")
    if context:
        url += "?" + urlencode({key: str(value) for key, value in context.items()})
    response = web.post(url, {"filename": term})
    assert response.status_code == 200
    return response


def _found(response):
    return {row["original_filename"] for row in response.context["attachments"]}


class TestPartialMatchInContext:
    def test_person_context_matches_part_of_the_name_without_case(
        self, client, facility, staff_user, client_identified, add_file
    ):
        add_file("Bescheid_Miete.pdf")
        add_file("Quittung.pdf")
        add_file("Bescheid_other.pdf", client=_make_client(facility, staff_user, "OTHER"))

        response = _search(client, staff_user, "bESCHEID", client=client_identified.pk)

        assert _found(response) == {"Bescheid_Miete.pdf"}
        assert response.context["standard_table_page"].paginator.count == 1

    def test_case_context_covers_the_case_and_its_events(
        self, client, facility, staff_user, client_identified, case_open, add_file
    ):
        case_type, case_template = _file_type(facility, "case", DocumentType.EntityType.CASE)
        case_open.document_type = case_type
        case_open.save()
        _attach(facility, case_open, case_template, staff_user, "report_direct.pdf")
        add_file("report_via_event.pdf", case=case_open)
        add_file("report_outside.pdf")

        response = _search(client, staff_user, "report", case=case_open.pk)

        assert _found(response) == {"report_direct.pdf", "report_via_event.pdf"}

    def test_event_context_covers_only_that_event(self, client, staff_user, add_file):
        inside = add_file("scan_inside.pdf")
        add_file("scan_outside.pdf")

        response = _search(client, staff_user, "scan", event=inside.event_id)

        assert _found(response) == {"scan_inside.pdf"}


class TestCompleteNameAcrossTheFacility:
    def test_only_the_complete_name_matches(self, client, staff_user, add_file):
        add_file("Bescheid.pdf")
        add_file("Bescheid_Miete.pdf")

        assert _found(_search(client, staff_user, "bescheid.PDF")) == {"Bescheid.pdf"}
        assert _found(_search(client, staff_user, "Bescheid")) == set()

    def test_a_document_type_filter_is_no_context_for_partial_matches(self, client, staff_user, add_file, event_type):
        add_file("Bescheid.pdf")

        response = _search(client, staff_user, "Besch", document_type=event_type[0].pk)

        assert _found(response) == set()

    def test_surrounding_whitespace_is_ignored(self, client, staff_user, add_file):
        add_file("Bescheid.pdf")

        assert _found(_search(client, staff_user, "  Bescheid.pdf ")) == {"Bescheid.pdf"}


class TestUnicode:
    @pytest.mark.parametrize(
        ("stored_form", "typed_form"),
        [("NFD", "NFC"), ("NFC", "NFD")],
    )
    def test_composed_and_decomposed_names_are_equal(self, client, staff_user, add_file, stored_form, typed_form):
        add_file(unicodedata.normalize(stored_form, "Gebühren.pdf"))

        response = _search(client, staff_user, unicodedata.normalize(typed_form, "GEBÜHREN.pdf"))

        assert len(response.context["attachments"]) == 1

    def test_case_folding_covers_the_sharp_s(self, client, staff_user, client_identified, add_file):
        add_file("Straße.pdf")

        assert _found(_search(client, staff_user, "STRASSE", client=client_identified.pk)) == {"Straße.pdf"}

    def test_a_plain_letter_does_not_match_an_umlaut(self, client, staff_user, client_identified, add_file):
        add_file(unicodedata.normalize("NFD", "Bär.pdf"))

        assert _found(_search(client, staff_user, "Ba", client=client_identified.pk)) == set()


class TestVisibility:
    def test_file_of_another_facility_stays_outside(
        self, client, staff_user, second_facility, second_facility_user, add_file
    ):
        add_file("same.pdf")
        foreign_type, foreign_template = _file_type(second_facility, "foreign")
        foreign_event = _event(second_facility, second_facility_user, foreign_type)
        _attach(second_facility, foreign_event, foreign_template, second_facility_user, "same.pdf")

        response = _search(client, staff_user, "same.pdf")

        assert response.context["standard_table_page"].paginator.count == 1
        assert response.context["attachments"][0]["attachment"].facility_id == staff_user.facility_id

    def test_foreign_context_finds_nothing(self, client, staff_user, second_facility, second_facility_user):
        foreign_client = _make_client(second_facility, second_facility_user, "FOREIGN")
        foreign_type, foreign_template = _file_type(second_facility, "foreign")
        foreign_event = _event(second_facility, second_facility_user, foreign_type, client=foreign_client)
        _attach(second_facility, foreign_event, foreign_template, second_facility_user, "foreign.pdf")

        response = _search(client, staff_user, "foreign", client=foreign_client.pk)

        assert _found(response) == set()

    def test_assistant_role_does_not_find_case_files(
        self, client, facility, staff_user, assistant_user, case_open, add_file
    ):
        case_type, case_template = _file_type(facility, "case", DocumentType.EntityType.CASE)
        case_open.document_type = case_type
        case_open.save()
        _attach(facility, case_open, case_template, staff_user, "case.pdf")
        add_file("event.pdf")

        assert _found(_search(client, staff_user, "case.pdf")) == {"case.pdf"}
        assert _found(_search(client, assistant_user, "case.pdf")) == set()
        assert _found(_search(client, assistant_user, "case", case=case_open.pk)) == set()
        assert _found(_search(client, assistant_user, "event.pdf")) == {"event.pdf"}

    @pytest.mark.parametrize("restricted", ["document-type", "field"])
    def test_sensitivity_above_the_role_stays_hidden(
        self, client, facility, assistant_user, lead_user, client_identified, add_file, restricted
    ):
        add_file("report_open.pdf")
        secret_type = _file_type(facility, "secret")
        add_file("report_secret.pdf", file_type=secret_type)
        document_type, template = secret_type
        model, pk = (DocumentType, document_type.pk) if restricted == "document-type" else (FieldTemplate, template.pk)
        model.objects.filter(pk=pk).update(sensitivity=DocumentType.Sensitivity.HIGH)

        assert _found(_search(client, lead_user, "report", client=client_identified.pk)) == {
            "report_open.pdf",
            "report_secret.pdf",
        }
        assert _found(_search(client, assistant_user, "report", client=client_identified.pk)) == {"report_open.pdf"}
        assert _found(_search(client, assistant_user, "report_secret.pdf")) == set()

    @pytest.mark.parametrize(
        "state",
        [{"is_deleted": True}, {"is_active": False}],
        ids=["trashed", "anonymized"],
    )
    def test_files_of_a_removed_person_stay_hidden(self, client, facility, staff_user, add_file, state):
        gone = _make_client(facility, staff_user, "GONE")
        add_file("file.pdf", client=gone)
        add_file("file.pdf")
        Client.objects.filter(pk=gone.pk).update(**state)

        response = _search(client, staff_user, "file.pdf")

        assert response.context["standard_table_page"].paginator.count == 1

    def test_deleted_event_and_trashed_case_stay_hidden(
        self, client, facility, staff_user, client_identified, case_open, add_file
    ):
        add_file("visible.pdf")
        deleted = add_file("deleted_event.pdf")
        Event.objects.filter(pk=deleted.event_id).update(is_deleted=True)
        case_type, case_template = _file_type(facility, "case", DocumentType.EntityType.CASE)
        case_open.document_type = case_type
        case_open.save()
        _attach(facility, case_open, case_template, staff_user, "trashed_case.pdf")
        Case.objects.filter(pk=case_open.pk).update(is_deleted=True)

        response = _search(client, staff_user, "pdf", client=client_identified.pk)

        assert _found(response) == {"visible.pdf"}


class TestVersionsAndRemovedFiles:
    def test_only_the_current_version_name_matches(self, client, staff_user, client_identified, add_file):
        previous = add_file("old_name.pdf")
        current = _attach(previous.facility, previous.event, previous.field_template, staff_user, "new_name.pdf")
        Attachment.objects.filter(pk=previous.pk).update(is_current=False, superseded_by=current)
        Attachment.objects.filter(pk=current.pk).update(entry_id=previous.entry_id)

        assert _found(_search(client, staff_user, "old", client=client_identified.pk)) == set()
        response = _search(client, staff_user, "new", client=client_identified.pk)
        assert _found(response) == {"new_name.pdf"}
        assert response.context["attachments"][0]["version_count"] == 2

    def test_removed_files_are_searched_in_the_removed_view_only(
        self, client, staff_user, lead_user, client_identified, add_file
    ):
        removed = add_file("scan_removed.pdf")
        add_file("scan_active.pdf")
        Attachment.objects.filter(pk=removed.pk).update(deleted_at=timezone.now())

        active = _search(client, lead_user, "scan", client=client_identified.pk)
        assert _found(active) == {"scan_active.pdf"}
        in_removed_view = _search(client, lead_user, "scan", client=client_identified.pk, removed="1")
        assert _found(in_removed_view) == {"scan_removed.pdf"}

    def test_removed_view_keeps_its_role_gate(self, client, staff_user, client_identified, add_file):
        removed = add_file("scan_removed.pdf")
        add_file("scan_active.pdf")
        Attachment.objects.filter(pk=removed.pk).update(deleted_at=timezone.now())

        response = _search(client, staff_user, "scan", client=client_identified.pk, removed="1")

        assert _found(response) == {"scan_active.pdf"}


class TestModules:
    @pytest.mark.parametrize("module", ["clients", "cases"])
    def test_disabled_module_gives_no_partial_context(
        self, client, facility, lead_user, client_identified, case_open, add_file, module
    ):
        add_file("Bescheid.pdf", case=case_open)
        Settings.objects.update_or_create(facility=facility, defaults={f"feature_{module}": False})
        context = {"client": client_identified.pk} if module == "clients" else {"case": case_open.pk}

        response = _search(client, lead_user, "Besch", **context)

        assert _found(response) == set()


class TestDamagedMetadata:
    def test_the_display_fallback_never_matches(self, client, staff_user, client_identified, add_file):
        broken = add_file("broken.pdf")
        add_file("intact.pdf")
        Attachment.objects.filter(pk=broken.pk).update(
            original_filename_encrypted={"__encrypted__": True, "value": "not-a-token"}
        )

        assert _found(_search(client, staff_user, "download", client=client_identified.pk)) == set()
        assert _found(_search(client, staff_user, "download")) == set()
        assert _found(_search(client, staff_user, "pdf", client=client_identified.pk)) == {"intact.pdf"}


class TestSizeLimit:
    @pytest.fixture
    def name_search(self):
        from core.services.file_vault import name_search

        return name_search

    def test_selection_at_the_limit_is_searched(self, client, staff_user, add_file, monkeypatch, name_search):
        monkeypatch.setattr(name_search, "FILENAME_SEARCH_MAX_FILES", 2)
        add_file("one.pdf")
        add_file("two.pdf")

        response = _search(client, staff_user, "one.pdf")

        assert _found(response) == {"one.pdf"}
        assert response.context["name_search_too_large"] is False

    def test_larger_selection_is_refused_before_any_decryption(
        self, client, staff_user, add_file, monkeypatch, name_search
    ):
        for name in ("one.pdf", "two.pdf", "three.pdf"):
            add_file(name)
        monkeypatch.setattr(name_search, "FILENAME_SEARCH_MAX_FILES", 2)

        def refuse(*args, **kwargs):
            raise AssertionError("must not decrypt")

        monkeypatch.setattr(name_search, "safe_decrypt", refuse)

        response = _search(client, staff_user, "one.pdf")

        assert _found(response) == set()
        assert response.context["name_search_too_large"] is True
        assert 'data-testid="attachment-name-search-too-large"' in response.content.decode()

    def test_hidden_files_do_not_count_towards_the_limit(
        self, client, facility, assistant_user, add_file, monkeypatch, name_search
    ):
        monkeypatch.setattr(name_search, "FILENAME_SEARCH_MAX_FILES", 1)
        add_file("open.pdf")
        secret_type = _file_type(facility, "secret")
        add_file("secret.pdf", file_type=secret_type)
        DocumentType.objects.filter(pk=secret_type[0].pk).update(sensitivity=DocumentType.Sensitivity.HIGH)

        response = _search(client, assistant_user, "open.pdf")

        assert response.context["name_search_too_large"] is False
        assert _found(response) == {"open.pdf"}


class TestExistingFilters:
    def test_type_filters_narrow_the_name_search(self, client, facility, staff_user, client_identified, add_file):
        other_type = _file_type(facility, "other")
        add_file("note_first.pdf")
        add_file("note_second.pdf", file_type=other_type)

        by_type = _search(client, staff_user, "note", client=client_identified.pk, document_type=other_type[0].pk)
        assert _found(by_type) == {"note_second.pdf"}
        by_mime = _search(client, staff_user, "note", client=client_identified.pk, mime_type="image/png")
        assert _found(by_mime) == set()

    def test_the_chosen_ordering_applies_to_the_matches(self, client, staff_user, client_identified, add_file):
        first = add_file("note_a.pdf")
        second = add_file("note_b.pdf")
        Attachment.objects.filter(pk=first.pk).update(file_size=10)
        Attachment.objects.filter(pk=second.pk).update(file_size=20)

        ascending = _search(client, staff_user, "note", client=client_identified.pk, sort="own:base:file_size")
        descending = _search(client, staff_user, "note", client=client_identified.pk, sort="-own:base:file_size")

        assert [row["original_filename"] for row in ascending.context["attachments"]] == ["note_a.pdf", "note_b.pdf"]
        assert [row["original_filename"] for row in descending.context["attachments"]] == ["note_b.pdf", "note_a.pdf"]


class TestPagination:
    @pytest.fixture(autouse=True)
    def _small_pages(self, monkeypatch):
        from core.views.attachments import AttachmentNameSearchView

        monkeypatch.setattr(AttachmentNameSearchView, "page_size", 2)

    def test_match_beyond_the_first_page_of_the_full_list_is_found(self, client, staff_user, add_file):
        add_file("wanted.pdf")
        for index in range(3):
            add_file(f"newer_{index}.pdf")

        response = _search(client, staff_user, "wanted.pdf")

        assert _found(response) == {"wanted.pdf"}

    def test_further_pages_send_the_term_in_the_body(self, client, staff_user, client_identified, add_file):
        for index in range(3):
            add_file(f"term_{index}.pdf")

        first = _search(client, staff_user, "term", client=client_identified.pk)
        second = _search(client, staff_user, "term", client=client_identified.pk, page="2")

        assert first.context["standard_table_page"].paginator.count == 3
        assert _found(first) == {"term_2.pdf", "term_1.pdf"}
        assert _found(second) == {"term_0.pdf"}
        content = first.content.decode()
        action = reverse("core:attachment_name_search") + f"?client={client_identified.pk}&amp;page=2"
        assert f'formaction="{action}"' in content
        assert 'name="filename" value="term"' in content
        assert "filename=term" not in content


class TestTermStaysInTheBody:
    def test_get_never_searches_and_returns_to_the_list(self, client, staff_user, client_identified):
        client.force_login(staff_user)
        url = reverse("core:attachment_name_search")

        response = client.get(url, {"client": str(client_identified.pk), "filename": "secret"})

        assert response.status_code == 302
        assert response.url == reverse("core:attachment_list") + f"?client={client_identified.pk}"

    def test_response_is_private_and_nothing_records_the_term(
        self, client, staff_user, client_identified, add_file, caplog
    ):
        add_file("confidential.pdf")
        client.force_login(staff_user)
        url = reverse("core:attachment_name_search") + f"?client={client_identified.pk}"
        audits = AuditLog.objects.count()
        caplog.set_level(logging.DEBUG)

        response = client.post(url, {"filename": "confidential"})

        assert _found(response) == {"confidential.pdf"}

        assert response["Cache-Control"] == "no-store, private"
        assert 'hx-history="false"' in response.content.decode()
        assert AuditLog.objects.count() == audits
        assert not SavedListFilter.objects.exists()
        assert "confidential" not in caplog.text

    def test_empty_term_searches_nothing(self, client, staff_user, add_file):
        add_file("file.pdf")

        response = _search(client, staff_user, "   ")

        assert _found(response) == set()
        assert 'data-testid="attachment-name-search-empty-term"' in response.content.decode()


class TestListEntry:
    def test_results_lead_back_to_the_list_with_the_same_filters(self, client, lead_user, client_identified, add_file):
        add_file("file.pdf")

        content = _search(client, lead_user, "file", client=client_identified.pk, removed="1").content.decode()

        back = reverse("core:attachment_list") + f"?client={client_identified.pk}&amp;removed=1"
        assert f'href="{back}"' in content
        assert content.count('data-testid="back-link"') == 1

    def test_list_offers_the_search_with_its_context_in_the_action(self, client, staff_user, client_identified):
        client.force_login(staff_user)

        content = client.get(reverse("core:attachment_list"), {"client": str(client_identified.pk)}).content.decode()

        action = reverse("core:attachment_name_search") + f"?client={client_identified.pk}"
        assert f'action="{action}"' in content
        assert 'data-name-search="partial"' in content

    def test_list_without_context_asks_for_the_complete_name(self, client, staff_user):
        client.force_login(staff_user)

        content = client.get(reverse("core:attachment_list")).content.decode()

        assert 'data-name-search="exact"' in content
        # A page with two search landmarks has to name this one.
        assert 'role="search" aria-label="Suche im Dateinamen"' in content


class TestFileTypeSelection:
    """The overview narrows by a stored file type, never by typed text."""

    @pytest.fixture
    def stored_types(self, add_file):
        add_file("letter.pdf")
        picture = add_file("picture.pdf")
        Attachment.objects.filter(pk=picture.pk).update(mime_type="image/png")

    def _list(self, web, user, **params):
        web.force_login(user)
        response = web.get(reverse("core:attachment_list"), params)
        assert response.status_code == 200
        return response

    def test_free_text_in_the_query_string_is_neither_applied_nor_shown(self, client, staff_user, stored_types):
        response = self._list(client, staff_user, q="Mustermann")

        assert _found(response) == {"letter.pdf", "picture.pdf"}
        assert "Mustermann" not in response.content.decode()

    def test_the_selected_type_filters_the_list(self, client, staff_user, stored_types):
        response = self._list(client, staff_user, mime_type="image/png")

        assert _found(response) == {"picture.pdf"}
        content = response.content.decode()
        assert re.search(r'<select[^>]*name="mime_type"', content)
        assert re.search(r'<option value="image/png"[^>]*selected', content)

    def test_a_jpeg_reported_as_image_jpg_is_listed_as_jpeg(
        self, client, facility, staff_user, client_identified, event_type
    ):
        buffer = io.BytesIO()
        Image.new("RGB", (2, 2)).save(buffer, "JPEG")
        upload = SimpleUploadedFile("photo.jpg", buffer.getvalue(), content_type="image/jpg")
        document_type, template = event_type
        owner = _event(facility, staff_user, document_type, client=client_identified)
        store_encrypted_file(facility, upload, template, owner, staff_user)

        response = self._list(client, staff_user, mime_type="image/jpeg")

        assert _found(response) == {"photo.jpg"}

    @pytest.mark.parametrize(
        ("selected", "reported"),
        [("application/zip", "application/x-zip-compressed"), ("image/bmp", "image/x-ms-bmp")],
    )
    def test_another_reported_spelling_counts_as_the_selected_type(
        self, client, staff_user, add_file, selected, reported
    ):
        stored = add_file("file.pdf")
        Attachment.objects.filter(pk=stored.pk).update(mime_type=reported)

        response = self._list(client, staff_user, mime_type=selected)

        assert _found(response) == {"file.pdf"}

    @pytest.mark.parametrize("value", ["image/", "Mustermann"])
    def test_an_unknown_type_is_ignored_and_not_repeated(self, client, staff_user, stored_types, value):
        response = self._list(client, staff_user, mime_type=value)

        assert _found(response) == {"letter.pdf", "picture.pdf"}
        assert f'value="{value}"' not in response.content.decode()
        assert "Mustermann" not in response.content.decode()

    def test_the_name_search_ignores_free_text_and_drops_it(self, client, staff_user, client_identified, add_file):
        add_file("note.pdf")

        response = _search(client, staff_user, "note", client=client_identified.pk, q="Mustermann")

        assert _found(response) == {"note.pdf"}
        assert "Mustermann" not in response.content.decode()
        redirected = client.get(reverse("core:attachment_name_search"), {"q": "Mustermann"})
        assert redirected.url == reverse("core:attachment_list")


class TestQueryBudget:
    @pytest.mark.parametrize("files", [2, 12])
    def test_queries_do_not_grow_with_the_number_of_files(
        self, client, lead_user, client_identified, add_file, django_assert_max_num_queries, files
    ):
        for index in range(files):
            add_file(f"budget_{index}.pdf")
        client.force_login(lead_user)
        url = reverse("core:attachment_name_search") + f"?client={client_identified.pk}"

        with django_assert_max_num_queries(QUERY_BUDGET):
            response = client.post(url, {"filename": "budget"})

        assert len(response.context["attachments"]) == files
