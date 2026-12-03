"""Search contracts for plaintext Normal fields on people and cases (Refs #2865)."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import AuditLog, Case, Client, DocumentType, DocumentTypeField, FieldTemplate, PersonalListColumns

pytestmark = pytest.mark.django_db

QUERY = "Kiesel"
VALUE = "Kiesel Maschinenbau"
FIELD = "Arbeitsstelle Suchprobe"
HIT = b'data-testid="field-search-match"'


@pytest.fixture
def field_records(facility, client_identified, case_open):
    field = FieldTemplate.objects.create(facility=facility, name=FIELD, field_type="text")
    protected = FieldTemplate.objects.create(
        facility=facility, name="Schutzprobe", field_type="text", sensitivity="elevated"
    )
    encrypted = FieldTemplate.objects.create(
        facility=facility, name="Chiffratprobe", field_type="text", is_encrypted=True
    )
    for record, kind in ((client_identified, "client"), (case_open, "case")):
        doc_type = DocumentType.objects.create(facility=facility, name=f"Suchprobe {kind}", entity_type=kind)
        for template in (field, protected, encrypted):
            DocumentTypeField.objects.create(document_type=doc_type, field_template=template)
        record.document_type = doc_type
        record.data_json = {
            field.slug: VALUE,
            protected.slug: "SchutzwortXYZ",
            encrypted.slug: "ChiffratwortXYZ",
            "nurimschluesselxyz": "Anderer Wert",
        }
        record.save()
    return client_identified, case_open


@pytest.mark.parametrize(
    "route,params,entity",
    [
        ("client_list", {}, "client"),
        ("case_list", {}, "case"),
        ("search", {}, "client"),
        ("search", {"type": "person"}, "client"),
        ("global_search", {}, "client"),
    ],
)
def test_field_hits_open_records_with_a_neutral_hint(client, staff_user, field_records, route, params, entity):
    person, case = field_records
    record = person if entity == "client" else case
    client.force_login(staff_user)

    response = client.get(reverse(f"core:{route}"), {"q": QUERY, **params})

    assert response.status_code == 200
    assert reverse(f"core:{entity}_detail", args=[record.pk]).encode() in response.content
    assert HIT in response.content
    assert FIELD.encode() not in response.content
    assert VALUE.encode() not in response.content
    if route == "search":
        assert response.context["counts"]["clients"] == 1
        assert response.context["counts"]["events"] == 0


@pytest.mark.parametrize("role", ["assistant_user", "staff_user", "lead_user"])
def test_person_field_hit_is_equal_for_list_roles_and_creates_no_search_audit(client, request, field_records, role):
    person, _case = field_records
    person.contact_stage = Client.ContactStage.QUALIFIED
    person.save(update_fields=["contact_stage"])
    user = request.getfixturevalue(role)
    client.force_login(user)
    audit = AuditLog.objects.filter(user=user)
    before = audit.count()

    listing = client.get(reverse("core:client_list"), {"q": QUERY})
    search = client.get(reverse("core:search"), {"q": QUERY})

    assert listing.context["clients"].paginator.count == 1
    assert search.context["counts"]["clients"] == 1
    assert audit.count() == before
    detail = client.get(reverse("core:client_detail", args=[person.pk]))
    assert VALUE.encode() in detail.content


@pytest.mark.parametrize("query", ["SchutzwortXYZ", "ChiffratwortXYZ", "nurimschluesselxyz"])
@pytest.mark.parametrize("route,entity", [("client_list", "client"), ("case_list", "case"), ("search", "client")])
def test_protected_fields_and_slugs_do_not_match(client, lead_user, field_records, route, entity, query):
    person, case = field_records
    client.force_login(lead_user)
    response = client.get(reverse(f"core:{route}"), {"q": query})
    record = person if entity == "client" else case
    assert response.status_code == 200
    assert reverse(f"core:{entity}_detail", args=[record.pk]).encode() not in response.content
    assert HIT not in response.content


def test_label_hits_win_and_case_index_is_local_to_its_list(client, staff_user, field_records):
    person, case = field_records
    person.pseudonym = f"{QUERY}-01"
    person.save(update_fields=["pseudonym"])
    case.title = f"Nur im Falltitel {QUERY}"
    case.save(update_fields=["title"])
    client.force_login(staff_user)

    for route, record, detail in [("client_list", person, "client_detail"), ("case_list", case, "case_detail")]:
        response = client.get(reverse(f"core:{route}"), {"q": QUERY})
        assert reverse(f"core:{detail}", args=[record.pk]).encode() in response.content
        assert HIT not in response.content
    response = client.get(reverse("core:search"), {"q": QUERY})
    assert reverse("core:client_detail", args=[person.pk]).encode() in response.content
    assert reverse("core:case_detail", args=[case.pk]).encode() not in response.content
    assert HIT not in response.content


@pytest.mark.parametrize("kind,column", [("clients", "age"), ("cases", "status")])
def test_personal_columns_render_the_same_neutral_hint(client, staff_user, facility, field_records, kind, column):
    PersonalListColumns.objects.create(
        facility=facility, owner=staff_user, list_kind=kind, columns=[f"own:base:{column}"]
    )
    client.force_login(staff_user)
    route = "client_list" if kind == "clients" else "case_list"

    response = client.get(reverse(f"core:{route}"), {"q": QUERY})

    assert b'data-testid="custom-list-columns"' in response.content
    assert response.content.count(HIT) == 1
    assert VALUE.encode() not in response.content


def test_normal_field_search_excludes_foreign_facility_and_leaves_autocomplete_pseudonym_only(
    client, staff_user, second_facility, field_records
):
    person, _case = field_records
    doc_type = DocumentType.objects.create(facility=second_facility, name="Andere Personen", entity_type="client")
    field = FieldTemplate.objects.create(facility=second_facility, name=FIELD, field_type="text")
    DocumentTypeField.objects.create(document_type=doc_type, field_template=field)
    foreign = Client.objects.create(
        facility=second_facility, pseudonym="Andere-Suchprobe", document_type=doc_type, data_json={field.slug: VALUE}
    )
    assert foreign.search_text == VALUE
    client.force_login(staff_user)
    for route in ["client_list", "search", "global_search"]:
        response = client.get(reverse(f"core:{route}"), {"q": QUERY})
        assert reverse("core:client_detail", args=[person.pk]).encode() in response.content
        assert reverse("core:client_detail", args=[foreign.pk]).encode() not in response.content
    response = client.get(reverse("core:client_autocomplete"), {"q": QUERY})
    assert str(person.pk).encode() not in response.content


def test_the_read_path_rejects_stale_field_matches_when_the_type_is_protected(client, lead_user, field_records):
    person, case = field_records
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE core_documenttype SET sensitivity = %s WHERE id IN (%s, %s)",
            ["high", person.document_type_id, case.document_type_id],
        )
    client.force_login(lead_user)
    for route, record, detail in [
        ("client_list", person, "client_detail"),
        ("search", person, "client_detail"),
        ("case_list", case, "case_detail"),
    ]:
        record.refresh_from_db()
        assert record.search_text == VALUE
        response = client.get(reverse(f"core:{route}"), {"q": QUERY})
        assert reverse(f"core:{detail}", args=[record.pk]).encode() not in response.content
        assert HIT not in response.content


@pytest.mark.parametrize("flag,value", [("is_active", False), ("is_deleted", True)])
def test_field_search_excludes_revoked_people_and_their_cases(client, staff_user, field_records, flag, value):
    person, case = field_records
    assert case.client_id == person.pk
    setattr(person, flag, value)
    person.save(update_fields=[flag])
    client.force_login(staff_user)
    for route, record, detail in [
        ("client_list", person, "client_detail"),
        ("search", person, "client_detail"),
        ("case_list", case, "case_detail"),
    ]:
        response = client.get(reverse(f"core:{route}"), {"q": QUERY})
        assert reverse(f"core:{detail}", args=[record.pk]).encode() not in response.content
        assert HIT not in response.content


@pytest.mark.parametrize(
    "route,model,label_attr,budget",
    [("client_list", Client, "pseudonym", 30), ("case_list", Case, "title", 25), ("search", Client, "pseudonym", 25)],
)
def test_field_search_query_count_does_not_grow_with_result_rows(
    client, staff_user, field_records, facility, route, model, label_attr, budget
):
    person, case = field_records
    example = person if model is Client else case
    client.force_login(staff_user)
    url = reverse(f"core:{route}")
    assert client.get(url, {"q": QUERY}).status_code == 200
    with CaptureQueriesContext(connection) as initial:
        response = client.get(url, {"q": QUERY})
    assert response.content.count(HIT) == (2 if model is Case else 1)

    for index in range(5):
        owner = {"client": person} if model is Case else {}
        model.objects.create(
            facility=facility,
            document_type=example.document_type,
            data_json=example.data_json,
            **{label_attr: f"Prüfzeile {index}"},
            **owner,
        )
    with CaptureQueriesContext(connection) as many:
        response = client.get(url, {"q": QUERY})
    assert response.content.count(HIT) == (12 if model is Case else 6)
    assert len(many) == len(initial)
    assert len(many) <= budget


def _field(facility):
    return FieldTemplate.objects.get(facility=facility, name=FIELD)


def _list_route(record):
    return ("client_list", "client_detail") if isinstance(record, Client) else ("case_list", "case_detail")


def _listed(client, record, query=QUERY):
    route, detail = _list_route(record)
    response = client.get(reverse(f"core:{route}"), {"q": query})
    assert response.status_code == 200
    return reverse(f"core:{detail}", args=[record.pk]).encode() in response.content


@pytest.mark.parametrize("kind", ["client", "case"])
def test_field_protection_change_removes_and_restores_hits(client, staff_user, facility, field_records, kind):
    person, case = field_records
    record = person if kind == "client" else case
    field = _field(facility)
    client.force_login(staff_user)
    assert _listed(client, record)

    field.sensitivity = "elevated"
    field.save(update_fields=["sensitivity"])
    record.refresh_from_db()
    assert record.search_text == ""
    assert not _listed(client, record)

    field.sensitivity = ""
    field.save(update_fields=["sensitivity"])
    record.refresh_from_db()
    assert record.search_text == VALUE
    assert _listed(client, record)


@pytest.mark.parametrize("kind", ["client", "case"])
def test_enabled_encryption_removes_hits_and_stays_enabled(client, staff_user, facility, field_records, kind):
    from django.core.exceptions import ValidationError

    from core.services.file_vault import is_encrypted_value

    person, case = field_records
    record = person if kind == "client" else case
    field = _field(facility)
    client.force_login(staff_user)

    field.is_encrypted = True
    field.save(update_fields=["is_encrypted"])
    record.refresh_from_db()
    assert is_encrypted_value(record.data_json[field.slug])
    assert record.search_text == ""
    assert not _listed(client, record)

    field.is_encrypted = False
    with pytest.raises(ValidationError):
        field.save(update_fields=["is_encrypted"])
    record.refresh_from_db()
    assert record.search_text == ""
    assert not _listed(client, record)


@pytest.mark.parametrize("kind", ["client", "case"])
def test_type_switch_on_save_reindexes_people_and_cases(client, staff_user, facility, field_records, kind):
    person, case = field_records
    record = person if kind == "client" else case
    original_type = record.document_type
    bare_type = DocumentType.objects.create(facility=facility, name=f"Ohne Suchfeld {kind}", entity_type=kind)
    client.force_login(staff_user)

    record.document_type = bare_type
    record.save()
    record.refresh_from_db()
    assert record.search_text == ""
    assert not _listed(client, record)

    record.document_type = original_type
    record.save()
    record.refresh_from_db()
    assert record.search_text == VALUE
    assert _listed(client, record)


def test_key_rotation_recomputes_person_and_case_indexes(facility, field_records):
    from django.db.models import QuerySet

    from core.services.file_vault import is_encrypted_value, rotation, safe_decrypt

    field = _field(facility)
    encrypted = FieldTemplate.objects.get(facility=facility, name="Chiffratprobe")
    for record in field_records:
        model = type(record)
        # Legacy state: a pending plaintext value in an encrypted field and a stale index.
        QuerySet.update(
            model.objects.filter(pk=record.pk),
            data_json={field.slug: VALUE, encrypted.slug: "ChiffratwortXYZ"},
            search_text="Stale ChiffratwortXYZ",
        )

    rotation.rotate_all(dry_run=False)

    for record in field_records:
        record.refresh_from_db()
        assert is_encrypted_value(record.data_json[encrypted.slug])
        assert safe_decrypt(record.data_json[encrypted.slug]) == "ChiffratwortXYZ"
        assert record.search_text == VALUE


def test_anonymizing_a_person_empties_person_and_case_indexes(client, admin_user, staff_user, field_records):
    from django.db.models import QuerySet

    from core.services.client.main import anonymize_client_now

    person, case = field_records
    person.is_deleted = True
    person.save(update_fields=["is_deleted"])
    # Residual plaintext from an older version must not survive the erasure either.
    for record in field_records:
        QuerySet.update(type(record).objects.filter(pk=record.pk), search_text=VALUE)

    anonymize_client_now(person, admin_user)

    for record in field_records:
        record.refresh_from_db()
        assert record.search_text == ""
        assert VALUE not in str(record.data_json)
    client.force_login(staff_user)
    assert not _listed(client, case)
    response = client.get(reverse("core:search"), {"q": QUERY})
    assert reverse("core:client_detail", args=[person.pk]).encode() not in response.content


def test_anonymizing_a_case_empties_its_index(client, admin_user, staff_user, field_records):
    from django.db.models import QuerySet

    from core.services.case.deletion import anonymize_case_now

    person, case = field_records
    case.is_deleted = True
    case.save(update_fields=["is_deleted"])
    QuerySet.update(Case.objects.filter(pk=case.pk), search_text=VALUE)

    anonymize_case_now(case, admin_user)

    case.refresh_from_db()
    person.refresh_from_db()
    assert case.search_text == ""
    assert case.data_json == {}
    assert person.search_text == VALUE
    client.force_login(staff_user)
    assert not _listed(client, case)


def test_person_without_type_is_not_found_by_field_values(client, staff_user, facility, field_records):
    from django.db.models import QuerySet

    field = _field(facility)
    untyped = Client.objects.create(facility=facility, pseudonym="Ohne-Typ-01", data_json={field.slug: VALUE})
    assert untyped.search_text == ""
    client.force_login(staff_user)
    assert not _listed(client, untyped)

    # The read path rejects a stale index without a type as well.
    QuerySet.update(Client.objects.filter(pk=untyped.pk), search_text=VALUE)
    for route in ["client_list", "search", "global_search"]:
        response = client.get(reverse(f"core:{route}"), {"q": QUERY})
        assert reverse("core:client_detail", args=[field_records[0].pk]).encode() in response.content
        assert reverse("core:client_detail", args=[untyped.pk]).encode() not in response.content


@pytest.mark.parametrize("kind", ["client", "case"])
def test_assigned_field_slug_is_not_a_search_term(client, staff_user, facility, field_records, kind):
    person, case = field_records
    record = person if kind == "client" else case
    slug = _field(facility).slug
    assert slug.lower() not in record.search_text.lower()
    client.force_login(staff_user)
    assert not _listed(client, record, query=slug)


def test_case_list_field_search_excludes_foreign_facility(client, staff_user, second_facility, field_records):
    _person, case = field_records
    doc_type = DocumentType.objects.create(facility=second_facility, name="Andere Fälle", entity_type="case")
    field = FieldTemplate.objects.create(facility=second_facility, name=FIELD, field_type="text")
    DocumentTypeField.objects.create(document_type=doc_type, field_template=field)
    owner = Client.objects.create(facility=second_facility, pseudonym="Andere-Fallperson")
    foreign = Case.objects.create(
        facility=second_facility,
        client=owner,
        title="Anderer Fall",
        document_type=doc_type,
        data_json={field.slug: VALUE},
    )
    assert foreign.search_text == VALUE
    client.force_login(staff_user)
    response = client.get(reverse("core:case_list"), {"q": QUERY})
    assert reverse("core:case_detail", args=[case.pk]).encode() in response.content
    assert reverse("core:case_detail", args=[foreign.pk]).encode() not in response.content


@pytest.mark.parametrize("role", ["staff_user", "lead_user"])
def test_case_list_field_hit_creates_no_audit_entry(client, request, field_records, role):
    _person, case = field_records
    user = request.getfixturevalue(role)
    client.force_login(user)
    before = AuditLog.objects.count()

    response = client.get(reverse("core:case_list"), {"q": QUERY})

    assert response.context["cases"].paginator.count == 1
    assert reverse("core:case_detail", args=[case.pk]).encode() in response.content
    assert AuditLog.objects.count() == before
