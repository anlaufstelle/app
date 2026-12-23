import re
from datetime import time

import pytest
from django.urls import reverse

from core.models import AuditLog, Event, TimeFilter

pytestmark = pytest.mark.django_db


def test_time_filter_crud_and_audit(client, admin_user, facility, sample_event):
    client.force_login(admin_user)
    overview = reverse("core:config_time_filter_list")
    data = {"label": "Nachtdienst", "start_time": "22:00", "end_time": "08:00", "is_active": "on", "sort_order": 2}

    hub = client.get(reverse("core:verwaltung_uebersicht"))
    assert overview.encode() in hub.content
    response = client.post(reverse("core:config_time_filter_create"), data)
    assert response.status_code == 302
    assert response.url == overview
    window = TimeFilter.objects.get(facility=facility, label="Nachtdienst")
    assert window.start_time == time(22) and window.end_time == time(8)
    body = client.get(overview).content.decode()
    assert "22:00–08:00, über Mitternacht" in body
    assert "Einträge genau zum Schichtwechsel zählen zur beginnenden Schicht." in body
    timeline = client.get(reverse("core:zeitstrom"), {"time_filter": window.pk})
    assert window in timeline.context["time_filters"]

    edit = reverse("core:config_time_filter_update", args=[window.pk])
    assert b'value="22:00"' in client.get(edit).content
    assert client.post(edit, {**data, "end_time": "07:00"}).status_code == 302
    window.refresh_from_db()
    assert window.end_time == time(7)

    toggle = reverse("core:config_time_filter_toggle", args=[window.pk])
    response = client.post(toggle, {"active": "0"}, HTTP_HX_REQUEST="true")
    assert response.status_code == 200
    assert b"Inaktiv" in response.content and b"<html" not in response.content
    assert client.post(toggle, {"active": "0"}).url == overview
    window.refresh_from_db()
    assert not window.is_active
    assert window not in client.get(reverse("core:zeitstrom")).context["time_filters"]

    delete = reverse("core:config_time_filter_delete", args=[window.pk])
    assert client.get(delete).status_code == 200
    assert TimeFilter.objects.filter(pk=window.pk).exists()
    assert client.post(delete).url == overview
    assert not TimeFilter.objects.filter(pk=window.pk).exists()
    assert Event.objects.filter(pk=sample_event.pk).exists()

    changes = list(
        AuditLog.objects.filter(target_type="TimeFilter", target_id=str(window.pk))
        .order_by("timestamp", "pk")
        .values_list("action", "detail")
    )
    assert changes == [
        (
            AuditLog.Action.CONFIG_CREATE,
            {"name": window.label, "changed_fields": ["label", "start_time", "end_time", "sort_order"]},
        ),
        (AuditLog.Action.CONFIG_UPDATE, {"name": window.label, "changed_fields": ["end_time"]}),
        (AuditLog.Action.CONFIG_UPDATE, {"name": window.label, "changed_fields": ["is_active"]}),
        (AuditLog.Action.CONFIG_DELETE, {"name": window.label}),
    ]


@pytest.mark.parametrize(
    ("changes", "invalid_field"), [({}, "label"), ({"label": "Gleich", "end_time": "09:00"}, "end_time")]
)
def test_create_time_filter_reports_form_errors(client, admin_user, facility, changes, invalid_field):
    client.force_login(admin_user)
    TimeFilter.objects.create(facility=facility, label="Dienst", start_time=time(9), end_time=time(10))
    response = client.post(
        reverse("core:config_time_filter_create"),
        {"label": "Dienst", "start_time": "09:00", "end_time": "10:00", "sort_order": 0, **changes},
    )
    assert response.status_code == 400
    assert invalid_field in response.context["form"].errors
    assert TimeFilter.objects.for_facility(facility).count() == 1
    assert not AuditLog.objects.filter(target_type="TimeFilter").exists()


def test_time_filter_list_uses_model_order_and_excludes_foreign_windows(client, admin_user, facility, other_facility):
    for label, start, order in (("Zweite Schicht", 10, 0), ("Erste Schicht", 8, 0), ("Letzte Schicht", 7, 1)):
        TimeFilter.objects.create(
            facility=facility, label=label, start_time=time(start), end_time=time(18), sort_order=order
        )
    TimeFilter.objects.create(
        facility=other_facility, label="Andere Einrichtung", start_time=time(8), end_time=time(18)
    )
    client.force_login(admin_user)
    body = client.get(reverse("core:config_time_filter_list")).content.decode()
    assert body.index("Erste Schicht") < body.index("Zweite Schicht") < body.index("Letzte Schicht")
    assert "Andere Einrichtung" not in body


def test_time_filter_labels_are_unique_only_within_the_facility(client, admin_user, facility, other_facility):
    TimeFilter.objects.create(facility=other_facility, label="Dienst", start_time=time(9), end_time=time(10))
    client.force_login(admin_user)
    response = client.post(
        reverse("core:config_time_filter_create"),
        {"label": "Dienst", "start_time": "09:00", "end_time": "10:00", "sort_order": 0},
    )
    assert response.status_code == 302
    assert TimeFilter.objects.for_facility(facility).filter(label="Dienst").exists()


def test_unchanged_times_keep_their_stored_seconds(client, admin_user, facility):
    """Admin and restored backups can store seconds; saving another field must not drop them (Refs #3353)."""
    window = TimeFilter.objects.create(
        facility=facility, label="Nachtdienst", start_time=time(21, 30, 15), end_time=time(6)
    )
    client.force_login(admin_user)
    edit = reverse("core:config_time_filter_update", args=[window.pk])

    form = client.get(edit).context["form"]
    shown = {name: form[name].value() for name in form.fields}
    shown |= {name: form[name].subwidgets[0].data["value"] for name in ("start_time", "end_time")}
    assert shown["start_time"] == "21:30:15"
    assert shown["end_time"] == "06:00"
    # Without step="1" browsers only offer full minutes from the stored value.
    assert 'step="1"' in str(form["start_time"])
    assert "step=" not in str(form["end_time"])

    data = {**shown, "is_active": "on", "label": "Spätdienst"}
    assert client.post(edit, data).status_code == 302

    window.refresh_from_db()
    assert (window.label, window.start_time, window.end_time) == ("Spätdienst", time(21, 30, 15), time(6))
    change = AuditLog.objects.get(target_type="TimeFilter", target_id=str(window.pk))
    assert change.detail["changed_fields"] == ["label"]


def test_stored_seconds_can_be_removed(client, admin_user, facility):
    window = TimeFilter.objects.create(facility=facility, label="Dienst", start_time=time(8, 0, 30), end_time=time(16))
    client.force_login(admin_user)
    data = {"label": "Dienst", "start_time": "08:00", "end_time": "16:00", "is_active": "on", "sort_order": 0}

    assert client.post(reverse("core:config_time_filter_update", args=[window.pk]), data).status_code == 302

    window.refresh_from_db()
    assert window.start_time == time(8)


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize(
    ("start", "end", "shown"),
    [
        pytest.param(time(8), time(16), "08:00–16:00", id="whole-minutes"),
        pytest.param(time(8, 0, 30), time(16), "08:00:30–16:00:00", id="seconds-at-the-start"),
        pytest.param(time(8), time(16, 0, 1), "08:00:00–16:00:01", id="seconds-at-the-end"),
        pytest.param(time(22, 0, 30), time(6), "22:00:30–06:00:00, über Mitternacht", id="seconds-over-midnight"),
        pytest.param(time(16), time(23, 59, 59, 999999), "16:00:00.000000–23:59:59.999999", id="microseconds"),
    ],
)
def test_the_list_shows_stored_seconds(client, admin_user, facility, language, start, end, shown):
    """Admin and packages can store seconds; the list must not show another time than the stored one (Refs #3353)."""
    admin_user.preferred_language = language
    admin_user.save()
    window = TimeFilter.objects.create(facility=facility, label="Dienst", start_time=start, end_time=end)
    client.force_login(admin_user)
    if language == "en":
        shown = shown.replace("über Mitternacht", "overnight")

    page = client.get(reverse("core:config_time_filter_list"))
    row = client.post(
        reverse("core:config_time_filter_toggle", args=[window.pk]), {"active": "1"}, HTTP_HX_REQUEST="true"
    )

    for response in (page, row):
        cells = re.findall(r"<td[^>]*text-ink-soft[^>]*>(.*?)</td>", response.content.decode(), re.DOTALL)
        assert [cell.strip() for cell in cells] == [shown]


@pytest.mark.parametrize("stored", [time(23, 59, 59, 999999), time(8, 0, 0, 5)], ids=["with-seconds", "without"])
def test_unchanged_times_keep_their_stored_microseconds(client, admin_user, facility, stored):
    """The field shows no microseconds, so saving something else must leave the stored time alone (Refs #3353)."""
    window = TimeFilter.objects.create(facility=facility, label="Dienst", start_time=stored, end_time=time(6))
    client.force_login(admin_user)
    edit = reverse("core:config_time_filter_update", args=[window.pk])
    form = client.get(edit).context["form"]
    shown = {name: form[name].subwidgets[0].data["value"] for name in ("start_time", "end_time")}

    data = {**shown, "end_time": "07:00", "is_active": "on", "sort_order": 0, "label": "Spätdienst"}
    assert client.post(edit, data).status_code == 302

    window.refresh_from_db()
    assert (window.label, window.start_time, window.end_time) == ("Spätdienst", stored, time(7))
