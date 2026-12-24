"""A field of a waiting task changes its type before the transfer (Refs #3350).

The device deletes its copy once the server confirms the task. A value may
therefore be stored only if the field's new type holds it unchanged. The table
is the one of ``tests/js/offline-task-field-types.test.mjs``.
"""

from urllib.parse import urlencode

import pytest
from django.urls import reverse

from core.models import DocumentType, DocumentTypeField, FieldTemplate, WorkItem

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("_encryption_key")]

FIELD_TYPES = ["text", "textarea", "link", "number", "date", "time", "boolean", "select", "multi_select", "file"]
TEXTS = {"text", "textarea"}
CHOICES = {"select", "multi_select"}

#: What a device sends, the type it was entered in, the types that store it unchanged.
TABLE = [
    ("desk", "text", TEXTS),
    ("a", "text", TEXTS),
    ("nein", "text", TEXTS),
    ("false", "text", TEXTS),
    ("true", "text", TEXTS),
    ("on", "text", TEXTS),
    ("42", "text", TEXTS | {"number"}),
    ("042", "text", TEXTS),
    ("4.0", "text", TEXTS),
    ("99999999999999999999", "text", TEXTS),
    ("2026-12-24", "text", TEXTS | {"date"}),
    ("2026-02-30", "text", TEXTS),
    ("24.12.2026", "text", TEXTS),
    ("14:30", "text", TEXTS | {"time"}),
    ("24:30", "text", TEXTS),
    ("https://example.org/a", "text", TEXTS | {"link"}),
    ("example.org", "text", TEXTS),
    ("two\nlines", "textarea", {"textarea"}),
    ("https://example.org/a", "link", TEXTS | {"link"}),
    ("42", "number", TEXTS | {"number"}),
    ("2026-12-24", "date", TEXTS | {"date"}),
    ("14:30", "time", TEXTS | {"time"}),
    ("true", "boolean", {"boolean"}),
    ("on", "boolean", {"boolean"}),
    ("a", "select", CHOICES),
    (["a"], "multi_select", CHOICES),
    (["a", "b"], "multi_select", {"multi_select"}),
]


@pytest.fixture
def retype(facility):
    """The task type with its field ``code``; returns the type after giving the field another type."""
    document_type = DocumentType.objects.create(facility=facility, entity_type="workitem", name="Confidential request")

    def give(field_type, **options):
        DocumentTypeField.objects.filter(document_type=document_type).delete()
        FieldTemplate.objects.filter(facility=facility).delete()
        if field_type.endswith("select"):
            options["options_json"] = [{"slug": slug, "label": slug.upper(), "is_active": True} for slug in "ab"]
        options = {"name": "code"} | options
        template = FieldTemplate.objects.create(facility=facility, field_type=field_type, **options)
        DocumentTypeField.objects.create(document_type=document_type, field_template=template)
        return document_type

    return give


@pytest.fixture
def replay(client, staff_user, client_identified):
    client.force_login(staff_user)

    def send(document_type, types=None, **details):
        task = {"client": client_identified.pk, "item_type": "task", "title": "Offline task", "priority": "normal"}
        recorded = [f"{name}:{field_type}" for name, field_type in (types or {}).items()]
        return client.post(
            reverse("core:workitem_create"),
            urlencode(task | {"document_type": document_type.pk, "_field_types": recorded} | details, doseq=True),
            content_type="application/x-www-form-urlencoded",
            HTTP_X_OFFLINE_REPLAY="2",
            HTTP_ACCEPT="application/json",
        )

    return send


def error_codes(response):
    assert response.status_code == 422, response.content
    assert not WorkItem.objects.exists()
    return {name: [error["code"] for error in errors] for name, errors in response.json()["errors"].items()}


def stored_value():
    value = WorkItem.objects.get().data_json["code"]
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else value


@pytest.mark.parametrize("to", FIELD_TYPES)
@pytest.mark.parametrize(("value", "source", "holds"), TABLE)
def test_a_value_is_stored_unchanged_or_refused(replay, retype, value, source, holds, to):
    response = replay(retype(to), {"code": source}, code=value)
    if to in holds:
        assert response.status_code == 200, response.content
        expected = {"boolean": True, "multi_select": list(value), "select": value[0]}.get(to, value)
        assert stored_value() in (expected, f"{expected}:00")
    else:
        # A form that cannot read the text at all reports it like any other error of the field.
        [(name, [code])] = error_codes(response).items()
        assert name == "code"
        assert code in {"field_unavailable", "invalid", "invalid_choice", "max_value"}


@pytest.mark.parametrize("to", FIELD_TYPES)
@pytest.mark.parametrize(("value", "source", "holds"), TABLE)
def test_a_value_the_device_kept_is_refused_by_name(replay, retype, value, source, holds, to):
    """The person may already have filled the field again; the earlier value is still not lost."""
    response = replay(retype(to), {"code__previous": source}, code__previous=value)
    assert error_codes(response) == {"code__previous": ["field_unavailable"]}
    if value == "desk":
        assert value not in response.content.decode()


@pytest.mark.parametrize("name", ["code", "priority"])
@pytest.mark.parametrize("edited", [False, True], ids=["new", "edited"])
def test_a_rejected_detail_is_named(client, staff_user, replay, retype, name, edited):
    """The list on the device shows the names of the answer (Refs #3386)."""
    document_type = retype("number", max_value=10, name=name)
    # A field that shares its key with a column of the task is sent under a name of its own.
    sent = "detail_priority" if name == "priority" else name
    response = replay(document_type, **{sent: "11"})
    if edited:
        WorkItem.objects.all().delete()
        task = WorkItem.objects.create(
            facility=staff_user.facility, title="Task", created_by=staff_user, document_type=document_type
        )
        response = client.post(
            reverse("core:workitem_update", args=[task.pk]),
            {
                "item_type": "task",
                "title": "Task",
                "priority": "normal",
                "recurrence": "none",
                "document_type": str(document_type.pk),
                "expected_updated_at": task.updated_at.isoformat(),
                sent: "11",
            },
            HTTP_X_OFFLINE_REPLAY="2",
            HTTP_ACCEPT="application/json",
        )
        assert response.status_code == 422
    errors = response.json()["errors"]
    assert {key: [item["code"] for item in items] for key, items in errors.items()} == {sent: ["max_value"]}


@pytest.mark.parametrize("name", ["code", "priority"])
def test_page_shows_an_error_of_the_service_at_its_field(client, staff_user, retype, name):
    """The form knows no limit of its own here; the service refuses a number that is too large (Refs #3386)."""
    client.force_login(staff_user)
    response = client.post(
        reverse("core:workitem_create"),
        {
            "item_type": "task",
            "title": "Task",
            "priority": "normal",
            "recurrence": "none",
            "document_type": str(retype("number", name=name).pk),
            "detail_priority" if name == "priority" else name: "99999999999999999999",
        },
    )
    assert response.status_code == 200
    form = response.context["form"]
    assert form.data_form.has_error(name, "max_value")
    assert list(form.errors) == ["__all__"]
    assert not WorkItem.objects.exists()


@pytest.mark.parametrize("to", [kind for kind in FIELD_TYPES if kind != "boolean"])
def test_an_unticked_box_is_never_stored_as_text(replay, retype, to):
    error_codes(replay(retype(to), {"code": "boolean"}, code="false"))


def test_an_unticked_box_stays_unticked(replay, retype):
    assert replay(retype("boolean"), {"code": "boolean"}, code="false").status_code == 200
    assert WorkItem.objects.get().data_json == {"code": False}


def test_an_unticked_box_without_a_field_is_no_input(replay, facility):
    document_type = DocumentType.objects.create(facility=facility, entity_type="workitem", name="Request")
    assert replay(document_type, {"code": "boolean"}, code="false").status_code == 200


def test_the_word_false_is_refused_once_its_field_is_gone(replay, facility):
    document_type = DocumentType.objects.create(facility=facility, entity_type="workitem", name="Request")
    assert error_codes(replay(document_type, {"code": "text"}, code="false")) == {"code": ["field_unavailable"]}


@pytest.mark.parametrize("to", ["boolean", "text"])
def test_encryption_does_not_change_the_answer(replay, retype, to):
    response = replay(retype(to, is_encrypted=True), {"code": "text"}, code="desk")
    if to == "text":
        assert response.status_code == 200, response.content
    else:
        assert error_codes(response) == {"code": ["field_unavailable"]}


@pytest.mark.parametrize(
    "types", [{}, {"code": "unknown"}, {"": "text"}, {"code:": ""}, {"title": "boolean", "client": "file"}]
)
def test_missing_or_malformed_types_leave_the_plain_check_in_place(replay, retype, types):
    assert error_codes(replay(retype("boolean"), types, code="desk")) == {"code": ["field_unavailable"]}
    assert replay(retype("text"), types, code="desk").status_code == 200


def test_a_browser_form_ignores_the_types(client, staff_user, retype):
    client.force_login(staff_user)
    data = {"item_type": "task", "title": "Online task", "priority": "normal", "document_type": retype("text").pk}
    response = client.post(reverse("core:workitem_create"), data | {"code": "true", "_field_types": "code:boolean"})
    assert response.status_code == 302
    assert WorkItem.objects.get().data_json == {"code": "true"}
