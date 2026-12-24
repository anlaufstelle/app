"""A refused account leaves the stored one selected in the edit form (Refs #3356).

The form refuses an account that may no longer take the case or the task. None
of the options was selected after that, so the browser showed the empty one,
and saving again removed the stored account without a word.
"""

import re
from html import unescape
from unittest.mock import patch

import pytest
from django.urls import reverse

from core.models import AuditLog, User, WorkItem
from core.services.attachments import stage_attachment_uploads
from core.services.case import update_workitem
from tests._standard_text import text_fields
from tests.test_moved_account_in_edit_forms import CASE, TASK, _url, _values, both_kinds, visit  # noqa: F401
from tests.test_rls_functional import rls_test_role  # noqa: F401

pytestmark = pytest.mark.django_db

UNAVAILABLE = "Bitte eine verfügbare Fachkraft auswählen."


@pytest.fixture
def stored(facility):
    return User.objects.create_user(username="stored-account", facility=facility, role=User.Role.STAFF)


@pytest.fixture
def chosen(facility):
    """Offered when the page is opened."""
    return User.objects.create_user(username="chosen-account", facility=facility, role=User.Role.STAFF)


@pytest.fixture
def record(kind, facility, client_identified, staff_user, stored):
    fields = {"facility": facility, "client": client_identified, "title": "Stored title", "created_by": staff_user}
    if kind is CASE:
        fields |= text_fields(facility, "Stored text", entity="case")
    return kind.model.objects.create(**fields, **{kind.field: stored})


def _options(kind, response):
    """The values the page offers, and the one a browser submits: the first if none is selected."""
    select = re.search(rf'<select name="{kind.field}".*?</select>', response.content.decode(), re.DOTALL).group()
    options = re.findall(r'<option value="(\d*)"( selected)?>', select)
    offered = [value for value, _selected in options]
    return offered, next((value for value, selected in options if selected), offered[0])


def _field_errors(kind, response):
    page = response.content.decode()
    listed = re.search(rf'<ul id="id_{kind.field}-error".*?</ul>', page, re.DOTALL)
    return [unescape(text) for text in re.findall(r"<li>(.*?)</li>", listed.group())] if listed else []


def _deactivated(account, second_facility):
    User.objects.filter(pk=account.pk).update(is_active=False)


def _moved(account, second_facility):
    User.objects.filter(pk=account.pk).update(facility=second_facility)


def _promoted(account, second_facility):
    User.objects.filter(pk=account.pk).update(role=User.Role.SUPER_ADMIN)


def _deleted(account, second_facility):
    account.delete()


@both_kinds
@pytest.mark.parametrize("change", [_deactivated, _moved, _promoted, _deleted])
def test_the_stored_account_stays_selected(kind, record, stored, chosen, change, second_facility, visit):  # noqa: F811
    page = visit(_url(kind, record))
    values = _values(kind, record, page, title="Changed title", **{kind.field: str(chosen.pk)})
    change(chosen, second_facility)

    refused = visit(_url(kind, record), values)

    assert refused.status_code == 200
    assert list(refused.context["form"].errors) == [kind.field]
    assert len(_field_errors(kind, refused)) == 1
    offered, selected = _options(kind, refused)
    assert values[kind.field] not in offered

    again = _values(kind, record, refused, **{kind.field: selected})
    assert again["title"] == "Changed title"
    assert visit(_url(kind, record), again).status_code == 302
    record.refresh_from_db()
    assert (record.title, getattr(record, kind.field)) == ("Changed title", stored)
    assert kind.field not in AuditLog.objects.get(action=kind.entry).detail["changed_fields"]


@both_kinds
@pytest.mark.parametrize("change", [_deactivated, _moved])
def test_a_stored_account_that_may_not_be_chosen_again_stays_too(
    kind,
    record,
    stored,
    chosen,
    change,
    second_facility,
    visit,  # noqa: F811
):
    change(stored, second_facility)
    page = visit(_url(kind, record))
    _deactivated(chosen, second_facility)

    refused = visit(_url(kind, record), _values(kind, record, page, **{kind.field: str(chosen.pk)}))

    assert _options(kind, refused)[1] == str(stored.pk)


@both_kinds
@pytest.mark.parametrize("submitted", ["999999999", "not-a-number"])
def test_a_number_that_names_nobody(kind, record, stored, submitted, visit):  # noqa: F811
    page = visit(_url(kind, record))

    refused = visit(_url(kind, record), _values(kind, record, page, **{kind.field: submitted}))

    assert list(refused.context["form"].errors) == [kind.field]
    assert _options(kind, refused)[1] == str(stored.pk)


@both_kinds
def test_without_a_stored_account_none_is_selected(kind, record, chosen, second_facility, visit):  # noqa: F811
    kind.model.objects.update(**{kind.field: None})
    page = visit(_url(kind, record))
    _deactivated(chosen, second_facility)

    refused = visit(_url(kind, record), _values(kind, record, page, **{kind.field: str(chosen.pk)}))

    assert _options(kind, refused)[1] == ""


@both_kinds
@pytest.mark.parametrize("choice", ["another account", "nobody"])
def test_a_valid_choice_survives_the_error_of_another_field(kind, record, chosen, choice, visit):  # noqa: F811
    value = str(chosen.pk) if choice == "another account" else ""
    page = visit(_url(kind, record))

    refused = visit(_url(kind, record), _values(kind, record, page, title="", **{kind.field: value}))

    assert list(refused.context["form"].errors) == ["title"]
    assert _options(kind, refused)[1] == value


@both_kinds
def test_a_new_record_has_no_account_to_fall_back_to(kind, record, chosen, second_facility, visit):  # noqa: F811
    url = reverse(f"core:{kind.route}_create")
    values = _values(kind, record, visit(_url(kind, record)), client=str(record.client_id))
    _deactivated(chosen, second_facility)

    refused = visit(url, values | {kind.field: str(chosen.pk)})

    assert list(refused.context["form"].errors) == [kind.field]
    offered, selected = _options(kind, refused)
    assert str(chosen.pk) not in offered
    assert selected == ""


@pytest.fixture
def refused_by_the_service(monkeypatch, chosen, second_facility):
    """The account is deactivated after the check of the form and before the one of the service."""

    def meanwhile(*args, **kwargs):
        _deactivated(chosen, second_facility)
        return stage_attachment_uploads(*args, **kwargs)

    monkeypatch.setattr("core.views._owner_update.stage_attachment_uploads", meanwhile)


@pytest.mark.parametrize("kind", [CASE], ids=["case"])
@pytest.mark.usefixtures("refused_by_the_service")
def test_the_service_refuses_the_chosen_lead(kind, record, stored, chosen, client, staff_user):
    client.force_login(staff_user)
    page = client.get(_url(kind, record))

    refused = client.post(_url(kind, record), _values(kind, record, page, lead_user=str(chosen.pk)))

    assert _field_errors(kind, refused) == [UNAVAILABLE]
    assert refused.content.decode().count(UNAVAILABLE) == 1
    offered, selected = _options(kind, refused)
    assert str(chosen.pk) not in offered
    assert selected == str(stored.pk)


@pytest.mark.parametrize("kind", [CASE], ids=["case"])
@pytest.mark.usefixtures("refused_by_the_service")
def test_the_refusal_after_an_htmx_submission_names_the_reason(kind, record, chosen, client, staff_user):
    """That answer opens the page again without the field error, so the message has to say it."""
    client.force_login(staff_user)
    values = _values(kind, record, client.get(_url(kind, record)), lead_user=str(chosen.pk))

    refused = client.post(_url(kind, record), values, HTTP_HX_REQUEST="true", follow=True)

    assert [str(message) for message in refused.context["messages"]] == [UNAVAILABLE]
    assert _field_errors(kind, refused) == []


def test_the_service_refuses_the_chosen_recipient(facility, stored, chosen, second_facility, client, staff_user):
    """The refusal is above the form, which keeps the input, and the stored account is selected."""
    task = WorkItem.objects.create(facility=facility, title="Stored", created_by=staff_user, assigned_to=stored)
    client.force_login(staff_user)
    page = client.get(_url(TASK, task))

    def meanwhile(*args, **kwargs):
        _deactivated(chosen, second_facility)
        return update_workitem(*args, **kwargs)

    with patch("core.views.workitem_actions.update_workitem", meanwhile):
        values = _values(TASK, task, page, title="Typed title", assigned_to=str(chosen.pk))
        refused = client.post(_url(TASK, task), values)

    assert refused.status_code == 200
    assert refused.context["form"]["title"].value() == "Typed title"
    assert refused.content.decode().count("Die Zielperson muss aktiv") == 1
    offered, selected = _options(TASK, refused)
    assert str(chosen.pk) not in offered
    assert selected == str(stored.pk)
    task.refresh_from_db()
    assert (task.title, task.assigned_to) == ("Stored", stored)
