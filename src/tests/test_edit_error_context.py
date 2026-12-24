"""Shared edit error presentation must disclose only permitted fields."""

from types import SimpleNamespace

import pytest
from django import forms
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import QueryDict
from django.template.loader import render_to_string
from django.utils import translation
from django.utils.datastructures import MultiValueDict

from core.views._edit_errors import edit_error_context, is_version_conflict


@pytest.mark.parametrize("code", ["version_conflict", "invalid_token", "missing_token"])
def test_version_errors_are_conflicts(code):
    assert is_version_conflict(ValidationError("Conflict", code=code))


def test_field_error_is_not_a_version_conflict():
    assert not is_version_conflict(ValidationError({"note": "Invalid"}))


def test_comparison_uses_filtered_forms_and_marks_differences():
    own = forms.Form({"note": "Own draft", "secret": "Posted secret"})
    own.fields["note"] = forms.CharField(label="Note")
    current = forms.Form(initial={"note": "Server draft", "secret": "Server secret"})
    current.fields["note"] = forms.CharField(label="Note")
    context = edit_error_context(
        ValidationError("Conflict", code="version_conflict"),
        own,
        current_forms=[(own, current)],
        current_version="fresh",
        current_form_state="fresh-state",
    )
    html = render_to_string("core/partials/_edit_conflict.html", context)
    assert "Aktueller Stand" in html
    assert "Server draft" in html
    assert "Abweichend" in html
    assert "bewusst erneut speichern" in html
    assert "secret" not in html
    assert "Posted secret" not in html
    assert "Server secret" not in html
    assert context["expected_updated_at"] == "fresh"
    assert context["form_state_token"] == "fresh-state"


def test_other_errors_do_not_refresh_tokens_or_show_server_state():
    own = forms.Form({"note": "Own draft"})
    own.fields["note"] = forms.CharField()
    context = edit_error_context(ValidationError({"note": "Invalid"}), own)
    assert own["note"].value() == "Own draft"
    assert own.has_error("note")
    assert "expected_updated_at" not in context
    assert "form_state_token" not in context
    assert not context["has_edit_conflict"]
    assert "Aktueller Stand" not in render_to_string("core/partials/_edit_conflict.html", context)


def test_replacement_upload_requires_file_reselection():
    own = forms.Form(
        {},
        MultiValueDict({"attachment__replace__entry": [SimpleUploadedFile("scan.pdf", b"pdf")]}),
    )
    own.fields["attachment"] = forms.FileField(label="Attachment", required=False)
    context = edit_error_context(ValidationError("Rejected"), own)
    assert context["file_reselection_fields"] == ["Attachment"]


def test_distinct_choice_values_with_equal_labels_are_marked():
    own = forms.Form({"selection": "one"})
    own.fields["selection"] = forms.ChoiceField(choices=[("one", "Same label"), ("two", "Same label")])
    current = forms.Form(initial={"selection": "two"})
    current.fields["selection"] = own.fields["selection"]
    context = edit_error_context(
        ValidationError("Conflict", code="version_conflict"),
        own,
        current_forms=[(own, current)],
        current_version="fresh",
    )
    assert context["edit_conflict_rows"][0]["differs"]


def _dynamic_form(document_type, data=None, **fields):
    form = forms.Form(data, initial={name: "Server" for name in fields})
    form.fields.update(fields)
    form.document_type = document_type
    return form


@pytest.mark.parametrize(
    ("own_type", "differs"), [("same", False), ("other", True), (None, True)], ids=["same", "other", "removed"]
)
def test_field_the_own_form_did_not_offer_differs_only_if_its_value_is_lost(own_type, differs):
    """Saving keeps such a value (Refs #3374), but a change of the type drops it."""
    current = _dynamic_form("same", note=forms.CharField(), flag=forms.BooleanField())
    context = edit_error_context(
        ValidationError("Conflict", code="version_conflict"),
        _dynamic_form(own_type, {}),
        current_forms=[(_dynamic_form(own_type, {}), current)],
        current_version="fresh",
    )
    assert [(row["value"], row["differs"]) for row in context["edit_conflict_rows"]] == [("Server", differs)] * 2


def test_without_an_own_form_every_value_is_kept():
    """The type was locked when the edit was sent, so there is no own form of its fields."""
    context = edit_error_context(
        ValidationError("Conflict", code="version_conflict"),
        None,
        current_forms=[(None, _dynamic_form("same", note=forms.CharField()))],
        current_version="fresh",
    )
    assert [row["differs"] for row in context["edit_conflict_rows"]] == [False]


def test_field_only_the_own_form_offers_still_differs():
    context = edit_error_context(
        ValidationError("Conflict", code="version_conflict"),
        None,
        current_forms=[(_dynamic_form("same", {"note": "Own"}, note=forms.CharField()), _dynamic_form("same"))],
        current_version="fresh",
    )
    assert [row["differs"] for row in context["edit_conflict_rows"]] == [True]


def _differs(own, current):
    context = edit_error_context(
        ValidationError("Conflict", code="version_conflict"),
        None,
        current_forms=[(own, current)],
        current_version="fresh",
    )
    [row] = context["edit_conflict_rows"]
    return row["differs"]


@pytest.mark.parametrize(
    ("value", "differs"),
    [(None, False), ("", False), ([], False), ("Server", True), (0, True), (False, True)],
    ids=["none", "empty", "empty-list", "text", "zero", "false"],
)
def test_lost_field_differs_only_if_it_shows_a_value(value, differs):
    current = _dynamic_form("same", note=forms.Field())
    current.initial["note"] = value
    assert _differs(_dynamic_form("other", {}), current) is differs


@pytest.mark.parametrize(
    ("field", "value", "differs"),
    [
        (forms.CharField(), "", False),
        (forms.CharField(), "  ", False),
        (forms.CharField(), "False", True),
        (forms.IntegerField(), "0", True),
        (forms.IntegerField(), "no number", True),
        (forms.BooleanField(), None, False),
        (forms.BooleanField(), "on", True),
        (forms.MultipleChoiceField(choices=[("a", "A")]), None, False),
        (forms.MultipleChoiceField(choices=[("a", "A")]), ["a"], True),
    ],
)
def test_field_only_the_own_form_has_differs_only_if_it_is_filled(field, value, differs):
    data = QueryDict(mutable=True)
    if value is not None:
        data.setlist("note", value if isinstance(value, list) else [value])
    assert _differs(_dynamic_form("other", data, note=field), _dynamic_form("same")) is differs


UPLOAD = SimpleUploadedFile("scan.pdf", b"pdf")


@pytest.mark.parametrize(
    ("data", "files", "differs"),
    [
        ({}, {}, False),
        ({}, {"note": [UPLOAD]}, True),
        ({}, {"note__replace__current": [UPLOAD]}, True),
        ({}, {"note__replace__gone": [UPLOAD]}, False),
        ({"note__remove": "gone, current"}, {}, True),
        ({"note__remove": "gone"}, {}, False),
    ],
    ids=["unchanged", "added", "replaced", "replaced-gone", "removed", "removed-gone"],
)
def test_files_differ_only_if_the_own_edit_changes_them(data, files, differs):
    """An action on a file that is not there any more does nothing when it is saved."""
    own = _dynamic_form("same", data, note=forms.FileField())
    own.files = MultiValueDict(files)
    current = _dynamic_form("same", note=forms.FileField())
    current._existing_file_slugs = {"note"}
    current._edit_attachments = {"note": [{"entry_id": "current", "filename": "old.pdf", "size": "1 KB"}]}
    assert _differs(own, current) is differs


def _checkbox_rows(stored, sent):
    """Comparison of a checkbox of a documentation type, as in every form with such fields."""
    template = SimpleNamespace(field_type="boolean", options_json=[])
    own = _dynamic_form("same", {"flag": "on"} if sent else {}, flag=forms.BooleanField(label="Flag", required=False))
    current = forms.Form(initial=stored)
    current.fields["flag"] = forms.BooleanField(label="Flag", required=False)
    current.document_type = "same"
    own._field_templates = current._field_templates = {"flag": template}
    context = edit_error_context(
        ValidationError("Conflict", code="version_conflict"),
        None,
        current_forms=[(own, current)],
        current_version="fresh",
    )
    return [(row["label"], str(row["value"]), row["differs"]) for row in context["edit_conflict_rows"]]


@pytest.mark.parametrize("sent", [True, False])
@pytest.mark.parametrize(
    ("language", "stored", "shown"),
    [("de", True, "Ja"), ("de", False, "Nein"), ("en", True, "Yes"), ("en", False, "No")],
)
def test_a_checkbox_reads_as_on_the_page_of_the_record(language, stored, shown, sent):
    with translation.override(language):
        assert _checkbox_rows({"flag": stored}, sent) == [("Flag", shown, stored != sent)]


def test_a_checkbox_without_a_stored_value_stays_empty():
    """The page of the record leaves such a field out."""
    assert [row[:2] for row in _checkbox_rows({}, True)] == [("Flag", "—")]
