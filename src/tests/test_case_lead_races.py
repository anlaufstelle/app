"""A case lead whose account changes while the case is written (Refs #3356).

Creating a case, editing it and the bulk action read the account first and
write later. Another session deactivates the account, moves it or gives it a
role that takes no cases in between. The case must not name such an account:
no new case, no changed lead and no entry in the audit log.

The races run real transactions on two PostgreSQL connections and wait for
observations, never for a fixed time (``tests._lock_cycle_helpers``).

The second half holds the lock order: person, case and attachments, then the
account, then the chain lock of the audit log. An account change takes the
account and then the chain lock, so the opposite order would end in ``40P01``.
"""

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse

from core.forms.cases import CaseForm
from core.models import Activity, AuditLog, Case, Client, DocumentType, User
from core.services.audit.chain import verify_chain
from core.services.case import create_case, update_case
from tests._lock_cycle_helpers import Session, run_sessions
from tests._standard_text import text_fields
from tests.test_account_change_lock_cycles import (
    CHANGED,
    Place,
    _access_hub,
    _account_is_locked,
    _admin_form,
    _browser,
    _failed_sign_in,
    _is_chain_lock,
    _status,
)
from tests.test_account_permission_races import DONE, REFUSED, Way, _meanwhile, _race, both_races
from tests.test_attachment_lock_order import _attach, _doc_type

pytestmark = pytest.mark.postgres
parallel = pytest.mark.django_db(transaction=True)

A = AuditLog.Action
UNAVAILABLE = "Bitte eine verfügbare Fachkraft auswählen."
TITLE = "Housing search"


@pytest.fixture
def account(facility):
    """The account that is chosen as the lead and changes meanwhile."""
    return User.objects.create_user(
        username="chosen-lead", facility=facility, role=User.Role.STAFF, email="chosen-lead@example.invalid"
    )


@pytest.fixture
def previous_lead(facility):
    return User.objects.create_user(username="previous-lead", facility=facility, role=User.Role.STAFF)


@pytest.fixture
def case(facility, client_identified, staff_user, previous_lead):
    return Case.objects.create(
        facility=facility,
        client=client_identified,
        title=TITLE,
        created_by=staff_user,
        lead_user=previous_lead,
        **text_fields(facility, "Stored text", entity="case"),
    )


# --- the ways to choose a lead -------------------------------------------------------------------


def _outcome(response, title):
    """Read the answer of the case form; a refusal is shown at the field and keeps the input."""
    if _status(response) == 302:
        return DONE
    assert response.status_code == 200
    form = response.context["form"]
    assert dict(form.errors) == {"lead_user": [UNAVAILABLE]}
    assert form["title"].value() == title
    page = response.content.decode()
    assert "Entered text" in page
    assert "Test-ID-01" in page
    assert "Ungültige Eingabe." not in page
    assert page.count(UNAVAILABLE) == 1
    return REFUSED


def _create(user, account):
    browser = _browser(user)
    data = {
        "client": str(Client.objects.get().pk),
        "title": "New case",
        "lead_user": str(account.pk),
        "document_type": str(text_fields(user.facility, "", entity="case")["document_type"].pk),
        "standard-description": "Entered text",
    }
    return lambda: _outcome(browser.post(reverse("core:case_create"), data), "New case")


def _edit(user, account, **changes):
    browser = _browser(user)
    case = Case.objects.get()
    path = reverse("core:case_update", args=[case.pk])
    page = browser.get(path)
    data = {
        "expected_updated_at": page.context["expected_updated_at"],
        "expected_form_state": page.context["form"].form_state_token,
        "title": "Edited case",
        "lead_user": str(account.pk),
        "document_type": str(case.document_type_id),
        "standard-description": "Entered text",
    }
    return lambda: _outcome(browser.post(path, data | changes), "Edited case")


def _edit_and_switch_the_type(user, account):
    """The files of the old type are discarded, which writes the first audit entry before the case is updated."""
    case = Case.objects.get()
    old_type, file_field, _text = _doc_type(case.facility, entity_type=DocumentType.EntityType.CASE, name="With file")
    Case.objects.filter(pk=case.pk).update(document_type=old_type, data_json={})
    _attach(case.facility, Case.objects.get(), file_field, user)
    new_type = text_fields(case.facility, "", entity="case")["document_type"]
    return _edit(user, account, document_type=str(new_type.pk))


def _bulk_rows(user, account):
    """The bulk action on all cases as a job that returns the status and the refusal of every row."""
    browser = _browser(user)
    selected = [str(pk) for pk in Case.objects.values_list("pk", flat=True)]
    review = browser.post(reverse("core:list_bulk_review", args=["cases"]), {"action": "assign", "selected": selected})
    data = {"token": review.context["bulk"]["token"], "assignee": str(account.pk)}

    def submit():
        response = browser.post(reverse("core:list_bulk_execute", args=["cases"]), data)
        assert _status(response) == 200
        rows = response.context["rows"]
        return sorted((row["status"], row["message"] if row["status"] == "error" else "") for row in rows)

    return submit


def _assign_in_bulk(user, account):
    submit = _bulk_rows(user, account)

    def outcome():
        rows = submit()
        return {(("done", ""),): DONE, (("error", UNAVAILABLE),): REFUSED}.get(tuple(rows), rows)

    return outcome


CREATE = Way(_create, 1)
EDIT = Way(_edit, 1)
SWITCH = Way(_edit_and_switch_the_type, 1)
BULK = Way(_assign_in_bulk, 2)

all_ways = pytest.mark.parametrize(
    "way", [CREATE, EDIT, SWITCH, BULK], ids=["create", "edit", "edit with a new type", "bulk action"]
)

all_changes = pytest.mark.parametrize(
    "change",
    [
        lambda second_facility: {"is_active": False},
        lambda second_facility: {"facility": second_facility},
        lambda second_facility: {"role": User.Role.ASSISTANT},
        lambda second_facility: {"role": User.Role.SUPER_ADMIN},
    ],
    ids=["deactivated", "moved", "assistant", "promoted"],
)


def _stored():
    return list(Case.objects.order_by("created_at").values_list("title", "lead_user__username"))


def _case_entries():
    return AuditLog.objects.filter(action__in=[A.CASE_CREATE, A.CASE_UPDATE]).values_list("action", flat=True)


# --- the account changes before the case is written ----------------------------------------------


@parallel
@all_ways
@all_changes
@both_races
def test_the_account_may_no_longer_take_cases(staff_user, account, case, second_facility, way, change, race):
    assert race(way, staff_user, account, **change(second_facility)) == REFUSED

    assert _stored() == [(TITLE, "previous-lead")]
    assert list(_case_entries()) == []
    assert not Activity.objects.exists()
    if way is SWITCH:
        assert Case.objects.get().attachments.filter(deleted_at__isnull=True).count() == 1


@parallel
@all_ways
@pytest.mark.parametrize(
    "values",
    [{"display_name": "Corrected"}, {"role": User.Role.LEAD}, {"role": User.Role.FACILITY_ADMIN}],
    ids=["other name", "lead", "facility administration"],
)
def test_a_change_that_leaves_the_account_eligible_does_not_stop_the_case(staff_user, account, case, way, values):
    assert _race(way, staff_user, account, **values) == DONE

    assert "chosen-lead" in {lead for _title, lead in _stored()}


@parallel
def test_the_bulk_action_decides_for_every_case(facility, staff_user, account, case):
    """Every case commits on its own: the first one keeps the lead, the second one is refused."""
    Case.objects.create(facility=facility, client=case.client, title="Second", created_by=staff_user)
    locked = set()

    def second_case_is_locked(sql, params):
        if sql.startswith("SELECT") and ' FROM "core_case"' in sql and "FOR UPDATE" in sql:
            locked.update(set(params) & set(Case.objects.values_list("pk", flat=True)))
        return len(locked) == 2

    results = run_sessions(
        Session("bulk", _bulk_rows(staff_user, account), park_after=second_case_is_locked),
        Session("other change", _meanwhile(account, is_active=False)),
    )

    assert results == {"bulk": [("done", ""), ("error", UNAVAILABLE)], "other change": CHANGED}
    assert sum(lead == "chosen-lead" for _title, lead in _stored()) == 1
    assert list(_case_entries()) == [A.CASE_UPDATE]


# --- next to an account change -------------------------------------------------------------------


@pytest.fixture
def place(facility, admin_user, account, super_admin_user):
    return Place(facility, admin_user, account, super_admin_user)


# The case is locked by the account change, or it holds the chain lock of its first audit entry.
both_orders = pytest.mark.parametrize("case_first", [False, True], ids=["account first", "case first"])


@parallel
@all_ways
@both_orders
@pytest.mark.parametrize(
    ("change", "allowed"),
    [
        (_access_hub(role="lead"), True),
        (_access_hub(username="renamed-{}"), True),
        (_access_hub(is_active=False), False),
        (_admin_form(role="lead"), True),
    ],
    ids=["role", "sign-in name", "deactivated", "role in the admin"],
)
def test_no_deadlock_with_an_account_change(facility, staff_user, place, case, way, case_first, change, allowed):
    write = way.prepare(staff_user, place.account)
    account_change = change(place)

    if case_first:
        sessions = [Session("case", write, park_after=_is_chain_lock), Session("account", account_change)]
    else:
        sessions = [Session("account", account_change, park_after=_account_is_locked), Session("case", write)]
    results = run_sessions(*sessions)

    # Whoever holds the account first is not affected by the other one.
    assert results == {"account": CHANGED, "case": DONE if allowed or case_first else REFUSED}
    chain = verify_chain(facility)
    assert chain.ok, chain.breaks


@parallel
@all_ways
def test_no_deadlock_with_a_move_to_another_facility(staff_user, place, case, second_facility, way):
    """The move locks the account and then both facility rows."""
    write = way.prepare(staff_user, place.account)
    move = _admin_form(facility=str(second_facility.pk))(place)

    results = run_sessions(Session("account", move, park_after=_account_is_locked), Session("case", write))

    assert results == {"account": CHANGED, "case": REFUSED}


@parallel
@all_ways
def test_no_deadlock_with_an_entry_that_names_the_account(facility, staff_user, account, case, way):
    """The entry holds the chain lock and needs ``FOR KEY SHARE`` on the account at commit."""
    write = way.prepare(staff_user, account)

    results = run_sessions(
        Session("case", write, park_after=_account_is_locked), Session("sign-in", _failed_sign_in(account))
    )

    assert results == {"case": DONE, "sign-in": 200}
    assert AuditLog.objects.filter(action=A.LOGIN_FAILED, user=account).count() == 1
    chain = verify_chain(facility)
    assert chain.ok, chain.breaks


# --- the lead that is already stored -------------------------------------------------------------


@pytest.mark.django_db
class TestTheStoredLead:
    """An edit that does not touch the lead keeps it, whatever happened to the account since."""

    @pytest.mark.parametrize(
        "values", [{"is_active": False}, {"role": User.Role.ASSISTANT}], ids=["deactivated", "assistant"]
    )
    def test_the_edit_page_keeps_it(self, staff_user, case, previous_lead, values):
        User.objects.filter(pk=previous_lead.pk).update(**values)
        browser = _browser(staff_user)
        path = reverse("core:case_update", args=[case.pk])
        page = browser.get(path)
        assert f'<option value="{previous_lead.pk}" selected>previous-lead</option>' in page.content.decode()

        assert _edit(staff_user, previous_lead)() == DONE

        assert _stored() == [("Edited case", "previous-lead")]
        entry = AuditLog.objects.get(action=A.CASE_UPDATE)
        assert "lead_user" not in entry.detail["changed_fields"]

    def test_a_system_account_is_not_named(self, staff_user, case, previous_lead):
        """It keeps its facility, which must not learn from the choices whose account it is."""
        User.objects.filter(pk=previous_lead.pk).update(role=User.Role.SUPER_ADMIN)

        page = _browser(staff_user).get(reverse("core:case_update", args=[case.pk])).content.decode()

        assert f'<option value="{previous_lead.pk}" selected>Nicht verfügbar</option>' in page
        assert "previous-lead" not in page

    @all_changes
    def test_the_service_keeps_it(self, staff_user, case, previous_lead, second_facility, change):
        User.objects.filter(pk=previous_lead.pk).update(**change(second_facility))

        update_case(case, staff_user, title="Edited case", lead_user=previous_lead)

        assert _stored() == [("Edited case", "previous-lead")]

    def test_a_lead_that_was_replaced_is_no_longer_the_stored_one(self, staff_user, case, account, previous_lead):
        """The comparison uses the locked row, not the instance that was read before."""
        outdated = Case.objects.get()
        Case.objects.update(lead_user=account)
        User.objects.filter(pk=previous_lead.pk).update(is_active=False)

        with pytest.raises(ValidationError) as refused:
            update_case(outdated, staff_user, lead_user=previous_lead)

        assert refused.value.message_dict == {"lead_user": [UNAVAILABLE]}
        assert _stored() == [(TITLE, "chosen-lead")]

    def test_it_can_be_removed(self, staff_user, case, previous_lead):
        User.objects.filter(pk=previous_lead.pk).update(is_active=False)

        update_case(case, staff_user, lead_user=None)

        assert _stored() == [(TITLE, None)]


# --- form and service agree ----------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("values", "allowed"),
    [
        ({"role": User.Role.STAFF}, True),
        ({"role": User.Role.LEAD}, True),
        ({"role": User.Role.FACILITY_ADMIN}, True),
        ({"role": User.Role.ASSISTANT}, False),
        ({"role": User.Role.SUPER_ADMIN}, False),
        ({"role": User.Role.LEAD, "is_active": False}, False),
    ],
    ids=["staff", "lead", "facility administration", "assistant", "system account", "deactivated"],
)
@pytest.mark.parametrize("write", ["create", "edit"])
def test_the_form_offers_whom_the_service_accepts(
    facility, client_identified, staff_user, account, case, values, allowed, write
):
    User.objects.filter(pk=account.pk).update(**values)
    chosen = User.objects.get(pk=account.pk)
    form = CaseForm(facility=facility, user=staff_user, instance=case if write == "edit" else None)
    assert form.fields["lead_user"].queryset.filter(pk=account.pk).exists() is allowed

    def store():
        if write == "edit":
            return update_case(case, staff_user, lead_user=chosen)
        return create_case(facility, staff_user, client_identified, "New case", lead_user=chosen)

    if allowed:
        assert store().lead_user_id == account.pk
        return
    with pytest.raises(ValidationError) as refused, transaction.atomic():
        store()
    assert refused.value.message_dict == {"lead_user": [UNAVAILABLE]}
    assert _stored() == [(TITLE, "previous-lead")]
    assert list(_case_entries()) == []


@pytest.mark.django_db
def test_an_account_of_another_facility_is_refused_when_editing(staff_user, second_facility_user, case):
    with pytest.raises(ValidationError) as refused:
        update_case(case, staff_user, lead_user=second_facility_user)

    assert refused.value.message_dict == {"lead_user": [UNAVAILABLE]}
    assert _stored() == [(TITLE, "previous-lead")]
