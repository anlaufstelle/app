"""A case or task whose assigned account moved to another facility (Refs #3356).

The edit form used to leave the account out of its choices, so the field came
back empty and saving removed the assignment without a word. Whoever does not
touch the field must not change it, as with a deactivated account.

The form shows as much about the account as the detail page: a neutral text.
The pages run under the restricted database role, where row level security applies.
"""

from dataclasses import dataclass

import pytest
from django.db import models
from django.urls import reverse
from django.utils.translation import gettext, override

from core.forms.cases import CaseForm
from core.forms.workitems import WorkItemForm
from core.models import AuditLog, Case, User, WorkItem
from tests._standard_text import text_fields
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = pytest.mark.django_db

A = AuditLog.Action
NAME = "Aaron Aardvark"


@dataclass(frozen=True)
class Kind:
    model: type[models.Model]
    form: type
    field: str
    route: str
    label: str
    entry: str
    saved: str


CASE = Kind(Case, CaseForm, "lead_user", "case", "Nicht verfügbar", A.CASE_UPDATE, "core:case_detail")
TASK = Kind(
    WorkItem,
    WorkItemForm,
    "assigned_to",
    "workitem",
    "Nicht verfügbar (aktuell)",
    A.WORKITEM_UPDATE,
    "core:workitem_inbox",
)

both_kinds = pytest.mark.parametrize("kind", [CASE, TASK], ids=["case", "task"])


@pytest.fixture(params=["another facility", "no facility"])
def account(request, second_facility):
    """Assigned while it belonged to the facility; since then moved, or a system account without a facility."""
    if request.param == "no facility":
        place = {"role": User.Role.SUPER_ADMIN, "facility": None}
    else:
        place = {"role": User.Role.STAFF, "facility": second_facility}
    return User.objects.create_user(username="moved-account", display_name=NAME, **place)


@pytest.fixture
def record(kind, facility, client_identified, staff_user, account):
    fields = {"facility": facility, "client": client_identified, "title": "Stored title", "created_by": staff_user}
    if kind is CASE:
        fields |= text_fields(facility, "Stored text", entity="case")
    return kind.model.objects.create(**fields, **{kind.field: account})


@pytest.fixture
def visit(client, staff_user, facility, rls_test_role):  # noqa: F811
    client.force_login(staff_user)

    def request(url, data=None):
        with as_rls_role(rls_test_role, facility_id=facility.pk):
            return client.get(url) if data is None else client.post(url, data)

    return request


def _values(kind, record, response, **changes):
    """What a browser submits: the selected option of every choice, and the two proofs of the version."""
    form = response.context["form"]
    names = {CASE: ("title", "lead_user", "document_type")}.get(
        kind, ("title", "item_type", "priority", "recurrence", "assigned_to", "document_type")
    )
    values = {name: form[name].value() or "" for name in names}
    # A select sends the first choice if none of its choices is the value of the field.
    offered = {str(value) for value, _label in form.fields[kind.field].choices}
    if str(values[kind.field]) not in offered:
        values[kind.field] = ""
    values["expected_updated_at"] = response.context["expected_updated_at"]
    return values | changes


def _url(kind, record, name="update"):
    return reverse(f"core:{kind.route}_{name}", args=[record.pk])


@both_kinds
def test_an_untouched_field_keeps_the_account(kind, record, account, visit):
    response = visit(_url(kind, record))
    values = _values(kind, record, response, title="Changed title")

    saved = visit(_url(kind, record), values)

    assert saved.status_code == 302, saved.context["form"].errors
    record.refresh_from_db()
    assert record.title == "Changed title"
    assert getattr(record, kind.field) == account
    entry = AuditLog.objects.get(action=kind.entry)
    assert kind.field not in entry.detail["changed_fields"]


@both_kinds
def test_the_form_shows_no_more_than_the_detail_page(kind, record, account, visit):
    detail = visit(_url(kind, record, "detail")).content.decode()
    assert '<span class="text-ink-muted">Nicht verfügbar</span>' in detail
    form = visit(_url(kind, record)).content.decode()

    assert f'<option value="{account.pk}" selected>{kind.label}</option>' in form
    for name in (NAME, "moved-account"):
        assert name not in detail
        assert name not in form


@both_kinds
def test_the_english_form_uses_the_translation(kind, record, account, staff_user, facility):
    form = kind.form(instance=record, facility=facility, user=staff_user)

    with override("en"):
        assert gettext("Nicht verfügbar") == "Unavailable"
        label = dict((str(value), str(text)) for value, text in form.fields[kind.field].choices)[str(account.pk)]

    assert label.startswith("Unavailable")


@pytest.mark.parametrize("kind", [TASK], ids=["task"])
def test_the_account_comes_after_the_names(kind, record, account, visit):
    """The names are sorted; the position must not give away one the facility may not see."""
    choices = visit(_url(kind, record)).context["form"].fields[kind.field].choices

    values = [str(value) for value, _label in choices]
    assert len(values) > 2
    assert values[-1] == str(account.pk)


@both_kinds
def test_the_account_cannot_be_chosen_again(kind, record, account, staff_user, visit):
    kind.model.objects.filter(pk=record.pk).update(**{kind.field: staff_user})
    response = visit(_url(kind, record))
    assert str(account.pk) not in {str(value) for value, _label in response.context["form"].fields[kind.field].choices}

    refused = visit(_url(kind, record), _values(kind, record, response, **{kind.field: str(account.pk)}))

    assert refused.status_code == 200
    assert list(refused.context["form"].errors) == [kind.field]
    record.refresh_from_db()
    assert getattr(record, kind.field) == staff_user


@both_kinds
def test_the_account_of_another_record_is_not_offered(kind, record, account, facility, client_identified, visit):
    fields = text_fields(facility, "", entity="case") if kind is CASE else {}
    other = kind.model.objects.create(facility=facility, client=client_identified, title="Other", **fields)

    for url in (_url(kind, other), reverse(f"core:{kind.route}_create")):
        response = visit(url)
        assert response.status_code == 200
        offered = {str(value) for value, _label in response.context["form"].fields[kind.field].choices}
        assert str(account.pk) not in offered


@both_kinds
def test_the_account_can_be_replaced_or_removed(kind, record, staff_user, visit):
    for chosen in (staff_user, None):
        response = visit(_url(kind, record))
        values = _values(kind, record, response, **{kind.field: str(chosen.pk) if chosen else ""})

        assert visit(_url(kind, record), values).status_code == 302

        record.refresh_from_db()
        assert getattr(record, kind.field) == chosen


@both_kinds
def test_a_refused_form_still_offers_the_account(kind, record, account, visit):
    response = visit(_url(kind, record))

    refused = visit(_url(kind, record), _values(kind, record, response, title=""))

    assert refused.status_code == 200
    assert f'<option value="{account.pk}" selected>{kind.label}</option>' in refused.content.decode()


@both_kinds
def test_a_record_of_another_facility_offers_nobody_from_there(kind, record, account, second_facility, staff_user):
    """The form is built for one facility; a record of another one contributes no account."""
    kind.model.objects.filter(pk=record.pk).update(**{kind.field: staff_user})
    record.refresh_from_db()

    form = kind.form(instance=record, facility=second_facility, user=staff_user)

    assert not form.fields[kind.field].queryset.filter(pk=staff_user.pk).exists()


def test_an_offline_edit_of_a_task_keeps_the_account(client, facility, client_identified, staff_user, account):
    """The device sends the number of the account it stored; the edit used to be refused for good."""
    task = WorkItem.objects.create(
        facility=facility, client=client_identified, title="Stored", created_by=staff_user, assigned_to=account
    )
    client.force_login(staff_user)

    response = client.post(
        reverse("core:workitem_update", args=[task.pk]),
        {
            "title": "Changed offline",
            "item_type": "task",
            "priority": "normal",
            "recurrence": "none",
            "assigned_to": str(account.pk),
            "expected_updated_at": task.updated_at.isoformat(),
        },
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code in (200, 302), response.content
    task.refresh_from_db()
    assert (task.title, task.assigned_to) == ("Changed offline", account)
