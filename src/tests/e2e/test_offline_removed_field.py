"""E2E: an offline task whose filled field is gone is refused, kept and sent by decision (Refs #3352).

The whole way in a real browser: the task form is filled online and sent
without a network, a lead removes the field, and the reconnect replays the
task. The server must refuse it. The device must keep the value in the conflict
list, name the reason and offer the export. "Ohne den Wert speichern" then
stores exactly one task with the remaining values.

Both local stores are covered, because a person can reach either of them:

* ``queue``: the plain form submission that the service worker keeps,
* ``entry``: the enhanced form that saves a local entry with its own button.

The E2E database is shared. Every test creates its own task type with two
fields and takes the type out of use again at the end.
"""

import json
import uuid
from pathlib import Path

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell, do_real_login, wait_until
from ._helpers import wait_for_active_service_worker as _wait_for_active_service_worker
from .test_client_dynamic_fields import DOC_TYPE_SELECT, fill_dynamic_field, switch_document_type
from .test_mfa_session_revocation import (
    _dispatch_online_and_await_sync,
    _new_context,
    _raw_new_entry_count,
    _raw_queue_count,
)
from .test_offline_form_relogin_replay import _purge_and_close

pytestmark = pytest.mark.e2e

USERNAME = "markus"  # no storage-state account in the E2E fixtures, no 2FA by default
VALUE = "Synthetic draft 4711"
KEPT_VALUE = "stays"
FIELD_GONE = "Ein ausgefülltes Feld steht nicht mehr zur Verfügung"
REFUSED = "Vom Server als ungültig abgelehnt"
ROW_PREFIX = {"queue": "queue-dead", "entry": "dead-event"}
FIELD_LIST = {"queue": "queue-dead-fields", "entry": "dead-event-field-errors"}


@pytest.fixture
def task_type(e2e_env):
    """A task type with two text fields. ``note`` is the field that goes away."""
    suffix = uuid.uuid4().hex[:6]
    lines = django_shell(
        e2e_env,
        f"""
import json
from core.models import DocumentType, DocumentTypeField, Facility, FieldTemplate
facility = Facility.objects.get(name='Hauptstelle')
task_type = DocumentType.objects.create(facility=facility, name='E2E-Gone-Type-{suffix}', entity_type='workitem',
                                        sensitivity='normal')
fields = {{}}
for position, key in enumerate(('note', 'kept')):
    name = 'e2e-gone-' + key + '-{suffix}'
    template = FieldTemplate.objects.create(facility=facility, name=name, slug=name, field_type='text',
                                            sensitivity='normal')
    DocumentTypeField.objects.create(document_type=task_type, field_template=template, sort_order=position)
    fields[key] = template.slug
print('JSON|' + json.dumps({{'pk': str(task_type.pk), **fields}}))
""",
    )
    seeded = json.loads([line for line in lines if line.startswith("JSON|")][-1][5:])
    yield seeded
    _set_type_active(e2e_env, seeded, False)


def _set_type_active(e2e_env, task_type: dict, active: bool) -> None:
    django_shell(
        e2e_env,
        "from core.models import DocumentType; "
        f"task_type = DocumentType.objects.get(pk='{task_type['pk']}'); "
        f"task_type.is_active = {active}; task_type.save()",
    )


def _deactivate_note(e2e_env, task_type: dict) -> None:
    django_shell(
        e2e_env,
        "from core.models import FieldTemplate; "
        f"field = FieldTemplate.objects.get(facility__name='Hauptstelle', slug='{task_type['note']}'); "
        "field.is_active = False; field.save()",
    )


def _unassign_note(e2e_env, task_type: dict) -> None:
    django_shell(
        e2e_env,
        "from core.models import DocumentTypeField; "
        f"DocumentTypeField.objects.get(document_type='{task_type['pk']}', "
        f"field_template__slug='{task_type['note']}').delete()",
    )


def _saved_details(e2e_env, title: str) -> list[dict]:
    """The stored details of every task with this title, one item per task."""
    lines = django_shell(
        e2e_env,
        "import json; from core.models import WorkItem; "
        f"tasks = WorkItem.objects.filter(title='{title}', is_deleted=False); "
        "print('JSON|' + json.dumps([task.data_json for task in tasks]))",
    )
    return json.loads([line for line in lines if line.startswith("JSON|")][-1][5:])


def _capture_offline(page, base_url, title: str, task_type: dict, *, store: str, while_open=None) -> None:
    """Fill the task form online and send it without a network; ``while_open`` runs in between."""
    page.goto(f"{base_url}/workitems/new/", wait_until="domcontentloaded")
    _wait_for_active_service_worker(page)
    # A single active type is already selected, then its fields are part of the page.
    if page.locator(DOC_TYPE_SELECT).input_value() != task_type["pk"]:
        switch_document_type(page, entity="workitems", value=task_type["pk"])
    fill_dynamic_field(page, f"[name='{task_type['note']}']", VALUE)
    fill_dynamic_field(page, f"[name='{task_type['kept']}']", KEPT_VALUE)
    page.fill("input[name='title']", title)
    if while_open is not None:
        while_open()

    page.context.set_offline(True)
    page.evaluate("window.dispatchEvent(new Event('offline'))")
    form = page.locator("form[data-live-offline-create='workitem']")
    if store == "queue":
        form.evaluate("(form) => HTMLFormElement.prototype.submit.call(form)")
        page.wait_for_function("() => document.body.innerText.includes('lokal verschlüsselt')", timeout=10000)
        assert _raw_queue_count(page) == 1, "the form must wait in the request queue"
    else:
        form.get_by_role("button", name="Speichern", exact=True).click()
        expect(page.locator("[data-live-offline-status]")).to_contain_text("Offline gespeichert")
        assert _raw_new_entry_count(page) == 1, "the task must wait as a local entry"
    # A page without app scripts, so nothing is sent before the test reconnects.
    page.goto(f"{base_url}/manifest.json", wait_until="domcontentloaded")
    page.context.set_offline(False)


def _reconnect(page, base_url) -> None:
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    page.wait_for_function("() => window.offlineStore && window.syncOrchestrator")
    sync = _dispatch_online_and_await_sync(page)
    assert not sync.get("error"), sync
    assert not sync["timedOut"], sync


def _open_refused_row(page, base_url, store: str):
    page.goto(f"{base_url}/offline/conflicts/", wait_until="domcontentloaded")
    row = page.get_by_test_id(f"{ROW_PREFIX[store]}-item")
    expect(row).to_have_count(1, timeout=10000)
    return row


def _action(row, store: str, name: str):
    return row.locator(f"button[data-testid^='{ROW_PREFIX[store]}-{name}-']")


def _expect_field_gone(row, store: str, task_type: dict) -> None:
    expect(row.get_by_test_id(f"{ROW_PREFIX[store]}-reason")).to_contain_text(FIELD_GONE)
    expect(row.get_by_test_id(FIELD_LIST[store])).to_contain_text(task_type["note"])
    expect(row).not_to_contain_text(VALUE)
    for name in ("export", "without-fields", "retry", "discard"):
        expect(_action(row, store, name)).to_be_visible()


def _export_text(page, row, store: str) -> str:
    page.once("dialog", lambda dialog: dialog.accept())
    with page.expect_download() as download_info:
        _action(row, store, "export").click()
    return Path(download_info.value.path()).read_text(encoding="utf-8")


def _send_without_value_once(page, base_url, e2e_env, row, title: str, task_type: dict, store: str) -> None:
    """Send the rest, then sync again: there must be one task and nothing left on the device."""
    expected = [{task_type["kept"]: KEPT_VALUE}]
    _action(row, store, "without-fields").click()
    expect(row).to_have_count(0, timeout=10000)
    assert wait_until(page, lambda: _saved_details(e2e_env, title) == expected, timeout_ms=30000, interval_ms=1000), (
        _saved_details(e2e_env, title)
    )

    _reconnect(page, base_url)
    assert _saved_details(e2e_env, title) == expected, "a second sync must not create another task"
    assert (_raw_queue_count(page), _raw_new_entry_count(page)) == (0, 0)
    page.goto(f"{base_url}/offline/conflicts/", wait_until="domcontentloaded")
    expect(page.get_by_test_id("conflict-list-empty")).to_be_visible()


@pytest.mark.parametrize("store", ["queue", "entry"])
@pytest.mark.parametrize("removed", ["while_form_is_open", "after_queueing"])
def test_value_of_a_removed_field_is_kept_until_the_person_decides(
    base_url, browser, e2e_env, task_type, store, removed
):
    title = f"Field-Gone {uuid.uuid4().hex[:6]}"
    context = page = None

    def remove():
        _deactivate_note(e2e_env, task_type)

    try:
        context, page = _new_context(browser)
        do_real_login(page, base_url, username=USERNAME)
        early = removed == "while_form_is_open"
        _capture_offline(page, base_url, title, task_type, store=store, while_open=remove if early else None)
        if not early:
            remove()

        _reconnect(page, base_url)

        assert _saved_details(e2e_env, title) == [], "an incomplete task must not be stored"
        row = _open_refused_row(page, base_url, store)
        _expect_field_gone(row, store, task_type)
        text = _export_text(page, row, store)
        assert VALUE in text and KEPT_VALUE in text, text
        expect(row).to_have_count(1)

        _send_without_value_once(page, base_url, e2e_env, row, title, task_type, store)
    finally:
        _purge_and_close(context, page)


@pytest.mark.parametrize("store", ["queue", "entry"])
def test_type_that_returns_without_the_field_does_not_lose_the_value(base_url, browser, e2e_env, task_type, store):
    title = f"Type-Returns {uuid.uuid4().hex[:6]}"
    context = page = None
    try:
        context, page = _new_context(browser)
        do_real_login(page, base_url, username=USERNAME)
        _capture_offline(page, base_url, title, task_type, store=store)

        # While the type is out of use, the whole task is refused and no value is to blame.
        _set_type_active(e2e_env, task_type, False)
        _reconnect(page, base_url)
        row = _open_refused_row(page, base_url, store)
        expect(row.get_by_test_id(f"{ROW_PREFIX[store]}-reason")).to_have_text(REFUSED)
        expect(_action(row, store, "without-fields")).to_have_count(0)

        # The same type is back, but without the field. The retry must not lose the value.
        _unassign_note(e2e_env, task_type)
        _set_type_active(e2e_env, task_type, True)
        _action(row, store, "retry").click()
        expect(row).to_have_count(0, timeout=10000)
        _reconnect(page, base_url)

        assert _saved_details(e2e_env, title) == [], "an incomplete task must not be stored"
        row = _open_refused_row(page, base_url, store)
        _expect_field_gone(row, store, task_type)

        _send_without_value_once(page, base_url, e2e_env, row, title, task_type, store)
    finally:
        _purge_and_close(context, page)
