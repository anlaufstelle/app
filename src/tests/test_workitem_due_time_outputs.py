"""The optional due time travels wherever the due date leaves the app (Refs #3179).

Access request (JSON and PDF), facility export, offline bundle, the offline
conflict answer, the edit form fingerprint and the case activity anchor.
"""

from datetime import date, time, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Case, WorkItem
from core.services.case.workitems import workitem_form_state_token
from core.services.client import export_client_data, render_client_export_html
from core.services.system.facility_export import _serialize_workitem as facility_workitem
from core.services.system.offline import _serialize_workitem as offline_workitem

pytestmark = pytest.mark.django_db

DUE = date(2026, 12, 20)


@pytest.fixture
def timed_task(facility, client_identified, staff_user):
    return WorkItem.objects.create(
        facility=facility,
        client=client_identified,
        created_by=staff_user,
        assigned_to=staff_user,
        title="Termin begleiten",
        due_date=DUE,
        due_time=time(15, 14),
    )


@pytest.fixture
def all_day_task(facility, client_identified, staff_user):
    return WorkItem.objects.create(
        facility=facility, client=client_identified, created_by=staff_user, title="Ganztägig", due_date=DUE
    )


def _by_title(rows):
    return {row["title"]: row for row in rows}


def test_access_request_json_carries_the_time(timed_task, all_day_task, client_identified, facility, admin_user):
    rows = _by_title(export_client_data(client_identified, facility, admin_user)["work_items"])
    assert (rows["Termin begleiten"]["due_date"], rows["Termin begleiten"]["due_time"]) == ("2026-12-20", "15:14")
    assert (rows["Ganztägig"]["due_date"], rows["Ganztägig"]["due_time"]) == ("2026-12-20", None)


def test_access_request_pdf_shows_the_time_next_to_the_date(
    timed_task, all_day_task, client_identified, facility, admin_user
):
    html = render_client_export_html(client_identified, facility, admin_user)
    assert "<td>2026-12-20 15:14</td>" in html
    assert "<td>2026-12-20</td>" in html


def test_facility_export_carries_the_time(timed_task, all_day_task):
    assert facility_workitem(timed_task)["due_time"] == "15:14"
    assert facility_workitem(all_day_task)["due_time"] is None


def test_offline_bundle_carries_the_time(timed_task, all_day_task, staff_user):
    assert offline_workitem(staff_user, timed_task, held=False)["due_time"] == "15:14"
    assert offline_workitem(staff_user, all_day_task, held=False)["due_time"] is None


def test_offline_conflict_answer_carries_the_server_time(client, staff_user, timed_task):
    client.force_login(staff_user)
    response = client.post(
        reverse("core:workitem_update", kwargs={"pk": timed_task.pk}),
        {"item_type": "task", "title": "Neu", "priority": "normal", "due_date": "", "due_time": ""},
        HTTP_ACCEPT="application/json",
    )
    assert response.status_code == 409
    server_state = response.json()["server_state"]
    assert (server_state["due_date"], server_state["due_time"]) == ("2026-12-20", "15:14")


def test_form_fingerprint_changes_with_the_time(timed_task):
    before = workitem_form_state_token(timed_task)
    timed_task.due_time = time(15, 15)
    assert workitem_form_state_token(timed_task) != before


def test_changing_the_time_counts_as_case_activity(timed_task, case_open):
    old = timezone.now() - timedelta(days=3)
    Case.objects.filter(pk=case_open.pk).update(created_at=old, last_activity_at=old)
    timed_task.due_time = time(16, 0)
    timed_task.save(update_fields=["due_time"])
    case_open.refresh_from_db()
    assert case_open.last_activity_at > old
