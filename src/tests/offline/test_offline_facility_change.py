"""Offline work of an account that moves to another facility (Refs #3361).

The key that opens the entries on the device comes from the password and the
salt of the account. If the account moves with the same role and neither the
salt nor the session ends, the device sends entries of the old facility into
the new one. A task without a person, case or type has no reference that would
fail there, so it is stored where it does not belong.

Two rules close this:

* The move ends the offline key and the sessions, like a change of the role.
* A transfer states the facility its entry was written in. The server refuses
  an entry from another facility before it looks at the form or at the key of
  the entry. The answer names the reason, but no facility.

The device keeps a refused entry; ``tests/js/offline-facility-change.test.mjs``
covers that side with the same answer.
"""

from html import unescape

import pytest
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.test import Client as HttpClient
from django.urls import reverse
from django.utils.translation import override
from django_otp.plugins.otp_totp.models import TOTPDevice

from core.forms.user_access import UserAccessUpdateForm
from core.models import AuditLog, DocumentType, User, WorkItem
from core.signals import offline_invalidation
from core.views._offline_replay import OFFLINE_REPLAY_RESULT_HEADER, OFFLINE_REPLAY_RESULT_SAVED
from tests.test_admin_audit_completeness import form_data

pytestmark = pytest.mark.django_db

PASSWORD = "testpass123"
KEY = "33613361-3361-4361-8361-336133613361"
TITLE = "Synthetic offline task"
CODE = "other_facility"
UNKNOWN = "facility_unknown"


def signed_in(user):
    """A browser with a real sign-in, so that its session is stored in the database."""
    browser = HttpClient()
    assert browser.login(username=user.username, password=PASSWORD)
    return browser


def moved(user, facility):
    """Somebody else stores the other facility; the role stays the same."""
    account = User.objects.get(pk=user.pk)
    account.facility = facility
    account.save()


def transfer(browser, name, payload, *, origin, content_type=None, marker="2", **kwargs):
    """Send *payload* like the device does, with the facility the entry was written in."""
    if hasattr(origin, "pk"):
        origin = str(origin.pk)
    return browser.post(
        reverse(f"core:{name}", kwargs=kwargs or None),
        payload,
        **({"content_type": content_type} if content_type else {}),
        **({} if origin is None else {"HTTP_X_OFFLINE_FACILITY": origin}),
        HTTP_ACCEPT="application/json",
        HTTP_X_OFFLINE_REPLAY=marker,
        HTTP_X_IDEMPOTENCY_KEY=KEY,
    )


def transfer_task(browser, *, origin, marker="2", **details):
    """The body ``replayNewWorkItem`` sends for a task without a person and without a type."""
    task = {
        "item_type": "task",
        "title": TITLE,
        "priority": "normal",
        "due_date": "",
        "due_time": "",
        "remind_at": "",
        "recurrence": "none",
        "assigned_to": "",
    }
    return transfer(browser, "workitem_create", task | details, origin=origin, marker=marker)


def places_of_the_task():
    return [task.facility for task in WorkItem.objects.filter(title=TITLE).select_related("facility")]


def assert_refused(response, *facilities, code=CODE):
    assert response.status_code == 422, (response.status_code, response.headers.get(OFFLINE_REPLAY_RESULT_HEADER))
    assert response.headers.get(OFFLINE_REPLAY_RESULT_HEADER) is None
    assert [error["code"] for error in response.json()["errors"]["__all__"]] == [code]
    answer = response.content.decode()
    for facility in facilities:
        assert facility.name not in answer
        assert str(facility.pk) not in answer


@pytest.fixture
def administration(super_admin_user):
    browser = HttpClient()
    browser.force_login(super_admin_user)
    verified = browser.session
    verified["mfa_verified"] = True
    verified.save()
    return browser


class TestTheMoveEndsTheOfflineAccess:
    @pytest.fixture(params=["to another facility", "out of the facility", "into a facility"])
    def move(self, request, staff_user, facility, second_facility):
        """The account before the move and the facility it moves to."""
        if request.param == "into a facility":
            User.objects.filter(pk=staff_user.pk).update(facility=None)
            staff_user.refresh_from_db()
        return staff_user, None if request.param == "out of the facility" else second_facility

    def test_the_old_key_and_the_old_sessions_end(self, move):
        account, target = move
        account.ensure_offline_key_salt()
        browser = signed_in(account)
        session = browser.session.session_key

        moved(account, target)

        account.refresh_from_db()
        assert account.facility == target
        assert account.offline_key_salt == ""
        assert not Session.objects.filter(session_key=session).exists()

    def test_the_change_under_the_column_name(self, staff_user, second_facility):
        staff_user.ensure_offline_key_salt()
        account = User.objects.get(pk=staff_user.pk)
        account.facility_id = second_facility.pk

        account.save(update_fields=["facility_id"])

        account.refresh_from_db()
        assert account.facility == second_facility
        assert account.offline_key_salt == ""

    def test_a_save_that_does_not_write_the_facility(self, staff_user, second_facility):
        """An older copy of the account in memory is no move, also if it holds no facility."""
        salt = staff_user.ensure_offline_key_salt()
        for remembered in (second_facility, None):
            account = User.objects.get(pk=staff_user.pk)
            account.facility = remembered
            account.save(update_fields=["phone"])

        staff_user.refresh_from_db()
        assert staff_user.offline_key_salt == salt

    @pytest.mark.parametrize("bound", [True, False], ids=["with a facility", "without a facility"])
    def test_a_save_without_a_move(self, staff_user, bound):
        if not bound:
            User.objects.filter(pk=staff_user.pk).update(facility=None)
        account = User.objects.get(pk=staff_user.pk)
        salt = account.ensure_offline_key_salt()
        account.phone = "030-3361"

        account.save()

        account.refresh_from_db()
        assert account.offline_key_salt == salt

    @pytest.fixture
    def revocations(self, monkeypatch):
        calls = []
        revoke = offline_invalidation.revoke_offline_access
        monkeypatch.setattr(
            offline_invalidation, "revoke_offline_access", lambda user: (calls.append(user), revoke(user))
        )
        return calls

    def test_the_move_in_the_administration(self, administration, staff_user, second_facility):
        staff_user.ensure_offline_key_salt()
        session = signed_in(staff_user).session.session_key
        path = reverse("admin:core_user_change", args=[staff_user.pk])
        data = form_data(administration.get(path)) | {"facility": str(second_facility.pk)}

        response = administration.post(path, {name: value for name, value in data.items() if value is not False})

        assert response.status_code == 302
        staff_user.refresh_from_db()
        assert staff_user.facility == second_facility
        assert staff_user.offline_key_salt == ""
        assert not Session.objects.filter(session_key=session).exists()

    def test_a_move_with_another_role_ends_it_once(self, administration, revocations, staff_user, second_facility):
        staff_user.ensure_offline_key_salt()
        session = signed_in(staff_user).session.session_key
        path = reverse("admin:core_user_change", args=[staff_user.pk])
        data = form_data(administration.get(path)) | {"facility": str(second_facility.pk), "role": User.Role.LEAD}

        response = administration.post(path, {name: value for name, value in data.items() if value is not False})

        assert response.status_code == 302
        staff_user.refresh_from_db()
        assert (staff_user.facility, staff_user.role) == (second_facility, User.Role.LEAD)
        assert [user.pk for user in revocations] == [staff_user.pk]
        assert staff_user.offline_key_salt == ""
        assert not Session.objects.filter(session_key=session).exists()


class TestTheTaskOfTheOldFacility:
    def test_the_old_session_has_to_sign_in_again(self, staff_user, facility, second_facility):
        """The device waits for the sign-in and keeps the entry."""
        browser = signed_in(staff_user)
        moved(staff_user, second_facility)

        response = transfer_task(browser, origin=facility)

        assert places_of_the_task() == []
        assert response.status_code == 302
        assert response.url.startswith(reverse("login"))

    def test_a_new_sign_in_does_not_bring_it_into_the_new_facility(self, staff_user, facility, second_facility):
        moved(staff_user, second_facility)

        response = transfer_task(signed_in(staff_user), origin=facility)

        assert places_of_the_task() == []
        assert_refused(response, facility, second_facility)

    def test_an_entry_that_the_old_facility_already_has(self, staff_user, facility, second_facility):
        """The confirmation got lost and the short-lived note of the key has expired."""
        first = transfer_task(signed_in(staff_user), origin=facility)
        assert first.headers.get(OFFLINE_REPLAY_RESULT_HEADER) == OFFLINE_REPLAY_RESULT_SAVED
        moved(staff_user, second_facility)
        cache.clear()
        browser = signed_in(staff_user)
        browser.raise_request_exception = False

        response = transfer_task(browser, origin=facility)

        assert places_of_the_task() == [facility]
        assert_refused(response, facility, second_facility)

    def test_the_refusal_does_not_use_up_the_key(self, staff_user, facility, second_facility):
        """Back in the old facility the same entry can still be sent."""
        moved(staff_user, second_facility)
        assert_refused(transfer_task(signed_in(staff_user), origin=facility), facility, second_facility)
        moved(staff_user, facility)

        response = transfer_task(signed_in(staff_user), origin=facility)

        assert response.headers.get(OFFLINE_REPLAY_RESULT_HEADER) == OFFLINE_REPLAY_RESULT_SAVED
        assert places_of_the_task() == [facility]


def test_the_export_of_a_note_is_not_recorded_in_the_new_facility(staff_user, facility, second_facility):
    """The queued report names an event of the old facility."""
    moved(staff_user, second_facility)
    note = "33613361-0000-4000-8000-336133613361"

    response = transfer(
        signed_in(staff_user),
        "offline_note_export_audit",
        {"event_pk": note},
        content_type="application/json",
        origin=facility,
    )

    exports = AuditLog.objects.filter(action=AuditLog.Action.OFFLINE_NOTE_EXPORT, target_id=note)
    assert [entry.facility for entry in exports] == []
    assert_refused(response, facility, second_facility)


class TestTheTaskOfAnUnknownFacility:
    """A waiting task from before the update names no facility; the person decides."""

    @pytest.mark.parametrize("marker", ["1", "2"])
    def test_it_is_not_stored_by_itself(self, staff_user, facility, marker):
        response = transfer_task(signed_in(staff_user), origin=None, marker=marker)

        assert places_of_the_task() == []
        assert_refused(response, facility, code=UNKNOWN)

    def test_the_facility_the_person_chose(self, staff_user, facility):
        """The device then states the facility of the page the person decided on."""
        browser = signed_in(staff_user)
        assert_refused(transfer_task(browser, origin=None), facility, code=UNKNOWN)

        response = transfer_task(browser, origin=facility)

        assert response.headers.get(OFFLINE_REPLAY_RESULT_HEADER) == OFFLINE_REPLAY_RESULT_SAVED
        assert places_of_the_task() == [facility]

    @pytest.mark.parametrize("note", ["is still known", "has expired"])
    def test_a_task_that_an_earlier_transfer_stored_elsewhere(self, staff_user, facility, second_facility, note):
        """The answer "saved" would claim the facility the person chose, although the task is in the other one."""
        transfer_task(signed_in(staff_user), origin=facility)
        moved(staff_user, second_facility)
        if note == "has expired":
            cache.clear()
        browser = signed_in(staff_user)
        browser.raise_request_exception = False

        response = transfer_task(browser, origin=second_facility)

        assert places_of_the_task() == [facility]
        assert_refused(response, facility, second_facility)

    def test_a_person_names_the_facility(self, staff_user, facility, client_identified):
        response = transfer_task(signed_in(staff_user), origin=None, client=str(client_identified.pk))

        assert response.headers.get(OFFLINE_REPLAY_RESULT_HEADER) == OFFLINE_REPLAY_RESULT_SAVED
        assert places_of_the_task() == [facility]

    def test_a_type_names_the_facility(self, staff_user, facility):
        request_type = DocumentType.objects.create(facility=facility, entity_type="workitem", name="Synthetic request")

        response = transfer_task(signed_in(staff_user), origin=None, document_type=str(request_type.pk))

        assert response.headers.get(OFFLINE_REPLAY_RESULT_HEADER) == OFFLINE_REPLAY_RESULT_SAVED
        assert places_of_the_task() == [facility]

    def test_the_online_form_is_not_affected(self, staff_user, facility):
        """Neither the form nor its first attempt through the service worker carries the marker."""
        browser = signed_in(staff_user)
        details = {"item_type": "task", "title": TITLE, "priority": "normal", "recurrence": "none"}

        for key in ({}, {"HTTP_X_IDEMPOTENCY_KEY": KEY}):
            response = browser.post(reverse("core:workitem_create"), details, **key)
            assert response.status_code == 302, key

        assert places_of_the_task() == [facility, facility]


class TestTheAnswerTellsNothingAboutFacilities:
    def test_every_other_value_gets_the_same_answer(self, staff_user, second_facility):
        browser = signed_in(staff_user)
        stated = [second_facility, "33613361-3361-4361-8361-336133613361", "no identifier", "' OR 1=1 --"]

        answers = {(r.status_code, r.content) for r in (transfer_task(browser, origin=value) for value in stated)}

        assert len(answers) == 1
        assert places_of_the_task() == []

    def test_a_view_that_does_not_know_the_entry(self, staff_user, facility, second_facility):
        """The comparison comes before the view, so it does not tell whether a record exists."""
        browser = signed_in(staff_user)
        unknown = "33613361-0000-4000-8000-000000000000"

        assert_refused(transfer(browser, "workitem_update", {}, origin=second_facility, pk=unknown))
        assert transfer(browser, "workitem_update", {}, origin=facility, pk=unknown).status_code == 404

    def test_nobody_is_signed_in(self, facility):
        for origin in (facility, None):
            response = transfer_task(HttpClient(), origin=origin)

            assert response.status_code == 302
            assert response.url.startswith(reverse("login"))

    @pytest.mark.parametrize("step", ["password_change", "mfa_verify"])
    def test_the_sign_in_is_not_complete(self, staff_user, second_facility, step):
        """The device waits for the missing step and keeps the entry."""
        if step == "password_change":
            User.objects.filter(pk=staff_user.pk).update(must_change_password=True)
        else:
            TOTPDevice.objects.create(user=staff_user, name="synthetic", confirmed=True)
        browser = signed_in(staff_user)

        for origin in (second_facility, None):
            response = transfer_task(browser, origin=origin)

            assert response.status_code == 302
            assert response.url.startswith(reverse(step))

    def test_an_account_without_a_facility(self, super_admin_user, facility):
        browser = HttpClient()
        browser.force_login(super_admin_user)
        verified = browser.session
        verified["mfa_verified"] = True
        verified.save()

        assert_refused(transfer_task(browser, origin=facility), facility)
        assert places_of_the_task() == []

    def test_the_answer_in_the_language_of_the_account(self, staff_user, second_facility):
        User.objects.filter(pk=staff_user.pk).update(preferred_language="en")

        response = transfer_task(signed_in(staff_user), origin=second_facility)

        assert response.json()["errors"]["__all__"][0]["message"] == "This entry was written in another facility."


class TestTheDeviceLearnsTheFacility:
    """Online pages name it on the body, the stored form data name it for the offline pages."""

    def test_an_online_page(self, staff_user, facility, second_facility):
        path = reverse("core:workitem_create")
        assert f'data-facility-id="{facility.pk}"' in signed_in(staff_user).get(path).content.decode()

        moved(staff_user, second_facility)

        assert f'data-facility-id="{second_facility.pk}"' in signed_in(staff_user).get(path).content.decode()

    def test_a_page_without_a_facility(self, client):
        assert "data-facility-id" not in client.get(reverse("login")).content.decode()

    def test_the_stored_form_data_are_replaced_after_a_move(self, staff_user, facility, second_facility):
        path = reverse("core:offline_facility_bundle")
        before = signed_in(staff_user).get(path)
        assert before.json()["facility_pk"] == str(facility.pk)

        moved(staff_user, second_facility)
        after = signed_in(staff_user).get(path, HTTP_IF_NONE_MATCH=before["ETag"])

        assert after.status_code == 200
        assert after.json()["facility_pk"] == str(second_facility.pk)


class TestTheAdministrationAnnouncesTheLoss:
    """What the account has not sent before the change is lost, so the page says so first."""

    NOTICE = "Offline-Eingaben, die es bis dahin nicht übertragen hat, sind endgültig verloren."

    @pytest.fixture
    def facility_admin(self, admin_user):
        browser = HttpClient()
        browser.force_login(admin_user)
        verified = browser.session
        verified["mfa_verified"] = True
        verified.save()
        return browser

    @pytest.mark.parametrize("field", ["facility", "role", "is_active"])
    def test_the_django_administration(self, administration, staff_user, field):
        page = administration.get(reverse("admin:core_user_change", args=[staff_user.pk]))

        assert self.NOTICE in str(page.context["adminform"].form.fields[field].help_text)
        assert self.NOTICE in page.content.decode()

    @pytest.mark.parametrize("field", ["role", "is_active"])
    def test_the_access_page_of_the_facility(self, facility_admin, staff_user, field):
        page = facility_admin.get(reverse("core:user_access_update", args=[staff_user.pk]))

        notice = str(page.context["form"].fields[field].help_text)
        assert self.NOTICE in notice
        assert notice in unescape(page.content.decode())

    @pytest.mark.parametrize(("language", "notice"), [("de", NOTICE), ("en", "are lost for good.")])
    def test_the_usual_hint_stays_before_the_notice(self, facility, admin_user, staff_user, language, notice):
        with override(language):
            usual = str(User._meta.get_field("is_active").help_text)
            form = UserAccessUpdateForm(instance=staff_user, facility=facility, actor=admin_user)
            hint = str(form.fields["is_active"].help_text)

        assert hint.startswith(f"{usual} ")
        assert notice in hint

    def test_a_deactivated_account_has_nothing_to_lose(self, administration, facility_admin, staff_user):
        """Its sessions and its offline key ended with the deactivation."""
        User.objects.filter(pk=staff_user.pk).update(is_active=False)

        django = administration.get(reverse("admin:core_user_change", args=[staff_user.pk]))
        access = facility_admin.get(reverse("core:user_access_update", args=[staff_user.pk]))

        for form in (django.context["adminform"].form, access.context["form"]):
            assert self.NOTICE not in str(form.fields["is_active"].help_text)
            assert self.NOTICE in str(form.fields["role"].help_text)

    def test_a_new_account_has_nothing_to_lose(self, facility_admin):
        page = facility_admin.get(reverse("core:user_access_create"))

        assert page.status_code == 200
        assert self.NOTICE not in page.content.decode()
