"""Role, type and typed values for the facility's quick templates."""

import re

import pytest
from django.core.exceptions import ValidationError
from django.forms import modelform_factory
from django.urls import reverse
from django.utils.translation import override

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
def test_quick_template_can_switch_type_after_preview(client, facility, admin_user, foreign_doc_type):
    old_type = DocumentType.objects.create(facility=facility, name="Alt")
    new_type = DocumentType.objects.create(facility=facility, name="Neu")
    shared = assign_field(old_type, "Gemeinsame Angabe", "text")
    removed = assign_field(old_type, "Alte Angabe", "text")
    DocumentTypeField.objects.create(document_type=new_type, field_template=shared)
    template = QuickTemplate.objects.create(
        facility=facility,
        document_type=old_type,
        name="Vorlage",
        prefilled_data={shared.slug: "Mitnehmen", removed.slug: "Entfernen"},
    )
    edit = reverse("core:config_quick_template_update", args=[template.pk])
    client.force_login(admin_user)
    preview = client.get(edit, {"document_type": new_type.pk})
    assert preview.status_code == 200
    assert b"Mitnehmen" in preview.content
    assert f'name="value-{removed.slug}"'.encode() not in preview.content
    assert b"entfallen Vorbelegungen" in preview.content
    template.refresh_from_db()
    assert template.document_type == old_type

    data = {"name": template.name, "sort_order": 0, "is_active": "on", "expected_type": old_type.pk}
    assert client.post(edit, {**data, "document_type": foreign_doc_type.pk}).status_code == 400
    response = client.post(edit, {**data, "document_type": new_type.pk, f"value-{shared.slug}": "Mitnehmen"})
    assert response.status_code == 302
    template.refresh_from_db()
    assert template.document_type == new_type
    assert template.prefilled_data == {shared.slug: "Mitnehmen"}
    audit = AuditLog.objects.get(action=AuditLog.Action.CONFIG_UPDATE, target_id=str(template.pk))
    # The dropped prefill is named in the audit (#2843 item 5); the kept one is unchanged; no values.
    assert audit.detail == {"name": "Vorlage", "changed_fields": sorted(["document_type", removed.slug])}
    assert "Entfernen" not in str(audit.detail) and "Mitnehmen" not in str(audit.detail)
    assert client.post(edit, {**data, "document_type": old_type.pk}).status_code == 409


@pytest.mark.django_db
def test_quick_template_type_switch_audits_dropped_core_prefills(client, facility, admin_user):
    old_type = DocumentType.objects.create(facility=facility, entity_type="case", name="Fall offen")
    new_type = DocumentType.objects.create(
        facility=facility, entity_type="case", name="Fall vertraulich", sensitivity=DocumentType.Sensitivity.ELEVATED
    )
    template = QuickTemplate.objects.create(
        facility=facility,
        document_type=old_type,
        name="Fallvorlage",
        prefilled_data={"__form__": {"title": "Erstgespräch"}},
    )
    edit = reverse("core:config_quick_template_update", args=[template.pk])
    client.force_login(admin_user)
    data = {"name": template.name, "sort_order": 0, "is_active": "on", "expected_type": old_type.pk}
    response = client.post(edit, {**data, "document_type": new_type.pk})
    assert response.status_code == 302
    template.refresh_from_db()
    assert template.prefilled_data == {}
    audit = AuditLog.objects.get(action=AuditLog.Action.CONFIG_UPDATE, target_id=str(template.pk))
    assert audit.detail == {"name": "Fallvorlage", "changed_fields": ["document_type", "title"]}
    assert "Erstgespräch" not in str(audit.detail)


@pytest.mark.django_db
def test_quick_template_list_warns_about_unavailable_prefills(client, facility, admin_user, doc_type_contact):
    QuickTemplate.objects.create(
        facility=facility, document_type=doc_type_contact, name="Vorlage", prefilled_data={"obsolete": "Alt"}
    )
    client.force_login(admin_user)
    response = client.get(reverse("core:config_quick_template_list"))
    assert b"Vorbelegungen pr" in response.content
    assert b'data-testid="quick-template-stale-prefill"' in response.content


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


@pytest.mark.django_db
def test_quick_template_row_opens_from_id_with_accessible_name(client, admin_user, doc_type_contact):
    """Refs #2997: the ID is the only link of a row, its name starts with the short ID."""
    template = QuickTemplate.objects.create(
        facility=doc_type_contact.facility, document_type=doc_type_contact, name="Kurzkontakt"
    )
    client.force_login(admin_user)
    html = client.get(reverse("core:config_quick_template_list")).content.decode()
    edit = reverse("core:config_quick_template_update", args=[template.pk])
    assert html.count(f'href="{edit}"') == 1
    link = re.search(rf'<a href="{re.escape(edit)}"[^>]*>', html)[0]
    assert f'aria-label="{str(template.pk)[:8]} · Kurzkontakt"' in link
    assert f'title="{template.pk}"' in link
    assert 'data-testid="quick-template-edit-link"' in link
    assert '<td data-label="ID">' in html
    # The name stays visible as plain text next to the ID.
    assert 'data-testid="quick-template-name">Kurzkontakt</span>' in html


OPTIONS = [
    {"slug": "beratung", "label": "Beratung", "is_active": True},
    {"slug": "begleitung", "label": "Begleitung", "is_active": True},
]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field_type", "field_kwargs", "posted", "stored", "rejected"),
    [
        ("text", {}, "Erstgespräch", "Erstgespräch", None),
        ("number", {"min_value": 1, "max_value": 10}, "7", 7, "11"),
        ("number", {"min_value": 1, "max_value": 10}, "1", 1, "0"),
        ("select", {"options_json": OPTIONS}, "begleitung", "begleitung", "unbekannt"),
        ("multi_select", {"options_json": OPTIONS}, ["beratung", "begleitung"], ["beratung", "begleitung"], ["x"]),
    ],
)
def test_each_field_type_saves_and_shows_its_prefilled_value(
    client, admin_user, doc_type_contact, field_type, field_kwargs, posted, stored, rejected
):
    """Refs #2843 acceptance: input and stored value per field type."""
    facility = doc_type_contact.facility
    field = assign_field(doc_type_contact, f"Vorbelegung {field_type}", field_type, **field_kwargs)
    key = f"value-{field.slug}"
    url = reverse("core:config_quick_template_create")
    selected = {"document_type": str(doc_type_contact.pk), "name": "Typvorlage", "sort_order": 0, "is_active": "on"}
    client.force_login(admin_user)

    if rejected is not None:
        response = client.post(url, {**selected, key: rejected})
        assert response.status_code == 400
        assert response.context["form"].has_error(key)
        assert not QuickTemplate.objects.for_facility(facility).exists()

    response = client.post(url, {**selected, key: posted})
    assert response.status_code == 302
    template = QuickTemplate.objects.get(facility=facility, name="Typvorlage")
    assert template.prefilled_data == {field.slug: stored}

    edit = client.get(reverse("core:config_quick_template_update", args=[template.pk]))
    assert edit.context["form"][key].value() in (stored, posted)
    assert not edit.context["form"].stale_prefill


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("path", ["create", "update"])
def test_config_save_validates_under_the_configuration_gate(client, admin_user, doc_type_contact, path):
    """Refs #2843 acceptance: a configuration change committed meanwhile wins over the save."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event as ThreadEvent

    from django.db import connections, transaction

    from core.services.dynamic_protection import lock_dynamic_protection
    from tests.test_sensitivity_write_locking import run_connection, wait_for_completion_or_lock

    facility = doc_type_contact.facility
    field = assign_field(doc_type_contact, "Bald abgelöst", "text")
    data = {"name": "Gesperrt", "sort_order": 0, f"value-{field.slug}": "Wert"}
    if path == "create":
        url = reverse("core:config_quick_template_create")
        data["document_type"] = str(doc_type_contact.pk)
    else:
        existing = QuickTemplate.objects.create(facility=facility, document_type=doc_type_contact, name="Gesperrt")
        url = reverse("core:config_quick_template_update", args=[existing.pk])
    client.force_login(admin_user)
    started, pids = ThreadEvent(), {}

    def post():
        pids["writer"] = connections["default"].connection.info.backend_pid
        started.set()
        return client.post(url, data)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            lock_dynamic_protection(facility.pk, exclusive=True)
            FieldTemplate.objects.filter(pk=field.pk).update(is_active=False)
            writer = pool.submit(run_connection, post)
            assert started.wait(5)
            assert wait_for_completion_or_lock(writer, pids["writer"])
        response = writer.result(timeout=12)

    assert response.status_code == 400
    assert not QuickTemplate.objects.filter(facility=facility, prefilled_data__has_key=field.slug).exists()


_DUPLICATE_NAME_ERROR = "Eine Schnellvorlage mit diesem Namen existiert für diesen Dokumentationstyp bereits."


@pytest.mark.django_db
def test_quick_template_name_is_validated_in_model_forms_and_rechecked_on_save(facility, doc_type_contact):
    form_class = modelform_factory(QuickTemplate, fields=("facility", "document_type", "name"))
    data = {"facility": facility.pk, "document_type": doc_type_contact.pk, "name": "Kurzkontakt"}
    first, racing = form_class(data), form_class(data)
    assert first.is_valid() and racing.is_valid()
    first.save()

    with override("de"):
        later = form_class(data)
        assert not later.is_valid()
        assert later.errors["name"] == [_DUPLICATE_NAME_ERROR]
        with pytest.raises(ValidationError, match="bereits"):
            racing.save()
    assert QuickTemplate.objects.for_facility(facility).filter(name="Kurzkontakt").count() == 1


@pytest.mark.django_db
def test_quick_template_name_is_unique_per_document_type_on_create(client, facility, admin_user):
    contact = DocumentType.objects.create(facility=facility, name="Kontakt")
    other = DocumentType.objects.create(facility=facility, name="Beratung")
    QuickTemplate.objects.create(facility=facility, document_type=contact, name="Kurzkontakt")
    url = reverse("core:config_quick_template_create")
    client.force_login(admin_user)

    with override("de"):
        rejected = client.post(url, {"document_type": contact.pk, "name": "Kurzkontakt", "sort_order": 0})
    assert rejected.status_code == 400
    assert rejected.context["form"].errors["name"] == [_DUPLICATE_NAME_ERROR]
    assert QuickTemplate.objects.for_facility(facility).filter(name="Kurzkontakt").count() == 1

    allowed = client.post(url, {"document_type": other.pk, "name": "Kurzkontakt", "sort_order": 0})
    assert allowed.status_code == 302
    assert QuickTemplate.objects.for_facility(facility).filter(name="Kurzkontakt").count() == 2


@pytest.mark.django_db
def test_quick_template_rename_and_type_switch_reject_duplicate_names(client, facility, admin_user):
    contact = DocumentType.objects.create(facility=facility, name="Kontakt")
    other = DocumentType.objects.create(facility=facility, name="Beratung")
    QuickTemplate.objects.create(facility=facility, document_type=contact, name="Kurzkontakt")
    QuickTemplate.objects.create(facility=facility, document_type=other, name="Kurzkontakt")
    template = QuickTemplate.objects.create(facility=facility, document_type=contact, name="Langkontakt")
    edit = reverse("core:config_quick_template_update", args=[template.pk])
    client.force_login(admin_user)
    data = {"sort_order": 0, "is_active": "on", "expected_type": contact.pk}

    unchanged = client.post(edit, {**data, "name": "Langkontakt"})
    assert unchanged.status_code == 302

    with override("de"):
        renamed = client.post(edit, {**data, "name": "Kurzkontakt"})
        switched = client.post(edit, {**data, "name": "Kurzkontakt", "document_type": other.pk})
    for response in (renamed, switched):
        assert response.status_code == 400
        assert response.context["form"].errors["name"] == [_DUPLICATE_NAME_ERROR]
    template.refresh_from_db()
    assert (template.name, template.document_type) == ("Langkontakt", contact)

    moved = client.post(edit, {**data, "name": "Langkontakt", "document_type": other.pk})
    assert moved.status_code == 302
    template.refresh_from_db()
    assert template.document_type == other


@pytest.mark.django_db
def test_prefill_rejected_after_validation_raises_validation_error(facility, doc_type_contact):
    from django.core.exceptions import ValidationError

    from core.forms.quick_templates import QuickTemplateForm

    field = assign_field(
        doc_type_contact,
        "Auswahl",
        "select",
        options_json=[{"slug": "a", "label": "A", "is_active": True}, {"slug": "b", "label": "B", "is_active": True}],
    )
    template = QuickTemplate(facility=facility, document_type=doc_type_contact)
    form = QuickTemplateForm({"name": "Vorlage", "sort_order": 0, f"value-{field.slug}": "b"}, instance=template)
    assert form.is_valid()
    # The option is switched off after validation, so saving finds a value it may no longer prefill.
    field.options_json = [
        {"slug": "a", "label": "A", "is_active": True},
        {"slug": "b", "label": "B", "is_active": False},
    ]
    field.save()

    with override("de"), pytest.raises(ValidationError) as error:
        form.prefilled_data()
    assert error.value.messages == ["Eine vorbelegte Angabe ist für diesen Dokumentationstyp nicht verfügbar."]


@pytest.mark.django_db
@pytest.mark.parametrize("operation", ["add", "change"])
def test_technical_admin_rejects_a_taken_quick_template_name(
    client, settings, facility, admin_user, doc_type_contact, operation
):
    settings.SUDO_MODE_ENABLED = False
    QuickTemplate.objects.create(facility=facility, document_type=doc_type_contact, name="Kurzkontakt")
    other = QuickTemplate.objects.create(facility=facility, document_type=doc_type_contact, name="Andere")
    client.force_login(admin_user)
    url = (
        reverse("admin:core_quicktemplate_add")
        if operation == "add"
        else reverse("admin:core_quicktemplate_change", args=[other.pk])
    )

    with override("de"):
        response = client.post(
            url,
            {
                "facility": facility.pk,
                "document_type": doc_type_contact.pk,
                "name": "Kurzkontakt",
                "prefilled_data": "{}",
                "sort_order": 0,
                "is_active": "on",
            },
            HTTP_ACCEPT_LANGUAGE="de",
        )
        assert response.status_code == 200
        assert response.context["adminform"].form.errors["name"] == [_DUPLICATE_NAME_ERROR]

    assert sorted(facility.quick_templates.values_list("name", flat=True)) == ["Andere", "Kurzkontakt"]
