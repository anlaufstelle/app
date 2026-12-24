"""Pins for configuration services around article values and protection levels.

Source: historical survivors of the 0.99.12 checkpoint (Refs #3100):

* ``field_template_delete_blockers`` 31–36: after the assignment was removed,
  only an older article revision holds a value of the template. The delete
  preview and the delete service name this reason with its exact text; the
  same slug in another facility does not block.
* ``add_field_to_doctype`` 29, 33 and ``save_field_template`` 46, 50, 52: a
  core field of a High article type inherits its level. Assigning it again and
  renaming it pass through the services; an ordinary inheriting field is
  still refused.
* ``remove_field_from_doctype`` 9, 11, 12: removing a field from an article
  type asks for the exclusive protection gate first; an aborted request keeps
  the assignment and writes no audit entry.
* ``save_field_template`` 62, 72: raising a searchable and filterable field to
  High through the real form changes encryption, search and filter
  automatically. The audit names each changed property exactly once.
* ``save_document_type`` 45: a new ordinary documentation type gets neither the
  article core fields nor their templates.
* ``set_field_template_active`` 14: a choice field that still has an active
  option can be switched on again.
"""

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.forms.config import DocumentTypeForm, FieldTemplateForm
from core.models import AuditLog, DocumentType, DocumentTypeField, FieldTemplate
from core.services.config import (
    add_field_to_doctype,
    delete_field_template,
    save_document_type,
    save_field_template,
    set_field_template_active,
)
from core.services.config import mutations as config_mutations
from core.services.config.delete_blockers import ConfigDeleteBlocked, field_template_delete_blockers
from core.services.knowledge import save_article
from core.services.knowledge_schema import KNOWLEDGE_TITLE, assign_knowledge_core_fields, ensure_knowledge_schema

pytestmark = pytest.mark.django_db

ARTICLE_CORE = {"artikel-titel": "Titel", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Text"}
ARTICLE_VALUES_REASON = "1 Wissensartikel enthält in mindestens einer Fassung Daten unter dem Slug „hinweis“."
INHERIT_REFUSED = (
    "Feldvorlage „{name}“ darf in einem Dokumentationstyp mit Stufe „Hoch“ nicht erben. "
    "Wählen Sie eine ausdrückliche Feldstufe: „Erhöht“ für Berichtsfelder, sonst „Hoch“."
)


@pytest.fixture
def config_request(rf, facility, admin_user):
    request = rf.post("/config/")
    request.user = admin_user
    request.current_facility = facility
    return request


def test_older_article_revision_keeps_the_template_from_deletion(
    client, facility, second_facility, admin_user, lead_user, config_request
):
    """``field_template_delete_blockers`` 31 reads no facility, 32–36 lose or alter the reason."""
    article_type = ensure_knowledge_schema(facility)
    note = FieldTemplate.objects.create(facility=facility, name="Hinweis", field_type="text")
    assignment = DocumentTypeField.objects.create(document_type=article_type, field_template=note)
    article = save_article(facility, lead_user, {**ARTICLE_CORE, note.slug: "Alt"}, publish=True)
    save_article(
        facility,
        lead_user,
        {**ARTICLE_CORE, note.slug: ""},
        article=article,
        expected_revision=article.latest_revision_id,
        publish=True,
    )
    client.force_login(admin_user)
    response = client.post(reverse("core:config_doctype_field_remove", args=[article_type.pk, assignment.pk]))
    assert (response.status_code, response.url) == (302, reverse("core:config_doctype_detail", args=[article_type.pk]))
    assert not DocumentTypeField.objects.filter(pk=assignment.pk).exists()
    foreign = FieldTemplate.objects.create(facility=second_facility, name="Hinweis", field_type="text")
    assert foreign.slug == note.slug

    assert field_template_delete_blockers(note) == [ARTICLE_VALUES_REASON]
    with pytest.raises(ConfigDeleteBlocked) as blocked:
        delete_field_template(config_request, note)
    assert blocked.value.reasons == [ARTICLE_VALUES_REASON]
    assert FieldTemplate.objects.filter(pk=note.pk).exists()
    assert field_template_delete_blockers(foreign) == []


@pytest.fixture
def article_field(facility):
    article_type = ensure_knowledge_schema(facility)
    note = FieldTemplate.objects.create(facility=facility, name="Hinweis", field_type="text")
    return DocumentTypeField.objects.create(document_type=article_type, field_template=note)


def _record_gate_requests(monkeypatch, *, refuse=False):
    """Record each gate request of the configuration service, then take the real gate.

    The model delete takes its own exclusive gate later through another module,
    so a shared first request would stay hidden in a serial run.
    """
    requests = []
    real_lock = config_mutations.lock_dynamic_protection

    def recording_lock(facility_id, *, exclusive=False):
        requests.append((facility_id, exclusive))
        if refuse:
            raise RuntimeError("gate unavailable")
        return real_lock(facility_id, exclusive=exclusive)

    monkeypatch.setattr(config_mutations, "lock_dynamic_protection", recording_lock)
    return requests


def test_removing_an_article_field_asks_for_the_exclusive_gate_first(
    client, facility, admin_user, article_field, monkeypatch
):
    """``remove_field_from_doctype`` 9, 11 and 12 ask for a shared gate."""
    requests = _record_gate_requests(monkeypatch)
    client.force_login(admin_user)

    article_type_id = article_field.document_type_id
    response = client.post(reverse("core:config_doctype_field_remove", args=[article_type_id, article_field.pk]))

    assert (response.status_code, response.url) == (302, reverse("core:config_doctype_detail", args=[article_type_id]))
    assert requests == [(facility.pk, True)]
    assert not DocumentTypeField.objects.filter(pk=article_field.pk).exists()


def test_aborted_gate_request_keeps_the_article_field(facility, article_field, config_request, monkeypatch):
    """The gate comes before the delete: an aborted request leaves no trace."""
    requests = _record_gate_requests(monkeypatch, refuse=True)
    audits = AuditLog.objects.count()

    with pytest.raises(RuntimeError, match="gate unavailable"):
        config_mutations.remove_field_from_doctype(config_request, article_field)

    assert requests == [(facility.pk, True)]
    assert DocumentTypeField.objects.filter(pk=article_field.pk).exists()
    assert AuditLog.objects.count() == audits


@pytest.fixture
def high_article_types(facility):
    """Two High article types sharing the core templates; the second has no assignment yet."""
    first = DocumentType.objects.create(
        facility=facility, name="Teamwissen", entity_type="knowledge", sensitivity="high"
    )
    assign_knowledge_core_fields(first)
    second = DocumentType.objects.create(
        facility=facility, name="Leitungswissen", entity_type="knowledge", sensitivity="high"
    )
    title = FieldTemplate.objects.for_facility(facility).get(slug=KNOWLEDGE_TITLE)
    assert title.sensitivity == ""
    return first, second, title


def test_core_field_of_a_high_article_type_may_inherit_on_assignment(facility, high_article_types, config_request):
    """``add_field_to_doctype`` 29, 33 drop the core-field exception."""
    _first, second, title = high_article_types

    assignment = add_field_to_doctype(config_request, second, title)

    assert (assignment.document_type_id, assignment.field_template_id) == (second.pk, title.pk)
    stored = DocumentTypeField.objects.get(pk=assignment.pk)
    assert (stored.document_type_id, stored.field_template_id) == (second.pk, title.pk)
    ordinary = FieldTemplate.objects.create(facility=facility, name="Zusatzangabe", field_type="text")
    with pytest.raises(ValidationError) as refused:
        add_field_to_doctype(config_request, second, ordinary)
    assert refused.value.messages == [INHERIT_REFUSED.format(name="Zusatzangabe")]
    assert not DocumentTypeField.objects.filter(document_type=second, field_template=ordinary).exists()


def test_core_field_of_a_high_article_type_can_be_renamed(facility, high_article_types, config_request):
    """``save_field_template`` 46, 50, 52 refuse the inheriting core field on rename."""
    _first, _second, title = high_article_types
    data = {
        "name": "Überschrift",
        "field_type": title.field_type,
        "sensitivity": "",
        "is_active": "on",
        "is_required": "on",
    }
    form = FieldTemplateForm(data, instance=title, facility=facility)
    assert form.is_valid(), form.errors

    save_field_template(config_request, form, creating=False, facility=facility)

    title.refresh_from_db()
    assert (title.name, title.sensitivity, title.slug) == ("Überschrift", "", KNOWLEDGE_TITLE)


def test_raising_to_high_audits_each_automatic_change_once(facility, config_request):
    """``save_field_template`` 62 skips (and then duplicates) the automatic changes, 72 records ``None``."""
    field = FieldTemplate.objects.create(
        facility=facility, name="Kurznotiz", field_type="text", is_searchable=True, is_filterable=True
    )
    assert (field.is_encrypted, field.is_searchable, field.is_filterable) == (False, True, True)
    data = {
        "name": field.name,
        "field_type": field.field_type,
        "sensitivity": "high",
        "is_active": "on",
        "is_searchable": "on",
        "is_filterable": "on",
    }
    if field.show_in_read_views:
        data["show_in_read_views"] = "on"
    form = FieldTemplateForm(data, instance=field, facility=facility)
    assert form.is_valid(), form.errors
    assert form.changed_data == ["sensitivity"]

    save_field_template(config_request, form, creating=False, facility=facility)

    field.refresh_from_db()
    assert (field.sensitivity, field.is_encrypted, field.is_searchable, field.is_filterable) == (
        "high",
        True,
        False,
        False,
    )
    entry = AuditLog.objects.filter(action=AuditLog.Action.CONFIG_UPDATE, target_id=str(field.pk)).get()
    assert entry.detail["changed_fields"] == ["sensitivity", "is_encrypted", "is_searchable", "is_filterable"]


def test_new_ordinary_document_type_gets_no_article_core_fields(facility, config_request):
    """``save_document_type`` 45 assigns the article core fields to every new type."""
    form = DocumentTypeForm(
        {"entity_type": "event", "name": "Beratung", "is_active": "on", "sensitivity": "normal", "sort_order": "0"},
        instance=DocumentType(facility=facility),
        facility=facility,
    )
    assert form.is_valid(), form.errors

    created = save_document_type(config_request, form, creating=True)

    assert (created.entity_type, created.facility_id) == ("event", facility.pk)
    assert not DocumentTypeField.objects.filter(document_type=created).exists()
    assert not FieldTemplate.objects.for_facility(facility).filter(slug__in=ARTICLE_CORE).exists()


def test_choice_field_with_an_active_option_can_be_switched_on_again(facility, config_request):
    """``set_field_template_active`` 14 checks no options and refuses the activation."""
    field = FieldTemplate.objects.create(
        facility=facility,
        name="Bereich",
        field_type="select",
        options_json=[
            {"slug": "alt", "label": "Alt", "is_active": False},
            {"slug": "neu", "label": "Neu", "is_active": True},
        ],
        is_active=False,
    )

    assert set_field_template_active(config_request, field, True).is_active is True

    field.refresh_from_db()
    assert field.is_active is True
