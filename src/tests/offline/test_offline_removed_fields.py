"""Offline replays that carry a value for a field the server no longer accepts (Refs #3352).

A replay answered with ``saved`` removes the local entry from the device. The
server may therefore only confirm it if every filled value was stored. A value
whose field was removed in the meantime is refused with 422 and the code
``field_unavailable`` under the submitted name; the value itself never appears
in the answer.
"""

import json
import logging
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.models import DocumentType, DocumentTypeField, Event, FieldTemplate, User, WorkItem
from core.services.dynamic_protection import configuration_write
from core.services.file_vault import safe_decrypt
from core.views._offline_replay import OFFLINE_REPLAY_RESULT_HEADER, OFFLINE_REPLAY_RESULT_SAVED

pytestmark = pytest.mark.django_db

REPLAY_HEADERS = {"HTTP_X_OFFLINE_REPLAY": "2", "HTTP_ACCEPT": "application/json"}
KEY = "33333333-3333-4333-8333-333333333333"
VALUE = "Synthetic draft 4711"
CODE = "field_unavailable"


def deactivate(template):
    template.is_active = False
    template.save()


def unassign(template):
    DocumentTypeField.objects.filter(field_template=template).delete()


def delete(template):
    template.delete()


def restrict(template):
    template.sensitivity = DocumentType.Sensitivity.HIGH
    template.save()


# "restrict" leaves the field in place but takes it from the person's form.
REMOVALS = [deactivate, unassign, delete, restrict]


@pytest.fixture
def task_type(facility):
    return DocumentType.objects.create(facility=facility, entity_type="workitem", name="Request")


@pytest.fixture
def note(facility, task_type):
    template = FieldTemplate.objects.create(facility=facility, name="note", field_type="text")
    DocumentTypeField.objects.create(document_type=task_type, field_template=template)
    return template


@pytest.fixture
def kept(facility, task_type):
    template = FieldTemplate.objects.create(facility=facility, name="kept", field_type="text")
    DocumentTypeField.objects.create(document_type=task_type, field_template=template, sort_order=1)
    return template


@pytest.fixture
def notiz(doc_type_contact):
    return FieldTemplate.objects.get(document_type_fields__document_type=doc_type_contact, slug="notiz")


def task_draft(task_type, **details):
    """The body ``replayNewWorkItem`` sends for a task from the offline creation page."""
    return {
        "item_type": "task",
        "title": "Offline task",
        "priority": "normal",
        "due_date": "",
        "due_time": "",
        "remind_at": "",
        "recurrence": "none",
        "assigned_to": "",
        "document_type": str(task_type.pk) if task_type else "",
        **details,
    }


def untyped_task_draft(task, **details):
    """The body the task form sends to edit a task without a type."""
    return task_draft(None, expected_updated_at=task.updated_at.isoformat(), **details)


def contact_draft(doc_type, person, **details):
    """The body ``replayNewEvent`` sends for a contact from the offline person record."""
    return {
        "client": str(person.pk),
        "document_type": str(doc_type.pk),
        "occurred_at": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
        **details,
    }


def replay(client, name, payload, *, key=KEY, origin=None, **kwargs):
    headers = REPLAY_HEADERS | ({"HTTP_X_IDEMPOTENCY_KEY": key} if key else {})
    if origin:
        headers["HTTP_X_OFFLINE_FACILITY"] = str(origin.pk)
    return client.post(reverse(f"core:{name}", kwargs=kwargs or None), payload, **headers)


def replay_edit(client, event, **details):
    payload = {"expected_updated_at": event.updated_at.isoformat(), **details}
    return replay(client, "event_update", payload, key=None, pk=event.pk)


def assert_saved(response):
    assert response.status_code == 200, response.content
    assert response.headers.get(OFFLINE_REPLAY_RESULT_HEADER) == OFFLINE_REPLAY_RESULT_SAVED


def assert_refused(response, *names):
    assert response.headers.get(OFFLINE_REPLAY_RESULT_HEADER) is None, response.content
    assert response.status_code == 422
    errors = response.json()["errors"]
    assert {name: [item["code"] for item in items] for name, items in errors.items()} == {
        name: [CODE] for name in names
    }
    assert VALUE not in response.content.decode()


class TestTaskDraft:
    @pytest.mark.parametrize("remove", REMOVALS)
    def test_filled_value_of_a_removed_field_is_refused(self, client, staff_user, task_type, note, kept, remove):
        client.force_login(staff_user)
        remove(note)

        response = replay(client, "workitem_create", task_draft(task_type, note=VALUE, kept="stays"))

        assert_refused(response, "note")
        assert not WorkItem.objects.exists()

    def test_renamed_detail_is_reported_under_its_submitted_name(self, client, staff_user, facility, task_type):
        # The offline form sends the slugs "priority" and "recurrence" as "detail_<slug>".
        template = FieldTemplate.objects.create(facility=facility, name="priority", field_type="text")
        DocumentTypeField.objects.create(document_type=task_type, field_template=template)
        client.force_login(staff_user)
        deactivate(template)

        response = replay(client, "workitem_create", task_draft(task_type, detail_priority=VALUE))

        assert_refused(response, "detail_priority")
        assert not WorkItem.objects.exists()

    @pytest.mark.parametrize("remove", [deactivate, unassign, delete])
    def test_text_that_looks_like_an_unset_checkbox_is_refused(self, client, staff_user, task_type, note, kept, remove):
        """A device sends "false" for an unset checkbox. In a text field it is what the person typed."""
        client.force_login(staff_user)
        remove(note)

        response = replay(client, "workitem_create", task_draft(task_type, note="false", kept="stays"))

        assert_refused(response, "note")
        assert not WorkItem.objects.exists()

    @pytest.mark.parametrize("remove", REMOVALS)
    def test_field_named_next_is_no_return_address(self, client, staff_user, facility, task_type, kept, remove):
        # Created without the model's checks: the key may be reserved by now.
        FieldTemplate.objects.bulk_create([FieldTemplate(facility=facility, name="next", slug="next")])
        template = FieldTemplate.objects.get(slug="next")
        DocumentTypeField.objects.create(document_type=task_type, field_template=template, sort_order=2)
        client.force_login(staff_user)
        remove(template)

        assert_refused(replay(client, "workitem_create", task_draft(task_type, kept="stays", next=VALUE)), "next")
        assert not WorkItem.objects.exists()

    def test_type_that_returns_without_the_field_refuses_the_value(self, client, staff_user, task_type, note, kept):
        client.force_login(staff_user)
        draft = task_draft(task_type, note=VALUE, kept="stays")
        task_type.is_active = False
        task_type.save()
        assert replay(client, "workitem_create", draft).status_code == 422

        task_type.is_active = True
        task_type.save()
        unassign(note)

        assert_refused(replay(client, "workitem_create", draft), "note")
        assert not WorkItem.objects.exists()

    def test_sending_without_the_value_creates_exactly_one_task(self, client, staff_user, task_type, note, kept):
        client.force_login(staff_user)
        deactivate(note)
        assert_refused(replay(client, "workitem_create", task_draft(task_type, note=VALUE, kept="stays")), "note")

        corrected = task_draft(task_type, kept="stays")
        assert_saved(replay(client, "workitem_create", corrected))
        assert_saved(replay(client, "workitem_create", corrected))

        assert WorkItem.objects.get().data_json == {"kept": "stays"}

    def test_edit_sent_from_the_task_form_keeps_the_stored_value(self, client, staff_user, facility, task_type, note):
        task = WorkItem.objects.create(
            facility=facility, created_by=staff_user, title="Stored", document_type=task_type, data_json={"note": "old"}
        )
        client.force_login(staff_user)
        deactivate(note)
        draft = task_draft(task_type, note=VALUE, expected_updated_at=task.updated_at.isoformat())

        assert_refused(replay(client, "workitem_update", draft, key=None, pk=task.pk), "note")

        task.refresh_from_db()
        assert (task.title, task.data_json) == ("Stored", {"note": "old"})

    # A task can have no type while no task type is active. An answer of 500
    # would stop the whole queue on the device.
    def test_new_task_without_type_refuses_an_unknown_value(self, client, staff_user, facility):
        assert not DocumentType.objects.filter(facility=facility, entity_type="workitem", is_active=True).exists()
        client.force_login(staff_user)

        assert_refused(replay(client, "workitem_create", task_draft(None, note=VALUE), origin=facility), "note")

        assert not WorkItem.objects.exists()

    def test_edit_of_a_task_without_type_refuses_an_unknown_value(self, client, staff_user, facility):
        assert not DocumentType.objects.filter(facility=facility, entity_type="workitem", is_active=True).exists()
        task = WorkItem.objects.create(facility=facility, created_by=staff_user, title="Stored")
        client.force_login(staff_user)
        draft = untyped_task_draft(task, title="Edited", note=VALUE)

        assert_refused(replay(client, "workitem_update", draft, key=None, pk=task.pk), "note")

        task.refresh_from_db()
        assert (task.title, task.document_type, task.data_json) == ("Stored", None, {})


class TestContactDraft:
    @pytest.mark.parametrize("remove", REMOVALS)
    def test_new_contact_is_refused(self, client, staff_user, doc_type_contact, client_identified, notiz, remove):
        client.force_login(staff_user)
        remove(notiz)

        response = replay(
            client, "event_create", contact_draft(doc_type_contact, client_identified, dauer="15", notiz=VALUE)
        )

        assert_refused(response, "notiz")
        assert not Event.objects.exists()

    @pytest.mark.parametrize("remove", [deactivate, unassign, restrict])
    def test_changed_value_of_an_edit_is_refused(self, client, staff_user, sample_event, notiz, remove):
        client.force_login(staff_user)
        remove(notiz)
        before = Event.objects.values("data_json", "updated_at").get(pk=sample_event.pk)

        assert_refused(replay_edit(client, sample_event, dauer="20", notiz=VALUE), "notiz")

        assert Event.objects.values("data_json", "updated_at").get(pk=sample_event.pk) == before

    def test_restricted_field_gives_no_hint_at_the_stored_value(self, client, staff_user, sample_event, notiz):
        # A guess that matches the hidden value must get the same answer as any other.
        client.force_login(staff_user)
        restrict(notiz)

        hit = replay_edit(client, sample_event, dauer="15", notiz="Testnotiz")
        miss = replay_edit(client, sample_event, dauer="15", notiz="Another guess")

        assert_refused(hit, "notiz")
        assert (hit.status_code, hit.content) == (miss.status_code, miss.content)


def add_field(document_type, name, field_type, **kwargs):
    template = FieldTemplate.objects.create(facility=document_type.facility, name=name, field_type=field_type, **kwargs)
    DocumentTypeField.objects.create(document_type=document_type, field_template=template)
    return template


def options(*slugs, inactive=()):
    return [{"slug": slug, "label": slug.title(), "is_active": slug not in inactive} for slug in slugs]


class TestChangedField:
    """The key is still offered, but the field reads the submitted value differently."""

    @pytest.mark.parametrize(
        ("new_type", "submitted"),
        [
            # A checkbox turns any text into "yes".
            ("boolean", VALUE),
            # A single-line field keeps only the last of several selected values.
            ("text", ["first", "second"]),
            # A file field reads uploads only.
            ("file", VALUE),
        ],
    )
    def test_value_the_new_type_would_drop_is_refused(self, client, staff_user, task_type, kept, new_type, submitted):
        add_field(task_type, "detail", new_type)
        client.force_login(staff_user)

        response = replay(client, "workitem_create", task_draft(task_type, detail=submitted, kept="stays"))

        assert_refused(response, "detail")
        assert not WorkItem.objects.exists()

    def test_value_the_new_type_rejects_stays_an_input_error(self, client, staff_user, task_type):
        add_field(task_type, "detail", "number")
        client.force_login(staff_user)

        response = replay(client, "workitem_create", task_draft(task_type, detail=VALUE))

        assert response.status_code == 422
        assert not WorkItem.objects.exists()

    @pytest.mark.parametrize(
        ("field_type", "submitted", "stored"),
        [
            ("boolean", "true", True),
            ("boolean", "on", True),
            ("number", "15", 15),
            ("text", "15", "15"),
            ("multi_select", ["a", "b"], ["a", "b"]),
        ],
    )
    def test_value_the_field_reads_completely_is_stored(
        self, client, staff_user, task_type, field_type, submitted, stored
    ):
        add_field(task_type, "detail", field_type, options_json=options("a", "b"))
        client.force_login(staff_user)
        assert_saved(replay(client, "workitem_create", task_draft(task_type, detail=submitted)))
        assert WorkItem.objects.get().data_json == {"detail": stored}

    @pytest.mark.parametrize(
        ("field_type", "submitted"), [("select", "b"), ("multi_select", ["b"]), ("multi_select", ["a", "b"])]
    )
    def test_removed_option_is_refused_by_the_form(self, client, staff_user, task_type, field_type, submitted):
        add_field(task_type, "choice", field_type, options_json=options("a", "b", inactive=("b",)))
        client.force_login(staff_user)

        response = replay(client, "workitem_create", task_draft(task_type, choice=submitted))

        assert response.status_code == 422
        assert not WorkItem.objects.exists()

    def test_upload_for_a_removed_file_field_is_refused(self, client, staff_user, doc_type_contact, client_identified):
        # The device never queues files; another JSON caller must not lose one either.
        scan = add_field(doc_type_contact, "scan", "file")
        client.force_login(staff_user)
        deactivate(scan)

        response = replay(
            client,
            "event_create",
            contact_draft(doc_type_contact, client_identified, dauer="15", scan=SimpleUploadedFile("a.txt", b"x")),
        )

        assert_refused(response, "scan")
        assert not Event.objects.exists()


class TestTally:
    def test_removed_number_is_refused_and_stores_nothing(self, client, staff_user, facility):
        tally = DocumentType.objects.create(facility=facility, name="Tally", tally_enabled=True)
        amount = add_field(tally, "amount", "number", is_required=True)
        other = add_field(tally, "other", "number", is_required=True)
        client.force_login(staff_user)
        payload = {"document_type": str(tally.pk), "value-amount": "3", "value-other": "4"}

        deactivate(other)
        assert replay(client, "tally_increment", payload).status_code == 422
        deactivate(amount)
        assert replay(client, "tally_increment", payload).status_code == 422

        assert not Event.objects.exists()


CONTACT_FIELDS = {
    "amount": "number",
    "at": "time",
    "choice": "select",
    "choices": "multi_select",
    "day": "date",
    "flag": "boolean",
    "note": "textarea",
    "scan": "file",
    "site": "link",
}
# What the server stores for the local values in ``conflict_replay.json``.
LOCAL_CONTACT = {
    "amount": 15,
    "at": "11:45:00",
    "choice": "b",
    "choices": ["b", "a"],
    "day": "2026-12-02",
    "flag": False,
    "note": "Local note",
    "site": "https://example.org/local",
}
STALE = ("expected_updated_at", "2000-01-01T00:00:00+00:00")


def _resolved_conflict(kind):
    """The bodies ``tests/js/conflict-replay-payload.test.mjs`` records from the merge view."""
    # Read when a test runs, not at import time (Refs #1600).
    path = Path(__file__).parents[1] / "data" / "conflict_replay.json"
    return json.loads(path.read_text(encoding="utf-8"))[kind]


@pytest.fixture
def contact(client, facility, staff_user, client_identified, _encryption_key):
    """A contact with one field of every type; the file comes in through the upload."""
    state = _resolved_conflict("contact")["server_state"]
    doc_type = DocumentType.objects.create(facility=facility, name=state["document_type_name"])
    for name, field_type in CONTACT_FIELDS.items():
        add_field(doc_type, name, field_type, options_json=options("a", "b", "c") if "choice" in name else [])
    client.force_login(staff_user)
    upload = SimpleUploadedFile("scan.pdf", b"%PDF-1.4 synthetic", content_type="application/pdf")
    assert_saved(replay(client, "event_create", contact_draft(doc_type, client_identified, scan=upload)))
    event = Event.objects.get()
    event.data_json = {**state["data_json"], "scan": event.data_json["scan"]}
    event.save()
    Event.objects.filter(pk=event.pk).update(updated_at=state["updated_at"])
    event.refresh_from_db()
    return event


def send(client, name, inputs, pk):
    """Post the inputs in their order, as the device does."""
    url = reverse(f"core:{name}", kwargs={"pk": pk})
    body = urlencode([tuple(item) for item in inputs])
    return client.post(url, body, content_type="application/x-www-form-urlencoded", **REPLAY_HEADERS)


class TestResolvedConflict:
    """The merge view shows more than the edit form has inputs for.

    It lists the status of a task and the stored files of a contact. Scripts
    from before this check sent both back; a device can still run them.
    """

    @pytest.fixture
    def task(self, facility, staff_user, task_type, note):
        state = _resolved_conflict("task")["server_state"]
        assignee = User.objects.create_user(
            pk=state["assigned_to"], username="assignee", role=User.Role.STAFF, facility=facility
        )
        task = WorkItem.objects.create(
            facility=facility,
            created_by=staff_user,
            assigned_to=assignee,
            document_type=task_type,
            data_json={"note": "stored"},
            **{key: state[key] for key in state.keys() - {"assigned_to", "updated_at"}},
        )
        WorkItem.objects.filter(pk=task.pk).update(updated_at=state["updated_at"])
        task.refresh_from_db()
        return task

    def test_recorded_task_state_is_the_answer_of_the_server(self, client, staff_user, task):
        client.force_login(staff_user)
        stale = [*_resolved_conflict("task")["sent"]["local"][:-1], STALE]
        state = send(client, "workitem_update", stale, task.pk).json()["server_state"]
        assert state == _resolved_conflict("task")["server_state"]

    def test_recorded_contact_state_is_the_answer_of_the_server(self, client, staff_user, contact):
        client.force_login(staff_user)
        state = send(client, "event_update", [STALE], contact.pk).json()["server_state"]
        recorded = _resolved_conflict("contact")["server_state"]
        # The id of the upload differs in every run.
        state["data_json"]["scan"]["entries"][0]["id"] = recorded["data_json"]["scan"]["entries"][0]["id"]
        assert state == recorded

    @pytest.mark.parametrize("older_scripts", [False, True])
    @pytest.mark.parametrize("choice", ["server", "local", "mixed"])
    def test_task_is_saved(self, client, staff_user, task, choice, older_scripts):
        recorded = _resolved_conflict("task")
        inputs = dict(recorded["sent"][choice])
        client.force_login(staff_user)

        added = recorded["added_by_older_scripts"] if older_scripts else []
        assert_saved(send(client, "workitem_update", [*added, *recorded["sent"][choice]], task.pk))

        task.refresh_from_db()
        assert (task.title, task.item_type, task.priority) == (inputs["title"], inputs["item_type"], inputs["priority"])
        assert (task.status, task.data_json) == ("in_progress", {"note": "stored"})

    def test_status_of_an_edit_is_not_applied(self, client, staff_user, task):
        client.force_login(staff_user)
        inputs = [("status", "done"), *_resolved_conflict("task")["sent"]["local"]]

        assert_saved(send(client, "workitem_update", inputs, task.pk))

        task.refresh_from_db()
        assert (task.title, task.status, task.completed_at) == ("Local task", "in_progress", None)

    def test_status_of_the_task_is_no_input_for_a_field_with_that_key(self, client, staff_user, task):
        # The slug is not reserved. A device edit never carries details, so they all stay.
        add_field(task.document_type, "status", "text")
        stored = {"note": "stored", "status": "waiting for reply"}
        WorkItem.objects.filter(pk=task.pk).update(data_json=stored)
        client.force_login(staff_user)
        recorded = _resolved_conflict("task")

        inputs = [*recorded["added_by_older_scripts"], *recorded["sent"]["local"]]
        assert_saved(send(client, "workitem_update", inputs, task.pk))

        task.refresh_from_db()
        assert (task.title, task.data_json, task.status) == ("Local task", stored, "in_progress")

    @pytest.mark.parametrize("edit", [True, False])
    def test_filled_field_named_status_is_refused_once_it_is_removed(self, client, staff_user, task, edit):
        # Forms that carry the type send their fields; there the key is no status of the task.
        deactivate(add_field(task.document_type, "status", "text"))
        client.force_login(staff_user)
        draft = task_draft(task.document_type, status=VALUE, expected_updated_at=task.updated_at.isoformat())

        name, target = ("workitem_update", {"pk": task.pk}) if edit else ("workitem_create", {})
        assert_refused(replay(client, name, draft, key=None, **target), "status")

        assert WorkItem.objects.get().title == "Server task"

    @pytest.mark.parametrize("older_scripts", [False, True])
    @pytest.mark.parametrize("choice", ["server", "local", "mixed"])
    def test_contact_is_saved_with_its_file(self, client, staff_user, contact, choice, older_scripts):
        recorded = _resolved_conflict("contact")
        before = contact.data_json
        chosen = {"server": before.keys(), "local": {"scan"}, "mixed": set(recorded["mixed"])}[choice]
        expected = {key: before[key] if key in chosen else value for key, value in LOCAL_CONTACT.items()}
        client.force_login(staff_user)

        added = recorded["added_by_older_scripts"] if older_scripts else []
        assert_saved(send(client, "event_update", [*added, *recorded["sent"][choice]], contact.pk))

        contact.refresh_from_db()
        assert contact.data_json == expected | {"scan": before["scan"]}
        assert contact.attachments.filter(deleted_at__isnull=True).count() == 1

    @pytest.mark.parametrize("remove", [deactivate, unassign])
    def test_unchanged_file_of_a_removed_field_does_not_block(self, client, staff_user, contact, remove):
        remove(FieldTemplate.objects.get(slug="scan"))
        before = contact.data_json
        client.force_login(staff_user)
        recorded = _resolved_conflict("contact")

        inputs = [*recorded["added_by_older_scripts"], *recorded["sent"]["local"]]
        assert_saved(send(client, "event_update", inputs, contact.pk))

        contact.refresh_from_db()
        assert contact.data_json == LOCAL_CONTACT | {"scan": before["scan"]}

    def test_text_for_a_file_field_is_refused(self, client, staff_user, contact):
        client.force_login(staff_user)
        before = contact.data_json
        inputs = [("scan", VALUE), *_resolved_conflict("contact")["sent"]["local"]]

        assert_refused(send(client, "event_update", inputs, contact.pk), "scan")

        contact.refresh_from_db()
        assert contact.data_json == before

    def test_hidden_file_gives_no_hint(self, client, staff_user, contact):
        # Whether a file is stored must not show in the answer for a field the person cannot see.
        client.force_login(staff_user)
        restrict(FieldTemplate.objects.get(slug="scan"))
        inputs = [("scan", "[object Object]"), *_resolved_conflict("contact")["sent"]["local"]]
        stored = send(client, "event_update", inputs, contact.pk)

        Event.objects.filter(pk=contact.pk).update(data_json={"note": "no file"})
        missing = send(client, "event_update", inputs, contact.pk)

        assert_refused(stored, "scan")
        assert (stored.status_code, stored.content) == (missing.status_code, missing.content)


class _Submission(HTMLParser):
    """What a browser submits for the untouched edit form of a contact."""

    def __init__(self, html):
        super().__init__()
        self.pairs, self._inside, self._select, self._textarea = [], False, None, None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        name, value = attrs.get("name"), attrs.get("value")
        if tag == "form":
            self._inside = "data-offline-enctype-downgrade" in attrs
        elif not self._inside:
            return
        elif tag == "select":
            self._select = name
        elif tag == "option" and self._select and "selected" in attrs:
            self.pairs.append((self._select, value))
        elif tag == "textarea":
            self._textarea = (name, [])
        elif tag == "input" and name and attrs.get("type") == "checkbox":
            if "checked" in attrs:
                self.pairs.append((name, value or "on"))
        elif tag == "input" and name:
            self.pairs.append((name, value or ""))

    def handle_data(self, data):
        if self._textarea:
            self._textarea[1].append(data)

    def handle_endtag(self, tag):
        if tag == "form":
            self._inside = False
        elif tag == "select":
            self._select = None
        elif tag == "textarea" and self._textarea:
            name, parts = self._textarea
            text = "".join(parts).replace("\r\n", "\n").removeprefix("\n")
            self.pairs.append((name, text.replace("\n", "\r\n")))
            self._textarea = None


class TestUnchangedValue:
    """An edit sends every field of its form, also those left alone.

    A form can write a value differently from the way it is stored. While the
    record still holds it, nothing is lost and the removed field must not block.
    """

    @pytest.fixture
    def edit_after_removal(self, client, staff_user, doc_type_contact, client_identified, _encryption_key):
        def edit(field_type, stored, submitted, *, remove=deactivate, encrypted=False):
            choices = options("a", "b", "c") if "select" in field_type else []
            field = add_field(doc_type_contact, "detail", field_type, options_json=choices, is_encrypted=encrypted)
            event = Event.objects.create(
                facility=doc_type_contact.facility,
                client=client_identified,
                document_type=doc_type_contact,
                occurred_at=timezone.now(),
                data_json={"detail": stored},
                created_by=staff_user,
            )
            event.refresh_from_db()
            remove(field)
            client.force_login(staff_user)
            return event, replay_edit(client, event, detail=submitted)

        return edit

    @pytest.mark.parametrize(("remove", "encrypted"), [(deactivate, False), (unassign, True)])
    @pytest.mark.parametrize(
        ("field_type", "stored", "submitted"),
        [
            ("text", "Old note", "Old note"),
            ("text", "Old note", " Old note "),
            # Browsers send the line breaks of a text area as CRLF.
            ("textarea", "one\ntwo", "one\r\ntwo"),
            ("link", "https://example.org/", "https://example.org/"),
            ("number", 15, "15"),
            # The form stores "015" and "15.0" as 15; the device still holds what was typed.
            ("number", 15, "015"),
            ("number", 15, "15.0"),
            ("date", "2026-12-01", "2026-12-01"),
            ("time", "11:45:00", "11:45:00"),
            # The same holds for a time typed without seconds.
            ("time", "11:45:00", "11:45"),
            # The online form sends "on", the offline form and the merge view "true".
            ("boolean", True, "on"),
            ("boolean", True, "true"),
            ("select", "a", "a"),
            # A form sends the selection in the order of its options.
            ("multi_select", ["a", "c"], ["a", "c"]),
            ("multi_select", ["a", "c"], ["c", "a"]),
        ],
    )
    def test_is_accepted(self, edit_after_removal, field_type, stored, submitted, remove, encrypted):
        event, response = edit_after_removal(field_type, stored, submitted, remove=remove, encrypted=encrypted)

        assert_saved(response)
        before = event.data_json["detail"]
        event.refresh_from_db()
        assert event.data_json["detail"] == before

    @pytest.mark.parametrize(
        ("field_type", "stored", "submitted"),
        [
            ("text", "Old note", "Other note"),
            ("text", "10:30", "10:31"),
            # Only a time field stores a full minute with its seconds.
            ("text", "11:45:00", "11:45"),
            ("textarea", "11:45", "11:45:00"),
            # Nothing is stored here that the text could be compared with.
            ("text", None, "None"),
            ("textarea", "one\ntwo", "one two"),
            ("link", "https://example.org/", "https://example.org/other"),
            ("number", 15, "16"),
            ("number", 15, "fifteen"),
            # The same number once both are read as floating point.
            ("number", 9007199254740993, "9007199254740992"),
            ("date", "2026-12-01", "2026-12-02"),
            ("time", "11:45:00", "11:46"),
            ("time", "11:45:30", "11:45"),
            ("boolean", False, "on"),
            ("boolean", True, "no"),
            ("select", "a", "b"),
            ("multi_select", ["a", "c"], ["a"]),
            ("multi_select", ["a", "c"], ["a", "b", "c"]),
            ("multi_select", [], ["a"]),
        ],
    )
    def test_is_refused_once_it_differs(self, edit_after_removal, field_type, stored, submitted):
        event, response = edit_after_removal(field_type, stored, submitted)

        assert_refused(response, "detail")
        event.refresh_from_db()
        assert event.data_json == {"detail": stored}

    def test_renamed_detail_of_a_task_is_compared_too(self, client, staff_user, facility, task_type):
        # The slug "priority" is sent as "detail_priority".
        field = add_field(task_type, "priority", "multi_select", options_json=options("a", "b", "c"))
        task = WorkItem.objects.create(
            facility=facility,
            created_by=staff_user,
            title="Stored",
            document_type=task_type,
            data_json={"priority": ["c", "a"]},
        )
        client.force_login(staff_user)
        deactivate(field)
        draft = task_draft(task_type, title="Edited", expected_updated_at=task.updated_at.isoformat())

        changed = replay(client, "workitem_update", draft | {"detail_priority": ["a", "b"]}, key=None, pk=task.pk)
        assert_refused(changed, "detail_priority")
        assert_saved(replay(client, "workitem_update", draft | {"detail_priority": ["a", "c"]}, key=None, pk=task.pk))

        task.refresh_from_db()
        assert (task.title, task.data_json) == ("Edited", {"priority": ["c", "a"]})

    @pytest.mark.parametrize("remove", [deactivate, unassign])
    def test_untouched_online_form_is_accepted_after_every_field_is_gone(self, client, staff_user, contact, remove):
        # The service worker queues the form as rendered; "c" was ticked before "a".
        before = contact.data_json | {"choices": ["c", "a"]}
        Event.objects.filter(pk=contact.pk).update(data_json=before)
        client.force_login(staff_user)
        page = client.get(reverse("core:event_update", kwargs={"pk": contact.pk}))
        inputs = _Submission(page.content.decode()).pairs
        assert {name for name, _value in inputs} >= CONTACT_FIELDS.keys() - {"scan"} | {"expected_form_state"}
        assert [pair for pair in inputs if pair[0] in ("choices", "flag")] == [
            ("choices", "a"),
            ("choices", "c"),
            ("flag", "on"),
        ]
        for slug in CONTACT_FIELDS:
            remove(FieldTemplate.objects.get(slug=slug))

        assert_saved(send(client, "event_update", inputs, contact.pk))

        contact.refresh_from_db()
        assert contact.data_json == before

    def test_server_version_from_the_merge_view_is_accepted_after_every_field_is_gone(
        self, client, staff_user, contact
    ):
        before = contact.data_json
        client.force_login(staff_user)
        for slug in CONTACT_FIELDS:
            unassign(FieldTemplate.objects.get(slug=slug))
        recorded = _resolved_conflict("contact")

        inputs = [*recorded["added_by_older_scripts"], *recorded["sent"]["server"]]
        assert_saved(send(client, "event_update", inputs, contact.pk))

        contact.refresh_from_db()
        assert contact.data_json == before


class TestEmptiedValue:
    """The person emptied a stored value. The field is gone, so the value would stay."""

    EMPTIED = [("text", "old", ""), ("boolean", True, "false"), ("select", "a", "")]

    @pytest.fixture
    def contact_with(self, sample_event):
        def make(field_type, before):
            choices = options("a", "b") if field_type == "select" else []
            field = add_field(sample_event.document_type, "detail", field_type, options_json=choices)
            data = {"dauer": 15} | ({} if before is None else {"detail": before})
            Event.objects.filter(pk=sample_event.pk).update(data_json=data)
            return field, data

        return make

    @pytest.mark.parametrize("remove", [deactivate, unassign])
    @pytest.mark.parametrize(("field_type", "before", "sent"), EMPTIED)
    def test_is_refused(self, client, staff_user, sample_event, contact_with, field_type, before, sent, remove):
        field, data = contact_with(field_type, before)
        client.force_login(staff_user)
        remove(field)

        assert_refused(replay_edit(client, sample_event, dauer="20", detail=sent), "detail")

        sample_event.refresh_from_db()
        assert sample_event.data_json == data

    @pytest.mark.parametrize("remove", [deactivate, unassign])
    @pytest.mark.parametrize(("field_type", "_before", "sent"), EMPTIED)
    def test_field_without_a_value_does_not_block(
        self, client, staff_user, sample_event, contact_with, field_type, _before, sent, remove
    ):
        field, _data = contact_with(field_type, None)
        client.force_login(staff_user)
        remove(field)

        assert_saved(replay_edit(client, sample_event, dauer="20", detail=sent))

    @pytest.mark.parametrize("before", [None, "old"])
    def test_restricted_field_gives_no_hint_at_a_stored_value(
        self, client, staff_user, sample_event, contact_with, before
    ):
        """Control: refusing only a filled field would tell that it holds a value."""
        field, data = contact_with("text", before)
        client.force_login(staff_user)
        restrict(field)

        assert_saved(replay_edit(client, sample_event, dauer="20", detail=""))

        sample_event.refresh_from_db()
        assert {slug: safe_decrypt(value) for slug, value in sample_event.data_json.items()} == data | {"dauer": 20}


class TestAttachmentControls:
    """Removing a stored file is an input of the online form, but no text of a field."""

    @staticmethod
    def removal(contact):
        entry = str(contact.attachments.get().entry_id)
        # The ticked box, the list the script keeps for it and the empty file inputs.
        return [
            ("__remove_checkbox__scan", entry),
            ("scan__remove", entry),
            (f"scan__replace__{entry}", ""),
            ("scan", ""),
            *_resolved_conflict("contact")["sent"]["local"],
        ]

    def test_queued_removal_is_carried_out(self, client, staff_user, contact):
        client.force_login(staff_user)

        assert_saved(send(client, "event_update", self.removal(contact), contact.pk))

        contact.refresh_from_db()
        assert contact.data_json == LOCAL_CONTACT
        assert not contact.attachments.filter(deleted_at__isnull=True).exists()

    @pytest.mark.parametrize("remove", [deactivate, unassign])
    def test_queued_removal_is_refused_once_the_field_is_gone(self, client, staff_user, contact, remove):
        client.force_login(staff_user)
        before = contact.data_json
        remove(FieldTemplate.objects.get(slug="scan"))

        response = send(client, "event_update", self.removal(contact), contact.pk)

        assert_refused(response, "__remove_checkbox__scan", "scan__remove")
        contact.refresh_from_db()
        assert contact.data_json == before
        assert contact.attachments.filter(deleted_at__isnull=True).count() == 1


class TestFieldRemovedDuringTheRequest:
    """The decision is made under the configuration gate, not with the form read before it."""

    @pytest.fixture
    def remove_before_gate(self, monkeypatch):
        """Take the field away after the form was validated, right before the writer gets the gate."""

        def arrange(module, template):
            original = module.lock_dynamic_protection
            pending = [template]

            def lock(facility_id, **kwargs):
                if pending:
                    removed = pending.pop()
                    with configuration_write(facility_id):
                        deactivate(removed)
                return original(facility_id, **kwargs)

            monkeypatch.setattr(module, "lock_dynamic_protection", lock)

        return arrange

    def test_new_task(self, client, staff_user, task_type, note, kept, remove_before_gate):
        from core.services import dynamic_protection

        remove_before_gate(dynamic_protection, note)
        client.force_login(staff_user)
        assert_refused(replay(client, "workitem_create", task_draft(task_type, note=VALUE, kept="stays")), "note")
        assert not WorkItem.objects.exists()

    def test_edited_task(self, client, staff_user, facility, task_type, note, remove_before_gate):
        from core.services import dynamic_protection

        task = WorkItem.objects.create(
            facility=facility, created_by=staff_user, title="Stored", document_type=task_type, data_json={"note": "old"}
        )
        remove_before_gate(dynamic_protection, note)
        client.force_login(staff_user)
        draft = task_draft(task_type, note=VALUE, expected_updated_at=task.updated_at.isoformat())
        assert_refused(replay(client, "workitem_update", draft, key=None, pk=task.pk), "note")
        task.refresh_from_db()
        assert (task.title, task.data_json) == ("Stored", {"note": "old"})

    def test_new_contact(self, client, staff_user, doc_type_contact, client_identified, notiz, remove_before_gate):
        from core.services.events import crud

        remove_before_gate(crud, notiz)
        client.force_login(staff_user)
        draft = contact_draft(doc_type_contact, client_identified, dauer="15", notiz=VALUE)
        assert_refused(replay(client, "event_create", draft), "notiz")
        assert not Event.objects.exists()

    def test_edited_contact(self, client, staff_user, sample_event, notiz, remove_before_gate):
        from core.services.events import crud

        remove_before_gate(crud, notiz)
        client.force_login(staff_user)
        before = Event.objects.values("data_json", "updated_at").get(pk=sample_event.pk)
        assert_refused(replay_edit(client, sample_event, dauer="20", notiz=VALUE), "notiz")
        assert Event.objects.values("data_json", "updated_at").get(pk=sample_event.pk) == before


class TestAcceptedReplays:
    """Cases the refusal must not catch; they hold before and after the change."""

    def test_unchanged_fields_are_stored(self, client, staff_user, task_type, note, kept):
        client.force_login(staff_user)
        assert_saved(replay(client, "workitem_create", task_draft(task_type, note=VALUE, kept="stays")))
        assert WorkItem.objects.get().data_json == {"note": VALUE, "kept": "stays"}

    @pytest.mark.parametrize("remove", REMOVALS)
    @pytest.mark.parametrize("empty", ["", "  "])
    def test_empty_optional_field_does_not_block(self, client, staff_user, task_type, note, kept, remove, empty):
        client.force_login(staff_user)
        remove(note)
        assert_saved(replay(client, "workitem_create", task_draft(task_type, note=empty, kept="stays")))
        assert WorkItem.objects.get().data_json == {"kept": "stays"}

    def test_unset_checkbox_does_not_block(self, client, staff_user, facility, task_type):
        template = FieldTemplate.objects.create(facility=facility, name="flag", field_type="boolean")
        DocumentTypeField.objects.create(document_type=task_type, field_template=template)
        client.force_login(staff_user)
        deactivate(template)
        assert_saved(replay(client, "workitem_create", task_draft(task_type, flag="false")))

    @pytest.mark.parametrize("remove", [deactivate, unassign])
    def test_unchanged_stored_value_of_an_edit_stays(self, client, staff_user, sample_event, notiz, remove):
        # An offline edit sends every field of the form, also those left alone.
        client.force_login(staff_user)
        remove(notiz)
        assert_saved(replay_edit(client, sample_event, dauer="20", notiz="Testnotiz"))
        sample_event.refresh_from_db()
        assert sample_event.data_json == {"dauer": 20, "notiz": "Testnotiz"}

    def test_version_conflict_is_reported_before_the_fields(self, client, staff_user, sample_event, notiz):
        # The merge view needs the current server state; the fields are checked on the next attempt.
        client.force_login(staff_user)
        unassign(notiz)
        stale = {"expected_updated_at": "2000-01-01T00:00:00+00:00", "dauer": "20", "notiz": VALUE}
        response = replay(client, "event_update", stale, key=None, pk=sample_event.pk)
        assert response.status_code == 409
        assert response.json()["error"] == "conflict"

    @pytest.mark.parametrize("cached", [True, False])
    def test_repeat_of_a_stored_entry_is_confirmed_after_the_removal(self, client, staff_user, task_type, note, cached):
        client.force_login(staff_user)
        draft = task_draft(task_type, note=VALUE)
        assert_saved(replay(client, "workitem_create", draft))
        deactivate(note)
        if not cached:
            cache.clear()
        assert_saved(replay(client, "workitem_create", draft))
        assert WorkItem.objects.get().data_json == {"note": VALUE}

    def test_lost_role_is_reported_before_the_fields(self, client, assistant_user, task_type, note):
        client.force_login(assistant_user)
        deactivate(note)
        assert replay(client, "workitem_create", task_draft(task_type, note=VALUE)).status_code == 403
        assert not WorkItem.objects.exists()

    def test_controls_of_the_online_forms_are_no_fields(self, client, staff_user, task_type, client_identified):
        # The service worker queues the online form as rendered, including its helper inputs.
        client.force_login(staff_user)
        controls = {
            "csrfmiddlewaretoken": "token",
            "confirm_data_loss": "1",
            "expected_form_state": "state",
            "idempotency_key": "key",
            "client": str(client_identified.pk),
        }
        assert_saved(replay(client, "workitem_create", task_draft(task_type, **controls)))

    def test_controls_of_the_online_contact_form_are_no_fields(
        self, client, staff_user, doc_type_contact, client_identified, settings_obj
    ):
        # Without its module the billable mark has no place (Refs #3386).
        settings_obj.feature_time_budget = True
        settings_obj.save()
        client.force_login(staff_user)
        controls = {
            "csrfmiddlewaretoken": "token",
            "_autosave_token": "token",
            "_is_billable": "true",
            "_save_and_new": "1",
            "case": "",
            "occurred_at_fold": "",
        }
        assert_saved(replay(client, "event_create", contact_draft(doc_type_contact, client_identified, **controls)))


def test_the_value_stays_out_of_the_log(client, staff_user, task_type, note, caplog):
    client.force_login(staff_user)
    deactivate(note)
    with caplog.at_level(logging.DEBUG):
        response = replay(client, "workitem_create", task_draft(task_type, note=VALUE))
    assert_refused(response, "note")
    assert VALUE not in caplog.text
    assert VALUE not in json.dumps([record.__dict__ for record in caplog.records], default=str)


class _FormInputs(HTMLParser):
    """Names and preset values of the inputs in the capture form of a page."""

    def __init__(self, html):
        super().__init__()
        self.inputs, self._inside = {}, False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self._inside = "data-quick-template-form" in attrs or "data-offline-enctype-downgrade" in attrs
        elif tag == "button" and attrs.get("type", "submit") != "submit":
            return  # never part of a submission
        elif self._inside and tag in ("input", "select", "textarea", "button") and attrs.get("name"):
            self.inputs[attrs["name"]] = attrs.get("value") or ""

    def handle_endtag(self, tag):
        if tag == "form":
            self._inside = False


class TestRenderedForms:
    """Every input a form renders is a field or a known control.

    The service worker queues these forms as rendered. An input the server does
    not know would be refused as a removed field, so a new one must be added to
    the known controls.
    """

    def replay_rendered(self, client, name, draft, **kwargs):
        page = client.get(reverse(f"core:{name}", kwargs=kwargs or None))
        assert page.status_code == 200
        form = page.context.get("form") or page.context["data_form"]
        fields = {*form.fields, *getattr(page.context.get("meta_form"), "fields", {})}
        inputs = _FormInputs(page.content.decode()).inputs
        assert "csrfmiddlewaretoken" in inputs
        # Presets stay; an empty control is filled, because empty ones are never checked.
        controls = {key: value or "filled" for key, value in inputs.items() if key not in fields}
        return replay(client, name, controls | draft, **kwargs), controls

    def test_new_task(self, client, staff_user, task_type, note):
        client.force_login(staff_user)
        response, _controls = self.replay_rendered(client, "workitem_create", task_draft(task_type, note=VALUE))
        assert_saved(response)

    def test_edited_task(self, client, staff_user, facility, task_type, note):
        task = WorkItem.objects.create(
            facility=facility, created_by=staff_user, title="Stored", document_type=task_type
        )
        client.force_login(staff_user)
        response, controls = self.replay_rendered(
            client, "workitem_update", task_draft(task_type, note=VALUE), pk=task.pk
        )
        assert_saved(response)
        assert {"expected_updated_at", "expected_form_state"} <= controls.keys()

    def test_new_contact(self, client, staff_user, doc_type_contact, client_identified):
        client.force_login(staff_user)
        response, controls = self.replay_rendered(
            client, "event_create", contact_draft(doc_type_contact, client_identified, dauer="15")
        )
        assert_saved(response)
        assert "_save_and_new" in controls

    def test_edited_contact(self, client, staff_user, sample_event):
        client.force_login(staff_user)
        response, controls = self.replay_rendered(client, "event_update", {"dauer": "20"}, pk=sample_event.pk)
        assert_saved(response)
        assert {"expected_updated_at", "expected_form_state", "idempotency_key"} <= controls.keys()
