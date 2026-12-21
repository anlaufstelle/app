"""A record is saved between the look for blockers and the deletion of configuration (Refs #3357).

The deletion of a field template or a documentation type used to collect its
reasons before it held the protection gate. A value or a record committed in
between was found by the deletion itself: the field template answered with
HTTP 500, the documentation type with another message than usual. Both have to
refuse as they do for a record that was there before.
"""

import time

import pytest
from django.contrib import messages as message_levels
from django.contrib.messages import get_messages
from django.db import connection
from django.test import Client as HttpClient
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Case, Client, DocumentType, Event, FieldTemplate, WorkItem
from core.services.security import SUDO_SESSION_KEY
from tests._lock_cycle_helpers import Session, run_in_another_session, run_sessions

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

DELETION = "deletion"


def _signed_in(admin_user):
    browser = HttpClient(HTTP_ACCEPT_LANGUAGE="de", raise_request_exception=False)
    browser.force_login(admin_user)
    session = browser.session
    session[SUDO_SESSION_KEY] = int(time.time()) + 600
    session.save()
    return browser


def _answer(response):
    notices = [(message.level, str(message.message)) for message in get_messages(response.wsgi_request)]
    return response.status_code, response.get("Location"), notices


def _refused_like_an_existing_record(admin_user, path, save_record):
    """Delete at *path* while *save_record* commits just before the gate; compare with the answer afterwards."""
    browser = _signed_in(admin_user)
    saved = []

    def save_before_the_gate(execute, sql, params, many, context):
        if not saved and "pg_advisory_xact_lock(2525" in sql:
            saved.append(run_in_another_session(lambda: save_record() and "saved"))
        return execute(sql, params, many, context)

    def delete():
        with connection.execute_wrapper(save_before_the_gate):
            return _answer(browser.post(path))

    results = run_sessions(Session(DELETION, delete))

    assert saved == ["saved"]
    usual = _answer(_signed_in(admin_user).post(path))
    assert usual[0] == 302 and [level for level, _text in usual[2]] == [message_levels.ERROR]
    assert results == {DELETION: usual}
    assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE).exists()


@pytest.mark.parametrize("carrier", ["event", "person", "case", "task"])
def test_a_value_saved_meanwhile_keeps_the_field_template(facility, admin_user, carrier):
    template = FieldTemplate.objects.create(facility=facility, name="Topic")
    values = {"facility": facility, "data_json": {template.slug: "Housing"}}
    event_type = DocumentType.objects.create(facility=facility, name="Contact")
    person = Client.objects.create(facility=facility, pseudonym="Without a value")
    save_record = {
        "event": lambda: Event.objects.create(document_type=event_type, occurred_at=timezone.now(), **values),
        "person": lambda: Client.objects.create(pseudonym="With a value", **values),
        "case": lambda: Case.objects.create(client=person, title="With a value", **values),
        "task": lambda: WorkItem.objects.create(title="With a value", **values),
    }[carrier]

    _refused_like_an_existing_record(
        admin_user, reverse("core:config_fieldtemplate_delete", args=[template.pk]), save_record
    )

    assert FieldTemplate.objects.filter(pk=template.pk).exists()


@pytest.mark.parametrize("carrier", ["event", "person"])
def test_a_record_saved_meanwhile_keeps_the_documentation_type(facility, admin_user, carrier):
    entity_type = DocumentType.EntityType.EVENT if carrier == "event" else DocumentType.EntityType.CLIENT
    document_type = DocumentType.objects.create(facility=facility, name="Contact", entity_type=entity_type)
    save_record = {
        "event": lambda: Event.objects.create(
            facility=facility, document_type=document_type, occurred_at=timezone.now()
        ),
        "person": lambda: Client.objects.create(facility=facility, pseudonym="Typed", document_type=document_type),
    }[carrier]

    _refused_like_an_existing_record(
        admin_user, reverse("core:config_doctype_delete", args=[document_type.pk]), save_record
    )

    assert DocumentType.objects.filter(pk=document_type.pk).exists()
