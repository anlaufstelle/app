"""Zentrale Datei-Uebersicht — Befunde B1-B3 + Owner-Generik (M24/AP4, Refs #1738).

Die Uebersicht (``core:attachment_list``) war bis M24 fest an das Ereignis
gebunden (Basis-Queryset ``event__facility=…``). Beim Umbau auf die
owner-generische Pipeline sind dabei drei Bestandsbefunde aufgefallen, die
hier je mit eigenem Failing-Test fixiert werden:

* **B1** — soft-geloeschte Anhaenge (``deleted_at``) erschienen weiter,
* **B2** — das Dokumentationstyp-Dropdown leakte HIGH-Typnamen an die Assistenz,
* **B3** — ein Nicht-UUID in ``?client=`` erzeugte HTTP 500.
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.models import Case, Client, DocumentType, DocumentTypeField, Event, FieldTemplate
from core.services.file_vault import store_encrypted_file
from core.views.attachments import AttachmentListView

pytestmark = pytest.mark.django_db

PDF_HEADER = (
    b"%PDF-1.4\n"
    b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Count 0/Kids[]>>endobj\n"
    b"xref\n0 3\n0000000000 65535 f\n"
    b"trailer<</Size 3/Root 1 0 R>>\n"
    b"startxref\n9\n%%EOF\n"
)

LIST_URL_NAME = "core:attachment_list"


def _owner_id_links(content: str) -> list[tuple[str, str]]:
    """``(href, accessible name)`` of every linked attachment ID, in any attribute order."""
    links = []
    for tag in re.findall(r'<a [^>]*data-testid="attachment-owner-id-link"[^>]*>', content):
        links.append((re.search(r'href="([^"]*)"', tag)[1], re.search(r'aria-label="([^"]*)"', tag)[1]))
    return links


def _file_template(facility, name, *, sensitivity=DocumentType.Sensitivity.NORMAL):
    return FieldTemplate.objects.create(
        facility=facility,
        name=name,
        field_type=FieldTemplate.FieldType.FILE,
        sensitivity=sensitivity,
    )


def _doc_type(facility, name, entity_type, *, sensitivity=DocumentType.Sensitivity.NORMAL, file_field=None):
    dt = DocumentType.objects.create(
        facility=facility,
        name=name,
        entity_type=entity_type,
        sensitivity=sensitivity,
    )
    if file_field is not None:
        DocumentTypeField.objects.create(document_type=dt, field_template=file_field, sort_order=0)
    return dt


def _attach(facility, owner, ft, user, filename):
    upload = SimpleUploadedFile(filename, PDF_HEADER + filename.encode(), content_type="application/pdf")
    attachment = store_encrypted_file(facility, upload, ft, owner, user)
    owner.data_json = dict(owner.data_json or {})
    owner.data_json[ft.slug] = {"__files__": True, "entries": [{"id": str(attachment.pk), "sort": 0}]}
    owner.save(update_fields=["data_json"])
    return attachment


@pytest.fixture
def event_attachment(facility, staff_user, client_identified):
    ft = _file_template(facility, "Ereignis-Datei")
    dt = _doc_type(facility, "Ereignistyp mit Datei", DocumentType.EntityType.EVENT, file_field=ft)
    event = Event.objects.create(
        facility=facility,
        client=client_identified,
        document_type=dt,
        occurred_at=timezone.now(),
        data_json={},
        created_by=staff_user,
    )
    return event, _attach(facility, event, ft, staff_user, "ereignis.pdf"), dt, ft


# ---------------------------------------------------------------------------
# B1 — soft-geloeschte Anhaenge
# ---------------------------------------------------------------------------


class TestSoftDeletedAttachmentsAreHidden:
    """B1 (Refs #1738): ``deleted_at`` blendet den Anhang ueberall aus — nur die
    Uebersicht hatte den Filter nicht.

    Der Download-View wies soft-geloeschte Anhaenge seit L5 (Refs #1375) mit 404
    ab; die Uebersicht listete sie weiter samt Dateiname und Download-Link. Wer
    einen Anhang entfernt hat, darf ihn dort nicht wiederfinden.
    """

    def test_soft_deleted_attachment_is_not_listed(self, client, staff_user, event_attachment):
        _event, attachment, _dt, _ft = event_attachment
        attachment.deleted_at = timezone.now()
        attachment.save(update_fields=["deleted_at"])
        client.force_login(staff_user)
        response = client.get(reverse(LIST_URL_NAME))
        assert response.status_code == 200
        assert "ereignis.pdf" not in response.content.decode()

    def test_active_attachment_is_still_listed(self, client, staff_user, event_attachment):
        client.force_login(staff_user)
        response = client.get(reverse(LIST_URL_NAME))
        assert "ereignis.pdf" in response.content.decode()


# ---------------------------------------------------------------------------
# B2 — Dropdown-Leak von HIGH-Typnamen
# ---------------------------------------------------------------------------


class TestDropdownSensitivityFilter:
    """B2 (Refs #1738, Security): das Filter-Dropdown listete ALLE aktiven
    Ereignistypen — auch solche, deren Sensitivitaet die Rolle nicht sehen darf.

    Der Typname ist selbst eine Information („Krisengespraech", „Suizidprotokoll"):
    die Zeilen waren korrekt gefiltert, der Name stand trotzdem im HTML.
    """

    def test_high_type_name_is_not_offered_to_assistant(self, client, assistant_user, facility):
        ft = _file_template(facility, "Geheimdatei")
        high = _doc_type(
            facility,
            "Hochsensibler Typ",
            DocumentType.EntityType.EVENT,
            sensitivity=DocumentType.Sensitivity.HIGH,
            file_field=ft,
        )
        client.force_login(assistant_user)
        response = client.get(reverse(LIST_URL_NAME))
        assert response.status_code == 200
        assert high.pk not in [dt.pk for dt in response.context["doc_types"]]
        assert "Hochsensibler Typ" not in response.content.decode()

    def test_normal_type_stays_offered(self, client, assistant_user, event_attachment):
        _event, _attachment, dt, _ft = event_attachment
        client.force_login(assistant_user)
        response = client.get(reverse(LIST_URL_NAME))
        assert dt.pk in [d.pk for d in response.context["doc_types"]]


# ---------------------------------------------------------------------------
# B3 — Nicht-UUID im Personen-Filter
# ---------------------------------------------------------------------------


class TestClientFilterGuard:
    """B3 (Refs #1738): ``?client=keine-uuid`` erzeugte HTTP 500.

    Das Eingabefeld ist ein freies Textfeld mit ``hx-trigger="keyup"`` — jeder
    Tastendruck vor der vollstaendigen UUID schickte einen Request. Postgres
    lehnt den Vergleich mit ``ValidationError`` ab, Django gab 500 zurueck.
    Fail-closed: unbrauchbarer Filter ⇒ leere Ergebnismenge.
    """

    def test_non_uuid_client_filter_returns_empty_result(self, client, staff_user, event_attachment):
        client.force_login(staff_user)
        response = client.get(reverse(LIST_URL_NAME), {"client": "keine-uuid"})
        assert response.status_code == 200
        assert response.context["attachments"] == []
        assert "ereignis.pdf" not in response.content.decode()

    def test_empty_client_filter_lists_everything(self, client, staff_user, event_attachment):
        client.force_login(staff_user)
        response = client.get(reverse(LIST_URL_NAME), {"client": ""})
        assert response.status_code == 200
        assert "ereignis.pdf" in response.content.decode()

    def test_matching_client_filter_still_works(self, client, staff_user, event_attachment, client_identified):
        client.force_login(staff_user)
        response = client.get(reverse(LIST_URL_NAME), {"client": str(client_identified.pk)})
        assert response.status_code == 200
        assert "ereignis.pdf" in response.content.decode()


# ---------------------------------------------------------------------------
# Owner-Generik
# ---------------------------------------------------------------------------


@pytest.fixture
def three_owner_attachments(facility, staff_user, client_identified):
    """Je ein Anhang an Ereignis, Person und Fall — derselben Person zugeordnet."""
    ft_event = _file_template(facility, "E-Datei")
    ft_client = _file_template(facility, "P-Datei")
    ft_case = _file_template(facility, "F-Datei")
    dt_event = _doc_type(facility, "E-Typ", DocumentType.EntityType.EVENT, file_field=ft_event)
    dt_client = _doc_type(facility, "P-Typ", DocumentType.EntityType.CLIENT, file_field=ft_client)
    dt_case = _doc_type(facility, "F-Typ", DocumentType.EntityType.CASE, file_field=ft_case)

    event = Event.objects.create(
        facility=facility,
        client=client_identified,
        document_type=dt_event,
        occurred_at=timezone.now(),
        data_json={},
        created_by=staff_user,
    )
    client_identified.document_type = dt_client
    client_identified.save(update_fields=["document_type", "data_json"])
    case = Case.objects.create(
        facility=facility,
        client=client_identified,
        title="Owner-Fall",
        document_type=dt_case,
        created_by=staff_user,
    )
    return {
        "event": (event, _attach(facility, event, ft_event, staff_user, "aus_ereignis.pdf")),
        "client": (client_identified, _attach(facility, client_identified, ft_client, staff_user, "aus_person.pdf")),
        "case": (case, _attach(facility, case, ft_case, staff_user, "aus_fall.pdf")),
        "types": (dt_event, dt_client, dt_case),
    }


class TestRevokedClientOwnerBoundary:
    """Die Loeschgrenze der Person greift auf ALLEN Owner-Flaechen (Refs #1777).

    Fuer eine Person im Papierkorb (``is_deleted=True``) liefern Personen-Detail,
    -Bearbeiten und Fall-Detail seit #1737/#1777 404. Die Datei-Uebersicht darf
    dieselben Anhaenge dann nicht mehr listen — weder die personen-eigenen noch
    die fall-eigenen. ``Case.is_deleted`` wird nie gesetzt (die Grenze verlaeuft
    ueber ``case.client``), daher fing der bisherige ``case__is_deleted=False``-
    Filter die Fall-Datei nicht.
    """

    def test_trashed_client_hides_own_and_case_attachments(self, client, staff_user, three_owner_attachments):
        person, _ = three_owner_attachments["client"]
        person.is_deleted = True
        person.deleted_at = timezone.now()
        person.save(update_fields=["is_deleted", "deleted_at"])
        client.force_login(staff_user)
        content = client.get(reverse(LIST_URL_NAME)).content.decode()
        assert "aus_person.pdf" not in content
        assert "aus_fall.pdf" not in content

    def test_anonymized_client_hides_case_attachment(self, client, staff_user, three_owner_attachments):
        person, _ = three_owner_attachments["client"]
        person.is_active = False
        person.save(update_fields=["is_active"])
        client.force_login(staff_user)
        content = client.get(reverse(LIST_URL_NAME)).content.decode()
        assert "aus_fall.pdf" not in content
        assert "aus_person.pdf" not in content


class TestOwnerGenericOverview:
    def test_all_three_owners_are_listed(self, client, staff_user, three_owner_attachments):
        client.force_login(staff_user)
        content = client.get(reverse(LIST_URL_NAME)).content.decode()
        assert "aus_ereignis.pdf" in content
        assert "aus_person.pdf" in content
        assert "aus_fall.pdf" in content

    def test_owner_column_labels_and_links(self, client, staff_user, three_owner_attachments):
        """Spalte „Zugeordnet zu": Owner-Typ + Link dorthin, wo die Rolle darf."""
        client.force_login(staff_user)
        rows = {item["original_filename"]: item for item in client.get(reverse(LIST_URL_NAME)).context["attachments"]}
        event, _ = three_owner_attachments["event"]
        person, _ = three_owner_attachments["client"]
        case, _ = three_owner_attachments["case"]
        assert rows["aus_ereignis.pdf"]["owner_url"] == reverse("core:event_detail", kwargs={"pk": event.pk})
        assert rows["aus_person.pdf"]["owner_url"] == reverse("core:client_detail", kwargs={"pk": person.pk})
        assert rows["aus_fall.pdf"]["owner_url"] == reverse("core:case_detail", kwargs={"pk": case.pk})
        assert {row["owner_type"] for row in rows.values()} == {"event", "client", "case"}

    def test_row_id_links_to_the_owner_record_and_says_so(self, client, staff_user, three_owner_attachments):
        """The attachment ID opens its owner; its name says which record opens, not only the file.

        Refs #2946 (CRM review B4): the ID belongs to the attachment but leads to the
        person, case or event. A name of only "<ID> · file.pdf" announced the file.
        """
        client.force_login(staff_user)
        response = client.get(reverse(LIST_URL_NAME))
        content = response.content.decode()
        rows = {item["original_filename"]: item for item in response.context["attachments"]}
        links = _owner_id_links(content)

        for filename, row in rows.items():
            short = str(row["attachment"].pk)[:8]
            name = f"{short} · {row['owner_label']} zur Datei {filename}"
            assert [href for href, label in links if label == name] == [row["owner_url"]]
            # Der dedizierte Download-Link bleibt bestehen.
            assert row["download_url"] in content

    def test_owner_link_name_escapes_the_file_name_once(self):
        from django.template.loader import render_to_string

        html = render_to_string(
            "core/attachments/partials/attachment_table.html",
            {
                "list_columns": {
                    "columns": [
                        {"base": "id", "label": "ID", "linked": True},
                        {"base": "filename", "label": "Dateiname"},
                    ]
                },
                "attachments": [
                    {
                        "attachment": SimpleNamespace(
                            pk="0f8fad5b-d9cb-469f-a165-70867728950e",
                            mime_type="application/pdf",
                            created_at=timezone.now(),
                        ),
                        "owner_type": "client",
                        "owner_label": "Person",
                        "owner_url": "/clients/x/",
                        "original_filename": '<b>"a&b".pdf',
                        "file_size_display": "1 KB",
                        "doc_type_name": "P-Typ",
                        "client_pseudonym": "P",
                        "download_url": "/attachments/x/download/",
                    }
                ],
            },
        )
        names = {label for _href, label in _owner_id_links(html)}
        assert names == {"0f8fad5b · Person zur Datei &lt;b&gt;&quot;a&amp;b&quot;.pdf"}

    def test_row_id_without_owner_url_renders_as_plain_text(self):
        """Fallback: ohne ``owner_url`` bleibt die ID unverlinkt (kein toter Link)."""
        from django.template.loader import render_to_string

        html = render_to_string(
            "core/attachments/partials/attachment_table.html",
            {
                "list_columns": {
                    "columns": [
                        {"base": "id", "label": "ID", "linked": True},
                        {"base": "filename", "label": "Dateiname"},
                    ]
                },
                "attachments": [
                    {
                        "attachment": SimpleNamespace(
                            pk="751efe21", mime_type="application/pdf", created_at=timezone.now()
                        ),
                        "owner_type": "case",
                        "owner_label": "Fall",
                        "owner_url": "",
                        "original_filename": "ohne_ziel.pdf",
                        "file_size_display": "1 KB",
                        "doc_type_name": "F-Typ",
                        "client_pseudonym": "—",
                        "download_url": "/attachments/x/download/",
                    }
                ],
            },
        )
        assert 'data-record-id="751efe21"' in html
        assert "ohne_ziel.pdf" in html
        assert 'data-testid="attachment-owner-id-link"' not in html

    def test_download_links_point_to_the_owner_route(self, client, staff_user, three_owner_attachments):
        client.force_login(staff_user)
        rows = {item["original_filename"]: item for item in client.get(reverse(LIST_URL_NAME)).context["attachments"]}
        person, person_attachment = three_owner_attachments["client"]
        assert rows["aus_person.pdf"]["download_url"] == reverse(
            "core:client_attachment_download",
            kwargs={"pk": person.pk, "attachment_pk": person_attachment.pk},
        )

    def test_client_filter_matches_all_three_owner_sources(self, client, staff_user, three_owner_attachments):
        person, _ = three_owner_attachments["client"]
        client.force_login(staff_user)
        content = client.get(reverse(LIST_URL_NAME), {"client": str(person.pk)}).content.decode()
        assert "aus_ereignis.pdf" in content
        assert "aus_person.pdf" in content
        assert "aus_fall.pdf" in content

    def test_doc_type_filter_matches_all_three_owner_sources(self, client, staff_user, three_owner_attachments):
        _dt_event, dt_client, _dt_case = three_owner_attachments["types"]
        client.force_login(staff_user)
        content = client.get(reverse(LIST_URL_NAME), {"document_type": str(dt_client.pk)}).content.decode()
        assert "aus_person.pdf" in content
        assert "aus_ereignis.pdf" not in content
        assert "aus_fall.pdf" not in content

    def test_assistant_never_sees_case_owned_rows(self, client, assistant_user, three_owner_attachments):
        """Rollen-Gefaelle (ADR-039 §12): Faelle sind fuer die Assistenz
        unsichtbar — auch ihre Dateien und ihre Typnamen."""
        _dt_event, _dt_client, dt_case = three_owner_attachments["types"]
        client.force_login(assistant_user)
        response = client.get(reverse(LIST_URL_NAME))
        content = response.content.decode()
        assert "aus_fall.pdf" not in content
        assert "aus_ereignis.pdf" in content
        assert "aus_person.pdf" in content
        assert dt_case.pk not in [dt.pk for dt in response.context["doc_types"]]

    def test_trashed_client_owner_is_hidden(self, client, staff_user, three_owner_attachments):
        person, _ = three_owner_attachments["client"]
        person.is_deleted = True
        person.deleted_at = timezone.now()
        person.save(update_fields=["is_deleted", "deleted_at"])
        client.force_login(staff_user)
        content = client.get(reverse(LIST_URL_NAME)).content.decode()
        assert "aus_person.pdf" not in content

    def test_trashed_event_owner_is_hidden(self, client, staff_user, three_owner_attachments):
        """Der Papierkorb-Filter gilt fuer ALLE drei Owner-Arten.

        Integrations-Review (Refs #1738): gepinnt war nur der Personen-Zweig.
        ``Event`` traegt ein eigenes ``is_deleted`` (kein
        ``SoftDeletableModel``) — faellt seine Klausel weg, taucht eine aus dem
        Zeitstrom entfernte Datei hier wieder auf, samt Download-Link.
        """
        event, _ = three_owner_attachments["event"]
        event.is_deleted = True
        event.save(update_fields=["is_deleted"])
        client.force_login(staff_user)
        content = client.get(reverse(LIST_URL_NAME)).content.decode()
        assert "aus_ereignis.pdf" not in content
        assert "aus_person.pdf" in content
        assert "aus_fall.pdf" in content

    def test_trashed_case_owner_is_hidden(self, client, staff_user, three_owner_attachments):
        """Spiegel fuer den Fall-Zweig (``Case`` erbt ``is_deleted``)."""
        case, _ = three_owner_attachments["case"]
        case.is_deleted = True
        case.deleted_at = timezone.now()
        case.save(update_fields=["is_deleted", "deleted_at"])
        client.force_login(staff_user)
        content = client.get(reverse(LIST_URL_NAME)).content.decode()
        assert "aus_fall.pdf" not in content
        assert "aus_ereignis.pdf" in content
        assert "aus_person.pdf" in content

    def test_owner_without_document_type_is_hidden_fail_closed(self, client, staff_user, facility, client_identified):
        """Ohne ``document_type`` gibt es keine Bezugs-Sensitivitaet — die Zeile
        bleibt fuer JEDE Rolle unsichtbar (fail-closed), statt still als NORMAL
        durchzurutschen."""
        ft = _file_template(facility, "Typlos-Datei")
        person = Client.objects.create(
            facility=facility,
            pseudonym="Typlos",
            contact_stage=Client.ContactStage.IDENTIFIED,
            created_by=staff_user,
        )
        _attach(facility, person, ft, staff_user, "typlos.pdf")
        client.force_login(staff_user)
        assert "typlos.pdf" not in client.get(reverse(LIST_URL_NAME)).content.decode()

    def test_field_sensitivity_still_filters(self, client, staff_user, facility, client_identified):
        ft_high = _file_template(facility, "Feld-HIGH", sensitivity=DocumentType.Sensitivity.HIGH)
        dt = _doc_type(facility, "P-Typ-Feldsens", DocumentType.EntityType.CLIENT, file_field=ft_high)
        client_identified.document_type = dt
        client_identified.save(update_fields=["document_type", "data_json"])
        _attach(facility, client_identified, ft_high, staff_user, "feld_high.pdf")
        client.force_login(staff_user)
        assert "feld_high.pdf" not in client.get(reverse(LIST_URL_NAME)).content.decode()

    def test_dropdown_only_offers_types_with_a_file_field(self, client, staff_user, three_owner_attachments, facility):
        """E21-Revision (Refs #1738): das Dropdown ist ein DATEI-Filter — Typen
        ohne FILE-Feld koennen dort nie ein Ergebnis liefern."""
        without_file = _doc_type(facility, "Ohne Datei", DocumentType.EntityType.EVENT)
        dt_event, dt_client, dt_case = three_owner_attachments["types"]
        client.force_login(staff_user)
        offered = [dt.pk for dt in client.get(reverse(LIST_URL_NAME)).context["doc_types"]]
        assert without_file.pk not in offered
        assert {dt_event.pk, dt_client.pk, dt_case.pk} <= set(offered)

    def test_cross_facility_attachment_is_never_listed(self, client, staff_user, foreign_client_attachment):
        client.force_login(staff_user)
        assert "authz.pdf" not in client.get(reverse(LIST_URL_NAME)).content.decode()


@pytest.fixture
def offered_type_candidates(facility, second_facility):
    """Document types that probe each condition of the displayed type choice."""
    ft = _file_template(facility, "Auswahl-Datei")
    foreign_ft = _file_template(second_facility, "Fremde Auswahl-Datei")
    inactive = _doc_type(facility, "Stillgelegter Dateityp", DocumentType.EntityType.EVENT, file_field=ft)
    inactive.is_active = False
    inactive.save(update_fields=["is_active"])
    return {
        "event": _doc_type(facility, "Sichtbarer Dateityp", DocumentType.EntityType.EVENT, file_field=ft),
        "case": _doc_type(facility, "Fallakte mit Dateien", DocumentType.EntityType.CASE, file_field=ft),
        "inactive": inactive,
        "without_file": _doc_type(facility, "Typ ganz ohne Datei", DocumentType.EntityType.EVENT),
        "foreign": _doc_type(
            second_facility, "Dateityp der Nachbarstelle", DocumentType.EntityType.EVENT, file_field=foreign_ft
        ),
    }


def _displayed_type_choices(response) -> dict[str, str]:
    """Choices of the rendered "document type" filter, keyed by primary key."""
    (control,) = [c for c in response.context["standard_table_controls"] if c["key"] == "document_type"]
    return dict(control["choices"])


class TestDisplayedDocumentTypeChoices:
    """The rendered filter choice, not the unread ``doc_types`` context value.

    The template renders ``standard_table_controls``; its choices come from
    ``extended_list_tables._document_types``. Type names are information in
    themselves (ADR-039 §12), so every condition is pinned on what is shown.
    """

    def test_staff_with_case_module_sees_only_active_own_file_types(self, client, staff_user, offered_type_candidates):
        client.force_login(staff_user)
        response = client.get(reverse(LIST_URL_NAME))
        offered = _displayed_type_choices(response)
        content = response.content.decode()
        for key in ("event", "case"):
            dt = offered_type_candidates[key]
            assert offered.get(str(dt.pk)) == dt.name
            assert dt.name in content
        for key in ("inactive", "without_file", "foreign"):
            dt = offered_type_candidates[key]
            assert str(dt.pk) not in offered
            assert dt.name not in content

    def test_assistant_is_never_offered_a_case_type(self, client, assistant_user, offered_type_candidates):
        client.force_login(assistant_user)
        response = client.get(reverse(LIST_URL_NAME))
        offered = _displayed_type_choices(response)
        case_type, event_type = offered_type_candidates["case"], offered_type_candidates["event"]
        assert str(case_type.pk) not in offered
        assert case_type.name not in response.content.decode()
        assert offered.get(str(event_type.pk)) == event_type.name

    def test_staff_without_case_module_is_not_offered_a_case_type(
        self, client, staff_user, settings_obj, offered_type_candidates
    ):
        settings_obj.feature_cases = False
        settings_obj.save(update_fields=["feature_cases"])
        client.force_login(staff_user)
        response = client.get(reverse(LIST_URL_NAME))
        offered = _displayed_type_choices(response)
        case_type, event_type = offered_type_candidates["case"], offered_type_candidates["event"]
        assert str(case_type.pk) not in offered
        assert case_type.name not in response.content.decode()
        assert offered.get(str(event_type.pk)) == event_type.name


class TestRawVisibilityQuerysetCharacterization:
    """Pinnt die rohe Compliance-Menge vor dem Service-Umzug (Refs #1837)."""

    @staticmethod
    def _raw_rows(client, user, params=None):
        client.force_login(user)
        # DTO-Bau bewusst neutralisieren: die Assertions laufen auf den vom
        # Queryset gelieferten Attachment-Instanzen samt Annotationen.
        with patch.object(AttachmentListView, "_build_row", side_effect=lambda _user, attachment, **_flags: attachment):
            return client.get(reverse(LIST_URL_NAME), params or {}).context["attachments"]

    def test_staff_raw_queryset_is_owner_scoped_and_sensitivity_filtered(
        self,
        client,
        staff_user,
        facility,
        three_owner_attachments,
        versioned_client_attachment,
    ):
        hidden_field = _file_template(
            facility,
            "Nur Leitung",
            sensitivity=DocumentType.Sensitivity.HIGH,
        )
        hidden_type = _doc_type(
            facility,
            "Normale Person mit geheimem Feld",
            DocumentType.EntityType.CLIENT,
            file_field=hidden_field,
        )
        hidden_person = Client.objects.create(
            facility=facility,
            pseudonym="Verdeckte Datei",
            document_type=hidden_type,
            created_by=staff_user,
        )
        hidden_attachment = _attach(
            facility,
            hidden_person,
            hidden_field,
            staff_user,
            "feld_high_verdeckt.pdf",
        )
        typeless_person = Client.objects.create(
            facility=facility,
            pseudonym="Ohne Dokumentationstyp",
            created_by=staff_user,
        )
        typeless_attachment = _attach(
            facility,
            typeless_person,
            _file_template(facility, "Typfreie Datei"),
            staff_user,
            "typfrei_verdeckt.pdf",
        )
        revoked_field = _file_template(facility, "Widerrufene Datei")
        revoked_type = _doc_type(
            facility,
            "Widerrufener Personentyp",
            DocumentType.EntityType.CLIENT,
            file_field=revoked_field,
        )
        revoked_person = Client.objects.create(
            facility=facility,
            pseudonym="Widerrufen",
            document_type=revoked_type,
            created_by=staff_user,
        )
        revoked_attachment = _attach(
            facility,
            revoked_person,
            revoked_field,
            staff_user,
            "widerrufen_verdeckt.pdf",
        )
        revoked_person.is_deleted = True
        revoked_person.deleted_at = timezone.now()
        revoked_person.save(update_fields=["is_deleted", "deleted_at"])

        rows = self._raw_rows(client, staff_user)
        visible_pks = {three_owner_attachments[owner_type][1].pk for owner_type in ("event", "client", "case")}
        chain_head = versioned_client_attachment.versions[-1]
        visible_pks.add(chain_head.pk)

        raw_pks = {attachment.pk for attachment in rows}
        assert raw_pks == visible_pks
        assert {hidden_attachment.pk, typeless_attachment.pk, revoked_attachment.pk}.isdisjoint(raw_pks)
        assert {attachment.owner_sensitivity for attachment in rows} == {DocumentType.Sensitivity.NORMAL}
        assert {attachment.pk: attachment.version_count for attachment in rows} == {
            **{three_owner_attachments[owner_type][1].pk: 1 for owner_type in ("event", "client", "case")},
            chain_head.pk: 3,
        }
        assert all(attachment.is_current for attachment in rows)

    def test_assistant_raw_queryset_excludes_case_owner(self, client, assistant_user, three_owner_attachments):
        rows = self._raw_rows(client, assistant_user)

        assert {attachment.pk for attachment in rows} == {
            three_owner_attachments["event"][1].pk,
            three_owner_attachments["client"][1].pk,
        }

    def test_removed_raw_queryset_preserves_all_visibility_boundaries(
        self,
        client,
        lead_user,
        staff_user,
        facility,
        versioned_client_attachment,
    ):
        removed_at = timezone.now()
        versions = versioned_client_attachment.versions
        type(versions[0]).objects.filter(entry_id=versions[-1].entry_id).update(deleted_at=removed_at)

        typeless_person = Client.objects.create(
            facility=facility,
            pseudonym="Entfernt ohne Typ",
            created_by=staff_user,
        )
        typeless_attachment = _attach(
            facility,
            typeless_person,
            _file_template(facility, "Entfernt typfrei"),
            staff_user,
            "entfernt_typfrei.pdf",
        )
        type(typeless_attachment).objects.filter(pk=typeless_attachment.pk).update(deleted_at=removed_at)

        revoked_field = _file_template(facility, "Entfernt widerrufen")
        revoked_type = _doc_type(
            facility,
            "Entfernter widerrufener Typ",
            DocumentType.EntityType.CLIENT,
            file_field=revoked_field,
        )
        revoked_person = Client.objects.create(
            facility=facility,
            pseudonym="Entfernt widerrufen",
            document_type=revoked_type,
            created_by=staff_user,
        )
        revoked_attachment = _attach(
            facility,
            revoked_person,
            revoked_field,
            staff_user,
            "entfernt_widerrufen.pdf",
        )
        type(revoked_attachment).objects.filter(pk=revoked_attachment.pk).update(deleted_at=removed_at)
        revoked_person.is_active = False
        revoked_person.save(update_fields=["is_active"])

        rows = self._raw_rows(client, lead_user, {"removed": "1"})

        assert [attachment.pk for attachment in rows] == [versions[-1].pk]
        assert typeless_attachment.pk not in {attachment.pk for attachment in rows}
        assert revoked_attachment.pk not in {attachment.pk for attachment in rows}
        assert rows[0].deleted_at is not None
        assert rows[0].is_current is True
        assert rows[0].owner_sensitivity == DocumentType.Sensitivity.NORMAL
        assert rows[0].version_count == 3


# ---------------------------------------------------------------------------
# B4 — Versionsketten in der Uebersicht (Refs #1781)
# ---------------------------------------------------------------------------


def _replace(facility, owner, ft, user, filename, previous):
    """Ersetzt ``previous`` durch eine neue Version derselben Kette."""
    upload = SimpleUploadedFile(filename, PDF_HEADER + filename.encode(), content_type="application/pdf")
    return store_encrypted_file(facility, upload, ft, owner, user, supersedes=previous)


@pytest.fixture
def versioned_client_attachment(facility, staff_user, client_identified):
    """Personen-eigene Kette mit drei Versionen (v3 ist die Spitze)."""
    ft = _file_template(facility, "Versionierte Datei")
    dt = _doc_type(facility, "P-Typ versioniert", DocumentType.EntityType.CLIENT, file_field=ft)
    client_identified.document_type = dt
    client_identified.save(update_fields=["document_type", "data_json"])
    v1 = _attach(facility, client_identified, ft, staff_user, "vertrag_v1.pdf")
    v2 = _replace(facility, client_identified, ft, staff_user, "vertrag_v2.pdf", v1)
    v3 = _replace(facility, client_identified, ft, staff_user, "vertrag_v3.pdf", v2)
    return SimpleNamespace(owner=client_identified, field_template=ft, doc_type=dt, versions=[v1, v2, v3])


class TestOverviewShowsChainHeadsOnly:
    """B4 (Refs #1781):
    Die Uebersicht listete jede nicht-soft-geloeschte Zeile — also auch jede
    ersetzte Vorversion. Eine dreifach ersetzte Datei erschien viermal, mit
    identischem Owner und fast identischem Namen; welche davon die aktuelle war,
    stand nirgends. Maintainer-Entscheid (Refs #1785): nur Ketten-Spitzen
    (``is_current=True``) zeigen, die Kettenlaenge als Badge.

    Der Soft-Delete-Filter aus B1 bleibt daneben bestehen — beide Bedingungen
    sind unabhaengig (eine Spitze kann soft-geloescht sein).
    """

    def test_superseded_versions_disappear_from_the_list(self, client, staff_user, versioned_client_attachment):
        client.force_login(staff_user)
        content = client.get(reverse(LIST_URL_NAME)).content.decode()
        assert "vertrag_v3.pdf" in content
        assert "vertrag_v2.pdf" not in content
        assert "vertrag_v1.pdf" not in content

    def test_only_the_head_row_reaches_the_context(self, client, staff_user, versioned_client_attachment):
        client.force_login(staff_user)
        rows = client.get(reverse(LIST_URL_NAME)).context["attachments"]
        assert [row["attachment"].pk for row in rows] == [versioned_client_attachment.versions[-1].pk]

    def test_soft_deleted_head_stays_hidden(self, client, staff_user, versioned_client_attachment):
        """B1 und B4 greifen unabhaengig voneinander."""
        head = versioned_client_attachment.versions[-1]
        head.deleted_at = timezone.now()
        head.save(update_fields=["deleted_at"])
        client.force_login(staff_user)
        content = client.get(reverse(LIST_URL_NAME)).content.decode()
        assert "vertrag_v3.pdf" not in content
        assert "vertrag_v2.pdf" not in content


class TestOverviewVersionBadge:
    def test_badge_counts_every_version_of_the_chain(self, client, staff_user, versioned_client_attachment):
        client.force_login(staff_user)
        response = client.get(reverse(LIST_URL_NAME))
        assert [row["version_count"] for row in response.context["attachments"]] == [3]
        assert 'data-testid="attachment-version-count"' in response.content.decode()

    def test_badge_is_absent_for_a_single_version(self, client, staff_user, event_attachment):
        """Bei genau einer Version ist der Badge nur Rauschen."""
        client.force_login(staff_user)
        response = client.get(reverse(LIST_URL_NAME))
        assert [row["version_count"] for row in response.context["attachments"]] == [1]
        assert "attachment-version-count" not in response.content.decode()

    def test_badge_query_count_is_independent_of_row_count(
        self, client, staff_user, django_assert_max_num_queries, three_owner_attachments, versioned_client_attachment
    ):
        """Kein N+1: die Kettenlaenge kommt als Annotation mit, nicht pro Zeile."""
        client.force_login(staff_user)
        with django_assert_max_num_queries(25):
            response = client.get(reverse(LIST_URL_NAME))
        assert len(response.context["attachments"]) >= 4

    def test_soft_deleted_versions_do_not_inflate_the_badge(self, client, staff_user, versioned_client_attachment):
        """Eine soft-geloeschte Kette verschwindet ganz; eine Teil-Loeschung der
        Historie darf die Zaehlung der sichtbaren Spitze nicht verfaelschen."""
        v1 = versioned_client_attachment.versions[0]
        v1.deleted_at = timezone.now()
        v1.save(update_fields=["deleted_at"])
        client.force_login(staff_user)
        rows = client.get(reverse(LIST_URL_NAME)).context["attachments"]
        assert [row["version_count"] for row in rows] == [2]


class TestOtherViewsKeepTheFullChain:
    """Gegenprobe: der Filter gilt NUR fuer die Uebersicht."""

    def test_art15_export_still_lists_every_version(self, facility, staff_user, versioned_client_attachment):
        from core.services.client import export_client_data

        payload = export_client_data(versioned_client_attachment.owner, facility, staff_user)
        entries = payload["attachments"]
        assert sorted(entry["filename"] for entry in entries) == [
            "vertrag_v1.pdf",
            "vertrag_v2.pdf",
            "vertrag_v3.pdf",
        ]
        assert sum(1 for entry in entries if entry["is_current"]) == 1

    def test_download_of_a_superseded_version_still_works(self, client, staff_user, versioned_client_attachment):
        """Der Download bleibt owner-gebunden, nicht spitzen-gebunden: ein Link
        aus der Art.-15-Auskunft auf eine Vorversion darf nicht ins Leere gehen."""
        client.force_login(staff_user)
        old = versioned_client_attachment.versions[0]
        response = client.get(
            reverse(
                "core:client_attachment_download",
                kwargs={"pk": versioned_client_attachment.owner.pk, "attachment_pk": old.pk},
            )
        )
        assert response.status_code == 200


class TestHeldAttachmentsQueryCount:
    """The hold column for the lead role is resolved per page, not per row (Refs #3123)."""

    def _queries_for_list(self, client):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        # Warm the session and the login check so both measurements compare page work only.
        client.get(reverse(LIST_URL_NAME))
        with CaptureQueriesContext(connection) as queries:
            response = client.get(reverse(LIST_URL_NAME))
        assert response.status_code == 200
        return len(queries), response.context["attachments"]

    def test_hold_column_query_count_is_independent_of_row_count(self, client, facility, lead_user, staff_user):
        from core.models import LegalHold

        ft = _file_template(facility, "Hold-Datei")
        event_type = _doc_type(facility, "Ereignis mit Hold-Datei", DocumentType.EntityType.EVENT, file_field=ft)
        case_type = _doc_type(facility, "Fall mit Hold-Datei", DocumentType.EntityType.CASE, file_field=ft)

        def add_rows(prefix):
            """One event row of a held case and one case row of another, free person.

            ``owner_has_active_hold`` protects every attachment of a person with a
            held case, so each batch uses people of its own.
            """
            held_person, free_person = (
                Client.objects.create(facility=facility, pseudonym=f"{prefix}-{name}", created_by=staff_user)
                for name in ("held", "free")
            )
            held = Case.objects.create(
                facility=facility, client=held_person, title=f"{prefix}-held", document_type=case_type
            )
            free = Case.objects.create(
                facility=facility, client=free_person, title=f"{prefix}-free", document_type=case_type
            )
            event = Event.objects.create(
                facility=facility,
                client=held_person,
                case=held,
                document_type=event_type,
                occurred_at=timezone.now(),
                data_json={},
                created_by=staff_user,
            )
            _attach(facility, event, ft, staff_user, f"{prefix}-event.pdf")
            _attach(facility, free, ft, staff_user, f"{prefix}-case.pdf")
            LegalHold.objects.create(
                facility=facility, target_type="Case", target_id=held.pk, created_by=lead_user, reason="AZ"
            )

        add_rows("first")
        client.force_login(lead_user)
        few, rows = self._queries_for_list(client)
        assert {row["original_filename"]: row["hold_blocked"] for row in rows} == {
            "first-event.pdf": True,
            "first-case.pdf": False,
        }

        add_rows("second")
        add_rows("third")
        many, rows = self._queries_for_list(client)
        assert len(rows) == 6
        assert sum(row["hold_blocked"] for row in rows) == 3
        assert many == few
