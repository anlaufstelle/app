"""An edit form saved after a field became available again (Refs #3374).

A field can be missing from a form because it was restricted, deactivated or not
assigned when the page was opened. If it is available again before the form is
saved, the request does not contain it. The server must not read that as an
emptied field: the stored value stays. A field the form did offer is still
emptied when the person empties it, also a checkbox or a selection, which a
browser leaves out of the request.

The online tests submit the page the server rendered, as a browser would, so
they do not depend on how the form states which fields it offered.
"""

import json
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from django.utils.module_loading import import_string

from core.models import (
    AuditLog,
    Case,
    Client,
    DocumentType,
    DocumentTypeField,
    Episode,
    Event,
    FieldCondition,
    FieldTemplate,
    User,
    WorkItem,
)
from core.services.attachments import build_attachment_context
from core.services.case import update_workitem
from core.services.file_vault import safe_decrypt, store_encrypted_file
from core.services.knowledge import save_article
from core.services.knowledge_schema import assign_knowledge_core_fields
from core.views._offline_replay import OFFLINE_REPLAY_RESULT_HEADER, OFFLINE_REPLAY_RESULT_SAVED

pytestmark = pytest.mark.django_db

REPLAY_HEADERS = {"HTTP_X_OFFLINE_REPLAY": "2", "HTTP_ACCEPT": "application/json"}
#: Input of every edit form: one entry per field the form offered, and an empty one so that
#: a form without any field is told apart from an older client.
OFFERED = "_offered_fields"
STORED = "Synthetic value 4711"
NORMAL, HIGH = DocumentType.Sensitivity.NORMAL, DocumentType.Sensitivity.HIGH
OPTIONS = [{"slug": slug, "label": slug.upper(), "is_active": True} for slug in ("a", "b")]

#: One field of every type a form can offer: stored value and options.
FIELDS = {
    "text": (STORED, []),
    "textarea": ("one\ntwo", []),
    "number": (15, []),
    "date": ("2026-12-01", []),
    "time": ("11:45:00", []),
    "link": ("https://example.org/", []),
    "select": ("a", OPTIONS),
    "boolean": (True, []),
    "multi_select": (["a", "b"], OPTIONS),
}


class _Forms(HTMLParser):
    """The pairs a browser submits for each untouched form of a page."""

    def __init__(self, html):
        super().__init__()
        self.forms, self._select, self._textarea = [], None, None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        name, value = attrs.get("name"), attrs.get("value")
        if tag == "form":
            self.forms.append([])
        elif not self.forms or "disabled" in attrs:
            return
        elif tag == "select":
            self._select = (name, "multiple" in attrs, [], [])
        elif tag == "option" and self._select:
            self._select[2 if "selected" in attrs else 3].append(value)
        elif tag == "textarea":
            self._textarea = (name, [])
        elif tag == "input" and name and attrs.get("type") == "checkbox":
            if "checked" in attrs:
                self.forms[-1].append((name, value or "on"))
        elif tag == "input" and name and attrs.get("type") != "file":
            self.forms[-1].append((name, value or ""))

    def handle_data(self, data):
        if self._textarea:
            self._textarea[1].append(data)

    def handle_endtag(self, tag):
        if tag == "select" and self._select:
            name, multiple, selected, others = self._select
            # A single selection without a choice submits its first option.
            values = selected or ([] if multiple else others[:1])
            self.forms[-1] += [(name, value) for value in values if name]
            self._select = None
        elif tag == "textarea" and self._textarea:
            name, parts = self._textarea
            self.forms[-1].append((name, "".join(parts).removeprefix("\n")))
            self._textarea = None


def restrict(template):
    template.sensitivity = HIGH
    template.save()


def lift(template):
    template.sensitivity = ""
    template.save()


def deactivate(template):
    template.is_active = False
    template.save()


def reactivate(template):
    template.is_active = True
    template.save()


def unassign(template):
    DocumentTypeField.objects.filter(field_template=template).delete()


def assign(template):
    document_type = DocumentType.objects.get(facility=template.facility, name="Synthetic type")
    DocumentTypeField.objects.create(document_type=document_type, field_template=template, sort_order=9)


CAUSES = {
    "protection": (restrict, lift),
    "activation": (deactivate, reactivate),
    "assignment": (unassign, assign),
}


@pytest.fixture
def make_type(facility):
    """A type with the always offered field ``kept`` and the given fields."""

    def make(entity_type, *field_types, **field_options):
        document_type = DocumentType.objects.create(
            facility=facility, entity_type=entity_type, name="Synthetic type", sensitivity=NORMAL
        )
        if entity_type == "knowledge":
            assign_knowledge_core_fields(document_type)
        templates = []
        for index, field_type in enumerate(("kept", *field_types)):
            template = FieldTemplate.objects.create(
                facility=facility,
                name=field_type.replace("_", "-"),
                field_type="text" if field_type == "kept" else field_type,
                options_json=FIELDS.get(field_type, ("", []))[1],
                **({} if field_type == "kept" else field_options),
            )
            DocumentTypeField.objects.create(document_type=document_type, field_template=template, sort_order=index)
            templates.append(template)
        return document_type, templates[1:]

    return make


@pytest.fixture
def make_record(facility, lead_user, staff_user, client_identified, case_open):
    """A stored record of the kind and the address of its edit form."""

    def make(document_type, data):
        kind, common = document_type.entity_type, {"document_type": document_type, "data_json": data}
        if kind == "event":
            record = Event.objects.create(
                facility=facility,
                client=client_identified,
                occurred_at=timezone.now(),
                created_by=staff_user,
                **common,
            )
        elif kind == "client":
            record = Client.objects.create(
                facility=facility, pseudonym="Synthetic-01", contact_stage="identified", created_by=staff_user, **common
            )
        elif kind == "case":
            record = Case.objects.create(
                facility=facility, client=client_identified, title="Case", created_by=staff_user, **common
            )
        elif kind == "episode":
            record = Episode.objects.create(
                case=case_open, title="Episode", started_at=timezone.localdate(), created_by=staff_user, **common
            )
            return record, reverse("core:episode_update", args=[case_open.pk, record.pk])
        elif kind == "workitem":
            record = WorkItem.objects.create(facility=facility, title="Task", created_by=staff_user, **common)
        else:
            values = {"artikel-titel": "Article", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Text"}
            record = save_article(facility, lead_user, values | data, document_type=document_type)
            return record, reverse("core:knowledge_edit", args=[record.pk])
        return record, reverse(f"core:{kind}_update", args=[record.pk])

    return make


def open_form(client, url, name="kept"):
    """The form of the page that has the given field."""
    page = client.get(url)
    assert page.status_code == 200
    forms = [pairs for pairs in _Forms(page.content.decode()).forms if name in dict(pairs)]
    assert len(forms) == 1
    return forms[0]


def change(pairs, name, value):
    return [(key, value if key == name else old) for key, old in pairs]


def submit(client, url, pairs, **headers):
    if "/knowledge/" in url:
        pairs = [*pairs, ("action", "draft")]
    return client.post(url, urlencode(pairs), content_type="application/x-www-form-urlencoded", **headers)


def stored(record):
    if hasattr(record, "latest_revision"):
        record = type(record).objects.get(pk=record.pk).latest_revision
    else:
        record.refresh_from_db()
    return {slug: safe_decrypt(value) for slug, value in record.data_json.items()}


KINDS = ["event", "workitem", "episode", "client", "case"]
#: The service that takes the locks; until then the view works with its own reading.
SERVICES = {
    "event": "core.views.events.update_event_with_attachments",
    "workitem": "core.views.workitem_actions.update_workitem",
    "episode": "core.views.case_episodes.update_episode",
    "client": "core.views.clients.update_client",
    "case": "core.views.cases.update_case",
}


def without_list(pairs):
    """The form as a page or a queue entry from before the update sends it."""
    return [pair for pair in pairs if pair[0] != OFFERED]


class TestFormOpenedWithoutTheField:
    @pytest.mark.parametrize("cause", CAUSES)
    @pytest.mark.parametrize("field_type", FIELDS)
    def test_contact_keeps_the_value(self, client, staff_user, make_type, make_record, field_type, cause):
        hide, show = CAUSES[cause]
        document_type, [template] = make_type("event", field_type)
        value = FIELDS[field_type][0]
        event, url = make_record(document_type, {"kept": "old", template.slug: value})
        client.force_login(staff_user)
        hide(template)
        form = open_form(client, url)
        assert template.slug not in dict(form)
        show(template)

        assert submit(client, url, change(form, "kept", "new")).status_code == 302

        assert stored(event) == {"kept": "new", template.slug: value}

    @pytest.mark.parametrize("cause", CAUSES)
    @pytest.mark.parametrize("kind", KINDS[1:])
    def test_other_records_keep_the_value(self, client, staff_user, make_type, make_record, kind, cause):
        hide, show = CAUSES[cause]
        document_type, templates = make_type(kind, "text", "boolean", "multi_select")
        values = {template.slug: FIELDS[template.field_type][0] for template in templates}
        record, url = make_record(document_type, {"kept": "old", **values})
        client.force_login(staff_user)
        for template in templates:
            hide(template)
        form = open_form(client, url)
        for template in templates:
            show(template)

        assert submit(client, url, change(form, "kept", "new")).status_code == 302

        assert stored(record) == {"kept": "new", **values}

    def test_article_keeps_the_value(self, client, lead_user, make_type, make_record):
        document_type, templates = make_type("knowledge", "text", "boolean", "multi_select")
        values = {template.slug: FIELDS[template.field_type][0] for template in templates}
        article, url = make_record(document_type, {"kept": "old", **values})
        client.force_login(lead_user)
        for template in templates:
            deactivate(template)
        form = open_form(client, url)
        for template in templates:
            reactivate(template)

        assert submit(client, url, change(form, "kept", "new")).status_code == 303

        data = stored(article)
        assert {slug: data.get(slug) for slug in ("kept", *values)} == {"kept": "new", **values}

    def test_article_shown_again_after_an_error_does_not_empty_it(self, client, lead_user, make_type, make_record):
        document_type, [number, template] = make_type("knowledge", "number", "text")
        article, url = make_record(document_type, {"kept": "old", "number": 15, "text": STORED})
        client.force_login(lead_user)
        deactivate(template)
        form = open_form(client, url)
        reactivate(template)
        refused = submit(client, url, change(form, "number", "not a number"))
        assert refused.status_code == 400
        [shown] = [pairs for pairs in _Forms(refused.content.decode()).forms if "kept" in dict(pairs)]

        assert submit(client, url, change(shown, "number", "16")).status_code == 303

        data = stored(article)
        assert (data["number"], data["text"]) == (16, STORED)

    def test_article_field_returning_while_the_request_is_processed_keeps_the_value(
        self, client, lead_user, make_type, make_record, monkeypatch
    ):
        document_type, [template] = make_type("knowledge", "text")
        article, url = make_record(document_type, {"kept": "old", "text": STORED})
        client.force_login(lead_user)
        deactivate(template)
        form = open_form(client, url)

        def save_later(*args, **kwargs):
            reactivate(template)
            return save_article(*args, **kwargs)

        monkeypatch.setattr("core.views.knowledge.save_article", save_later)

        assert submit(client, url, change(form, "kept", "new")).status_code == 303

        assert stored(article)["text"] == STORED

    @pytest.mark.parametrize("kind", KINDS)
    def test_higher_role_since_opening_keeps_the_value(self, client, staff_user, make_type, make_record, kind):
        document_type, [template] = make_type(kind, "text")
        restrict(template)
        record, url = make_record(document_type, {"kept": "old", "text": STORED})
        client.force_login(staff_user)
        form = open_form(client, url)
        staff_user.role = User.Role.LEAD
        staff_user.save()
        client.force_login(staff_user)

        assert submit(client, url, change(form, "kept", "new")).status_code == 302

        assert stored(record) == {"kept": "new", "text": STORED}

    @pytest.mark.parametrize("kind", KINDS)
    def test_required_field_does_not_block_saving(self, client, staff_user, make_type, make_record, kind):
        document_type, [template] = make_type(kind, "text", is_required=True)
        record, url = make_record(document_type, {"kept": "old", "text": STORED})
        client.force_login(staff_user)
        restrict(template)
        form = open_form(client, url)
        lift(template)

        assert submit(client, url, change(form, "kept", "new")).status_code == 302

        assert stored(record) == {"kept": "new", "text": STORED}

    @pytest.mark.parametrize("kind", KINDS)
    def test_form_shown_again_after_an_error_does_not_empty_it(self, client, staff_user, make_type, make_record, kind):
        """The refused form must not show the field empty and send that with the correction."""
        document_type, [number, template] = make_type(kind, "number", "text")
        record, url = make_record(document_type, {"kept": "old", "number": 15, "text": STORED})
        client.force_login(staff_user)
        restrict(template)
        form = open_form(client, url)
        lift(template)
        refused = submit(client, url, change(form, "number", "not a number"))
        assert refused.status_code == 200
        [shown] = [pairs for pairs in _Forms(refused.content.decode()).forms if "kept" in dict(pairs)]

        assert submit(client, url, change(shown, "number", "16")).status_code == 302

        assert stored(record) == {"kept": "old", "number": 16, "text": STORED}

    @pytest.mark.parametrize("kind", KINDS[1:])
    def test_error_in_a_main_field_does_not_empty_it(self, client, staff_user, make_type, make_record, kind):
        document_type, [template] = make_type(kind, "text")
        record, url = make_record(document_type, {"kept": "old", "text": STORED})
        client.force_login(staff_user)
        restrict(template)
        form = open_form(client, url)
        lift(template)
        name = "pseudonym" if kind == "client" else "title"
        refused = submit(client, url, change(form, name, ""))
        assert refused.status_code == 200
        [shown] = [pairs for pairs in _Forms(refused.content.decode()).forms if "kept" in dict(pairs)]

        assert submit(client, url, change(shown, name, "Synthetic-02")).status_code == 302

        assert stored(record) == {"kept": "old", "text": STORED}

    @pytest.mark.parametrize("cause", CAUSES)
    @pytest.mark.parametrize("kind", KINDS)
    def test_field_returning_while_the_request_is_processed_keeps_the_value(
        self, client, staff_user, make_type, make_record, monkeypatch, kind, cause
    ):
        """The view reads the fields before the service locks the configuration."""
        hide, show = CAUSES[cause]
        document_type, [template] = make_type(kind, "text")
        record, url = make_record(document_type, {"kept": "old", "text": STORED})
        client.force_login(staff_user)
        hide(template)
        form = open_form(client, url)
        service = import_string(SERVICES[kind])

        def save_later(*args, **kwargs):
            show(template)
            return service(*args, **kwargs)

        monkeypatch.setattr(SERVICES[kind], save_later)

        assert submit(client, url, change(form, "kept", "new")).status_code == 302

        assert stored(record) == {"kept": "new", "text": STORED}

    @pytest.mark.parametrize("kind", KINDS)
    def test_new_field_without_a_value_is_not_stored_as_empty(self, client, staff_user, make_type, make_record, kind):
        document_type, templates = make_type(kind, "text", "boolean", "multi_select")
        record, url = make_record(document_type, {"kept": "old"})
        client.force_login(staff_user)
        for template in templates:
            unassign(template)
        form = open_form(client, url)
        for template in templates:
            assign(template)

        assert submit(client, url, change(form, "kept", "new")).status_code == 302

        assert stored(record) == {"kept": "new"}

    @pytest.mark.parametrize("kind", KINDS)
    def test_new_required_field_without_a_value_is_asked_for(self, client, staff_user, make_type, make_record, kind):
        document_type, [template] = make_type(kind, "text", is_required=True)
        record, url = make_record(document_type, {"kept": "old"})
        client.force_login(staff_user)
        unassign(template)
        form = open_form(client, url)
        assign(template)

        refused = submit(client, url, change(form, "kept", "new"))

        assert refused.status_code == 200
        [shown] = [pairs for pairs in _Forms(refused.content.decode()).forms if "kept" in dict(pairs)]
        assert ("text", "") in shown
        assert submit(client, url, change(shown, "text", "entered")).status_code == 302
        assert stored(record) == {"kept": "new", "text": "entered"}

    def test_untouched_field_is_not_logged_as_changed(self, client, staff_user, make_type, make_record):
        document_type, [template] = make_type("event", "text")
        event, url = make_record(document_type, {"kept": "old", "text": STORED})
        client.force_login(staff_user)
        restrict(template)
        form = open_form(client, url)
        lift(template)

        submit(client, url, change(form, "kept", "new"))

        entry = AuditLog.objects.get(action=AuditLog.Action.EVENT_UPDATE, target_id=str(event.pk))
        assert entry.detail["changed_fields"] == ["kept"]


class TestConflictView:
    """What the comparison after a conflict says about a field the own form does not have."""

    OWNERS = ["event", "client", "case"]

    @pytest.fixture
    def conflict(self, client, staff_user, make_type, make_record):
        """Open a form without the field, let another person save, and send the form."""

        def make(kind, field_type="text", show=lift, **changes):
            document_type, [template, both] = make_type(kind, field_type, "number")
            value = FIELDS[field_type][0]
            record, url = make_record(document_type, {"kept": "old", "number": 15, template.slug: value})
            client.force_login(staff_user)
            restrict(template)
            form = open_form(client, url)
            show(template)
            record.refresh_from_db()
            record.data_json["kept"] = "server"
            record.save()
            for name, new in changes.items():
                form = change(form, name, new)
            return record, url, value, submit(client, url, form)

        return make

    @staticmethod
    def rows(response):
        assert response.status_code == 200
        assert response.context["has_edit_conflict"]
        return {row["label"]: row["differs"] for row in response.context["edit_conflict_rows"]}

    @staticmethod
    def shown(response):
        [pairs] = [pairs for pairs in _Forms(response.content.decode()).forms if "expected_updated_at" in dict(pairs)]
        return pairs

    @classmethod
    def agree(cls, client, url, asked, *names):
        """Send the form again and agree to lose exactly the given fields, which the page asked about."""
        assert "has_edit_conflict" not in asked.context
        return submit(client, url, [*cls.shown(asked), *(("_discarded_fields", name) for name in names)])

    @pytest.mark.parametrize("field_type", ["text", "boolean", "multi_select"])
    @pytest.mark.parametrize("kind", OWNERS)
    def test_field_that_keeps_its_value_does_not_differ(self, client, conflict, kind, field_type):
        record, url, value, refused = conflict(kind, field_type, number="16")

        rows = self.rows(refused)
        # What the person filled in differently stays marked: a change of their own and one of the other person.
        assert (rows[field_type.replace("_", "-")], rows["number"], rows["kept"]) == (False, True, True)

        assert submit(client, url, self.shown(refused)).status_code == 302
        assert stored(record) == {"kept": "old", "number": 16, field_type.replace("_", "-"): value}

    @pytest.mark.parametrize(
        ("language", "value", "shown"),
        [("de", True, "Ja"), ("de", False, "Nein"), ("en", True, "Yes"), ("en", False, "No")],
    )
    @pytest.mark.parametrize("kind", OWNERS)
    def test_checkbox_reads_as_on_the_page_of_the_record(
        self, client, staff_user, make_type, make_record, kind, language, value, shown
    ):
        document_type, _templates = make_type(kind, "boolean")
        record, url = make_record(document_type, {"kept": "old", "boolean": not value})
        staff_user.preferred_language = language
        staff_user.save()
        client.force_login(staff_user)
        client.cookies["django_language"] = language
        form = open_form(client, url)
        record.data_json = {"kept": "old", "boolean": value}
        record.save()

        refused = submit(client, url, change(form, "kept", "own"))

        [row] = [row for row in refused.context["edit_conflict_rows"] if row["label"] == "boolean"]
        assert (row["value"], row["differs"]) == (shown, True)
        section = refused.content.decode().split('data-testid="edit-current-state"')[1].split("</section>")[0]
        assert f">{shown}</dd>" in section
        detail = client.get(reverse(f"core:{kind}_detail", args=[record.pk])).content.decode()
        assert re.search(rf"boolean\s*</dt>\s*<dd[^>]*>\s*{shown}\s*</dd>", detail)

    @pytest.mark.parametrize("kind", OWNERS)
    def test_field_still_hidden_from_the_role_is_not_shown(self, conflict, kind):
        _record, _url, value, refused = conflict(kind, show=lambda template: None)

        assert "text" not in self.rows(refused)
        assert value not in refused.content.decode()

    @pytest.mark.parametrize("kind", OWNERS[1:])
    def test_field_lost_with_a_change_of_the_type_differs(self, client, facility, conflict, kind):
        other = DocumentType.objects.create(facility=facility, entity_type=kind, name="Other type", sensitivity=NORMAL)

        record, url, _value, asked = conflict(kind, document_type=str(other.pk))
        # The other type has none of the filled fields, so the page asks before the versions are compared (Refs #3386).
        refused = self.agree(client, url, asked, "kept", "number")

        rows = self.rows(refused)
        assert (rows["text"], rows["number"], rows["kept"]) == (True, True, True)
        assert submit(client, url, self.shown(refused)).status_code == 302
        assert stored(record) == {}


class TestConflictViewWithFiles:
    """The comparison marks a file field if saving again changes the stored files, and only then."""

    OWNERS = ["client", "case"]

    @pytest.fixture
    def shared(self, client, staff_user, facility, make_type, make_record, settings, tmp_path):
        """A record with a file, and a second type that has the file field as well."""
        settings.MEDIA_ROOT = str(tmp_path)

        def make(kind):
            document_type, [template] = make_type(kind, "file")
            other = DocumentType.objects.create(
                facility=facility, entity_type=kind, name="Other type", sensitivity=NORMAL
            )
            DocumentTypeField.objects.create(document_type=other, field_template=template)
            record, url = make_record(document_type, {"kept": "old"})
            self.attach(record, template, staff_user, "first.pdf")
            client.force_login(staff_user)
            return record, url, template, other

        return make

    @staticmethod
    def attach(record, template, user, *names):
        uploads = [SimpleUploadedFile(name, b"%PDF-1.4\n", content_type="application/pdf") for name in names]
        attachments = [store_encrypted_file(record.facility, upload, template, record, user) for upload in uploads]
        entries = [{"id": str(attachment.pk), "sort": n} for n, attachment in enumerate(attachments)]
        record.data_json = record.data_json | {template.slug: {"__files__": True, "entries": entries}}
        record.save()

    @staticmethod
    def save_as_other_person(record):
        """A case without any change is saved without a conflict, so change its main field."""
        setattr(record, "pseudonym" if isinstance(record, Client) else "title", "Synthetic-02")
        record.save()

    @staticmethod
    def names(record):
        """File names that the record still shows."""
        record = type(record).objects.get(pk=record.pk)
        return [entry["filename"] for entries in build_attachment_context(record).values() for entry in entries]

    def row(self, response, label="file"):
        assert response.context["has_edit_conflict"]
        [row] = [row for row in response.context["edit_conflict_rows"] if row["label"] == label]
        return row

    @pytest.mark.parametrize("changed_by", ["own", "server"])
    @pytest.mark.parametrize("kind", OWNERS)
    def test_shared_field_differs_if_saving_changes_the_type(self, client, shared, kind, changed_by):
        record, url, _template, other = shared(kind)
        form = open_form(client, url)
        if changed_by == "own":
            form = change(form, "document_type", str(other.pk))
        else:
            record.document_type = other
        self.save_as_other_person(record)

        refused = submit(client, url, form)
        if changed_by == "own":
            # The other type has no field "kept", so the page asks before the versions are compared (Refs #3386).
            refused = TestConflictView.agree(client, url, refused, "kept")

        row = self.row(refused)
        assert (row["differs"], "first.pdf" in row["value"]) == (True, True)
        assert self.names(record) == ["first.pdf"]
        assert submit(client, url, TestConflictView.shown(refused)).status_code == 302
        assert self.names(record) == []
        assert "file" not in stored(record)
        assert not record.attachments.filter(deleted_at=None).exists()

    @pytest.mark.parametrize("kind", OWNERS)
    def test_field_does_not_differ_if_both_changed_to_the_same_type(self, client, shared, kind):
        record, url, _template, other = shared(kind)
        form = change(open_form(client, url), "document_type", str(other.pk))
        record.document_type = other
        self.save_as_other_person(record)

        refused = submit(client, url, form)

        assert self.row(refused)["differs"] is False
        assert submit(client, url, TestConflictView.shown(refused)).status_code == 302
        assert self.names(record) == ["first.pdf"]

    @pytest.mark.parametrize("kind", ["event", *OWNERS])
    def test_file_added_by_another_person_does_not_differ(self, client, staff_user, shared, kind):
        record, url, template, _other = shared(kind)
        form = open_form(client, url)
        self.attach(record, template, staff_user, "first.pdf", "second.pdf")

        refused = submit(client, url, change(form, "kept", "own"))

        assert self.row(refused)["differs"] is False
        assert self.row(refused, "kept")["differs"] is True
        assert submit(client, url, TestConflictView.shown(refused)).status_code == 302
        assert self.names(record) == ["first.pdf", "second.pdf"]

    @pytest.mark.parametrize("kind", OWNERS)
    def test_field_without_files_does_not_differ(self, client, shared, kind):
        record, url, _template, other = shared(kind)
        del record.data_json["file"]
        record.save()
        form = change(open_form(client, url), "document_type", str(other.pk))
        self.save_as_other_person(record)

        refused = TestConflictView.agree(client, url, submit(client, url, form), "kept")

        assert self.row(refused) == {"label": "file", "value": "—", "differs": False}

    @pytest.mark.parametrize("kind", ["event", *OWNERS])
    def test_field_hidden_from_the_role_stays_hidden(self, client, staff_user, shared, kind):
        record, url, template, _other = shared(kind)
        restrict(template)
        form = open_form(client, url)
        self.attach(record, template, staff_user, "first.pdf", "second.pdf")

        refused = submit(client, url, change(form, "kept", "own"))

        assert "file" not in TestConflictView.rows(refused)
        assert ".pdf" not in refused.content.decode()


class TestConflictViewAfterATypeChange:
    """Fields that only one of the two types has, compared after a change of the type."""

    ONLY_NEW = {"text": "entered", "number": "7", "boolean": "on", "multi_select": "a", "select": "a"}

    @pytest.fixture
    def refused(self, client, staff_user, facility, make_type, make_record):
        """Change to a type with the fields of ``ONLY_NEW`` while another person saves the record."""

        def make(kind, values, *, hidden=None, **stored_values):
            document_type, templates = make_type(kind, *self.ONLY_NEW)
            for template in templates:
                if template.slug == hidden:
                    restrict(template)
            other = DocumentType.objects.create(
                facility=facility, entity_type=kind, name="Other type", sensitivity=NORMAL
            )
            DocumentTypeField.objects.filter(field_template__in=templates).update(document_type=other)
            record, url = make_record(document_type, stored_values)
            client.force_login(staff_user)
            opened = open_form(client, url)
            TestConflictViewWithFiles.save_as_other_person(record)
            form = [pair for pair in change(opened, "document_type", str(other.pk)) if pair[0] not in {"kept", OFFERED}]
            slugs = [template.slug for template in templates]
            form += [(OFFERED, name) for name in ("", *slugs)]
            # A browser sends neither an unset checkbox nor an empty multiple selection.
            always = {"text": "", "number": "", "select": ""}
            form += (always | values).items()
            return submit(client, url, form)

        return make

    @pytest.mark.parametrize("kind", ["client", "case"])
    def test_empty_field_does_not_differ(self, refused, kind):
        rows = TestConflictView.rows(refused(kind, {}))

        assert rows == rows | dict.fromkeys(["text", "number", "boolean", "multi-select", "select", "kept"], False)

    @pytest.mark.parametrize("kind", ["client", "case"])
    def test_filled_field_and_lost_value_differ(self, refused, kind):
        values = {name.replace("_", "-"): value for name, value in self.ONLY_NEW.items()}

        rows = TestConflictView.rows(refused(kind, values, kept="old"))

        assert rows == rows | dict.fromkeys([*values, "kept"], True)

    @pytest.mark.parametrize("values", [{}, {"text": "entered"}], ids=["empty", "filled"])
    @pytest.mark.parametrize("kind", ["client", "case"])
    def test_field_hidden_from_the_role_is_not_listed(self, client, refused, kind, values):
        response = refused(kind, values, hidden="text")
        if values:
            # The sent value has no field for this role, so the page asks before the versions are compared (Refs #3386).
            response = TestConflictView.agree(client, response.wsgi_request.path, response, "text")
        rows = TestConflictView.rows(response)

        assert "number" in rows
        assert "text" not in rows


class TestNewFieldWithACondition:
    """A required field assigned while the form is open. It only applies if ``kept`` is "show"."""

    @staticmethod
    def add(template):
        assign(template)
        target = DocumentTypeField.objects.get(field_template=template)
        FieldCondition.objects.create(
            target_field=target,
            depends_on_field=DocumentTypeField.objects.get(
                document_type=target.document_type, field_template__slug="kept"
            ),
            operator=FieldCondition.Operator.EQUALS,
            value="show",
            group_index=0,
        )

    @pytest.fixture
    def opened(self, client, staff_user, lead_user, make_type, make_record):
        """A record whose form was opened before the field existed."""

        def make(kind, field_type):
            document_type, [template] = make_type(kind, field_type, is_required=True)
            unassign(template)
            record, url = make_record(document_type, {"kept": "old"})
            client.force_login(lead_user if kind == "knowledge" else staff_user)
            form = open_form(client, url)
            self.add(template)
            return record, url, form

        return make

    @pytest.mark.parametrize("field_type", ["text", "boolean", "multi_select"])
    @pytest.mark.parametrize("kind", KINDS)
    def test_hidden_field_is_not_stored(self, client, opened, kind, field_type):
        record, url, form = opened(kind, field_type)

        assert submit(client, url, change(form, "kept", "new")).status_code == 302

        assert stored(record) == {"kept": "new"}

    def test_hidden_field_does_not_block_an_article(self, client, opened):
        article, url, form = opened("knowledge", "text")

        assert submit(client, url, change(form, "kept", "new")).status_code == 303

        data = stored(article)
        assert (data["kept"], "text" in data) == ("new", False)

    def test_hidden_field_is_not_logged_as_changed(self, client, opened):
        event, url, form = opened("event", "text")

        submit(client, url, change(form, "kept", "new"))

        entry = AuditLog.objects.get(action=AuditLog.Action.EVENT_UPDATE, target_id=str(event.pk))
        assert entry.detail["changed_fields"] == ["kept"]

    @pytest.mark.parametrize("kind", KINDS)
    def test_visible_field_is_asked_for(self, client, opened, kind):
        record, url, form = opened(kind, "text")

        refused = submit(client, url, change(form, "kept", "show"))

        assert refused.status_code == 200
        assert stored(record) == {"kept": "old"}
        [shown] = [pairs for pairs in _Forms(refused.content.decode()).forms if "kept" in dict(pairs)]
        assert ("text", "") in shown
        assert submit(client, url, change(shown, "text", "entered")).status_code == 302
        assert stored(record) == {"kept": "show", "text": "entered"}


class TestPageOpenedBeforeTheUpdate:
    """The page has no list yet. Only an input that browsers always send tells the two cases apart."""

    @pytest.mark.parametrize("field_type", [name for name in FIELDS if name not in {"boolean", "multi_select"}])
    @pytest.mark.parametrize("kind", KINDS)
    def test_missing_input_keeps_the_value(self, client, staff_user, make_type, make_record, kind, field_type):
        document_type, [template] = make_type(kind, field_type)
        value = FIELDS[field_type][0]
        record, url = make_record(document_type, {"kept": "old", template.slug: value})
        client.force_login(staff_user)
        restrict(template)
        form = without_list(open_form(client, url))
        lift(template)

        assert submit(client, url, change(form, "kept", "new")).status_code == 302

        assert stored(record) == {"kept": "new", template.slug: value}

    @pytest.mark.parametrize("kind", KINDS)
    def test_emptied_fields_are_emptied(self, client, staff_user, make_type, make_record, kind):
        document_type, templates = make_type(kind, "text", "boolean", "multi_select")
        values = {template.slug: FIELDS[template.field_type][0] for template in templates}
        record, url = make_record(document_type, {"kept": "old", **values})
        client.force_login(staff_user)
        form = [pair for pair in without_list(open_form(client, url)) if pair[0] not in {"boolean", "multi-select"}]

        assert submit(client, url, change(form, "text", "")).status_code == 302

        assert stored(record) == {"kept": "old", "text": "", "boolean": False, "multi-select": []}


class TestFormWithoutAnyField:
    """The page offered no additional field. It must still differ from a page without the list."""

    #: A field of the edit form that is no additional field.
    MAIN = {"event": "expected_updated_at", "client": "pseudonym", "knowledge": "artikel-titel"}

    @pytest.mark.parametrize("field_type", ["text", "boolean", "multi_select"])
    def test_article_keeps_the_value(self, client, lead_user, make_type, make_record, field_type):
        document_type, [template] = make_type("knowledge", field_type)
        value = FIELDS[field_type][0]
        article, url = make_record(document_type, {"kept": "old", template.slug: value})
        client.force_login(lead_user)
        for hidden in (template, FieldTemplate.objects.get(slug="kept")):
            deactivate(hidden)
        form = open_form(client, url, self.MAIN["knowledge"])
        assert dict(form).keys().isdisjoint({"kept", template.slug})
        reactivate(template)

        assert submit(client, url, form).status_code == 303

        assert stored(article).get(template.slug) == value

    @pytest.mark.parametrize("cause", CAUSES)
    @pytest.mark.parametrize("kind", KINDS)
    def test_record_keeps_every_value(self, client, staff_user, make_type, make_record, kind, cause):
        hide, show = CAUSES[cause]
        document_type, templates = make_type(kind, "text", "boolean", "multi_select")
        values = {template.slug: FIELDS[template.field_type][0] for template in templates}
        record, url = make_record(document_type, {"kept": "old", **values})
        client.force_login(staff_user)
        templates.append(FieldTemplate.objects.get(slug="kept"))
        for template in templates:
            hide(template)
        form = open_form(client, url, self.MAIN.get(kind, "title"))
        assert dict(form).keys().isdisjoint({"kept", *values})
        for template in templates:
            show(template)

        assert submit(client, url, form).status_code == 302

        assert stored(record) == {"kept": "old", **values}


class TestLockedType:
    @pytest.mark.parametrize("kind", KINDS[1:])
    def test_type_readable_since_opening_keeps_every_value(self, client, staff_user, make_type, make_record, kind):
        document_type, [template] = make_type(kind, "text")
        record, url = make_record(document_type, {"kept": "old", "text": STORED})
        DocumentType.objects.filter(pk=document_type.pk).update(sensitivity=HIGH)
        client.force_login(staff_user)
        page = client.get(url)
        form = next(p for p in _Forms(page.content.decode()).forms if {"pseudonym", "title"} & dict(p).keys())
        assert "kept" not in dict(form)
        DocumentType.objects.filter(pk=document_type.pk).update(sensitivity=NORMAL)

        response = submit(client, url, form)
        if kind in {"workitem", "episode"}:
            # These forms offer the type itself. It was not among the choices and is chosen again.
            assert response.status_code == 200
            assert "document_type" in response.context["form"].errors
            assert stored(record) == {"kept": "old", "text": STORED}
            [shown] = [pairs for pairs in _Forms(response.content.decode()).forms if "title" in dict(pairs)]
            response = submit(client, url, change(shown, "document_type", str(document_type.pk)))
        assert response.status_code == 302

        assert stored(record) == {"kept": "old", "text": STORED}


class TestConflictWithAnEarlierPage:
    """Somebody else saved in between. The page compares both states field by field."""

    @pytest.mark.parametrize("cause", CAUSES)
    @pytest.mark.parametrize("kind", ["event", "client", "case"])
    def test_field_the_page_did_not_offer_is_no_difference(
        self, client, staff_user, make_type, make_record, kind, cause
    ):
        hide, show = CAUSES[cause]
        document_type, [template] = make_type(kind, "text")
        _record, url = make_record(document_type, {"kept": "old", "text": STORED})
        client.force_login(staff_user)
        hide(template)
        form = open_form(client, url)
        show(template)
        assert submit(client, url, change(open_form(client, url), "kept", "theirs")).status_code == 302

        response = submit(client, url, change(form, "kept", "mine"))

        differs = {row["label"]: row["differs"] for row in response.context["edit_conflict_rows"]}
        assert differs["kept"] is True
        assert differs["text"] is False


class TestStoredNumberOutsideItsRange:
    """The limits of a field became stricter than a stored value (Refs #3386)."""

    @staticmethod
    def tighten(template):
        FieldTemplate.objects.filter(pk=template.pk).update(max_value=100)

    @pytest.mark.parametrize("returns", [True, False], ids=["returns", "stays hidden"])
    @pytest.mark.parametrize("cause", CAUSES)
    @pytest.mark.parametrize("kind", KINDS)
    def test_field_the_page_does_not_show_does_not_block(
        self, client, staff_user, make_type, make_record, kind, cause, returns
    ):
        hide, show = CAUSES[cause]
        document_type, [template] = make_type(kind, "number")
        record, url = make_record(document_type, {"kept": "old", "number": 500})
        client.force_login(staff_user)
        hide(template)
        form = open_form(client, url)
        self.tighten(template)
        if returns:
            template.refresh_from_db()
            show(template)

        assert submit(client, url, change(form, "kept", "new")).status_code == 302

        data = stored(record)
        assert (data["kept"], str(data["number"])) == ("new", "500")

    @pytest.mark.parametrize("kind", KINDS)
    def test_field_the_page_shows_is_still_checked(self, client, staff_user, make_type, make_record, kind):
        document_type, [template] = make_type(kind, "number")
        record, url = make_record(document_type, {"kept": "old", "number": 500})
        client.force_login(staff_user)
        form = open_form(client, url)
        self.tighten(template)

        assert submit(client, url, change(form, "kept", "new")).status_code == 200
        assert stored(record) == {"kept": "old", "number": 500}


class TestTypeSwitch:
    """Both types share a field. The page of the new type offers it with the stored value."""

    @pytest.mark.parametrize("emptied", [True, False], ids=["emptied", "left alone"])
    @pytest.mark.parametrize("field_type", ["boolean", "multi_select"])
    @pytest.mark.parametrize("kind", KINDS[1:])
    def test_shared_field_follows_the_person(
        self, client, staff_user, make_type, make_record, kind, field_type, emptied
    ):
        document_type, [template] = make_type(kind, field_type)
        other = DocumentType.objects.create(
            facility=document_type.facility, entity_type=kind, name="Other type", sensitivity=NORMAL
        )
        for assignment in document_type.fields.all():
            DocumentTypeField.objects.create(document_type=other, field_template=assignment.field_template)
        value = FIELDS[field_type][0]
        record, url = make_record(document_type, {"kept": "old", template.slug: value})
        client.force_login(staff_user)
        form = change(open_form(client, url), "document_type", str(other.pk))
        assert template.slug in dict(form)
        if emptied:
            # A browser leaves an unset checkbox or selection out of the request.
            form = [pair for pair in form if pair[0] != template.slug]

        assert submit(client, url, [*form, ("confirm_data_loss", "true")]).status_code == 302

        assert (stored(record).get(template.slug) or None) == (None if emptied else value)
        assert record.document_type_id == other.pk


class TestRecordWithoutType:
    """No type is set or active, so the form has no detail field at all."""

    @pytest.fixture
    def untyped(self, client, facility, staff_user, make_type, make_record):
        """A record of the kind that still holds a value of an earlier type."""

        def make(kind):
            document_type, _templates = make_type(kind, "text")
            record, url = make_record(document_type, {"kept": "old", "text": STORED})
            type(record)._base_manager.filter(pk=record.pk).update(document_type=None)
            DocumentType.objects.filter(pk=document_type.pk).update(is_active=False)
            client.force_login(staff_user)
            record.refresh_from_db()
            return record, url

        return make

    @pytest.mark.parametrize("kind", KINDS[1:])
    def test_unrelated_edit_keeps_the_stored_values(self, client, untyped, kind):
        record, url = untyped(kind)
        name = "pseudonym" if kind == "client" else "title"
        page = client.get(url)
        [form] = [pairs for pairs in _Forms(page.content.decode()).forms if name in dict(pairs)]

        assert submit(client, url, change(form, name, "Synthetic-02")).status_code == 302

        assert stored(record) == {"kept": "old", "text": STORED}
        assert getattr(record, name) == "Synthetic-02"

    def test_offline_edit_of_a_task_is_no_conflict(self, client, untyped):
        task, url = untyped("workitem")
        body = [("title", "Changed offline"), ("item_type", "task"), ("priority", "normal"), ("recurrence", "none")]
        token = ("expected_updated_at", task.updated_at.isoformat())

        assert_saved(submit(client, url, [*body, token], **REPLAY_HEADERS))

        assert stored(task) == {"kept": "old", "text": STORED}
        assert task.title == "Changed offline"

    def test_new_value_is_still_refused(self, client, staff_user, untyped):
        task, _url = untyped("workitem")
        with pytest.raises(ValidationError, match="Ohne Dokumentationstyp"):
            update_workitem(task, staff_user, document_type=None, data_json={"text": "new"})
        assert stored(task) == {"kept": "old", "text": STORED}


class TestOfferedField:
    """Controls: what the form offered keeps its meaning."""

    @pytest.mark.parametrize("kind", KINDS)
    def test_emptied_fields_are_emptied(self, client, staff_user, make_type, make_record, kind):
        document_type, templates = make_type(kind, "text", "boolean", "multi_select")
        values = {template.slug: FIELDS[template.field_type][0] for template in templates}
        record, url = make_record(document_type, {"kept": "old", **values})
        client.force_login(staff_user)
        # A browser sends no pair for a cleared checkbox or selection.
        form = [pair for pair in open_form(client, url) if pair[0] not in {"boolean", "multi-select"}]

        assert submit(client, url, change(form, "text", "")).status_code == 302

        assert stored(record) == {"kept": "old", "text": "", "boolean": False, "multi-select": []}

    def test_emptied_article_fields_are_emptied(self, client, lead_user, make_type, make_record):
        document_type, templates = make_type("knowledge", "text", "boolean", "multi_select")
        values = {template.slug: FIELDS[template.field_type][0] for template in templates}
        article, url = make_record(document_type, {"kept": "old", **values})
        client.force_login(lead_user)
        form = [pair for pair in open_form(client, url) if pair[0] not in {"boolean", "multi-select"}]

        assert submit(client, url, change(form, "text", "")).status_code == 303

        # Articles store filled fields only.
        assert stored(article).keys().isdisjoint(values)

    @pytest.mark.parametrize("cause", CAUSES)
    @pytest.mark.parametrize("kind", KINDS)
    def test_field_lost_since_opening_keeps_the_value(self, client, staff_user, make_type, make_record, kind, cause):
        document_type, [template] = make_type(kind, "text")
        record, url = make_record(document_type, {"kept": "old", "text": STORED})
        client.force_login(staff_user)
        form = open_form(client, url)
        CAUSES[cause][0](template)

        response = submit(client, url, change(form, "text", ""))
        if cause != "protection":
            # The person emptied the field on purpose, so the page asks (Refs #3386). A restricted
            # field gives no hint, because the question would tell that it holds a value.
            assert response.status_code == 200
            assert stored(record) == {"kept": "old", "text": STORED}
            assert 'data-removed-field="text"' in response.content.decode()
            [shown] = [pairs for pairs in _Forms(response.content.decode()).forms if "kept" in dict(pairs)]
            response = submit(client, url, [*shown, ("_discarded_fields", "text")])
        if (kind, cause) == ("episode", "protection"):
            # Restricting a field encrypts its values. The episode form takes that for a newer state.
            assert response.status_code == 200
            [shown] = [pairs for pairs in _Forms(response.content.decode()).forms if "kept" in dict(pairs)]
            response = submit(client, url, shown)
        assert response.status_code == 302

        assert stored(record)["text"] == STORED

    def test_file_stays_when_its_field_returns(self, client, facility, staff_user, make_type, make_record):
        document_type, [template] = make_type("event", "file")
        event, url = make_record(document_type, {"kept": "old"})
        client.force_login(staff_user)
        upload = SimpleUploadedFile("scan.pdf", b"%PDF-1.4 synthetic", content_type="application/pdf")
        client.post(url, {**dict(open_form(client, url)), "file": upload})
        marker = stored(event)["file"]
        restrict(template)
        form = open_form(client, url)
        lift(template)

        assert submit(client, url, change(form, "kept", "new")).status_code == 302

        assert stored(event) == {"kept": "new", "file": marker}


def assert_saved(response):
    assert response.status_code == 200, response.content
    assert response.headers.get(OFFLINE_REPLAY_RESULT_HEADER) == OFFLINE_REPLAY_RESULT_SAVED


class TestDeviceTransfer:
    """An edit made on a device; it sends every offered field, an unset checkbox as ``false``."""

    @pytest.fixture
    def contact(self, client, staff_user, make_type, make_record):
        document_type, templates = make_type("event", *FIELDS)
        self.values = {template.slug: FIELDS[template.field_type][0] for template in templates}
        event, self.url = make_record(document_type, {"kept": "old", **self.values})
        client.force_login(staff_user)
        return event

    def send(self, client, event, *pairs):
        token = ("expected_updated_at", event.updated_at.isoformat())
        return submit(client, self.url, [token, *pairs], **REPLAY_HEADERS)

    @pytest.mark.parametrize("slug", [name.replace("_", "-") for name in FIELDS])
    def test_field_the_draft_did_not_offer_keeps_the_value(self, client, contact, slug):
        offered = [(OFFERED, name) for name in ("", "kept", *self.values) if name != slug]
        others = [(name, "") for name in self.values if name not in (slug, "boolean", "multi-select")]

        assert_saved(self.send(client, contact, ("kept", "new"), *others, *offered))

        assert stored(contact)[slug] == self.values[slug]
        assert stored(contact)["kept"] == "new"

    def test_entry_the_person_removed_again_keeps_the_value(self, client, contact):
        """The correction form of a draft that never had these fields: entered, saved, emptied, saved.

        ``tests/js/offline-field-not-offered.test.mjs`` records the inputs from the device.
        """
        path = Path(__file__).parent / "data" / "removed_entry_replay.json"
        recorded = json.loads(path.read_text(encoding="utf-8"))
        assert recorded["entries"].keys() == self.values.keys()
        Event.objects.filter(pk=contact.pk).update(updated_at=recorded["updated_at"])

        assert_saved(submit(client, self.url, [tuple(pair) for pair in recorded["sent"]], **REPLAY_HEADERS))

        assert stored(contact) == {"kept": "third", **self.values}

    def test_draft_without_any_field_changes_nothing(self, client, contact):
        assert_saved(self.send(client, contact, (OFFERED, "")))
        assert stored(contact) == {"kept": "old", **self.values}

    def test_selection_emptied_in_the_draft_is_emptied(self, client, contact):
        offered = [(OFFERED, name) for name in ("", "multi-select", "boolean", "text")]
        assert_saved(self.send(client, contact, ("text", ""), ("boolean", "false"), *offered))
        emptied = {"text": "", "boolean": False, "multi-select": []}
        assert stored(contact) == {"kept": "old", **self.values, **emptied}

    def test_value_counts_even_if_the_field_is_not_listed(self, client, contact):
        assert_saved(self.send(client, contact, (OFFERED, ""), ("text", "new")))
        assert stored(contact) == {"kept": "old", **self.values, "text": "new"}

    def test_older_draft_without_the_list_keeps_missing_inputs(self, client, contact):
        assert_saved(self.send(client, contact, ("kept", "new")))
        # A checkbox and a selection without a pair could also have been emptied.
        always_sent = {slug: value for slug, value in self.values.items() if slug not in {"boolean", "multi-select"}}
        data = stored(contact)
        assert {slug: data.get(slug) for slug in always_sent} == always_sent

    def test_older_draft_without_the_list_still_empties_a_field(self, client, contact):
        assert_saved(self.send(client, contact, ("kept", "new"), ("text", ""), ("boolean", "false")))
        data = stored(contact)
        assert (data["text"], data["boolean"]) == ("", False)

    @pytest.mark.parametrize("required", [False, True], ids=["optional", "required"])
    @pytest.mark.parametrize("claimed", [False, True], ids=["not listed", "listed"])
    def test_hidden_field_gives_no_hint(self, client, contact, claimed, required, caplog):
        """The answer is the same with and without a stored value, whatever the device claims."""
        template = FieldTemplate.objects.get(slug="text")
        template.is_required = required
        restrict(template)
        offered = [(OFFERED, name) for name in ("", "kept", *(["text"] if claimed else []))]
        answers = []
        for value in (STORED, None):
            data = {"kept": "old"} | ({"text": value} if value else {})
            Event.objects.filter(pk=contact.pk).update(data_json=data)
            contact.refresh_from_db()
            response = self.send(client, contact, ("kept", "new"), *offered)
            answers.append((response.status_code, response.content))
            assert_saved(response)
            assert stored(contact).get("text") == value
        assert answers[0] == answers[1]
        assert STORED not in caplog.text

    def test_repeat_from_an_updated_device_is_confirmed(self, client, contact):
        """The list is transport data: a device can add it between two attempts of one edit."""
        body = [("kept", "new"), *((slug, "") for slug in self.values if slug not in {"boolean", "multi-select"})]
        key = {"HTTP_X_IDEMPOTENCY_KEY": "33333333-3333-4333-8333-333333333333"}
        token = ("expected_updated_at", contact.updated_at.isoformat())
        assert_saved(submit(client, self.url, [token, *body], **REPLAY_HEADERS, **key))
        offered = [(OFFERED, name) for name in ("", "kept", *self.values)]
        assert_saved(submit(client, self.url, [token, *body, *offered], **REPLAY_HEADERS, **key))
