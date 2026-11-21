"""Role, type and typed values for the facility's quick templates."""

import pytest
from django.urls import reverse

from core.models import AuditLog, DocumentType, DocumentTypeField, FieldTemplate, QuickTemplate


def assign_field(document_type, name, field_type, **kwargs):
    field = FieldTemplate.objects.create(facility=document_type.facility, name=name, field_type=field_type, **kwargs)
    DocumentTypeField.objects.create(document_type=document_type, field_template=field)
    return field


@pytest.mark.django_db
def test_facility_admin_manages_typed_case_template(client, facility, admin_user):
    document_type = DocumentType.objects.create(facility=facility, entity_type="case", name="Beratung")
    day = assign_field(document_type, "Termin", "date", is_required=True)
    confirmed = assign_field(document_type, "Bestätigt", "boolean")
    secret = assign_field(document_type, "Vertraulicher Inhalt", "text", is_encrypted=True)

    client.force_login(admin_user)
    create = reverse("core:config_quick_template_create")
    selected = {"document_type": str(document_type.pk)}
    type_response = client.get(create)
    assert type_response.status_code == 200
    assert b"Beratung" in type_response.content
    form_response = client.get(create, selected)
    assert f'name="value-{day.slug}"'.encode() in form_response.content
    assert f'name="value-{secret.slug}"'.encode() not in form_response.content

    values = {
        "name": "Beratungsfall",
        "sort_order": 2,
        "core-title": "Beratungstermin",
        f"value-{day.slug}": "2026-12-02",
        f"value-{confirmed.slug}": "false",
    }
    invalid = client.post(create, {**selected, **values, f"value-{day.slug}": "kein Datum"})
    assert invalid.context["form"].has_error(f"value-{day.slug}")
    assert not QuickTemplate.objects.for_facility(facility).exists()

    rejected = client.post(create, {**selected, **values, f"value-{secret.slug}": "VERTRAULICH"})
    assert rejected.status_code == 400
    assert not QuickTemplate.objects.for_facility(facility).exists()

    response = client.post(create, {**selected, **values, "is_active": "on"})
    assert response.url == reverse("core:config_quick_template_list")
    template = QuickTemplate.objects.get(facility=facility, name="Beratungsfall")
    assert template.created_by == admin_user
    expected_values = {
        "__form__": {"title": "Beratungstermin"},
        day.slug: "2026-12-02",
        confirmed.slug: False,
    }
    assert template.prefilled_data == expected_values
    audit = AuditLog.objects.get(action=AuditLog.Action.CONFIG_CREATE, target_id=str(template.pk))
    assert audit.detail == {
        "name": "Beratungsfall",
        "changed_fields": sorted(["name", "sort_order", "title", day.slug, confirmed.slug]),
    }
    assert "Beratungstermin" not in str(audit.detail) and "2026-12-02" not in str(audit.detail)

    edit = reverse("core:config_quick_template_update", args=[template.pk])
    assert client.post(edit, values).status_code == 302
    template.refresh_from_db()
    assert not template.is_active
    assert template.prefilled_data == expected_values


@pytest.mark.django_db
def test_quick_template_management_is_scoped(client, admin_user, lead_user, foreign_doc_type):
    foreign = QuickTemplate.objects.create(
        facility=foreign_doc_type.facility, document_type=foreign_doc_type, name="Andere Einrichtung"
    )
    list_url = reverse("core:config_quick_template_list")
    create_url = reverse("core:config_quick_template_create")
    update_url = reverse("core:config_quick_template_update", args=[foreign.pk])

    client.force_login(lead_user)
    assert client.get(list_url).status_code == 403
    assert client.post(create_url, {}).status_code == 403

    client.force_login(admin_user)
    assert b"Andere Einrichtung" not in client.get(list_url).content
    assert client.get(update_url).status_code == client.post(update_url, {}).status_code == 404
    assert client.post(create_url, {"document_type": str(foreign_doc_type.pk)}).status_code == 400
    assert QuickTemplate.objects.for_facility(admin_user.facility).count() == 0


@pytest.mark.django_db
def test_inactive_options_are_neither_offered_nor_accepted(client, facility, admin_user, doc_type_contact):
    field = assign_field(
        doc_type_contact,
        "Auswahl",
        "select",
        options_json=[
            {"slug": "aktiv", "label": "Aktive Auswahl", "is_active": True},
            {"slug": "aus", "label": "Alte Auswahl", "is_active": False},
        ],
    )
    url = reverse("core:config_quick_template_create")
    client.force_login(admin_user)
    selected = {"document_type": doc_type_contact.pk}
    response = client.get(url, selected)
    assert b"Aktive Auswahl" in response.content
    assert b"Alte Auswahl" not in response.content
    response = client.post(url, {**selected, "name": "Vorlage", "sort_order": 0, f"value-{field.slug}": "aus"})
    assert response.status_code == 400
    assert response.context["form"].has_error(f"value-{field.slug}")
    assert not QuickTemplate.objects.for_facility(facility).exists()


@pytest.mark.django_db
def test_document_type_link_filters_quick_templates(client, admin_user, doc_type_contact, doc_type_case_form):
    facility = doc_type_contact.facility
    QuickTemplate.objects.create(facility=facility, document_type=doc_type_contact, name="Typgenaue Vorlage")
    QuickTemplate.objects.create(facility=facility, document_type=doc_type_case_form, name="Vorlage für anderen Typ")
    link = f"{reverse('core:config_quick_template_list')}?document_type={doc_type_contact.pk}"
    client.force_login(admin_user)
    assert link.encode() in client.get(reverse("core:config_doctype_detail", args=[doc_type_contact.pk])).content
    response = client.get(link)
    assert b"Typgenaue Vorlage" in response.content
    assert "Vorlage für anderen Typ".encode() not in response.content


@pytest.mark.django_db
def test_facility_admin_deletes_quick_template_after_confirmation(client, admin_user, lead_user, doc_type_contact):
    """Refs #2843: a quick template blocks deleting its type, so /config/ offers deleting it."""
    facility = doc_type_contact.facility
    note = assign_field(doc_type_contact, "Vorlagennotiz", "text")
    template = QuickTemplate.objects.create(
        facility=facility, document_type=doc_type_contact, name="Alte Vorlage", prefilled_data={note.slug: "GEHEIM"}
    )
    delete_url = reverse("core:config_quick_template_delete", args=[template.pk])

    client.force_login(lead_user)
    assert client.get(delete_url).status_code == client.post(delete_url).status_code == 403

    client.force_login(admin_user)
    edit = client.get(reverse("core:config_quick_template_update", args=[template.pk]))
    assert delete_url.encode() in edit.content
    confirm = client.get(delete_url)
    assert confirm.status_code == 200
    assert b"Alte Vorlage" in confirm.content
    assert b'data-testid="quick-template-delete-confirm"' in confirm.content
    assert QuickTemplate.objects.filter(pk=template.pk).exists()

    response = client.post(delete_url)
    assert response.url == reverse("core:config_quick_template_list")
    assert not QuickTemplate.objects.filter(pk=template.pk).exists()
    audit = AuditLog.objects.get(action=AuditLog.Action.CONFIG_DELETE, target_id=str(template.pk))
    assert audit.target_type == "QuickTemplate"
    assert audit.detail == {"name": "Alte Vorlage"}
    assert "GEHEIM" not in str(audit.detail)
    assert client.post(delete_url).status_code == 404


@pytest.mark.django_db
def test_quick_template_delete_is_scoped(client, admin_user, foreign_doc_type):
    foreign = QuickTemplate.objects.create(
        facility=foreign_doc_type.facility, document_type=foreign_doc_type, name="Andere Einrichtung"
    )
    delete_url = reverse("core:config_quick_template_delete", args=[foreign.pk])
    client.force_login(admin_user)
    assert client.get(delete_url).status_code == client.post(delete_url).status_code == 404
    assert QuickTemplate.objects.filter(pk=foreign.pk).exists()
    assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE, target_id=str(foreign.pk)).exists()


@pytest.mark.django_db
def test_quick_template_list_shows_number_of_prefilled_fields(client, admin_user, doc_type_contact):
    facility = doc_type_contact.facility
    note = assign_field(doc_type_contact, "Vorlagennotiz", "text")
    retired = assign_field(doc_type_contact, "Abgelöst", "text", is_active=False)
    QuickTemplate.objects.create(
        facility=facility,
        document_type=doc_type_contact,
        name="Mit Werten",
        # The inactive field no longer applies and is not counted.
        prefilled_data={note.slug: "Text", retired.slug: "Alt"},
    )
    QuickTemplate.objects.create(facility=facility, document_type=doc_type_contact, name="Ohne Werte")
    client.force_login(admin_user)
    response = client.get(reverse("core:config_quick_template_list"))
    content = response.content.decode()
    assert "Vorbelegte Felder" in content
    counts = {template.name: template.prefilled_count for template in response.context["page"]}
    assert counts == {"Mit Werten": 1, "Ohne Werte": 0}
