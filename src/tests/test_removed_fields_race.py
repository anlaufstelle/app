"""A field that goes away between the page and the lock of the service (Refs #3386).

Two real connections: one changes the configuration and holds the gate of the facility,
the other one saves a page. The view of the second still reads the old configuration. Its
service then waits for the gate and has to decide again with what the first one committed.
"""

import re
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from threading import Event as Signal
from time import monotonic

import pytest
from django.db import connections

from core.services.dynamic_protection import configuration_write
from tests import test_removed_fields_online as online
from tests._retention_race_helpers import backend_pid, waits_for_a_lock
from tests.test_fields_not_offered import KINDS, STORED, deactivate, open_form, restrict, stored, submit
from tests.test_removed_fields_online import MODELS, TYPED, created, success_messages, with_values

pytestmark = pytest.mark.django_db(transaction=True)

# Shared fixtures.
make_record, make_type, new_form = online.make_record, online.make_type, online.new_form


def submit_while(change, template, client, url, pairs):
    """Send the page on a connection of its own, which has to wait for the change."""
    session = {}
    started = Signal()

    def send():
        try:
            session["pid"] = backend_pid()
            started.set()
            return submit(client, url, pairs)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with configuration_write(template.facility_id):
            change(template)
            request = pool.submit(send)
            assert started.wait(10)
            deadline = monotonic() + 10
            while not waits_for_a_lock(session["pid"]):
                assert not request.done(), request.result()
                assert monotonic() < deadline, "The request did not wait for the change"
                Signal().wait(0.01)
            assert session["pid"] != backend_pid()
        return request.result(timeout=15)


def assert_not_confirmed(response, change):
    assert response.status_code == 200, (response.status_code, success_messages(response))
    assert success_messages(response) == []
    html = unescape(response.content.decode())
    assert re.search(r'data-removed-field="text"', html)
    # What the person may not read any more is not shown again.
    assert (TYPED in html) is (change is deactivate)


@pytest.mark.parametrize("change", [deactivate, restrict])
@pytest.mark.parametrize("kind", KINDS)
def test_new_record_is_not_confirmed(client, make_type, new_form, kind, change):
    _document_type, [template] = make_type(kind, "text")
    url, form = new_form(kind)

    response = submit_while(change, template, client, url, with_values(form, kept="stays", text=TYPED))

    assert_not_confirmed(response, change)
    assert not created(kind).exists()


@pytest.mark.parametrize("change", [deactivate, restrict])
@pytest.mark.parametrize("kind", KINDS)
def test_edit_is_not_confirmed(client, staff_user, make_type, make_record, kind, change):
    document_type, [template] = make_type(kind, "text")
    record, url = make_record(document_type, {"kept": "old"})
    client.force_login(staff_user)
    form = open_form(client, url)

    response = submit_while(change, template, client, url, with_values(form, kept="new", text=TYPED))

    assert_not_confirmed(response, change)
    assert stored(record) == {"kept": "old"}


@pytest.mark.parametrize("kind", KINDS)
def test_stored_value_stays(client, staff_user, make_type, make_record, kind):
    document_type, [template] = make_type(kind, "text")
    record, url = make_record(document_type, {"kept": "old", "text": STORED})
    client.force_login(staff_user)
    form = open_form(client, url)

    response = submit_while(deactivate, template, client, url, with_values(form, kept="new", text=""))

    assert response.status_code == 200
    assert 'data-removed-field="text"' in response.content.decode()
    assert stored(record) == {"kept": "old", "text": STORED}
    assert MODELS[kind]._base_manager.filter(pk=record.pk).count() == 1
