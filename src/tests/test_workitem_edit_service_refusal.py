"""A task edit refused only by the service shows the same form with the input (Refs #3356).

The form is valid, but something changed before the row was locked. The page went back
to a fresh form then, and everything typed was gone. A version conflict keeps the version
the form was opened with: with the current one, the next save would overwrite the other
change without anybody noticing.
"""

from html.parser import HTMLParser

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from core.models import Activity, AuditLog, Client, User, WorkItem
from core.retention.legal_holds import create_hold_for_target
from core.services.case import update_workitem
from core.views import workitem_actions
from tests._dynamic_test_data import detail_form_values, entity_details

pytestmark = pytest.mark.django_db

CONFLICT = "Die Aufgabe wurde zwischenzeitlich bearbeitet."


class _Inputs(HTMLParser):
    """The values of the task form as a browser would send them."""

    def __init__(self):
        super().__init__()
        self.values, self.select, self.textarea, self.inside = {}, None, None, False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.inside = "data-quick-template-form" in attrs
        if not self.inside:
            return
        if tag == "input" and attrs.get("name") and (attrs.get("type") != "checkbox" or "checked" in attrs):
            self.values[attrs["name"]] = attrs.get("value") or ""
        elif tag == "select":
            self.select = attrs.get("name")
        elif tag == "option" and self.select and "selected" in attrs:
            self.values[self.select] = attrs.get("value") or ""
        elif tag == "textarea":
            self.textarea = attrs.get("name")
            self.values[self.textarea] = ""

    def handle_data(self, data):
        if self.textarea:
            self.values[self.textarea] += data

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False
        elif tag == "select":
            self.select = None
        elif tag == "textarea":
            self.textarea = None


def _inputs(response):
    parser = _Inputs()
    parser.feed(response.content.decode())
    parser.values.pop("csrfmiddlewaretoken", None)
    return {name: value.strip() for name, value in parser.values.items()}


@pytest.fixture
def workitem(facility, client_identified, staff_user):
    return WorkItem.objects.create(
        facility=facility,
        client=client_identified,
        created_by=staff_user,
        title="Stored title",
        **entity_details(facility, "workitem", "Stored details"),
    )


@pytest.fixture
def url(workitem):
    return reverse("core:workitem_update", args=[workitem.pk])


@pytest.fixture
def typed(client, staff_user, lead_user, workitem, url):
    """The opened form with an input in every kind of field."""
    client.force_login(staff_user)
    values = _inputs(client.get(url))
    assert values["expected_updated_at"] and values["expected_form_state"]
    (details,) = detail_form_values(workitem).keys() - {"document_type"}
    return values | {
        "title": "Typed title",
        details: "Typed details",
        "priority": "urgent",
        "due_date": "2027-03-04",
        "due_time": "09:30",
        "recurrence": "weekly",
        "assigned_to": str(lead_user.pk),
    }


def _state(workitem):
    row = WorkItem.objects.filter(pk=workitem.pk).values().get()
    return row, AuditLog.objects.filter(action=AuditLog.Action.WORKITEM_UPDATE).count(), Activity.objects.count()


@pytest.fixture
def before_the_service(monkeypatch):
    """Change something once, after the form was checked and before the service locks the task."""

    def stage(change):
        original, done = workitem_actions.update_workitem, []

        def update(*args, **kwargs):
            if not done:
                done.append(True)
                change()
            return original(*args, **kwargs)

        monkeypatch.setattr(workitem_actions, "update_workitem", update)

    return stage


def _trash_the_person(workitem, lead_user, admin_user):
    Client.objects.filter(pk=workitem.client_id).update(is_deleted=True, deleted_at=timezone.now())


def _restrict_the_person(workitem, lead_user, admin_user):
    Client.objects.filter(pk=workitem.client_id).update(processing_restricted=True)


def _hold_the_person(workitem, lead_user, admin_user):
    create_hold_for_target(
        workitem.facility, target_type="Client", target_id=workitem.client_id, user=admin_user, reason="Private reason"
    )


def _delete_the_task(workitem, lead_user, admin_user):
    WorkItem.objects.filter(pk=workitem.pk).update(is_deleted=True)


REFUSALS = {
    "person in the trash": (_trash_the_person, "Person wurde gelöscht oder anonymisiert"),
    "person restricted": (_restrict_the_person, "eingeschränkt"),
    "person on hold": (_hold_the_person, "aktive Aufbewahrungssperre"),
    "task deleted": (_delete_the_task, "gelöscht"),
}


@pytest.mark.parametrize(("change", "message"), REFUSALS.values(), ids=REFUSALS)
def test_the_refused_form_keeps_every_input(
    client, workitem, lead_user, admin_user, url, typed, before_the_service, change, message
):
    before = {}

    def change_and_note():
        change(workitem, lead_user, admin_user)
        before["state"] = _state(workitem)

    before_the_service(change_and_note)

    response = client.post(url, typed)

    assert response.status_code == 200
    assert _inputs(response) == typed
    (error,) = response.context["form"].non_field_errors()
    assert message in error
    assert escape(error) in response.content.decode()
    assert "Private reason" not in response.content.decode()
    # Shown in the form, so not once more on the next page.
    assert list(get_messages(response.wsgi_request)) == []
    assert _state(workitem) == before["state"]


def test_an_account_deactivated_meanwhile_leaves_the_other_inputs(
    client, workitem, lead_user, url, typed, before_the_service
):
    before_the_service(lambda: User.objects.filter(pk=lead_user.pk).update(is_active=False))

    response = client.post(url, typed)

    assert response.status_code == 200
    # The account can no longer be chosen.
    assert _inputs(response) == typed | {"assigned_to": ""} or _inputs(response) == {
        name: value for name, value in typed.items() if name != "assigned_to"
    }
    assert "aktiv" in response.context["form"].non_field_errors()[0]
    workitem.refresh_from_db()
    assert (workitem.title, workitem.priority, workitem.assigned_to) == ("Stored title", "normal", None)


def test_a_conflict_keeps_the_input_and_the_opened_version(client, staff_user, workitem, url, typed):
    update_workitem(WorkItem.objects.get(pk=workitem.pk), staff_user, title="Title of somebody else")
    before = _state(workitem)

    first = client.post(url, typed)

    assert first.status_code == 200
    assert _inputs(first) == typed
    assert first.context["form"].non_field_errors()[0].startswith(CONFLICT)
    current = WorkItem.objects.get(pk=workitem.pk).updated_at.isoformat()
    assert current not in first.content.decode()

    # Saving the page as it is stays refused, however often.
    for _attempt in range(2):
        again = client.post(url, _inputs(first))
        assert again.status_code == 200
        assert again.context["form"].non_field_errors()[0].startswith(CONFLICT)
        assert _state(workitem) == before


def test_a_conflict_links_the_current_state_in_a_new_tab(client, staff_user, workitem, url, typed):
    """The way on: the browser would only send the refused form again when it reloads the page."""
    update_workitem(WorkItem.objects.get(pk=workitem.pk), staff_user, title="Title of somebody else")

    refused = client.post(url, typed).content.decode()

    assert f'<a href="{url}" target="_blank" rel="noopener" data-testid="workitem-current-state"' in refused
    fresh = _inputs(client.get(url))
    assert fresh["title"] == "Title of somebody else"
    assert client.post(url, fresh | {"title": "Typed title"}).status_code == 302
    assert WorkItem.objects.get(pk=workitem.pk).title == "Typed title"


def test_an_unusable_version_links_the_current_state_too(client, workitem, url, typed):
    before = _state(workitem)

    response = client.post(url, typed | {"expected_updated_at": "not-a-time"})

    assert response.status_code == 200
    assert _inputs(response) == typed | {"expected_updated_at": "not-a-time"}
    assert 'data-testid="workitem-current-state"' in response.content.decode()
    assert _state(workitem) == before


def test_other_refusals_offer_no_current_state(client, workitem, lead_user, admin_user, url, typed, before_the_service):
    assert 'data-testid="workitem-current-state"' not in client.get(url).content.decode()
    before_the_service(lambda: _restrict_the_person(workitem, lead_user, admin_user))

    assert 'data-testid="workitem-current-state"' not in client.post(url, typed).content.decode()


@pytest.mark.parametrize(
    "headers",
    [{"HTTP_ACCEPT": "application/json"}, {"HTTP_HX_REQUEST": "true"}],
    ids=["offline transfer", "htmx"],
)
def test_a_json_client_still_gets_the_conflict(client, staff_user, workitem, url, typed, headers):
    update_workitem(WorkItem.objects.get(pk=workitem.pk), staff_user, title="Title of somebody else")

    response = client.post(url, typed, **headers)

    assert response.status_code == 409
    assert response.json()["error"] == "conflict"
    assert response.json()["server_state"]["title"] == "Title of somebody else"


def test_an_offline_transfer_still_gets_the_hold(
    client, workitem, lead_user, admin_user, url, typed, before_the_service
):
    before_the_service(lambda: _hold_the_person(workitem, lead_user, admin_user))

    response = client.post(url, typed, HTTP_ACCEPT="application/json")

    assert response.status_code == 422
    assert response.json()["errors"]["__all__"][0]["code"] == "active_legal_hold"
