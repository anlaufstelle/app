"""Offline task fields provide unique accessible validation placeholders."""

import re
import uuid

import pytest
from django.urls import reverse

from tests.test_workitem_filter_contract import Controls


@pytest.mark.django_db
@pytest.mark.parametrize("shell", [True, False])
def test_offline_task_error_placeholders(client, staff_user, shell):
    client.force_login(staff_user)
    url = (
        reverse("core:offline_workitem_shell") if shell else reverse("core:offline_client_detail", args=[uuid.uuid4()])
    )
    response = client.get(url)
    assert response.status_code == 200
    controls = Controls(response.content.decode())
    ids = [attrs["id"] for _, attrs in controls.elements if attrs.get("id")]
    root = next(
        attrs for _, attrs in controls.elements if attrs.get("x-data") in {"offlineWorkItemCreate", "offlineClientView"}
    )
    assert root["data-wi-title-required"]
    assert root["data-wi-title-too-long"]
    assert root["data-wi-reminder-after-due"]
    assert root["data-wi-time-without-date"]
    fields = [attrs for tag, attrs in controls.elements if tag == "input" and attrs.get("data-wi-field")]
    assert len(fields) == (4 if shell else 8)
    for field in fields:
        assert ids.count(field["id"]) == 1
        assert field["@input"] == "clearWorkItemErrors"
        assert field["data-testid"] == "offline-wi-input-" + field["data-wi-field"]
        error_id = field["data-wi-error-id"]
        assert ids.count(error_id) == 1
        error = next(attrs for _, attrs in controls.elements if attrs.get("id") == error_id)
        assert error["role"] == "alert"
        assert "hidden" in error


def _offline_url(shell):
    return (
        reverse("core:offline_workitem_shell") if shell else reverse("core:offline_client_detail", args=[uuid.uuid4()])
    )


@pytest.mark.django_db
@pytest.mark.parametrize(("language", "expected"), [("de", "{time} Uhr"), ("en", "{time}")])
@pytest.mark.parametrize("view", ["core:offline_workitem_list_shell", "core:offline_client_detail"])
def test_offline_due_time_label_follows_the_language(client, staff_user, view, language, expected):
    """The offline list and person record format the due time with this rendered pattern."""
    staff_user.preferred_language = language
    staff_user.save(update_fields=["preferred_language"])
    client.force_login(staff_user)
    url = reverse(view, args=[uuid.uuid4()]) if view == "core:offline_client_detail" else reverse(view)
    response = client.get(url)
    assert response.status_code == 200
    labels = [
        attrs["data-due-time-label"]
        for _, attrs in Controls(response.content.decode()).elements
        if "data-due-time-label" in attrs
    ]
    assert labels == [expected]


@pytest.mark.django_db
@pytest.mark.parametrize("shell", [True, False])
def test_offline_due_time_help_is_linked_to_the_field(client, staff_user, shell):
    client.force_login(staff_user)
    html = client.get(_offline_url(shell)).content.decode()
    controls = Controls(html)
    ids = [attrs["id"] for _, attrs in controls.elements if attrs.get("id")]
    fields = [attrs for tag, attrs in controls.elements if tag == "input" and attrs.get("data-wi-field") == "due_time"]
    assert len(fields) == (1 if shell else 2)
    for field in fields:
        help_id = field["data-wi-help-id"]
        assert ids.count(help_id) == 1
        assert help_id in field["aria-describedby"].split()
        help_text = re.search(rf'<p id="{re.escape(help_id)}"[^>]*>([^<]*)</p>', html)
        assert help_text is not None
        assert help_text.group(1) == "Optional. Ohne Uhrzeit gilt die Aufgabe für den ganzen Tag."
