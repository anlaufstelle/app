"""Personal column configurations preserve read boundaries and batched output."""

import re

import pytest
from django.core.exceptions import ValidationError
from django.test import RequestFactory
from django.urls import reverse

from core.models import DocumentTypeField, FieldTemplate, PersonalListColumns
from core.services.list_columns import column_catalogue, column_configuration, list_column_context, save_columns

pytestmark = pytest.mark.django_db


def req(user, facility):
    request = RequestFactory().get("/clients/")
    request.user, request.current_facility = user, facility
    return request


def field_key(source, field, document_type=None):
    return f"{source}:field:{field.pk}" + (f":{document_type.pk}" if document_type else "")


def test_open_setting_uses_usable_value_and_falls_back_per_row(
    client, facility, staff_user, client_qualified, client_identified, doc_type_client_profile
):
    number = FieldTemplate.objects.create(facility=facility, name="Zahl", field_type="number")
    DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=number)
    client_qualified.document_type = doc_type_client_profile
    client_qualified.data_json = {number.slug: 0}
    client_qualified.save()
    key = field_key("own", number)
    client.force_login(staff_user)
    editor = reverse("core:list_columns", kwargs={"list_kind": "clients"})
    assert (
        client.post(
            editor,
            {
                "columns": [key],
                "revision": 0,
                "operation": "save",
                "linked_columns_present": "1",
                "linked_columns": [key],
            },
        ).status_code
        == 302
    )
    from tests.test_a11y_board_navigation import TreeParser

    response = client.get(reverse("core:client_list"))
    rows = TreeParser(response.content.decode()).root
    filled = rows.find(f".//tr[@data-pk='{client_qualified.pk}']")
    empty = rows.find(f".//tr[@data-pk='{client_identified.pk}']")
    assert filled.find("td[@data-label]/a/span[@data-cell-state='value']").text == "0"
    assert filled.find("td[@data-label]/a").get("href") == reverse("core:client_detail", args=[client_qualified.pk])
    assert empty.find("td[@data-label]/a") is None
    assert empty.find(".//a[@data-testid='column-row-open']").text == "Öffnen"


def test_personal_order_is_saved_and_other_accounts_keep_defaults(facility, staff_user, lead_user):
    save_columns(facility, staff_user, "clients", ["own:base:age", "own:base:stage"], preference_id=None, revision=0)
    preference = PersonalListColumns.objects.get(owner=staff_user)
    assert preference.columns == ["own:base:age", "own:base:stage"]
    assert column_configuration(req(staff_user, facility), "clients")["customized"]
    assert not column_configuration(req(lead_user, facility), "clients")["customized"]
    with pytest.raises(ValidationError):
        save_columns(facility, staff_user, "clients", ["client__data_json"], preference_id=preference.pk, revision=1)


@pytest.mark.parametrize("index", ["9" * 5000, "-1", "1.5", "2"], ids=["oversized", "negative", "fraction", "past-end"])
def test_invalid_column_reordering_is_rejected_without_saving(client, staff_user, index):
    client.force_login(staff_user)
    response = client.post(
        reverse("core:list_columns", kwargs={"list_kind": "clients"}),
        {"columns": ["own:base:age", "own:base:stage"], "revision": 0, "operation": f"up:{index}"},
    )
    assert response.status_code == 400
    assert not PersonalListColumns.objects.filter(owner=staff_user).exists()


def test_only_readable_labels_appear_in_catalogue(facility, staff_user, doc_type_client_profile):
    visible = FieldTemplate.objects.create(facility=facility, name="Sichtbar", field_type="text")
    hidden = FieldTemplate.objects.create(
        facility=facility, name="Verborgener Name", field_type="text", show_in_read_views=False
    )
    secret = FieldTemplate.objects.create(
        facility=facility, name="Geheimer Name", field_type="text", sensitivity="high"
    )
    for field in (visible, hidden, secret):
        DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    catalogue = column_catalogue(facility, staff_user, "clients")
    assert field_key("own", visible) in catalogue
    assert field_key("own", visible, doc_type_client_profile) in catalogue
    assert "Verborgener Name" not in str(catalogue)
    assert "Geheimer Name" not in str(catalogue)


@pytest.mark.parametrize(
    ("language", "groups"),
    [
        ("de", ("Eigene Angaben", "Person · aktuell", "Fall · aktuell")),
        ("en", ("Own details", "Person · current", "Case · current")),
    ],
)
def test_event_column_catalogue_distinguishes_own_and_referenced_values(facility, staff_user, language, groups):
    from django.utils.translation import override

    with override(language):
        catalogue = column_catalogue(facility, staff_user, "events")
        representative_keys = ("own:base:occurred_at", "client:base:pseudonym", "case:base:title")
        assert tuple(str(catalogue[key]["group"]) for key in representative_keys) == groups


def test_zero_and_false_are_values_and_only_selected_values_are_decrypted(
    facility, staff_user, client_qualified, doc_type_client_profile
):
    number = FieldTemplate.objects.create(facility=facility, name="Zahl", field_type="number")
    boolean = FieldTemplate.objects.create(facility=facility, name="Antwort", field_type="boolean")
    for field in (number, boolean):
        DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    client_qualified.document_type = doc_type_client_profile
    client_qualified.data_json = {number.slug: 0, boolean.slug: False, "diagnose": "PRIVATE UNSELECTED"}
    client_qualified.save()
    save_columns(
        facility,
        staff_user,
        "clients",
        [field_key("own", number), field_key("own", boolean)],
        preference_id=None,
        revision=0,
    )
    context = list_column_context(req(staff_user, facility), "clients", [client_qualified])["list_columns"]
    cells = [cell for cell in context["rows"][0]["cells"] if not cell.get("is_id")]
    assert str(cells[0]["value"]) == "0"
    assert str(cells[1]["value"]) == "Nein"
    assert "PRIVATE UNSELECTED" not in str(cells)
    assert all(cell["state"] == "value" for cell in cells)


@pytest.mark.parametrize(
    ("kind", "route", "record_fixture", "type_fixture"),
    (
        ("clients", "client_list", "client_qualified", "doc_type_client_profile"),
        ("events", "event_list", "sample_event", "doc_type_contact"),
        ("cases", "case_list", "case_open", "doc_type_case_form"),
    ),
    ids=["people", "contacts", "cases"],
)
def test_list_field_badge_formats_only_current_visible_values(
    client, facility, staff_user, request, kind, route, record_fixture, type_fixture
):
    record = request.getfixturevalue(record_fixture)
    doc_type = request.getfixturevalue(type_fixture)
    field = FieldTemplate.objects.create(
        facility=facility, name="Einwilligung", field_type="boolean", show_as_badge=True
    )
    DocumentTypeField.objects.create(document_type=doc_type, field_template=field)
    record.document_type = doc_type
    record.data_json = {field.slug: False}
    record.save()
    save_columns(facility, staff_user, kind, [field_key("own", field)], preference_id=None, revision=0)
    client.force_login(staff_user)
    url = reverse(f"core:{route}")

    output = client.get(url).content.decode()
    assert re.search(r'data-cell-state="value"><span class="badge [^"]+">Nein</span>\s*</span>', output)

    field.show_as_badge = False
    field.save()
    assert 'data-cell-state="value">Nein</span>' in client.get(url).content.decode()

    field.show_as_badge = True
    field.show_in_read_views = False
    field.save()
    output = client.get(url).content.decode()
    assert 'data-cell-state="unavailable">' in output
    assert ">Nein</span>" not in output


def test_anonymous_contacts_never_reconstruct_person_from_case(
    facility, staff_user, client_qualified, doc_type_contact, doc_type_client_profile
):
    from django.utils import timezone

    from core.models import Case, Event

    field = FieldTemplate.objects.create(facility=facility, name="Wohnort", field_type="text")
    DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    client_qualified.document_type = doc_type_client_profile
    client_qualified.data_json = {field.slug: "PERSON SECRET"}
    client_qualified.save()
    case = Case.objects.create(facility=facility, client=client_qualified, title="Fall")
    event = Event.objects.create(
        facility=facility,
        document_type=doc_type_contact,
        case=case,
        client=None,
        is_anonymous=True,
        occurred_at=timezone.now(),
    )
    save_columns(
        facility, staff_user, "events", [field_key("client", field), "case:base:title"], preference_id=None, revision=0
    )
    cells = list_column_context(req(staff_user, facility), "events", [event])["list_columns"]["rows"][0]["cells"]
    cells = [cell for cell in cells if not cell.get("is_id")]
    assert cells[0]["state"] == "not_applicable"
    assert str(cells[0]["value"]) == "Nicht zutreffend"
    assert cells[1]["value"] == "Fall"
    assert "PERSON SECRET" not in str(cells)


def test_stale_configuration_hides_labels_and_never_decrypts(
    facility, staff_user, client_qualified, doc_type_client_profile
):
    from unittest.mock import patch

    field = FieldTemplate.objects.create(
        facility=facility, name="CONFIDENTIAL LABEL", field_type="text", is_encrypted=True
    )
    DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    client_qualified.document_type = doc_type_client_profile
    client_qualified.data_json = {field.slug: "SECRET VALUE"}
    client_qualified.save()
    save_columns(facility, staff_user, "clients", [field_key("own", field)], preference_id=None, revision=0)
    request = req(staff_user, facility)
    config = column_configuration(request, "clients")
    field.show_in_read_views = False
    field.save()
    with patch("core.services.file_vault.safe_decrypt", side_effect=AssertionError("Forbidden decryption")):
        output = list_column_context(request, "clients", [client_qualified], configuration=config)["list_columns"]
    assert next(column for column in output["columns"] if column["key"] != "own:base:id")["label"] == "Nicht verfügbar"
    assert next(cell for cell in output["rows"][0]["cells"] if not cell.get("is_id"))["state"] == "unavailable"
    assert "CONFIDENTIAL LABEL" not in str(output["columns"])


def test_role_change_hides_direct_case_columns(facility, staff_user, assistant_user, sample_event):
    PersonalListColumns.objects.create(
        facility=facility, owner=assistant_user, list_kind="events", columns=["case:base:title"]
    )
    output = list_column_context(req(assistant_user, facility), "events", [sample_event])["list_columns"]
    assert next(column for column in output["columns"] if column["key"] != "own:base:id")["kind"] == "unavailable"
    assert next(cell for cell in output["rows"][0]["cells"] if not cell.get("is_id"))["state"] == "unavailable"


def test_dynamic_output_audit_has_only_technical_metadata_and_repeats(
    facility, staff_user, client_qualified, doc_type_client_profile
):
    from core.models import AuditLog

    field = FieldTemplate.objects.create(facility=facility, name="Wohnort", field_type="text")
    DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    client_qualified.document_type = doc_type_client_profile
    client_qualified.data_json = {field.slug: "SECRET VALUE"}
    client_qualified.save()
    token = field_key("own", field)
    save_columns(facility, staff_user, "clients", [token], preference_id=None, revision=0)
    for _ in range(2):
        list_column_context(req(staff_user, facility), "clients", [client_qualified])
    logs = AuditLog.objects.filter(action=AuditLog.Action.LIST_COLUMN_READ)
    assert logs.count() == 2
    assert logs.first().detail == {"list": "clients", "columns": [token], "column_sources": ["own:client"], "count": 1}
    assert str(client_qualified.pk) not in str(logs.first().detail)
    assert "SECRET VALUE" not in str(logs.first().detail)
    assert not logs.first().target_id


def test_column_query_count_does_not_grow_with_rows(facility, staff_user, doc_type_client_profile):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from core.models import Client

    fields = [FieldTemplate.objects.create(facility=facility, name=f"Feld {i}", field_type="number") for i in range(3)]
    for field in fields:
        DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    people = [
        Client.objects.create(
            facility=facility,
            pseudonym=f"Person {i}",
            document_type=doc_type_client_profile,
            data_json={field.slug: i for field in fields},
        )
        for i in range(20)
    ]
    save_columns(
        facility, staff_user, "clients", [field_key("own", field) for field in fields], preference_id=None, revision=0
    )
    counts = []
    for rows in [people[:1], people]:
        with CaptureQueriesContext(connection) as captured:
            output = list_column_context(req(staff_user, facility), "clients", rows)
        assert len(output["list_columns"]["rows"]) == len(rows)
        counts.append(len(captured))
    assert counts[1] == counts[0]


@pytest.mark.parametrize(
    ("kind", "route", "role"),
    [
        ("clients", "client_list", "staff_user"),
        ("events", "event_list", "staff_user"),
        ("cases", "case_list", "staff_user"),
        ("field_templates", "config_fieldtemplate_list", "admin_user"),
    ],
)
def test_each_list_offers_column_configuration(client, request, kind, route, role):
    from django.urls import reverse

    client.force_login(request.getfixturevalue(role))
    response = client.get(reverse("core:" + route))
    assert response.status_code == 200
    assert 'data-testid="configure-list-columns"' in response.content.decode()


def test_field_template_base_labels_follow_the_current_language(facility, admin_user):
    from django.utils.translation import override

    with override("en"):
        catalogue = column_catalogue(facility, admin_user, "field_templates")
        assert str(catalogue["own:base:usage"]["label"]) == "Usage"


def test_editor_no_js_reorders_saves_conflicts_and_resets(client, facility, staff_user):
    from django.urls import reverse

    from core.models import AuditLog

    client.force_login(staff_user)
    url = reverse("core:list_columns", kwargs={"list_kind": "clients"})
    keys = ["own:base:stage", "own:base:age"]
    response = client.post(url, {"columns": keys, "revision": 0, "operation": "up:1"})
    assert response.status_code == 200
    assert response.context["draft_keys"] == list(reversed(keys))
    assert not PersonalListColumns.objects.exists()
    response = client.post(url, {"columns": list(reversed(keys)), "revision": 0, "operation": "save"})
    assert response.status_code == 302
    pref = PersonalListColumns.objects.get()
    assert pref.columns == list(reversed(keys))
    assert AuditLog.objects.filter(action=AuditLog.Action.SETTINGS_CHANGE, detail__list="clients").count() == 1
    response = client.post(url, {"columns": keys, "preference_id": pref.pk, "revision": 0, "operation": "save"})
    assert response.status_code == 409
    pref.refresh_from_db()
    assert pref.columns == list(reversed(keys))
    response = client.post(url, {"columns": keys, "preference_id": pref.pk, "revision": 1, "operation": "save"})
    assert response.status_code == 302
    pref.refresh_from_db()
    assert pref.columns == keys
    assert pref.revision == 2
    response = client.post(url, {"columns": keys, "preference_id": pref.pk, "revision": 2, "operation": "reset"})
    assert response.status_code == 302
    assert not PersonalListColumns.objects.exists()


@pytest.mark.parametrize("operation", ["save", "reset"])
def test_stale_editor_cannot_change_recreated_preference(client, staff_user, operation):
    from django.urls import reverse

    client.force_login(staff_user)
    url = reverse("core:list_columns", kwargs={"list_kind": "clients"})

    def draft():
        form = client.get(url).context["form"]
        return {name: (form[name].value() if form[name].value() is not None else "") for name in form.fields}

    initial = draft()
    initial.update(columns=["own:base:age"], operation="save")
    assert client.post(url, initial).status_code == 302
    original = PersonalListColumns.objects.get(owner=staff_user)
    tab_a = draft()
    tab_b = draft()
    assert client.post(url, {**tab_b, "operation": "reset"}).status_code == 302
    tab_b = draft()
    tab_b.update(columns=["own:base:stage"], operation="save")
    assert client.post(url, tab_b).status_code == 302
    replacement = PersonalListColumns.objects.get(owner=staff_user)
    assert replacement.pk != original.pk
    assert replacement.revision == original.revision == 1

    # A draft-only POST must preserve the old identity as well as its revision.
    response = client.post(url, {**tab_a, "operation": "search"})
    assert response.status_code == 200
    form = response.context["form"]
    stale = {name: (form[name].value() if form[name].value() is not None else "") for name in form.fields}
    assert client.post(url, {**stale, "operation": operation}).status_code == 409
    replacement.refresh_from_db()
    assert replacement.columns == ["own:base:stage"]
    assert replacement.revision == 1


def test_reference_base_values_do_not_reveal_hidden_target_type(
    facility, staff_user, client_qualified, doc_type_contact, doc_type_client_profile
):
    from django.utils import timezone

    from core.models import Event

    DocumentTypeField.objects.filter(document_type=doc_type_client_profile).delete()
    doc_type_client_profile.sensitivity = "high"
    doc_type_client_profile.save()
    client_qualified.document_type = doc_type_client_profile
    client_qualified.save()
    event = Event.objects.create(
        facility=facility, document_type=doc_type_contact, client=client_qualified, occurred_at=timezone.now()
    )
    save_columns(facility, staff_user, "events", ["client:base:pseudonym"], preference_id=None, revision=0)
    output = list_column_context(req(staff_user, facility), "events", [event])["list_columns"]
    assert next(cell for cell in output["rows"][0]["cells"] if not cell.get("is_id"))["state"] == "unavailable"
    assert client_qualified.pseudonym not in str(output["rows"][0]["cells"])


def test_vvt_names_dynamic_list_read_exception():
    from core.services.compliance.vvt import PROCESSING_ACTIVITIES

    toms = " ".join(str(tom) for entry in PROCESSING_ACTIVITIES for tom in entry["toms"])
    assert "dynamischer Personen-/Fallspalten" in toms
    assert "Suchaufrufe werden nicht protokolliert" in toms


@pytest.mark.parametrize("kind,route", [("events", "event_list"), ("cases", "case_list")])
def test_reference_encrypted_columns_use_current_values_and_only_selected_decryption(
    client, facility, staff_user, client_qualified, doc_type_client_profile, doc_type_contact, kind, route
):
    from unittest.mock import patch

    from django.urls import reverse
    from django.utils import timezone

    from core.models import Case, Event
    from core.services.file_vault import safe_decrypt

    selected = FieldTemplate.objects.create(
        facility=facility, name="Aktuelle Angabe", field_type="text", is_encrypted=True
    )
    unselected = FieldTemplate.objects.create(facility=facility, name="Ungewählt", field_type="text", is_encrypted=True)
    for field in (selected, unselected):
        DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    client_qualified.document_type = doc_type_client_profile
    client_qualified.data_json = {selected.slug: "AKTUELLER WERT", unselected.slug: "NICHT AUSGEBEN"}
    client_qualified.save()
    Case.objects.create(facility=facility, client=client_qualified, title="Fall")
    Event.objects.create(
        facility=facility, client=client_qualified, document_type=doc_type_contact, occurred_at=timezone.now()
    )
    save_columns(facility, staff_user, kind, [field_key("client", selected)], preference_id=None, revision=0)
    client.force_login(staff_user)
    with patch("core.services.file_vault.safe_decrypt", wraps=safe_decrypt) as decrypt:
        response = client.get(reverse("core:" + route))
    assert response.status_code == 200
    html = response.content.decode()
    assert "AKTUELLER WERT" in html
    assert "NICHT AUSGEBEN" not in html
    assert "Person · aktuell" in html
    assert decrypt.call_count == 1
    assert 'data-testid="column-row-open"' in html


def test_type_binding_removed_assignment_and_renamed_field_keep_identity(
    facility, staff_user, client_qualified, doc_type_client_profile
):
    from core.models import DocumentType

    other_type = DocumentType.objects.create(facility=facility, entity_type="client", name="Andere Art")
    field = FieldTemplate.objects.create(facility=facility, name="Alter Name", field_type="text")
    assignment = DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    DocumentTypeField.objects.create(document_type=other_type, field_template=field)
    client_qualified.document_type = doc_type_client_profile
    client_qualified.data_json = {field.slug: "Bestandswert"}
    client_qualified.save()
    keys = [field_key("own", field), field_key("own", field, other_type)]
    save_columns(facility, staff_user, "clients", keys, preference_id=None, revision=0)
    field.name = "Neuer Name"
    field.save()
    cells = list_column_context(req(staff_user, facility), "clients", [client_qualified])["list_columns"]["rows"][0][
        "cells"
    ]
    cells = [cell for cell in cells if not cell.get("is_id")]
    assert cells[0]["value"] == "Bestandswert"
    assert "Neuer Name" in cells[0]["label"]
    assert cells[1]["state"] == "not_applicable"
    assignment.delete()
    cells = list_column_context(req(staff_user, facility), "clients", [client_qualified])["list_columns"]["rows"][0][
        "cells"
    ]
    cells = [cell for cell in cells if not cell.get("is_id")]
    assert cells[0]["state"] == "not_applicable"
    assert "Bestandswert" not in str(cells)


def test_custom_output_replaces_default_cells_and_preserves_controls(client, facility, staff_user, client_qualified):
    from django.urls import reverse

    client_qualified.processing_restricted = True
    client_qualified.save()
    save_columns(facility, staff_user, "clients", ["own:base:age"], preference_id=None, revision=0)
    client.force_login(staff_user)
    response = client.get(reverse("core:client_list"), HTTP_HX_REQUEST="true")
    html = response.content.decode()
    assert response.status_code == 200
    assert 'data-testid="custom-list-columns"' in html
    assert 'data-testid="client-row-processing-restricted-badge"' in html
    assert 'data-testid="row-take-offline-btn"' in html
    assert "Letzter Kontakt</" not in html
    assert 'data-cell-state="value"' in html
    assert 'data-testid="column-row-open"' in html


def test_id_column_can_be_reordered_and_hidden(client, staff_user, client_identified):
    from tests.test_a11y_board_navigation import TreeParser, find

    id_key = "own:base:id"
    client.force_login(staff_user)
    path = reverse("core:client_list")
    editor_url = reverse("core:list_columns", kwargs={"list_kind": "clients"})
    editor = client.get(editor_url).context
    assert editor["draft_keys"][0] == id_key

    def change(operation, columns):
        form = client.get(editor_url).context["form"]
        return client.post(
            editor_url,
            {
                "columns": columns,
                "revision": form["revision"].value(),
                "preference_id": form["preference_id"].value() or "",
                "operation": operation,
                "linked_columns_present": "1",
                "linked_columns": [id_key],
            },
        )

    def row_after_saving(columns):
        assert change("save", columns).status_code == 302
        response = client.get(path)
        assert [column["key"] for column in response.context["list_columns"]["columns"]] == columns
        table = find(TreeParser(response.content.decode()).root, "data-testid", "custom-list-columns").find("table")
        return table.find("tbody/tr")

    age = "own:base:age"
    href = reverse("core:client_detail", args=[client_identified.pk])
    moved = change("down:0", [id_key, age]).context["draft_keys"]
    assert moved == [age, id_key]
    row = row_after_saving(moved)
    assert [cell.get("data-label") for cell in row if cell.get("data-label")] == ["Alter", "ID", "Aktionen"]
    link = row.find("td[@data-label='ID']/a")
    assert link.find("span").text == str(client_identified.pk)[:8] + "…"
    assert link.get("href") == href
    assert len(list(row.iter("a"))) == 1

    hidden = change("remove:1", moved).context["draft_keys"]
    assert hidden == [age]
    row = row_after_saving(hidden)
    assert row.find("td[@data-label='ID']") is None
    link = find(row, "data-testid", "column-row-open")
    assert link.text == "Öffnen"
    assert link.get("href") == href
    assert change(f"add:{id_key}", hidden).context["draft_keys"] == moved


def test_foreign_facility_and_owner_cannot_modify_preferences(facility, other_facility, staff_user, lead_user):
    from django.http import Http404

    from core.services.list_columns import ColumnsConflictError

    preference = save_columns(facility, staff_user, "clients", ["own:base:age"], preference_id=None, revision=0)
    with pytest.raises(Http404):
        save_columns(
            other_facility,
            staff_user,
            "clients",
            [],
            preference_id=preference.pk,
            revision=1,
        )
    with pytest.raises(ColumnsConflictError):
        save_columns(
            facility,
            lead_user,
            "clients",
            [],
            preference_id=preference.pk,
            revision=1,
        )
    assert PersonalListColumns.objects.get().columns == ["own:base:age"]


@pytest.mark.parametrize("kind", ["cases", "field_templates"])
def test_restricted_editor_returns_no_catalogue(client, assistant_user, kind):
    from django.urls import reverse

    client.force_login(assistant_user)
    url = reverse("core:list_columns", kwargs={"list_kind": kind})
    assert client.get(url).status_code == 403
    assert client.post(url, {"columns": [], "revision": 0, "operation": "save"}).status_code == 403
    assert not PersonalListColumns.objects.exists()


def test_columns_have_forced_rls_and_owner_deletion_cascades(facility, staff_user):
    from django.db import connection

    save_columns(facility, staff_user, "clients", ["own:base:age"], preference_id=None, revision=0)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = %s", ["core_personallistcolumns"]
        )
        assert cursor.fetchone() == (True, True)
        cursor.execute("SELECT qual FROM pg_policies WHERE tablename = %s", ["core_personallistcolumns"])
        policy = cursor.fetchone()[0]
        assert "app.current_facility_id" in policy
        assert "app.is_super_admin" in policy
    staff_user.delete()
    assert not PersonalListColumns.objects.exists()


def test_column_editor_requires_csrf(facility, staff_user):
    from django.test import Client
    from django.urls import reverse

    browser = Client(enforce_csrf_checks=True)
    browser.force_login(staff_user)
    url = reverse("core:list_columns", kwargs={"list_kind": "clients"})
    assert browser.post(url, {"columns": [], "revision": 0, "operation": "save"}).status_code == 403
    assert not PersonalListColumns.objects.exists()


def test_file_columns_resolve_only_their_owner_and_field(
    facility, staff_user, client_qualified, client_identified, doc_type_client_profile
):
    from core.models import Attachment
    from core.services.file_vault import encrypt_field

    field = FieldTemplate.objects.create(facility=facility, name="Datei", field_type="file")
    other_field = FieldTemplate.objects.create(facility=facility, name="Andere Datei", field_type="file")
    DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    files = []
    for owner, ft, name in [
        (client_qualified, field, "richtig.pdf"),
        (client_identified, field, "fremd.pdf"),
        (client_qualified, other_field, "anderes-feld.pdf"),
    ]:
        files.append(
            Attachment.objects.create(
                facility=facility,
                client=owner,
                field_template=ft,
                storage_filename=name,
                original_filename_encrypted=encrypt_field(name),
                file_size=10,
                mime_type="application/pdf",
            )
        )
    client_qualified.document_type = doc_type_client_profile
    client_qualified.data_json = {field.slug: {"__files__": True, "entries": [{"id": str(file.pk)} for file in files]}}
    client_qualified.save()
    save_columns(facility, staff_user, "clients", [field_key("own", field)], preference_id=None, revision=0)
    cells = list_column_context(req(staff_user, facility), "clients", [client_qualified])["list_columns"]["rows"][0][
        "cells"
    ]
    cell = next(cell for cell in cells if cell.get("is_file"))
    assert cell["is_file"]
    assert [entry["original_filename"] for entry in cell["entries"]] == ["richtig.pdf"]
    assert str(client_qualified.pk) in cell["entries"][0]["download_url"]


def test_query_count_is_constant_for_more_reference_rows_and_columns(
    facility, staff_user, doc_type_client_profile, doc_type_contact
):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from django.utils import timezone

    from core.models import Case, Client, Event

    fields = [
        FieldTemplate.objects.create(facility=facility, name=f"Angabe {i}", field_type="number") for i in range(3)
    ]
    for field in fields:
        DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    rows = []
    for i in range(20):
        person = Client.objects.create(
            facility=facility,
            pseudonym=f"Person {i}",
            document_type=doc_type_client_profile,
            data_json={field.slug: i for field in fields},
        )
        case = Case.objects.create(facility=facility, client=person, title=f"Fall {i}")
        rows.append(
            Event.objects.create(
                facility=facility, client=person, case=case, document_type=doc_type_contact, occurred_at=timezone.now()
            )
        )
    counts = []
    preference_id = None
    for revision, (selected, page) in enumerate([(fields[:1], rows[:1]), (fields, rows)]):
        preference = save_columns(
            facility,
            staff_user,
            "events",
            [field_key("client", field) for field in selected] + ["case:base:title"],
            preference_id=preference_id,
            revision=revision,
        )
        preference_id = preference.pk
        with CaptureQueriesContext(connection) as captured:
            context = list_column_context(req(staff_user, facility), "events", page)
        assert len(context["list_columns"]["rows"]) == len(page)
        counts.append(len(captured))
    assert counts[1] == counts[0]


def test_field_template_custom_usage_hides_unreadable_type_names(client, facility, admin_user):
    from django.urls import reverse

    from core.models import DocumentType

    field = FieldTemplate.objects.create(
        facility=facility, name="Verwendungstest", field_type="text", sensitivity="normal"
    )
    for i in range(6):
        doc = DocumentType.objects.create(facility=facility, entity_type="client", name=f"Sichtbar {i}")
        DocumentTypeField.objects.create(document_type=doc, field_template=field)
    hidden = DocumentType.objects.create(
        facility=facility, entity_type="client", name="VERBORGENE ART", sensitivity="unknown"
    )
    DocumentTypeField.objects.create(document_type=hidden, field_template=field)
    save_columns(
        facility, admin_user, "field_templates", ["own:base:used_in", "own:base:usage"], preference_id=None, revision=0
    )
    client.force_login(admin_user)
    response = client.get(reverse("core:config_fieldtemplate_list"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "VERBORGENE ART" not in html
    assert "weitere 1" in html
    assert "6 Typen" in html
    assert "0 Anhänge" in html


def test_head_and_empty_dynamic_cells_do_not_write_read_audit(
    client, facility, staff_user, client_qualified, doc_type_client_profile
):
    from django.urls import reverse

    from core.models import AuditLog

    field = FieldTemplate.objects.create(facility=facility, name="Zusatzangabe", field_type="text")
    DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    client_qualified.document_type = doc_type_client_profile
    client_qualified.data_json = {field.slug: "Wert"}
    client_qualified.save()
    save_columns(facility, staff_user, "clients", [field_key("own", field)], preference_id=None, revision=0)
    client.force_login(staff_user)
    assert client.head(reverse("core:client_list")).status_code == 200
    assert not AuditLog.objects.filter(action=AuditLog.Action.LIST_COLUMN_READ).exists()
    client_qualified.data_json = {}
    client_qualified.save()
    assert client.get(reverse("core:client_list")).status_code == 200
    assert not AuditLog.objects.filter(action=AuditLog.Action.LIST_COLUMN_READ).exists()


def test_custom_person_rows_keep_upstream_safety_badge_without_reason(
    client, facility, assistant_user, client_identified
):
    from django.urls import reverse
    from django.utils import timezone

    from core.models import DocumentType, Event

    ban_type = DocumentType.objects.create(
        facility=facility,
        name="Vertraulicher Hausverbotstyp",
        system_type="ban",
        min_contact_stage="identified",
        sensitivity="high",
    )
    Event.objects.create(
        facility=facility,
        client=client_identified,
        document_type=ban_type,
        occurred_at=timezone.now(),
        data_json={"aktiv": True, "grund": "PRIVATE REASON"},
    )
    save_columns(facility, assistant_user, "clients", ["own:base:pseudonym"], preference_id=None, revision=0)
    client.force_login(assistant_user)
    response = client.get(reverse("core:client_list"))
    html = response.content.decode()
    assert response.status_code == 200
    assert 'data-testid="custom-list-columns"' in html
    assert 'data-testid="client-row-ban-badge"' in html
    assert "PRIVATE REASON" not in html
    assert ban_type.name not in html
    assert 'data-testid="row-take-offline-btn"' in html


@pytest.mark.parametrize("testid", ["client-row", "column-row"])
def test_person_rows_of_both_tables_mark_an_outdated_offline_copy(
    client, facility, assistant_user, client_identified, testid
):
    """Refs #3358: both tables carry the label and the person ID that "take all" reads."""
    from tests.test_a11y_board_navigation import TreeParser, find

    if testid == "column-row":
        save_columns(facility, assistant_user, "clients", ["own:base:pseudonym"], preference_id=None, revision=0)
    client.force_login(assistant_user)
    root = TreeParser(client.get(reverse("core:client_list")).content.decode()).root

    row = next(node for node in root.iter() if node.get("data-testid") == testid)
    assert row.get("data-pk") == str(client_identified.pk)
    assert row.get("x-data") == "clientRowOffline"
    label = find(row, "data-testid", "client-row-offline-outdated-badge")
    assert label.get("x-show") == "needsUpdate"
    assert "Aktualisierung nötig" in "".join(label.itertext())
    assert label.get("title") == "Diese Offline-Kopie lässt sich ohne Netz nicht öffnen. Bitte erneut mitnehmen."


def test_custom_contact_view_queries_stay_bounded_to_page(facility, staff_user, doc_type_contact, sample_event):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from core.models import Event, Facility
    from core.views.event_list import EventListView

    for _ in range(9):
        Event.objects.create(facility=facility, document_type=doc_type_contact, occurred_at=sample_event.occurred_at)
    save_columns(facility, staff_user, "events", ["own:base:occurred_at"], preference_id=None, revision=0)
    counts = []
    for size in (1, 10):
        request = RequestFactory().get("/events/", HTTP_HX_REQUEST="true")
        request.user, request.current_facility = staff_user, Facility.objects.get(pk=facility.pk)
        with CaptureQueriesContext(connection) as captured:
            response = EventListView.as_view(page_size=size)(request)
        assert response.status_code == 200
        assert response.content.count(b'data-testid="column-row"') == size
        counts.append(len(captured))
    assert counts[0] == counts[1]


def test_column_catalogue_adds_one_entry_per_button_and_reports_the_search(client, staff_user):
    """Refs #2946: a grouped list with its own button per entry replaces select plus button."""
    import re

    from django.urls import reverse

    client.force_login(staff_user)
    url = reverse("core:list_columns", kwargs={"list_kind": "clients"})
    response = client.get(url)
    html = response.content.decode()
    assert "Das sind Ihre Standardspalten für diese Liste." in html
    assert 'data-testid="header-search"' not in html
    assert 'data-testid="header-search"' in client.get(reverse("core:client_list")).content.decode()
    assert 'id="id_new_column"' not in html
    form = response.context["form"]
    draft = {name: (form[name].value() if form[name].value() is not None else "") for name in form.fields}
    available = re.findall(r'<button name="operation" value="add:([^"]+)"', html)
    assert available and f"{len(available)} Angaben verfügbar." in html
    key = available[0]

    added = client.post(url, {**draft, "operation": "add:" + key})
    assert added.status_code == 200
    assert added.context["draft_keys"][-1] == key
    assert f'value="add:{key}"' not in added.content.decode()
    assert client.post(url, {**draft, "operation": "add:own:base:unbekannt"}).status_code == 400

    searched = client.post(url, {**draft, "operation": "search", "search": "gibt-es-nicht"})
    assert "Keine verfügbare Angabe passt zu „gibt-es-nicht“." in searched.content.decode()
    assert searched.context["draft_keys"] == response.context["draft_keys"]
    assert searched.context["available_count"] == 0
    assert not searched.context["visible_groups"]

    client.cookies["django_language"] = "en"
    localized = client.get(url).content.decode()
    assert 'data-no-match="No available column matches “%(q)s”.' in localized


@pytest.mark.parametrize("kind", ("clients", "cases"))
def test_creator_is_optional_and_only_available_for_the_record(facility, staff_user, kind):
    catalogue = column_catalogue(facility, staff_user, kind)
    assert "own:base:created_by" in catalogue
    assert "client:base:created_by" not in catalogue
    assert "created_by" not in {
        column["base"] for column in column_configuration(req(staff_user, facility), kind, editor=True)["columns"]
    }


@pytest.mark.parametrize(
    ("kind", "route"), (("imports", "import_list"), ("clients_trash", "client_trash"), ("cases_trash", "case_trash"))
)
def test_creator_column_editor_preserves_list_permissions(
    client, admin_user, assistant_user, staff_user, lead_user, kind, route
):
    editor = reverse("core:list_columns", kwargs={"list_kind": kind})
    for user in (assistant_user, staff_user, lead_user):
        client.force_login(user)
        assert client.get(reverse("core:" + route)).status_code == 403
        assert client.get(editor).status_code == 403
    client.force_login(admin_user)
    assert client.get(editor).status_code == 200


@pytest.mark.parametrize("kind", ["clients", "events", "cases", "field_templates"])
def test_views_sorted_by_id_stay_valid(facility, admin_user, kind):
    from core.services.saved_list_filters import make_view_definition, valid_view_definition

    # A view saved with an ID sort stays valid.
    definition = make_view_definition(kind, {"sort": "-own:base:id"}, facility, admin_user, ["own:base:id"])
    assert definition["sort"] == "-own:base:id"
    assert valid_view_definition(definition, kind, facility, admin_user)


def test_default_client_list_can_sort_by_id(client, staff_user, client_identified, client_qualified):
    client.force_login(staff_user)
    response = client.get(reverse("core:client_list"), {"sort": "-own:base:id"})
    assert [person.pk for person in response.context["clients"]] == sorted(
        [client_identified.pk, client_qualified.pk], reverse=True
    )


def test_creator_labels_sort_by_the_visible_name_and_hide_foreign_accounts(
    client, facility, other_facility, staff_user, assistant_user, client_identified, client_qualified
):
    from core.models import User

    staff_user.display_name = "Zulu Creator"
    staff_user.save(update_fields=["display_name"])
    assistant_user.first_name = ""
    assistant_user.last_name = "Alpha Creator"
    assistant_user.save(update_fields=["first_name", "last_name"])
    foreign_user = User.objects.create_user(
        username="foreign-creator", display_name="Foreign Creator", facility=other_facility
    )
    client_identified.created_by = staff_user
    client_identified.save(update_fields=["created_by"])
    client_qualified.created_by = assistant_user
    client_qualified.save(update_fields=["created_by"])
    foreign = type(client_identified).objects.create(
        facility=facility, pseudonym="Foreign Account Fixture", created_by=foreign_user
    )
    save_columns(
        facility,
        assistant_user,
        "clients",
        ["own:base:pseudonym", "own:base:created_by"],
        preference_id=None,
        revision=0,
    )
    client.force_login(assistant_user)
    response = client.get(reverse("core:client_list"), {"sort": "own:base:created_by"})
    assert response.status_code == 200
    rows = response.context["list_columns"]["rows"]
    assert [row["pk"] for row in rows] == [client_qualified.pk, client_identified.pk, foreign.pk]
    assert [next(cell for cell in row["cells"] if cell["label"] == "Erstellt von")["value"] for row in rows] == [
        "Alpha Creator",
        "Zulu Creator",
        "Nicht verfügbar",
    ]
    assert b"Foreign Creator" not in response.content and b"foreign-creator" not in response.content


def test_creator_column_queries_are_batched(facility, staff_user, client_identified, client_qualified):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    save_columns(facility, staff_user, "clients", ["own:base:created_by"], preference_id=None, revision=0)
    counts = []
    for records in ([client_identified], [client_identified, client_qualified]):
        request = req(staff_user, facility)
        with CaptureQueriesContext(connection) as captured:
            context = list_column_context(request, "clients", records)
        assert all(
            next(cell for cell in row["cells"] if not cell.get("is_id"))["state"] == "value"
            for row in context["list_columns"]["rows"]
        )
        counts.append(len(captured))
    assert counts[0] == counts[1]


def test_import_creator_column_preserves_default_and_handles_deleted_accounts(client, admin_user, import_job):
    client.force_login(admin_user)
    url = reverse("core:import_list")
    response = client.get(url)
    assert b'data-label="ID"' in response.content
    assert b'data-label="Erstellt von"' in response.content
    assert reverse("core:import_detail", args=[import_job.pk]).encode() in response.content

    import_job.created_by = None
    import_job.save(update_fields=["created_by"])
    assert b"Nicht angegeben" in client.get(url).content

    columns = reverse("core:list_columns", kwargs={"list_kind": "imports"})
    response = client.post(columns, {"operation": "save", "columns": [], "revision": 0})
    assert response.status_code == 302
    assert b'data-label="Erstellt von"' not in client.get(url).content


@pytest.mark.parametrize("kind", ["attachments", "imports", "clients_trash", "cases_trash"])
def test_extended_columns_editor_describes_the_personal_scope(client, admin_user, kind):
    client.force_login(admin_user)
    html = client.get(reverse("core:list_columns", kwargs={"list_kind": kind})).content.decode()
    scope = html.split('data-testid="columns-scope">', 1)[1].split("</p>", 1)[0]
    assert scope == "Diese Darstellung gilt für Ihr Konto in dieser Einrichtung."
    assert "Erstellt von" in html


def test_chosen_columns_decide_which_values_open_the_record(client, staff_user, client_identified):
    """Refs #2973: the ID can hand its link to another column or share it."""
    from tests.test_a11y_board_navigation import TreeParser

    client.force_login(staff_user)
    editor = reverse("core:list_columns", kwargs={"list_kind": "clients"})
    href = reverse("core:client_detail", args=[client_identified.pk])
    data = {"columns": ["own:base:id", "own:base:pseudonym"], "operation": "save", "linked_columns_present": "1"}

    def links_after_saving(linked, **revision):
        assert client.post(editor, {**data, **revision, "linked_columns": linked}).status_code == 302
        page = TreeParser(client.get(reverse("core:client_list")).content.decode()).root
        row = page.find(f".//tr[@data-pk='{client_identified.pk}']")
        return {
            cell.get("data-label"): [link.get("href") for link in cell.iter("a")]
            for cell in row
            if cell.get("data-label") in ("ID", "Pseudonym")
        }

    assert links_after_saving(["own:base:pseudonym"], revision=0) == {"ID": [], "Pseudonym": [href]}
    preference = PersonalListColumns.objects.get(owner=staff_user, list_kind="clients")
    # A column that is not shown cannot stay linked.
    both = ["own:base:id", "own:base:pseudonym", "own:base:age"]
    assert links_after_saving(both, revision=1, preference_id=preference.pk) == {"ID": [href], "Pseudonym": [href]}
    preference.refresh_from_db()
    assert preference.layout == {"linked_columns": ["own:base:id", "own:base:pseudonym"]}


@pytest.mark.parametrize("kind", ["attachments", "imports", "clients_trash", "cases_trash"])
def test_former_creator_switch_lists_offer_every_column(client, admin_user, kind):
    """Refs #2973: these lists offered only the creator; the editor covers the whole table."""
    client.force_login(admin_user)
    html = client.get(reverse("core:list_columns", kwargs={"list_kind": kind})).content.decode()

    assert 'data-column-key="own:base:id"' in html
    # The creator stays one step away: shown where it was by default, offered otherwise.
    shown = 'data-column-key="own:base:created_by"' in html
    assert shown == (kind == "imports")
    assert ('data-catalogue-key="own:base:created_by"' in html) != shown
