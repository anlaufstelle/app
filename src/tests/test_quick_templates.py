"""Tests für Quick-Templates (vorbefüllte Event-Eingaben).

Refs #494.
"""

import pytest
from django.urls import reverse

from core.models import DocumentType, DocumentTypeField, FieldTemplate, QuickTemplate
from core.services.dashboard import (
    apply_template,
    filter_prefilled_data,
    get_template_for_user,
    get_templates_for_document_type,
    list_templates_for_user,
)


@pytest.fixture
def ft_bemerkung(facility):
    """Ein NORMAL-sensitives Text-Feld."""
    return FieldTemplate.objects.create(
        facility=facility,
        name="Bemerkung",
        field_type=FieldTemplate.FieldType.TEXT,
    )


@pytest.fixture
def ft_priority_select(facility):
    """SELECT-Feld mit einer aktiven und einer inaktiven Option."""
    return FieldTemplate.objects.create(
        facility=facility,
        name="Priorität",
        field_type=FieldTemplate.FieldType.SELECT,
        options_json=[
            {"slug": "hoch", "label": "Hoch", "is_active": True},
            {"slug": "niedrig", "label": "Niedrig", "is_active": True},
            {"slug": "alt", "label": "Alt (deaktiviert)", "is_active": False},
        ],
    )


@pytest.fixture
def ft_sensitive(facility):
    """HIGH-sensitives Feld, darf nie in prefilled_data landen."""
    return FieldTemplate.objects.create(
        facility=facility,
        name="Krisen-Notiz",
        field_type=FieldTemplate.FieldType.TEXTAREA,
        sensitivity="high",
    )


@pytest.fixture
def ft_encrypted(facility):
    """Verschlüsseltes Feld, darf nie in prefilled_data landen."""
    return FieldTemplate.objects.create(
        facility=facility,
        name="Geheim",
        field_type=FieldTemplate.FieldType.TEXT,
        is_encrypted=True,
    )


@pytest.fixture
def doc_type_with_all(facility, ft_bemerkung, ft_priority_select, ft_sensitive, ft_encrypted):
    dt = DocumentType.objects.create(
        facility=facility,
        name="Mit-Mix-Felder",
    )
    DocumentTypeField.objects.create(document_type=dt, field_template=ft_bemerkung, sort_order=0)
    DocumentTypeField.objects.create(document_type=dt, field_template=ft_priority_select, sort_order=1)
    DocumentTypeField.objects.create(document_type=dt, field_template=ft_sensitive, sort_order=2)
    DocumentTypeField.objects.create(document_type=dt, field_template=ft_encrypted, sort_order=3)
    return dt


@pytest.fixture
def doc_type_elevated(facility):
    """DocumentType mit ELEVATED-Sensitivität (Assistenz nicht erlaubt)."""
    dt = DocumentType.objects.create(
        facility=facility,
        name="Erhöht-sensibel",
        sensitivity=DocumentType.Sensitivity.ELEVATED,
    )
    ft = FieldTemplate.objects.create(
        facility=facility,
        name="Offen-Feld",
        field_type=FieldTemplate.FieldType.TEXT,
    )
    DocumentTypeField.objects.create(document_type=dt, field_template=ft, sort_order=0)
    return dt


@pytest.mark.django_db
class TestFilterPrefilledData:
    def test_normal_field_passes(self, doc_type_with_all):
        cleaned = filter_prefilled_data(doc_type_with_all, {"bemerkung": "Hallo"})
        assert cleaned == {"bemerkung": "Hallo"}

    def test_encrypted_field_dropped(self, doc_type_with_all):
        cleaned = filter_prefilled_data(doc_type_with_all, {"geheim": "PIN-123"})
        assert cleaned == {}

    def test_high_sensitivity_field_dropped(self, doc_type_with_all):
        cleaned = filter_prefilled_data(doc_type_with_all, {"krisen-notiz": "Details"})
        assert cleaned == {}

    def test_unknown_slug_dropped(self, doc_type_with_all):
        cleaned = filter_prefilled_data(doc_type_with_all, {"does-not-exist": "x"})
        assert cleaned == {}

    def test_inactive_select_option_dropped(self, doc_type_with_all):
        cleaned = filter_prefilled_data(doc_type_with_all, {"prioritaet": "alt"})
        assert cleaned == {}

    def test_active_select_option_kept(self, doc_type_with_all):
        cleaned = filter_prefilled_data(doc_type_with_all, {"prioritaet": "hoch"})
        assert cleaned == {"prioritaet": "hoch"}

    def test_empty_input_returns_empty(self, doc_type_with_all):
        assert filter_prefilled_data(doc_type_with_all, None) == {}
        assert filter_prefilled_data(doc_type_with_all, {}) == {}


@pytest.mark.django_db
class TestListTemplatesForUser:
    def test_template_list_filtered_by_sensitivity(
        self, facility, assistant_user, staff_user, doc_type_with_all, doc_type_elevated, ft_bemerkung
    ):
        """Assistenz sieht nur Templates mit NORMAL-DocumentTypes; Staff sieht beide."""
        t_normal = QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_with_all,
            name="Normal-Vorlage",
            prefilled_data={"bemerkung": "Hi"},
        )
        t_elevated = QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_elevated,
            name="Erhöht-Vorlage",
            prefilled_data={},
        )

        seen_assistant = {t.pk for t in list_templates_for_user(assistant_user, facility)}
        assert t_normal.pk in seen_assistant
        assert t_elevated.pk not in seen_assistant

        seen_staff = {t.pk for t in list_templates_for_user(staff_user, facility)}
        assert t_normal.pk in seen_staff
        assert t_elevated.pk in seen_staff

    def test_inactive_templates_hidden(self, facility, staff_user, doc_type_with_all):
        QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_with_all,
            name="Aus",
            is_active=False,
        )
        assert list_templates_for_user(staff_user, facility) == []

    def test_other_facility_templates_hidden(self, facility, other_facility, staff_user, doc_type_with_all):
        other_dt = DocumentType.objects.create(facility=other_facility, name="Other")
        QuickTemplate.objects.create(
            facility=other_facility,
            document_type=other_dt,
            name="Fremd",
        )
        assert list_templates_for_user(staff_user, facility) == []

    def test_client_type_template_hidden(self, facility, staff_user):
        """M2 (Refs #1058, F-2): ein Template auf einem
        client-/case-Typ ist kein Event-Recording-Feature und fällt aus der
        Liste — unabhängig von der Sensitivity-Berechtigung des Users."""
        client_dt = DocumentType.objects.create(
            facility=facility,
            name="Personendaten",
            entity_type=DocumentType.EntityType.CLIENT,
        )
        QuickTemplate.objects.create(
            facility=facility,
            document_type=client_dt,
            name="Client-Vorlage",
        )
        assert list_templates_for_user(staff_user, facility) == []


@pytest.mark.django_db
class TestApplyTemplate:
    def test_apply_template_prefills_form(self, facility, staff_user, doc_type_with_all):
        template = QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_with_all,
            name="Std",
            prefilled_data={"bemerkung": "Standard-Notiz", "prioritaet": "hoch"},
            created_by=staff_user,
        )
        merged = apply_template(template, form_data={})
        assert merged == {"bemerkung": "Standard-Notiz", "prioritaet": "hoch"}

    def test_apply_template_does_not_override_existing(self, facility, staff_user, doc_type_with_all):
        template = QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_with_all,
            name="Std",
            prefilled_data={"bemerkung": "Template-Wert"},
        )
        merged = apply_template(template, form_data={"bemerkung": "User-Wert"})
        assert merged["bemerkung"] == "User-Wert"

    def test_apply_template_drops_high_sensitivity_silently(self, facility, doc_type_with_all):
        """Auch wenn ein Template historisch HIGH-Werte hätte: apply filtert."""
        template = QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_with_all,
            name="Std",
            prefilled_data={"bemerkung": "ok", "krisen-notiz": "darf nicht durch"},
        )
        merged = apply_template(template, form_data={})
        assert merged == {"bemerkung": "ok"}
        assert "krisen-notiz" not in merged


@pytest.mark.django_db
class TestGetTemplateForUser:
    def test_visible_template_returned(self, facility, staff_user, doc_type_with_all):
        template = QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_with_all,
            name="Visible",
        )
        assert get_template_for_user(staff_user, facility, template.pk) == template

    def test_hidden_by_sensitivity(self, facility, assistant_user, doc_type_elevated):
        template = QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_elevated,
            name="Hidden",
        )
        assert get_template_for_user(assistant_user, facility, template.pk) is None

    def test_inactive_template_not_returned(self, facility, staff_user, doc_type_with_all):
        template = QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_with_all,
            name="Aus",
            is_active=False,
        )
        assert get_template_for_user(staff_user, facility, template.pk) is None

    def test_client_type_template_not_returned(self, facility, staff_user):
        """M2 (Refs #1058, Nachtrag F-2): ein Template auf einem
        client-/case-Typ wirkt wie „kein Template" (analog zum
        E21-Fix in resolve_default_document_type)."""
        client_dt = DocumentType.objects.create(
            facility=facility,
            name="Personendaten",
            entity_type=DocumentType.EntityType.CLIENT,
        )
        template = QuickTemplate.objects.create(
            facility=facility,
            document_type=client_dt,
            name="Client-Vorlage",
        )
        assert get_template_for_user(staff_user, facility, template.pk) is None


@pytest.mark.django_db
class TestEventCreateWithTemplate:
    def test_event_create_without_template_param_still_renders(self, client, staff_user, doc_type_contact):
        client.force_login(staff_user)
        response = client.get(reverse("core:event_create"))
        assert response.status_code == 200

    def test_event_create_with_template_param_loads_data(self, client, staff_user, facility, doc_type_with_all):
        """``?template=<uuid>`` setzt DocumentType und befüllt Felder vor."""
        template = QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_with_all,
            name="Beratungsgespräch 30 Min",
            prefilled_data={"bemerkung": "Standard-Notiz", "prioritaet": "hoch"},
            created_by=staff_user,
        )
        client.force_login(staff_user)
        url = reverse("core:event_create") + f"?template={template.pk}"
        response = client.get(url)
        assert response.status_code == 200

        content = response.content.decode()
        # DocumentType des Templates wird vorausgewählt
        assert str(doc_type_with_all.pk) in content
        # Prefill-Wert landet im gerenderten Formular
        assert "Standard-Notiz" in content
        # Applied-Template-Hinweis wird angezeigt
        assert "Beratungsgespräch 30 Min" in content
        # Context enthält den applied_template
        assert response.context["applied_template"] == template
        # Applying a template is an explicit choice that replaces an older draft.
        assert "data-autosave-template-prefilled" in content
        assert "data-autosave-keep-draft" not in content

    def test_template_opened_in_further_tab_keeps_the_other_draft(
        self, client, staff_user, facility, doc_type_with_all
    ):
        """Refs #2843: ``keep_draft`` marks a tab that must leave the shared draft alone."""
        template = QuickTemplate.objects.create(
            facility=facility, document_type=doc_type_with_all, name="Further tab", created_by=staff_user
        )
        client.force_login(staff_user)
        plain = client.get(reverse("core:event_create")).content.decode()
        # Links open in a further tab without JavaScript and say so.
        assert f"?template={template.pk}&amp;keep_draft=1" in plain

        response = client.get(reverse("core:event_create"), {"template": template.pk, "keep_draft": "1"})
        content = response.content.decode()
        assert "data-autosave-keep-draft" in content
        assert 'data-testid="autosave-keep-draft"' in content
        assert f'href="{reverse("core:event_create")}?keep_draft=1"' in content

        response = client.post(
            reverse("core:event_create") + f"?template={template.pk}&keep_draft=1",
            {"document_type": "", "occurred_at": ""},
        )
        assert response.status_code == 200
        assert "data-autosave-keep-draft" in response.content.decode()

    def test_event_create_lists_templates_in_context(self, client, staff_user, facility, doc_type_with_all):
        QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_with_all,
            name="Tpl-A",
            sort_order=1,
        )
        QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_with_all,
            name="Tpl-B",
            sort_order=0,
        )
        client.force_login(staff_user)
        response = client.get(reverse("core:event_create"))
        assert response.status_code == 200
        names = [t.name for t in response.context["quick_templates"]]
        # sort_order=0 vor sort_order=1
        assert names == ["Tpl-B", "Tpl-A"]

    def test_event_create_unknown_template_param_ignored(self, client, staff_user, facility, doc_type_contact):
        """Unbekannte Template-UUID rendert normales Formular ohne Fehler."""
        import uuid as _uuid

        client.force_login(staff_user)
        url = reverse("core:event_create") + f"?template={_uuid.uuid4()}"
        response = client.get(url)
        assert response.status_code == 200
        assert response.context["applied_template"] is None

    def test_event_create_template_from_other_facility_ignored(
        self, client, staff_user, facility, other_facility, doc_type_contact
    ):
        other_dt = DocumentType.objects.create(facility=other_facility, name="X")
        foreign = QuickTemplate.objects.create(
            facility=other_facility,
            document_type=other_dt,
            name="Fremd-Tpl",
        )
        client.force_login(staff_user)
        url = reverse("core:event_create") + f"?template={foreign.pk}"
        response = client.get(url)
        assert response.status_code == 200
        assert response.context["applied_template"] is None

    def test_event_create_client_type_template_ignored_no_field_leak(self, client, staff_user, facility):
        """M2 (Refs #1058, F-2): ``?template=<client-Typ-Template>``
        darf weder den Typ vorwaehlen noch dessen Feldlabels im
        ``DynamicEventDataForm`` vorrendern — wirkt wie ein unbekanntes
        Template (``applied_template`` bleibt ``None``)."""
        unique_label = "Klienten-Template-Feld-RF1058"
        client_dt = DocumentType.objects.create(
            facility=facility,
            name="Personendaten",
            entity_type=DocumentType.EntityType.CLIENT,
        )
        ft = FieldTemplate.objects.create(
            facility=facility,
            name=unique_label,
            field_type=FieldTemplate.FieldType.TEXT,
        )
        DocumentTypeField.objects.create(document_type=client_dt, field_template=ft, sort_order=0)
        template = QuickTemplate.objects.create(
            facility=facility,
            document_type=client_dt,
            name="Client-Vorlage",
        )
        client.force_login(staff_user)
        url = reverse("core:event_create") + f"?template={template.pk}"
        response = client.get(url)
        assert response.status_code == 200
        assert response.context["applied_template"] is None
        body = response.content.decode()
        assert unique_label not in body, "client-Typ-Template darf keine Feldlabels vorrendern (Refs #774-Muster)."


@pytest.mark.django_db
class TestGetTemplatesForDocumentType:
    def test_returns_only_matching_doctype(self, facility, staff_user, doc_type_with_all, doc_type_contact):
        t1 = QuickTemplate.objects.create(facility=facility, document_type=doc_type_with_all, name="A")
        QuickTemplate.objects.create(facility=facility, document_type=doc_type_contact, name="B")
        result = get_templates_for_document_type(staff_user, facility, doc_type_with_all)
        assert [t.pk for t in result] == [t1.pk]

    def test_assistant_blocked_for_elevated_doctype(self, facility, assistant_user, doc_type_elevated):
        QuickTemplate.objects.create(facility=facility, document_type=doc_type_elevated, name="Hidden")
        result = get_templates_for_document_type(assistant_user, facility, doc_type_elevated)
        assert result == []

    def test_client_type_doctype_returns_empty(self, facility, staff_user):
        """M2 (Refs #1058, F-2): Defense-in-Depth — auch ein
        direkt uebergebener client-Typ liefert keine Templates."""
        client_dt = DocumentType.objects.create(
            facility=facility,
            name="Personendaten",
            entity_type=DocumentType.EntityType.CLIENT,
        )
        QuickTemplate.objects.create(facility=facility, document_type=client_dt, name="Hidden")
        result = get_templates_for_document_type(staff_user, facility, client_dt)
        assert result == []


@pytest.mark.django_db
def test_scoped_template_catalogue_checks_entity_and_create_permission(
    facility, other_facility, assistant_user, staff_user, lead_user
):
    kind = DocumentType.EntityType
    templates = {}
    for entity in kind:
        doc_type = DocumentType.objects.create(facility=facility, name=entity.label, entity_type=entity)
        templates[entity] = QuickTemplate.objects.create(facility=facility, document_type=doc_type, name=entity.label)

    assert list_templates_for_user(assistant_user, facility, entity_type=None) == [templates[kind.EVENT]]
    assert set(list_templates_for_user(staff_user, facility, entity_type=None)) == {
        template for entity, template in templates.items() if entity != kind.KNOWLEDGE
    }
    assert set(list_templates_for_user(lead_user, facility, entity_type=None)) == set(templates.values())
    assert list_templates_for_user(lead_user, other_facility, entity_type=None) == []
    assert get_template_for_user(staff_user, facility, templates[kind.KNOWLEDGE].pk, entity_type=kind.KNOWLEDGE) is None
    assert get_template_for_user(staff_user, facility, templates[kind.CASE].pk, entity_type=kind.CLIENT) is None


@pytest.mark.django_db
def test_template_values_drop_stale_fields_and_disallow_relations(facility, ft_bemerkung):
    from core.services.dashboard.quick_templates import filter_template_data, template_form_defaults

    doc_type = DocumentType.objects.create(facility=facility, name="Fall", entity_type=DocumentType.EntityType.CASE)
    DocumentTypeField.objects.create(document_type=doc_type, field_template=ft_bemerkung)
    ft_bemerkung.is_active = False
    ft_bemerkung.save(update_fields=["is_active"])
    data = {"bemerkung": "Staler Wert", "__form__": {"title": "Beratung", "client": "fremd", "lead_user": "fremd"}}
    template = QuickTemplate(facility=facility, document_type=doc_type, name="Fallvorlage", prefilled_data=data)

    assert filter_template_data(doc_type, data) == {"__form__": {"title": "Beratung"}}
    assert template_form_defaults(template) == {"title": "Beratung"}
    assert apply_template(template) == {}
    assert filter_template_data(doc_type, {"__form__": {"title": "A" * 201}}) == {}


@pytest.mark.django_db
class TestQuickTemplateXSS:
    """WP4: ``prefilled_data`` muss beim Rendern escaped werden.

    Django escaped per Default alle Variable-Ausgaben in Templates. Dieser
    Test stellt sicher, dass das Quick-Template-Prefill den Schutz nicht
    durch ``|safe`` oder ``mark_safe`` umgeht. Der Prefill-Wert landet im
    ``DynamicEventDataForm`` als ``field.initial`` (siehe
    ``src/core/forms/events.py`` Zeilen 133–146) und wird im Widget
    gerendert — Django-Forms escapen Widget-``value``-Attribute automatisch.
    """

    def test_prefilled_script_tag_is_escaped(self, client, staff_user, facility, doc_type_with_all):
        """Script-Payload im prefilled_data wird nicht als aktives HTML
        gerendert, sondern HTML-escaped."""
        payload = "<script>alert('xss')</script>"
        template = QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_with_all,
            name="XSS-Versuch",
            prefilled_data={"bemerkung": payload},
            created_by=staff_user,
        )
        client.force_login(staff_user)
        url = reverse("core:event_create") + f"?template={template.pk}"
        response = client.get(url)
        assert response.status_code == 200
        content = response.content.decode("utf-8")

        # Der Payload darf NICHT unverändert im HTML auftauchen (kein aktives <script>)
        assert payload not in content
        assert "<script>alert" not in content
        # Die escapte Variante MUSS vorhanden sein
        assert "&lt;script&gt;alert" in content or "&lt;script&gt;" in content


@pytest.mark.django_db
class TestQuickTemplateOrdering:
    """WP4: Deterministische Reihenfolge bei gleichem ``sort_order``.

    Am Code verifiziert: ``list_templates_for_user`` und
    ``get_templates_for_document_type`` ordnen nach ``("sort_order", "name")``
    (siehe ``src/core/services/quick_templates.py``). Bei gleichem
    ``sort_order`` wird also nach ``name`` aufsteigend sortiert — das ist
    die Sekundär-Sortierung, die Determinismus garantiert.
    """

    def test_list_templates_for_user_stable_order_same_sort_order(self, facility, staff_user, doc_type_with_all):
        """Zwei Templates mit identischem ``sort_order`` müssen über
        mehrere Aufrufe in derselben Reihenfolge erscheinen — sortiert
        nach ``name`` als Tiebreaker."""
        tpl_b = QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_with_all,
            name="B-Template",
            sort_order=10,
        )
        tpl_a = QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_with_all,
            name="A-Template",
            sort_order=10,
        )

        order1 = [t.pk for t in list_templates_for_user(staff_user, facility)]
        order2 = [t.pk for t in list_templates_for_user(staff_user, facility)]
        assert order1 == order2, "Reihenfolge darf nicht zwischen Aufrufen schwanken"
        # Sekundär-Sortierung nach name: "A-Template" vor "B-Template"
        assert order1 == [tpl_a.pk, tpl_b.pk]

    def test_get_templates_for_document_type_stable_order_same_sort_order(
        self, facility, staff_user, doc_type_with_all
    ):
        """``get_templates_for_document_type`` nutzt dieselbe
        Sekundär-Sortierung nach ``name``."""
        tpl_b = QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_with_all,
            name="B-Doctype-Tpl",
            sort_order=5,
        )
        tpl_a = QuickTemplate.objects.create(
            facility=facility,
            document_type=doc_type_with_all,
            name="A-Doctype-Tpl",
            sort_order=5,
        )

        order1 = [t.pk for t in get_templates_for_document_type(staff_user, facility, doc_type_with_all)]
        order2 = [t.pk for t in get_templates_for_document_type(staff_user, facility, doc_type_with_all)]
        assert order1 == order2
        assert order1 == [tpl_a.pk, tpl_b.pk]


@pytest.mark.django_db
def test_clean_rejects_document_type_from_other_facility(facility, other_facility):
    from django.core.exceptions import ValidationError

    foreign_type = DocumentType.objects.create(facility=other_facility, name="Foreign type")
    template = QuickTemplate(facility=facility, document_type=foreign_type, name="Cross facility")

    with pytest.raises(ValidationError) as excinfo:
        template.full_clean()

    assert "document_type" in excinfo.value.message_dict


@pytest.mark.django_db
def test_clean_accepts_document_type_of_same_facility(facility):
    own_type = DocumentType.objects.create(facility=facility, name="Own type")
    template = QuickTemplate(facility=facility, document_type=own_type, name="Same facility")

    template.full_clean()
