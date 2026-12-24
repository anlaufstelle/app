"""Values of online forms whose field is gone by the time they are saved (Refs #3386).

While a page is open, one of its fields can be deactivated, taken from the type,
deleted or restricted. The server used to drop the value and still report success.
Expected: nothing is saved, the form comes back with every value the person entered
and says that the field is gone. The person can then save without the value.

A value of a field the person may no longer read is not shown again. The answer
depends on the request only, never on what is stored under that field.

The tests submit the page the server rendered, as a browser would. The names of
the new input and of its marker are a proposal and may change.
"""

import logging
import re
from contextlib import contextmanager
from html import unescape
from html.parser import HTMLParser
from types import SimpleNamespace

import pytest
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.module_loading import import_string

from core.models import Case, Client, DocumentType, DocumentTypeField, Episode, Event, FieldTemplate, WorkItem
from tests import test_fields_not_offered as offered_fields
from tests.test_fields_not_offered import (
    FIELDS,
    KINDS,
    OPTIONS,
    SERVICES,
    STORED,
    _Forms,
    change,
    deactivate,
    open_form,
    reactivate,
    restrict,
    stored,
    submit,
    unassign,
)

pytestmark = pytest.mark.django_db

# Shared fixtures.
make_record, make_type = offered_fields.make_record, offered_fields.make_type

MODELS = {"event": Event, "workitem": WorkItem, "episode": Episode, "client": Client, "case": Case}
TYPED = "Synthetic draft 0815"
#: Proposed input: one entry per removed field the person agrees to save without.
DISCARDED = "_discarded_fields"


def delete(template):
    template.delete()


REMOVALS = [deactivate, unassign, delete]
CREATE_SERVICES = {
    "event": "core.views.events.create_event",
    "workitem": "core.views.workitem_actions.create_workitem",
    "episode": "core.views.case_episodes.create_episode",
    "client": "core.views.clients.create_client",
    "case": "core.views.cases.create_case",
}


class _Text(HTMLParser):
    """What a reader sees: the text of the page and of its alerts, and the values of its inputs."""

    VOID = {"input", "br", "img", "meta", "link", "hr", "path"}

    def __init__(self, html):
        super().__init__()
        self.text, self.alerts, self.values, self._open = [], [], [], []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("type") != "hidden":
            self.values.append(attrs.get("value") or "")
        if tag not in self.VOID:
            # Prepared alerts stay hidden until a script needs them.
            hidden = tag in {"script", "style", "template"} or attrs.keys() & {"hidden", "x-cloak"}
            self._open.append((tag, attrs.get("role") == "alert", bool(hidden)))

    def handle_endtag(self, tag):
        if tag in (name for name, *_rest in self._open):
            while self._open.pop()[0] != tag:
                pass

    def handle_data(self, data):
        if not data.strip() or any(hidden for *_rest, hidden in self._open):
            return
        self.text.append(data.strip())
        if any(alert for _tag, alert, _hidden in self._open):
            self.alerts.append(data.strip())


def success_messages(response):
    return [str(message) for message in get_messages(response.wsgi_request) if message.level_tag == "success"]


def shown_form(response, name="kept"):
    assert response.status_code == 200, (response.status_code, success_messages(response))
    [pairs] = [pairs for pairs in _Forms(response.content.decode()).forms if name in dict(pairs)]
    # The script of the page fills in the chosen person again.
    person = response.wsgi_request.POST.get("client", "")
    return [(key, value or (person if key == "client" else "")) for key, value in pairs]


def with_values(pairs, **values):
    """The form with the given fields filled in; a list stands for a multiple selection."""
    slugs = {name.replace("_", "-"): value for name, value in values.items()}
    rest = [pair for pair in pairs if pair[0] not in slugs]
    return rest + [(s, v) for s, value in slugs.items() for v in (value if isinstance(value, list) else [value])]


def agreed(pairs, *slugs):
    return [pair for pair in pairs if pair[0] != DISCARDED] + [(DISCARDED, slug) for slug in slugs]


def assert_asked(response, *values, label="text"):
    """The page is back: nothing was confirmed, the values are visible, an alert names the field."""
    assert response.status_code == 200, (response.status_code, success_messages(response))
    assert success_messages(response) == []
    page = _Text(response.content.decode())
    for value in values:
        assert value in " ".join([*page.text, *page.values])
    assert re.search(rf"\b{label}\b", " ".join(page.alerts))


@pytest.fixture
def new_form(client, staff_user, case_open, client_identified):
    """Open the creation page of a kind; returns its address and its filled main fields."""

    def make(kind):
        url = reverse(f"core:{kind}_create", args=[case_open.pk] if kind == "episode" else None)
        document_type = DocumentType.objects.get(name="Synthetic type")
        client.force_login(staff_user)
        pairs = open_form(client, f"{url}?document_type={document_type.pk}&client={client_identified.pk}")
        main = {
            "title": "Synthetic",
            "pseudonym": "Synthetic-77",
            "contact_stage": "identified",
            "started_at": timezone.localdate().isoformat(),
        }
        # The script of the page fills in the chosen person.
        person = {"client": str(client_identified.pk)} if kind in {"event", "case"} else {}
        return url, [(name, value or (main | person).get(name, "")) for name, value in pairs]

    return make


def upload():
    return SimpleUploadedFile("scan.pdf", b"%PDF-1.4 synthetic", content_type="application/pdf")


def list_values(pairs):
    return {name: [value for key, value in pairs if key == name] for name, _value in pairs}


def created(kind):
    """The records sent by the tests, without those the fixtures need."""
    names = {"event": {}, "client": {"pseudonym": "Synthetic-77"}}
    return MODELS[kind]._base_manager.filter(**names.get(kind, {"title": "Synthetic"}))


class TestNewRecord:
    @pytest.mark.parametrize("remove", REMOVALS)
    @pytest.mark.parametrize("kind", KINDS)
    def test_value_of_a_removed_field_is_asked_about(self, client, make_type, new_form, kind, remove):
        _document_type, [template] = make_type(kind, "text")
        url, form = new_form(kind)
        remove(template)

        response = submit(client, url, with_values(form, kept="stays", text=TYPED))

        assert_asked(response, TYPED, "stays")
        assert not created(kind).exists()

    @pytest.mark.parametrize("kind", KINDS)
    def test_saving_without_the_value_creates_one_record(self, client, make_type, new_form, kind):
        _document_type, [template] = make_type(kind, "text")
        url, form = new_form(kind)
        deactivate(template)
        shown = shown_form(submit(client, url, with_values(form, kept="stays", text=TYPED)))

        # Sending the page again as it is does not count as an agreement.
        repeated = submit(client, url, shown)
        assert_asked(repeated, TYPED, "stays")
        assert not created(kind).exists()

        assert submit(client, url, agreed(shown_form(repeated), "text")).status_code == 302
        assert stored(created(kind).get()) == {"kept": "stays"}

    @pytest.mark.parametrize("kind", KINDS)
    def test_field_deactivated_with_its_whole_type_keeps_the_value(self, client, make_type, new_form, kind):
        document_type, _templates = make_type(kind, "text")
        url, form = new_form(kind)
        DocumentType.objects.filter(pk=document_type.pk).update(is_active=False)

        response = submit(client, url, with_values(form, kept="stays", text=TYPED))

        assert response.status_code == 200
        assert not created(kind).exists()
        page = _Text(response.content.decode())
        assert {"stays", TYPED} <= {*page.text, *page.values}

    @pytest.mark.parametrize("kind", KINDS)
    def test_error_in_another_field_does_not_hide_the_loss(self, client, make_type, new_form, kind):
        """The first answer already has to name the removed field, or the correction saves without its value."""
        _document_type, [number, template] = make_type(kind, "number", "text")
        url, form = new_form(kind)
        deactivate(template)

        response = submit(client, url, with_values(form, number="not a number", text=TYPED))

        assert_asked(response, TYPED)
        corrected = submit(client, url, change(shown_form(response), "number", "15"))
        assert_asked(corrected, TYPED)
        assert not created(kind).exists()

    @pytest.mark.parametrize("kind", KINDS)
    def test_field_removed_while_the_request_is_processed(self, client, make_type, new_form, monkeypatch, kind):
        """The view reads the fields before the service locks the configuration.

        The refusal also undoes the change made here, so the page has to name
        the field the service refused instead of looking for it again.
        """
        _document_type, [template] = make_type(kind, "text")
        url, form = new_form(kind)
        service = import_string(CREATE_SERVICES[kind])

        def save_later(*args, **kwargs):
            deactivate(template)
            return service(*args, **kwargs)

        monkeypatch.setattr(CREATE_SERVICES[kind], save_later)

        response = submit(client, url, with_values(form, kept="stays", text=TYPED))

        assert_asked(response, TYPED, "stays")
        assert not created(kind).exists()


class TestEdit:
    @pytest.mark.parametrize("before", [None, "old text"], ids=["no value before", "changed value"])
    @pytest.mark.parametrize("remove", [deactivate, unassign])
    @pytest.mark.parametrize("kind", KINDS)
    def test_input_for_a_removed_field_is_asked_about(
        self, client, staff_user, make_type, make_record, kind, remove, before
    ):
        document_type, [template] = make_type(kind, "text")
        data = {"kept": "old"} | ({"text": before} if before else {})
        record, url = make_record(document_type, data)
        client.force_login(staff_user)
        form = open_form(client, url)
        remove(template)

        response = submit(client, url, with_values(form, kept="new", text=TYPED))

        assert_asked(response, TYPED, "new")
        assert stored(record) == data

    @pytest.mark.parametrize("kind", KINDS)
    def test_input_for_a_deleted_field_is_asked_about(self, client, staff_user, make_type, make_record, kind):
        # A field can only be deleted while no record holds a value for it.
        document_type, [template] = make_type(kind, "text")
        record, url = make_record(document_type, {"kept": "old"})
        client.force_login(staff_user)
        form = open_form(client, url)
        delete(template)

        response = submit(client, url, with_values(form, kept="new", text=TYPED))

        assert_asked(response, TYPED, "new")
        assert stored(record) == {"kept": "old"}

    @pytest.mark.parametrize("kind", KINDS)
    def test_saving_without_the_value_keeps_the_stored_one(self, client, staff_user, make_type, make_record, kind):
        document_type, [template] = make_type(kind, "text")
        record, url = make_record(document_type, {"kept": "old", "text": STORED})
        client.force_login(staff_user)
        form = open_form(client, url)
        deactivate(template)
        shown = shown_form(submit(client, url, with_values(form, kept="new", text=TYPED)))
        repeated = submit(client, url, shown)
        assert_asked(repeated, TYPED, "new")

        assert submit(client, url, agreed(shown_form(repeated), "text")).status_code == 302

        assert stored(record) == {"kept": "new", "text": STORED}

    @pytest.mark.parametrize("kind", KINDS)
    def test_agreement_sent_twice_saves_once(self, client, staff_user, make_type, make_record, kind):
        document_type, [template] = make_type(kind, "text")
        record, url = make_record(document_type, {"kept": "old", "text": STORED})
        client.force_login(staff_user)
        form = open_form(client, url)
        deactivate(template)
        asked = submit(client, url, with_values(form, kept="new", text=TYPED))
        assert_asked(asked, TYPED, "new")
        agreement = agreed(shown_form(asked), "text")

        assert submit(client, url, agreement).status_code == 302
        assert stored(record) == {"kept": "new", "text": STORED}
        saved = MODELS[kind]._base_manager.filter(pk=record.pk).values().get()
        submit(client, url, agreement)

        assert MODELS[kind]._base_manager.filter(pk=record.pk).values().get() == saved

    @pytest.mark.parametrize("kind", KINDS)
    def test_form_can_still_be_sent_if_no_field_is_left(self, client, staff_user, make_type, make_record, kind):
        document_type, [template] = make_type(kind, "text")
        record, url = make_record(document_type, {"kept": "old"})
        client.force_login(staff_user)
        form = open_form(client, url)
        for each in (template, FieldTemplate.objects.get(slug="kept")):
            deactivate(each)

        response = submit(client, url, with_values(form, text=TYPED))

        assert_asked(response, TYPED)
        [shown] = [part for part in re.findall(r"<form\b.*?</form>", response.content.decode(), re.S) if TYPED in part]
        assert 'type="submit"' in shown
        assert submit(client, url, agreed(shown_form(response, "text"), "text")).status_code == 302
        assert stored(record) == {"kept": "old"}

    @pytest.mark.parametrize("kind", KINDS)
    def test_field_removed_while_the_request_is_processed(
        self, client, staff_user, make_type, make_record, monkeypatch, kind
    ):
        document_type, [template] = make_type(kind, "text")
        record, url = make_record(document_type, {"kept": "old", "text": STORED})
        client.force_login(staff_user)
        form = open_form(client, url)
        service = import_string(SERVICES[kind])

        def save_later(*args, **kwargs):
            deactivate(template)
            return service(*args, **kwargs)

        monkeypatch.setattr(SERVICES[kind], save_later)

        response = submit(client, url, with_values(form, kept="new", text=TYPED))

        assert_asked(response, TYPED, "new")
        assert stored(record) == {"kept": "old", "text": STORED}

    @pytest.mark.parametrize("remove", [deactivate, unassign])
    @pytest.mark.parametrize("kind", KINDS)
    def test_untouched_values_do_not_ask(self, client, staff_user, make_type, make_record, kind, remove):
        """Control: an edit form sends every field; a value nobody changed is no loss."""
        document_type, templates = make_type(kind, *FIELDS)
        data = {"kept": "old"} | {template.slug: FIELDS[template.field_type][0] for template in templates}
        record, url = make_record(document_type, data)
        client.force_login(staff_user)
        form = open_form(client, url)
        for template in templates:
            remove(template)

        assert submit(client, url, change(form, "kept", "new")).status_code == 302

        assert stored(record) == data | {"kept": "new"}

    @pytest.mark.parametrize("remove", [deactivate, unassign])
    @pytest.mark.parametrize("kind", ["event", "client", "case"])
    def test_untouched_file_does_not_ask(self, client, staff_user, make_type, make_record, kind, remove):
        """Control: a page never sends a stored file again, so its missing input says nothing."""
        document_type, [template] = make_type(kind, "file")
        record, url = make_record(document_type, {"kept": "old"})
        client.force_login(staff_user)
        assert client.post(url, {**dict(open_form(client, url)), "file": upload()}).status_code == 302
        marker = stored(record)["file"]
        form = open_form(client, url)
        remove(template)

        assert submit(client, url, change(form, "kept", "new")).status_code == 302

        assert stored(record) == {"kept": "new", "file": marker}

    @pytest.mark.parametrize("kind", ["event", "client", "case"])
    def test_upload_for_a_removed_field_is_asked_about(self, client, staff_user, make_type, make_record, kind):
        document_type, [template] = make_type(kind, "file")
        record, url = make_record(document_type, {"kept": "old"})
        client.force_login(staff_user)
        form = open_form(client, url)
        deactivate(template)

        # A browser cannot fill in a file again; the page has to name it.
        response = client.post(url, {**list_values(form), "kept": "new", "file": upload()})

        assert_asked(response, "scan.pdf", "new", label="file")
        assert stored(record) == {"kept": "old"}


def _recreate(template, field_type, **options):
    """Delete the field and create another one under the same key."""
    assignment = DocumentTypeField.objects.get(field_template=template)
    document_type, facility, name = assignment.document_type, template.facility, template.name
    template.delete()
    successor = FieldTemplate.objects.create(facility=facility, name=name, field_type=field_type, **options)
    assert successor.slug == name
    DocumentTypeField.objects.create(document_type=document_type, field_template=successor, sort_order=5)


class TestChangedField:
    """The key still exists, but the field no longer takes the value."""

    @pytest.mark.parametrize("kind", KINDS)
    def test_text_for_a_field_that_is_now_a_checkbox(self, client, make_type, new_form, kind):
        _document_type, [template] = make_type(kind, "text")
        url, form = new_form(kind)
        _recreate(template, "boolean")

        response = submit(client, url, with_values(form, kept="stays", text=TYPED))

        assert_asked(response, TYPED, "stays")
        assert not created(kind).exists()

    @pytest.mark.parametrize("field_type", ["number", "date", "select"])
    def test_text_the_new_field_type_rejects_stays_visible(self, client, make_type, new_form, field_type):
        """Control: the new field reports the text as an ordinary input error and keeps showing it."""
        _document_type, [template] = make_type("client", "text")
        url, form = new_form("client")
        _recreate(template, field_type, **({"options_json": OPTIONS} if field_type == "select" else {}))

        response = submit(client, url, with_values(form, kept="stays", text=TYPED))

        assert_asked(response, TYPED, "stays", label="Bitte")
        assert not created("client").exists()

    @pytest.mark.parametrize("field_type", ["select", "multi_select"])
    @pytest.mark.parametrize("inactive", [False, True], ids=["removed", "deactivated"])
    @pytest.mark.parametrize("kind", KINDS)
    def test_choice_that_is_gone_is_named(self, client, make_type, new_form, kind, field_type, inactive):
        """Control: the form already refuses the choice and names it."""
        _document_type, [template] = make_type(kind, field_type)
        url, form = new_form(kind)
        if inactive:
            template.options_json = [option | {"is_active": option["slug"] != "a"} for option in OPTIONS]
        else:
            template.options_json = [option for option in OPTIONS if option["slug"] != "a"]
        template.save()

        value = "a" if field_type == "select" else ["a", "b"]
        response = submit(client, url, with_values(form, kept="stays", **{field_type: value}))

        assert response.status_code == 200
        assert not created(kind).exists()
        # The form drops the choice from its list, so the message has to say what was chosen.
        assert re.search(r"\b[Aa]\b", " ".join(_Text(response.content.decode()).alerts))


class TestNothingEntered:
    """Controls: a removed field the person left empty does not ask."""

    @pytest.mark.parametrize("remove", REMOVALS)
    @pytest.mark.parametrize("kind", KINDS)
    def test_new_record_is_saved(self, client, make_type, new_form, kind, remove):
        _document_type, templates = make_type(kind, "text", "number", "date", "select", "boolean", "multi_select")
        url, form = new_form(kind)
        for template in templates:
            remove(template)

        # A browser sends no pair for an unset checkbox or selection; blanks are no input either.
        response = submit(client, url, with_values(form, kept="stays", text="   "))

        assert response.status_code == 302
        assert stored(created(kind).get()) == {"kept": "stays"}

    @pytest.mark.parametrize("kind", KINDS)
    def test_empty_field_of_an_edit_is_saved(self, client, staff_user, make_type, make_record, kind):
        document_type, templates = make_type(kind, "text", "number", "date", "select", "boolean", "multi_select")
        record, url = make_record(document_type, {"kept": "old"})
        client.force_login(staff_user)
        form = open_form(client, url)
        for template in templates:
            deactivate(template)

        assert submit(client, url, change(form, "kept", "new")).status_code == 302

        assert stored(record) == {"kept": "new"}


class TestEmptiedField:
    """The person emptied a stored value on purpose and the field is gone when saving.

    The stored value stays, so the success message would hide that the change was not made.
    """

    CLEARED = {"text": ("", STORED), "boolean": (None, True), "multi_select": (None, ["a", "b"])}

    @pytest.mark.parametrize("field_type", CLEARED)
    @pytest.mark.parametrize("kind", KINDS)
    def test_is_asked_about(self, client, staff_user, make_type, make_record, kind, field_type):
        sent, before = self.CLEARED[field_type]
        document_type, [template] = make_type(kind, field_type)
        slug = template.slug
        record, url = make_record(document_type, {"kept": "old", slug: before})
        client.force_login(staff_user)
        form = [pair for pair in open_form(client, url) if pair[0] != slug]
        form += [(slug, sent)] if sent is not None else []
        deactivate(template)

        response = submit(client, url, change(form, "kept", "new"))

        assert_asked(response, "new", label=slug)
        assert stored(record) == {"kept": "old", slug: before}
        agreement = agreed(shown_form(response), slug)
        assert submit(client, url, agreement).status_code == 302
        assert stored(record) == {"kept": "new", slug: before}


def _protected_field(facility, kind, place):
    """A field the person may not read and that the type of the page does not have."""
    by_type = place == "a protected type"
    template = FieldTemplate.objects.create(
        facility=facility,
        name="Synthetic secret label",
        slug="forged-key",
        field_type="select",
        options_json=OPTIONS,
        sensitivity="" if by_type else DocumentType.Sensitivity.HIGH,
    )
    if place != "no type":
        other = DocumentType.objects.create(facility=facility, entity_type=kind, name="Other type")
        DocumentTypeField.objects.create(document_type=other, field_template=template)
        if by_type:
            DocumentType.objects.filter(pk=other.pk).update(sensitivity=DocumentType.Sensitivity.HIGH)
    return template


def _answer(response):
    """Everything of a page with a question that the person or a script can tell apart."""
    [question] = re.findall(r'<section[^>]*data-testid="removed-fields".*?</section>', response.content.decode(), re.S)
    page = _Text(response.content.decode())
    # Two inputs are random in every answer.
    inputs = [pair for pair in shown_form(response) if pair[0] not in {"csrfmiddlewaretoken", "idempotency_key"}]
    return {"question": question, "text": page.text, "values": page.values, "inputs": inputs}


class TestRestrictedField:
    """The field exists, but the person may no longer read it."""

    @pytest.mark.parametrize("kind", KINDS)
    def test_new_record_asks_without_showing_the_value(self, client, make_type, new_form, kind):
        _document_type, [template] = make_type(kind, "text")
        url, form = new_form(kind)
        restrict(template)

        response = submit(client, url, with_values(form, kept="stays", text=TYPED))

        assert response.status_code == 200
        assert success_messages(response) == []
        assert not created(kind).exists()
        assert TYPED not in unescape(response.content.decode())
        assert _Text(response.content.decode()).alerts
        assert submit(client, url, agreed(shown_form(response), "text")).status_code == 302
        assert stored(created(kind).get()) == {"kept": "stays"}

    @pytest.mark.parametrize("kind", KINDS)
    def test_edit_gives_no_hint_at_the_stored_value(self, client, staff_user, make_type, make_record, kind):
        """A match, a miss and a record without a value get the same answer."""
        document_type, [template] = make_type(kind, "text")
        client.force_login(staff_user)
        model, answers = MODELS[kind], []
        record, url = make_record(document_type, {"kept": "old", "text": STORED})
        form = with_values(open_form(client, url), kept="new", text=STORED)
        restrict(template)
        held = model._base_manager.get(pk=record.pk).data_json
        for data in (held, held | {"text": "Another value"}, {"kept": held["kept"]}):
            model._base_manager.filter(pk=record.pk).update(data_json=data)
            before = model._base_manager.filter(pk=record.pk).values().get()
            response = submit(client, url, form)
            html = unescape(response.content.decode())
            assert STORED not in html
            assert "Another value" not in html
            assert response.status_code == 200
            # The warning about a change of type counts the stored values on every edit page.
            usual = _Text(client.get(url).content.decode()).alerts
            answers.append([text for text in _Text(html).alerts if text not in usual])
            assert answers[-1]
            assert model._base_manager.filter(pk=record.pk).values().get() == before
        assert answers[0] == answers[1] == answers[2]

    @pytest.mark.parametrize("kind", ["client", "case"])
    def test_type_restricted_while_editing_does_not_drop_every_input(
        self, client, staff_user, make_type, make_record, kind
    ):
        """The edit of the record itself stays allowed, only its details are out of reach."""
        document_type, _templates = make_type(kind, "text")
        record, url = make_record(document_type, {"kept": "old", "text": STORED})
        client.force_login(staff_user)
        form = with_values(open_form(client, url), kept="Second 4712", text=TYPED)
        DocumentType.objects.filter(pk=document_type.pk).update(sensitivity=DocumentType.Sensitivity.HIGH)

        response = submit(client, url, form)

        assert response.status_code == 200, success_messages(response)
        html = unescape(response.content.decode())
        assert not [value for value in (TYPED, "Second 4712", STORED) if value in html]
        assert {"kept", "text"} <= set(" ".join(_Text(html).alerts).split())
        assert stored(record) == {"kept": "old", "text": STORED}

    @pytest.mark.parametrize("kind", KINDS)
    def test_forged_name_of_a_restricted_field_is_not_explained(self, client, make_type, new_form, kind):
        """Nobody offered the field: neither its label nor its options may appear."""
        _document_type, [template] = make_type(kind, "select")
        template.name = "Synthetic secret label"
        template.save()
        restrict(template)
        url, form = new_form(kind)

        response = submit(
            client, url, [*with_values(form, kept="stays"), ("_offered_fields", "select"), ("select", "a")]
        )

        assert response.status_code == 200
        html = unescape(response.content.decode())
        assert "Synthetic secret label" not in html
        assert not created(kind).exists()

    @pytest.mark.parametrize("editing", [False, True], ids=["new", "edit"])
    @pytest.mark.parametrize("place", ["another type", "a protected type", "no type"])
    @pytest.mark.parametrize("kind", KINDS)
    def test_forged_name_does_not_tell_that_the_field_exists(
        self, client, facility, staff_user, make_type, make_record, new_form, kind, place, editing
    ):
        """A field that no type of the page has is answered like a name the facility does not know."""
        document_type, _templates = make_type(kind)
        if editing:
            _record, url = make_record(document_type, {"kept": "old"})
            client.force_login(staff_user)
            form = open_form(client, url)
        else:
            url, form = new_form(kind)
        # Later than the form: the creation page only selects a type by itself if there is no other.
        template = _protected_field(facility, kind, place)
        form = with_values(form, kept="stays")
        forged = [
            [*form, ("_offered_fields", template.slug), (template.slug, "a")],
            [*form, ("_withheld_fields", template.slug)],
        ]

        known = [_answer(submit(client, url, pairs)) for pairs in forged]
        template.delete()
        unknown = [_answer(submit(client, url, pairs)) for pairs in forged]

        assert known == unknown
        assert "Synthetic secret label" not in str(known)
        assert submit(client, url, agreed(known[0]["inputs"], "forged-key")).status_code == 302

    @pytest.mark.parametrize("kind", KINDS)
    def test_field_that_left_the_type_and_was_restricted_loses_nothing_silently(
        self, client, make_type, new_form, kind
    ):
        """Nothing in the request tells this from a forged name, so the page repeats what it was sent."""
        _document_type, [template] = make_type(kind, "text")
        url, form = new_form(kind)
        FieldTemplate.objects.filter(pk=template.pk).update(name="Synthetic secret label")
        template.refresh_from_db()
        unassign(template)
        restrict(template)

        response = submit(client, url, with_values(form, kept="stays", text=TYPED))

        assert_asked(response, TYPED, "stays")
        assert "Synthetic secret label" not in unescape(response.content.decode())
        assert not created(kind).exists()
        assert submit(client, url, agreed(shown_form(response), "text")).status_code == 302
        assert stored(created(kind).get()) == {"kept": "stays"}


class TestBetweenNoticeAndAgreement:
    @pytest.mark.parametrize("kind", KINDS)
    def test_second_removed_field_is_asked_about_too(self, client, make_type, new_form, kind):
        _document_type, [first, second] = make_type(kind, "text", "textarea")
        url, form = new_form(kind)
        deactivate(first)
        shown = shown_form(submit(client, url, with_values(form, kept="stays", text=TYPED, textarea="Second 4712")))
        deactivate(second)

        response = submit(client, url, agreed(shown, "text"))

        assert_asked(response, "Second 4712", "stays", label="textarea")
        assert not created(kind).exists()
        # The value the person already agreed to lose stays readable until the record is saved.
        assert_asked(response, TYPED)
        assert submit(client, url, agreed(shown_form(response), "text", "textarea")).status_code == 302
        assert stored(created(kind).get()) == {"kept": "stays"}

    @pytest.mark.parametrize("kind", KINDS)
    def test_field_that_returns_does_not_take_the_discarded_value(self, client, make_type, new_form, kind):
        """The agreement says without this value, and the page did not offer the field any more."""
        _document_type, [template] = make_type(kind, "text")
        url, form = new_form(kind)
        deactivate(template)
        shown = shown_form(submit(client, url, with_values(form, kept="stays", text=TYPED)))
        reactivate(template)

        assert submit(client, url, agreed(shown, "text")).status_code == 302

        assert TYPED not in stored(created(kind).get()).values()

    @pytest.mark.parametrize("kind", KINDS)
    def test_field_that_returns_takes_the_value_without_an_agreement(self, client, make_type, new_form, kind):
        _document_type, [template] = make_type(kind, "text")
        url, form = new_form(kind)
        deactivate(template)
        shown = shown_form(submit(client, url, with_values(form, kept="stays", text=TYPED)))
        reactivate(template)

        assert submit(client, url, shown).status_code == 302

        assert stored(created(kind).get()) == {"kept": "stays", "text": TYPED}

    @pytest.mark.parametrize("kind", KINDS)
    def test_agreement_for_another_field_does_not_count(self, client, make_type, new_form, kind):
        _document_type, [template] = make_type(kind, "text")
        url, form = new_form(kind)
        deactivate(template)

        response = submit(client, url, agreed(with_values(form, kept="stays", text=TYPED), "kept", "other"))

        assert_asked(response, TYPED, "stays")
        assert not created(kind).exists()


class TestAgreementCoversOnlyItsField:
    @pytest.mark.parametrize("kind", KINDS)
    def test_forged_agreement_for_a_present_field_changes_nothing(self, client, make_type, new_form, kind):
        make_type(kind, "text")
        url, form = new_form(kind)

        assert submit(client, url, agreed(with_values(form, kept="stays", text=TYPED), "text")).status_code == 302

        assert stored(created(kind).get()) == {"kept": "stays", "text": TYPED}

    @pytest.mark.parametrize("kind", KINDS)
    def test_hidden_value_is_asked_about_until_the_person_agrees(self, client, make_type, new_form, kind):
        """The page does not repeat the value, so it has to say that the question is still open."""
        _document_type, [template] = make_type(kind, "text")
        url, form = new_form(kind)
        restrict(template)
        shown = shown_form(submit(client, url, with_values(form, kept="stays", text=TYPED)))

        repeated = submit(client, url, shown)

        assert_asked(repeated, "stays")
        assert not created(kind).exists()
        # Not shown and not stored: once the person may read the field again, the page still asks.
        template.sensitivity = ""
        template.save()
        repeated = submit(client, url, shown_form(repeated))
        assert_asked(repeated, "stays")
        assert not created(kind).exists()

    @pytest.mark.parametrize("kind", ["event", "client", "case"])
    def test_file_is_asked_about_until_the_person_agrees(self, client, staff_user, make_type, make_record, kind):
        document_type, [template] = make_type(kind, "file")
        record, url = make_record(document_type, {"kept": "old"})
        client.force_login(staff_user)
        form = open_form(client, url)
        deactivate(template)
        shown = shown_form(client.post(url, {**list_values(form), "kept": "new", "file": upload()}))

        repeated = submit(client, url, shown)

        assert_asked(repeated, "scan.pdf", "new", label="file")
        assert submit(client, url, agreed(shown_form(repeated), "file")).status_code == 302
        assert stored(record) == {"kept": "new"}

    @pytest.mark.parametrize("kind", KINDS)
    def test_required_field_that_returns_is_shown_again(self, client, make_type, new_form, kind):
        """It cannot stay empty, so the agreement does not hold and the value is back in its place."""
        _document_type, [template] = make_type(kind, "text", is_required=True)
        url, form = new_form(kind)
        deactivate(template)
        shown = shown_form(submit(client, url, with_values(form, kept="stays", text=TYPED)))
        reactivate(template)

        response = submit(client, url, agreed(shown, "text"))

        assert response.status_code == 200
        assert not created(kind).exists()
        again = shown_form(response)
        assert [value for name, value in again if name == "text"] == [TYPED]
        assert submit(client, url, again).status_code == 302
        assert stored(created(kind).get()) == {"kept": "stays", "text": TYPED}

    @pytest.mark.parametrize("kind", KINDS)
    def test_selection_travels_with_every_option(self, client, make_type, new_form, kind):
        _document_type, [template] = make_type(kind, "multi_select")
        url, form = new_form(kind)
        deactivate(template)
        response = submit(client, url, with_values(form, kept="stays", multi_select=["a", "b"]))
        # The options are shown with their labels.
        assert_asked(response, "A", "B", label="multi-select")
        reactivate(template)

        assert submit(client, url, shown_form(response)).status_code == 302

        assert stored(created(kind).get()) == {"kept": "stays", "multi-select": ["a", "b"]}


class TestRestrictedWhileTheServiceRefuses:
    """The service refuses the save, and the field is restricted before the page is built again.

    The form of the request still has the field. The page may name neither the field nor the
    value, and it asks about the value it does not show any more.
    """

    LABEL, LIMIT = "Synthetic secret label", "Synthetic limit 20"
    #: The arguments of the error: at the field, or about the record as a whole.
    REFUSALS = {"at the field": ({"text": LIMIT},), "elsewhere": ("Synthetic refusal", "case_closed")}

    @pytest.fixture
    def refused_page(self, client, staff_user, make_type, make_record, new_form, monkeypatch):
        """Send a page whose save is refused; returns the answer and its address."""

        def send(kind, editing, refusal, **headers):
            document_type, [template] = make_type(kind, "text")
            FieldTemplate.objects.filter(pk=template.pk).update(name=self.LABEL)
            template.refresh_from_db()
            if editing:
                _record, url = make_record(document_type, {"kept": "old"})
                client.force_login(staff_user)
                form = open_form(client, url)
            else:
                url, form = new_form(kind)

            def refuse(*args, **kwargs):
                if path != "core.views.workitem_actions.create_workitem":
                    restrict(template)
                raise ValidationError(*self.REFUSALS[refusal])

            @contextmanager
            def atomic():
                # This view undoes what happens in its transaction, so the field is restricted after it.
                try:
                    with transaction.atomic():
                        yield
                finally:
                    restrict(template)

            path = (SERVICES if editing else CREATE_SERVICES)[kind]
            with monkeypatch.context() as patched:
                patched.setattr(path, refuse)
                if kind == "workitem" and not editing:
                    patched.setattr("core.views.workitem_actions.transaction", SimpleNamespace(atomic=atomic))
                response = submit(client, url, with_values(form, kept="stays", text=TYPED), **headers)
            assert FieldTemplate.objects.get(pk=template.pk).sensitivity == DocumentType.Sensitivity.HIGH
            html = unescape(response.content.decode())
            assert not [text for text in (TYPED, self.LABEL, self.LIMIT) if text in html]
            return response, url

        return send

    @pytest.mark.parametrize("refusal", REFUSALS)
    @pytest.mark.parametrize("editing", [False, True], ids=["new", "edit"])
    @pytest.mark.parametrize("kind", ["workitem", "episode"])
    def test_page_names_neither_the_field_nor_the_value(self, client, refused_page, kind, editing, refusal):
        response, url = refused_page(kind, editing, refusal)

        assert_asked(response, "stays")
        assert ("_withheld_fields", "text") in shown_form(response)
        assert submit(client, url, agreed(shown_form(response), "text")).status_code == 302
        [saved] = [record for record in MODELS[kind]._base_manager.all() if record.data_json]
        assert stored(saved) == {"kept": "stays"}

    @pytest.mark.parametrize("editing", [False, True], ids=["new", "edit"])
    def test_device_learns_only_that_the_entry_was_refused(self, refused_page, editing):
        response, _url = refused_page("workitem", editing, "at the field", HTTP_ACCEPT="application/json")

        assert response.status_code == 422
        assert list(response.json()["errors"]) == ["__all__"]


class TestTypeDeletedMeanwhile:
    """The type itself is gone before the service reads it; only a new record can lose it."""

    @pytest.mark.parametrize("refusal", [None, ("Synthetic refusal", "case_closed")], ids=["values", "service"])
    @pytest.mark.parametrize("kind", ["workitem", "episode", "client", "case"])
    def test_every_value_is_asked_about(self, client, make_type, new_form, monkeypatch, kind, refusal):
        document_type, _templates = make_type(kind, "text")
        url, form = new_form(kind)
        service = import_string(CREATE_SERVICES[kind])

        def save_later(*args, **kwargs):
            DocumentType.objects.filter(pk=document_type.pk).delete()
            if refusal:
                raise ValidationError(*refusal)
            return service(*args, **kwargs)

        monkeypatch.setattr(CREATE_SERVICES[kind], save_later)

        response = submit(client, url, with_values(form, kept="stays", text=TYPED))

        assert response.status_code == 200
        assert success_messages(response) == []
        page = _Text(response.content.decode())
        assert {"stays", TYPED} <= {*page.text, *page.values}
        assert not created(kind).exists()


class TestVersionConflictAfterTheAgreement:
    @pytest.mark.parametrize("kind", ["event", "episode", "client", "case"])
    def test_every_input_stays_on_the_page(self, client, staff_user, make_type, make_record, kind):
        document_type, [template] = make_type(kind, "text")
        record, url = make_record(document_type, {"kept": "old", "text": STORED})
        client.force_login(staff_user)
        form = open_form(client, url)
        deactivate(template)
        assert submit(client, url, change(open_form(client, url), "kept", "theirs")).status_code == 302
        open_form(client, url)  # shows the message about the other save

        # The page asks about the field first, the other version comes after it.
        asked = submit(client, url, with_values(form, kept="mine", text=TYPED))
        assert_asked(asked, TYPED, "mine")
        response = submit(client, url, agreed(shown_form(asked), "text"))

        shown = shown_form(response)
        assert [value for name, value in shown if name == "kept"] == ["mine"]
        assert ("text", TYPED) in shown
        assert (DISCARDED, "text") in shown
        assert stored(record) == {"kept": "theirs", "text": STORED}


class TestPageAndAnswer:
    @pytest.mark.parametrize("kind", KINDS)
    def test_scripted_submission_gets_the_same_answer(self, client, staff_user, make_type, make_record, kind):
        document_type, [template] = make_type(kind, "text")
        record, url = make_record(document_type, {"kept": "old", "text": STORED})
        client.force_login(staff_user)
        form = with_values(open_form(client, url), kept="new", text=TYPED)
        deactivate(template)

        plain, scripted = submit(client, url, form), submit(client, url, form, HTTP_HX_REQUEST="true")

        for response in (plain, scripted):
            assert_asked(response, TYPED, "new")
            html = response.content.decode()
            [section] = re.findall(r"<section[^>]*data-testid=\"removed-fields\"[^>]*>", html)
            assert "autofocus" in section and 'tabindex="-1"' in section and "data-hx-focus" in section
            # A required box would keep the person from saving once the field is back.
            [box] = re.findall(r'<input type="checkbox" name="_discarded_fields" value="text"[^>]*>', html)
            assert "required" not in box
        assert stored(record) == {"kept": "old", "text": STORED}
        saved = submit(client, url, agreed(shown_form(scripted), "text"), HTTP_HX_REQUEST="true")
        assert saved.status_code in {200, 204, 302}
        assert stored(record) == {"kept": "new", "text": STORED}

    @pytest.mark.parametrize("kind", KINDS)
    def test_page_from_before_the_update_is_saved_as_before(self, client, make_type, new_form, kind):
        _document_type, [template] = make_type(kind, "text")
        url, form = new_form(kind)
        deactivate(template)
        older = [pair for pair in with_values(form, kept="stays", text=TYPED) if pair[0] != "_offered_fields"]

        assert submit(client, url, older).status_code == 302

        assert stored(created(kind).get()) == {"kept": "stays"}

    @pytest.mark.parametrize("kind", KINDS)
    def test_edit_page_from_before_the_update_is_saved_as_before(
        self, client, staff_user, make_type, make_record, kind
    ):
        document_type, [template] = make_type(kind, "text")
        record, url = make_record(document_type, {"kept": "old", "text": STORED})
        client.force_login(staff_user)
        form = with_values(open_form(client, url), kept="new", text=TYPED)
        deactivate(template)

        assert submit(client, url, [pair for pair in form if pair[0] != "_offered_fields"]).status_code == 302

        assert stored(record) == {"kept": "new", "text": STORED}

    @pytest.mark.parametrize("kind", KINDS)
    def test_field_that_moved_to_a_protected_type_is_named_by_its_key(
        self, client, facility, make_type, new_form, kind
    ):
        """The person entered the value here, but the current label belongs to a type they may not read."""
        _document_type, [template] = make_type(kind, "text")
        url, form = new_form(kind)
        FieldTemplate.objects.filter(pk=template.pk).update(name="Synthetic secret label")
        unassign(template)
        protected = DocumentType.objects.create(facility=facility, entity_type=kind, name="Protected type")
        DocumentTypeField.objects.create(document_type=protected, field_template=template)
        DocumentType.objects.filter(pk=protected.pk).update(sensitivity=DocumentType.Sensitivity.HIGH)

        response = submit(client, url, with_values(form, kept="stays", text=TYPED))

        assert_asked(response, TYPED, "stays")
        assert "Synthetic secret label" not in unescape(response.content.decode())


@pytest.mark.parametrize("kind", KINDS)
def test_emptied_zero_is_a_value(client, staff_user, make_type, make_record, kind):
    document_type, [template] = make_type(kind, "number")
    record, url = make_record(document_type, {"kept": "old", "number": 0})
    client.force_login(staff_user)
    form = change(open_form(client, url), "number", "")
    deactivate(template)

    assert_asked(submit(client, url, change(form, "kept", "new")), "new", label="number")

    assert stored(record) == {"kept": "old", "number": 0}


@pytest.mark.parametrize("remove", [*REMOVALS, restrict])
@pytest.mark.parametrize("kind", KINDS)
def test_the_value_stays_out_of_the_log(client, make_type, new_form, caplog, kind, remove):
    _document_type, [template] = make_type(kind, "text")
    url, form = new_form(kind)
    remove(template)
    with caplog.at_level(logging.DEBUG):
        submit(client, url, with_values(form, kept="stays", text=TYPED))
    assert TYPED not in caplog.text
    assert "stays" not in caplog.text


class TestPersonOrCaseRestrictedWhileEdited:
    """A field of a person or a case is restricted while the record is edited.

    Every path compares the stored value of the field, read back decrypted, and the
    staff member edits with a role below the new protection. What may go is the
    person's own input, never a value the record holds.
    """

    LABEL, LIMIT = "Synthetic secret label", "Synthetic limit 20"
    #: How the service refuses: at the field, about the record, or because another save came first.
    REFUSALS = {
        "at the field": ({"text": LIMIT},),
        "elsewhere": ("Synthetic refusal",),
        "other version": None,
    }

    @pytest.fixture
    def edit(self, client, staff_user, make_type, make_record):
        """A stored record with a value in ``text`` and its edit page, as a staff member sees it."""

        def make(kind):
            document_type, [template] = make_type(kind, "text")
            FieldTemplate.objects.filter(pk=template.pk).update(name=self.LABEL)
            template.refresh_from_db()
            record, url = make_record(document_type, {"kept": "old", "text": STORED})
            client.force_login(staff_user)
            assert not staff_user.is_lead_or_admin
            return SimpleNamespace(document_type=document_type, template=template, record=record, url=url)

        return make

    @staticmethod
    def protect(page, what):
        if what == "field":
            restrict(page.template)
        else:
            DocumentType.objects.filter(pk=page.document_type.pk).update(sensitivity=DocumentType.Sensitivity.HIGH)

    @staticmethod
    def hidden(response):
        html = unescape(response.content.decode())
        return [text for text in (TYPED, STORED, TestPersonOrCaseRestrictedWhileEdited.LABEL) if text in html]

    @pytest.mark.parametrize("kind", ["client", "case"])
    def test_page_opened_after_the_restriction_keeps_the_stored_value(self, client, edit, kind):
        page = edit(kind)
        restrict(page.template)
        form = open_form(client, page.url)
        assert "text" not in dict(form)

        assert submit(client, page.url, change(form, "kept", "new")).status_code == 302

        assert stored(page.record) == {"kept": "new", "text": STORED}

    @pytest.mark.parametrize("value", [TYPED, "", STORED], ids=["typed", "emptied", "untouched"])
    @pytest.mark.parametrize("kind", ["client", "case"])
    def test_page_opened_before_the_restriction_keeps_the_stored_value(self, client, edit, kind, value):
        page = edit(kind)
        form = with_values(open_form(client, page.url), kept="new", text=value)
        restrict(page.template)

        response = submit(client, page.url, form)

        assert self.hidden(response) == []
        if response.status_code == 200:
            # Asked about the field: nothing is saved yet.
            assert stored(page.record) == {"kept": "old", "text": STORED}
            response = submit(client, page.url, agreed(shown_form(response), "text"))
        assert response.status_code == 302
        assert stored(page.record) == {"kept": "new", "text": STORED}

    @pytest.mark.parametrize("value", [TYPED, ""], ids=["typed", "emptied"])
    @pytest.mark.parametrize("kind", ["client", "case"])
    def test_restricted_between_the_form_and_the_service_keeps_the_stored_value(
        self, client, edit, monkeypatch, kind, value
    ):
        """The view read the field as visible; the restriction is committed before the service takes its lock."""
        page = edit(kind)
        form = with_values(open_form(client, page.url), kept="new", text=value)

        @contextmanager
        def atomic():
            restrict(page.template)
            with transaction.atomic():
                yield

        monkeypatch.setattr("core.views._owner_update.transaction", SimpleNamespace(atomic=atomic))

        response = submit(client, page.url, form)

        assert self.hidden(response) == []
        assert stored(page.record)["text"] == STORED, (response.status_code, success_messages(response))

    @pytest.fixture
    def refused_edit(self, client, edit, monkeypatch):
        """Send an edit the service refuses; the protection rises before the page is built again."""

        def send(kind, refusal, what="field"):
            page = edit(kind)
            form = with_values(open_form(client, page.url), kept="stays", text=TYPED)
            expected = {"kept": "old", "text": STORED}
            if self.REFUSALS[refusal] is None:
                # Another member of staff saves first; the service then refuses the older page.
                other = change(open_form(client, page.url), "kept", "theirs")
                assert submit(client, page.url, other).status_code == 302
                open_form(client, page.url)  # shows the message about the other save
                expected["kept"] = "theirs"

            @contextmanager
            def atomic():
                # The view undoes what happens in its transaction, so the protection rises after it.
                try:
                    with transaction.atomic():
                        yield
                finally:
                    self.protect(page, what)

            def refuse(*args, **kwargs):
                raise ValidationError(*self.REFUSALS[refusal])

            with monkeypatch.context() as patched:
                patched.setattr("core.views._owner_update.transaction", SimpleNamespace(atomic=atomic))
                if self.REFUSALS[refusal] is not None:
                    patched.setattr(SERVICES[kind], refuse)
                response = submit(client, page.url, form)
            assert stored(page.record) == expected
            assert self.hidden(response) == []
            assert self.LIMIT not in unescape(response.content.decode())
            return response, page

        return send

    @pytest.mark.parametrize("what", ["field", "type"])
    @pytest.mark.parametrize("refusal", REFUSALS)
    @pytest.mark.parametrize("kind", ["client", "case"])
    def test_page_shown_after_the_refusal_keeps_the_stored_value(self, client, refused_edit, kind, refusal, what):
        """Sending the page as it came back does not touch the restricted value."""
        response, page = refused_edit(kind, refusal, what=what)

        # Without its type the page has no detail field; the form is found by a main field.
        main = "kept" if what == "field" else {"client": "pseudonym", "case": "title"}[kind]
        again = submit(client, page.url, shown_form(response, name=main))

        assert again.status_code in {200, 302}
        assert stored(page.record)["text"] == STORED


@pytest.mark.parametrize("kind", ["event", "workitem", "episode"])
def test_emptied_field_restricted_before_the_service_keeps_the_stored_value(
    client, staff_user, make_type, make_record, monkeypatch, kind
):
    """A contact, a task or an episode: the field is restricted after the view read it as visible.

    The service then writes for a person who may no longer see the field. An
    emptied input must not clear what the record holds. The field is encrypted
    already, so the restriction leaves the stored data as it is and no check of
    the form state refuses the save.
    """
    document_type, [template] = make_type(kind, "text", is_encrypted=True)
    record, url = make_record(document_type, {"kept": "old", "text": STORED})
    client.force_login(staff_user)
    assert not staff_user.is_lead_or_admin
    form = with_values(open_form(client, url), kept="new", text="")
    service = import_string(SERVICES[kind])

    def save_later(*args, **kwargs):
        restrict(template)
        return service(*args, **kwargs)

    monkeypatch.setattr(SERVICES[kind], save_later)

    response = submit(client, url, form)

    assert STORED not in unescape(response.content.decode())
    assert stored(record) == {"kept": "new", "text": STORED}, (response.status_code, success_messages(response))


@pytest.mark.parametrize("kind", ["workitem", "episode", "client", "case"])
def test_type_change_with_a_field_restricted_before_the_service_keeps_the_stored_value(
    client, staff_user, make_type, make_record, monkeypatch, kind
):
    """The edit also changes the type; the field is restricted after the view read it as visible.

    The edit form refuses a type change that would drop a value the person may
    not read. The service refuses it the same way, so an emptied input does not
    clear what the record holds and the page names no value.
    """
    document_type, [template] = make_type(kind, "text", is_encrypted=True)
    other = DocumentType.objects.create(
        facility=document_type.facility,
        entity_type=kind,
        name="Synthetic other type",
        sensitivity=document_type.sensitivity,
    )
    for assignment in document_type.fields.all():
        DocumentTypeField.objects.create(
            document_type=other, field_template=assignment.field_template, sort_order=assignment.sort_order
        )
    record, url = make_record(document_type, {"kept": "old", "text": STORED})
    client.force_login(staff_user)
    assert not staff_user.is_lead_or_admin
    form = with_values(change(open_form(client, url), "document_type", str(other.pk)), kept="new", text="")
    service = import_string(SERVICES[kind])

    def save_later(*args, **kwargs):
        restrict(template)
        return service(*args, **kwargs)

    monkeypatch.setattr(SERVICES[kind], save_later)

    response = submit(client, url, form)

    assert stored(record) == {"kept": "old", "text": STORED}, (response.status_code, success_messages(response))
    assert type(record).objects.filter(pk=record.pk, document_type=document_type).exists()
    assert response.status_code == 200
    page = _Text(response.content.decode())
    assert "Keine Berechtigung für diesen Dokumentationstyp." in " ".join(page.text)
    assert STORED not in unescape(response.content.decode())
