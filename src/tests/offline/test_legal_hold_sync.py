"""What a disconnected device may show and what the server accepts on reconnect."""

import json
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Event, LegalHold, Settings, WorkItem
from core.models.settings import LEGAL_HOLD_SETTINGS
from core.services.system import build_client_offline_bundle

pytestmark = pytest.mark.django_db

PRIVATE_REASON = "internal-hold-reference-3169"


def _hold(user, record, **kwargs):
    return LegalHold.objects.create(
        facility=user.facility,
        target_type=type(record).__name__,
        target_id=record.pk,
        created_by=user,
        reason=PRIVATE_REASON,
        **kwargs,
    )


@pytest.mark.parametrize("release", [True, False])
@pytest.mark.parametrize("role", ["staff_user", "assistant_user"])
def test_person_hold_survives_an_entry_setting_change(
    request,
    facility,
    settings_obj,
    admin_user,
    client_identified,
    case_open,
    case_event,
    sample_workitem,
    role,
    release,
):
    viewer = request.getfixturevalue(role)
    hold = _hold(admin_user, client_identified)
    Settings.objects.filter(pk=settings_obj.pk).update(**{LEGAL_HOLD_SETTINGS["Client"]: release})
    facility.refresh_from_db()

    bundle = build_client_offline_bundle(viewer, facility, client_identified)

    assert bundle["client"]["active_legal_hold"] is True
    assert bundle["client"]["can_create_workitem"] is False
    assert PRIVATE_REASON not in json.dumps(bundle)
    assert str(hold.pk) not in json.dumps(bundle)
    if role == "assistant_user":
        assert bundle["cases"] == []
    else:
        assert bundle["cases"][0]["active_legal_hold"] is True
    (event,) = bundle["events"]
    assert event["active_legal_hold"] is True
    assert event["can_edit"] is False
    (task,) = bundle["workitems"]
    assert task["active_legal_hold"] is True
    assert task["can_edit"] is False
    assert task["can_change_status"] is False


def test_inherited_person_marker_does_not_block_independent_tasks(
    facility, admin_user, staff_user, client_identified, case_open, case_event, sample_workitem, second_facility_user
):
    def snapshot():
        return build_client_offline_bundle(staff_user, facility, client_identified)

    _hold(second_facility_user, client_identified)
    free = snapshot()
    assert free["client"]["active_legal_hold"] is False
    assert free["client"]["can_create_workitem"] is True
    assert free["workitems"][0]["can_change_status"] is True
    assert free["events"][0]["can_edit"] is True
    today = timezone.localdate()
    case_hold = _hold(admin_user, case_open, expires_at=today)
    event_hold = _hold(admin_user, case_event)
    both = snapshot()
    assert both["client"]["active_legal_hold"] is True
    assert both["cases"][0]["active_legal_hold"] is True
    assert both["events"][0]["active_legal_hold"] is True
    assert both["events"][0]["can_edit"] is False
    assert both["client"]["can_create_workitem"] is True
    assert both["workitems"][0]["active_legal_hold"] is False
    assert both["workitems"][0]["can_change_status"] is True

    LegalHold.objects.filter(pk=case_hold.pk).update(expires_at=today - timedelta(days=1))
    remaining = snapshot()
    assert remaining["client"]["active_legal_hold"] is True
    assert remaining["events"][0]["can_edit"] is False
    LegalHold.objects.filter(pk=event_hold.pk).update(dismissed_at=timezone.now(), dismissed_by=admin_user)
    released = snapshot()
    assert released["client"]["active_legal_hold"] is False
    assert released["events"][0]["can_edit"] is True


def test_a_person_hold_changes_the_etag_even_without_related_records(client, admin_user, staff_user, client_identified):
    client.force_login(staff_user)
    url = reverse("core:offline_bundle", kwargs={"pk": client_identified.pk})
    first = client.get(url)
    assert first.status_code == 200
    assert client.get(url, HTTP_IF_NONE_MATCH=first["ETag"]).status_code == 304
    _hold(admin_user, client_identified)
    refresh = client.get(url, HTTP_IF_NONE_MATCH=first["ETag"])
    assert refresh.status_code == 200
    assert refresh.json()["client"]["active_legal_hold"] is True
    assert refresh["ETag"] != first["ETag"]


def test_task_hold_is_distinct_from_a_disabled_module(
    client, admin_user, staff_user, client_identified, case_open, settings_obj
):
    Settings.objects.filter(pk=settings_obj.pk).update(feature_workitems=False)
    _hold(admin_user, case_open)
    client.force_login(staff_user)
    url = reverse("core:offline_bundle", kwargs={"pk": client_identified.pk})
    inherited = client.get(url)
    assert inherited.status_code == 200
    assert inherited.json()["client"]["active_legal_hold"] is True
    assert inherited.json()["client"]["can_create_workitem"] is False
    assert inherited.json()["client"]["workitems_held"] is False

    _hold(admin_user, client_identified)
    direct = client.get(url, HTTP_IF_NONE_MATCH=inherited["ETag"])
    assert direct.status_code == 200
    assert direct.json()["client"]["workitems_held"] is True
    assert direct["ETag"] != inherited["ETag"]


@pytest.mark.parametrize("route", ["workitem_create", "workitem_update", "workitem_status_update", "event_update"])
def test_replay_under_a_new_hold_is_a_business_rejection(
    client, facility, staff_user, admin_user, client_identified, sample_workitem, sample_event, route
):
    client.force_login(staff_user)
    bundle = build_client_offline_bundle(staff_user, facility, client_identified)
    (task,) = bundle["workitems"]
    (event,) = bundle["events"]
    assert task["can_edit"] and event["can_edit"]
    task_title = sample_workitem.title
    event_data = sample_event.data_json.copy()
    kwargs = {"pk": sample_workitem.pk}
    payload = {"title": "Local task", "item_type": "task", "priority": "normal", "client": str(client_identified.pk)}
    if route == "workitem_create":
        kwargs = {}
    elif route == "workitem_update":
        payload["expected_updated_at"] = task["updated_at"]
    elif route == "workitem_status_update":
        payload = {"status": "done", "expected_updated_at": task["updated_at"]}
    else:
        kwargs = {"pk": sample_event.pk}
        payload = {"dauer": "9", "notiz": "Local edit", "expected_updated_at": event["updated_at"]}

    _hold(admin_user, client_identified)
    response = client.post(reverse(f"core:{route}", kwargs=kwargs), payload, HTTP_ACCEPT="application/json")

    sample_workitem.refresh_from_db()
    sample_event.refresh_from_db()
    assert WorkItem.objects.for_facility(facility).count() == 1
    assert sample_workitem.status == WorkItem.Status.OPEN
    assert sample_workitem.title == task_title
    assert sample_workitem.updated_at.isoformat() == task["updated_at"]
    assert sample_event.data_json == event_data
    assert sample_event.updated_at.isoformat() == event["updated_at"]
    assert response.status_code == 422
    body = response.json()
    assert body["error"] == "invalid"
    (error,) = body["errors"]["__all__"]
    assert error["code"] == "active_legal_hold"
    assert "Aufbewahrungssperre" in error["message"]
    assert PRIVATE_REASON not in response.content.decode()
    assert "server_state" not in body


def test_replaying_a_case_contact_respects_a_new_hold_but_a_standalone_contact_is_allowed(
    client, facility, admin_user, staff_user, client_identified, case_open, doc_type_contact
):
    client.force_login(staff_user)
    (case,) = build_client_offline_bundle(staff_user, facility, client_identified)["cases"]
    assert case["active_legal_hold"] is False
    payload = {
        "client": str(client_identified.pk),
        "document_type": str(doc_type_contact.pk),
        "occurred_at": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
        "dauer": "13",
        "notiz": "New contact",
    }
    _hold(admin_user, client_identified)
    url = reverse("core:event_create")
    denied = client.post(url, {**payload, "case": case["pk"]}, HTTP_ACCEPT="application/json")
    assert denied.status_code == 422
    (error,) = denied.json()["errors"]["__all__"]
    assert error["code"] == "active_legal_hold"
    assert PRIVATE_REASON not in denied.content.decode()
    assert not Event.objects.for_facility(facility).filter(client=client_identified).exists()

    client.post(url, payload, HTTP_ACCEPT="application/json")
    saved = Event.objects.for_facility(facility).get(client=client_identified)
    assert saved.case_id is None
    assert saved.data_json["notiz"] == "New contact"
