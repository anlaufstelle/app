"""A time filter keeps and shows its exact times in the Django admin (Refs #3353).

Packages can store fractions of a second. The time fields of the admin show
whole seconds, so saving another field must leave the stored times alone, and
the name of the time filter must not show another time than the stored one.
"""

import re
from datetime import time

import pytest
from django.contrib.admin.models import LogEntry
from django.urls import reverse

from core.models import AuditLog, TimeFilter
from tests.test_admin_audit_completeness import form_data

DAY_END = time(23, 59, 59, 999999)


@pytest.fixture
def system_browser(client, super_admin_user):
    client.force_login(super_admin_user)
    return client


def _save(browser, window, **changes):
    path = reverse("admin:core_timefilter_change", args=[window.pk])
    data = form_data(browser.get(path)) | changes
    response = browser.post(path, data, follow=True)
    assert response.redirect_chain, response.context["adminform"].form.errors
    window.refresh_from_db()
    return response


@pytest.mark.django_db
@pytest.mark.parametrize(
    "stored", [DAY_END, time(8, 0, 0, 5), time(8, 0, 30)], ids=["with-seconds", "fraction-only", "seconds-only"]
)
@pytest.mark.parametrize("name", ["start_time", "end_time"])
def test_an_unchanged_time_keeps_its_stored_value(system_browser, facility, name, stored):
    times = {"start_time": time(6), "end_time": time(7)} | {name: stored}
    window = TimeFilter.objects.create(facility=facility, label="Dienst", **times)

    response = _save(system_browser, window, label="Spätdienst")

    assert window.label == "Spätdienst"
    assert {field: getattr(window, field) for field in times} == times
    entry = AuditLog.objects.get(
        target_type="TimeFilter", target_id=str(window.pk), action=AuditLog.Action.CONFIG_UPDATE
    )
    assert entry.detail["changed_fields"] == ["label"]
    # Confirmation and history name the stored times, not the ones of the form.
    assert LogEntry.objects.get(object_id=str(window.pk)).object_repr == str(window)
    assert str(window) in str(next(iter(response.context["messages"])))


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("entered", "saved"),
    [("23:59", time(23, 59)), ("23:59:58", time(23, 59, 58)), ("22:15:30", time(22, 15, 30))],
)
def test_a_changed_time_is_saved_as_entered(system_browser, facility, entered, saved):
    window = TimeFilter.objects.create(facility=facility, label="Dienst", start_time=time(8, 0, 0, 5), end_time=DAY_END)
    _save(system_browser, window, end_time=entered)
    assert (window.start_time, window.end_time) == (time(8, 0, 0, 5), saved)


@pytest.mark.django_db
def test_a_missing_time_is_still_refused(system_browser, facility):
    window = TimeFilter.objects.create(facility=facility, label="Dienst", start_time=time(8), end_time=DAY_END)
    path = reverse("admin:core_timefilter_change", args=[window.pk])
    data = form_data(system_browser.get(path)) | {"end_time": ""}
    response = system_browser.post(path, data)
    assert set(response.context["adminform"].form.errors) == {"end_time"}
    window.refresh_from_db()
    assert window.end_time == DAY_END


@pytest.mark.django_db
def test_a_new_time_filter_is_saved_as_entered(system_browser, facility):
    path = reverse("admin:core_timefilter_add")
    data = form_data(system_browser.get(path)) | {
        "facility": str(facility.pk),
        "label": "Dienst",
        "start_time": "08:00:30",
        "end_time": "16:00",
    }
    assert system_browser.post(path, data).status_code == 302
    window = TimeFilter.objects.get(facility=facility)
    assert (window.start_time, window.end_time) == (time(8, 0, 30), time(16))


NAMES = pytest.mark.parametrize(
    ("start", "end", "shown"),
    [
        pytest.param(time(8), time(16), "Dienst (08:00–16:00)", id="whole-minutes"),
        pytest.param(time(8, 0, 30), time(16), "Dienst (08:00:30–16:00:00)", id="seconds-at-the-start"),
        pytest.param(time(8), time(16, 0, 1), "Dienst (08:00:00–16:00:01)", id="seconds-at-the-end"),
        pytest.param(time(16), DAY_END, "Dienst (16:00:00.000000–23:59:59.999999)", id="fraction-at-the-end"),
        pytest.param(time(8, 0, 0, 5), time(16), "Dienst (08:00:00.000005–16:00:00.000000)", id="fraction-only"),
    ],
)


@NAMES
def test_the_name_shows_seconds_as_soon_as_one_time_has_some(start, end, shown):
    assert str(TimeFilter(label="Dienst", start_time=start, end_time=end)) == shown


@pytest.mark.django_db
@NAMES
def test_the_deletion_page_of_the_admin_shows_the_stored_times(system_browser, facility, start, end, shown):
    window = TimeFilter.objects.create(facility=facility, label="Dienst", start_time=start, end_time=end)
    page = system_browser.get(reverse("admin:core_timefilter_delete", args=[window.pk]))
    assert shown in page.content.decode()


@pytest.mark.django_db
@NAMES
def test_the_list_of_the_admin_shows_the_stored_times(system_browser, facility, start, end, shown):
    TimeFilter.objects.create(facility=facility, label="Dienst", start_time=start, end_time=end)
    page = system_browser.get(reverse("admin:core_timefilter_changelist"))
    assert len(page.context["cl"].result_list) == 1
    columns = re.findall(
        r'<td class="field-[a-z_]*(?:start|end)_time[^"]*"[^>]*>(.*?)</td>', page.content.decode(), re.S
    )
    assert "–".join(column.strip() for column in columns) == shown.removeprefix("Dienst (").removesuffix(")")
