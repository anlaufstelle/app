"""The revision sent to a browser must order the switch values it receives."""

import json
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.conf import settings as django_settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from core.middleware import facility_scope
from core.models import Settings, User
from core.views.offline import OfflineQuickExitStateView


@pytest.mark.django_db
def test_later_read_of_changed_switch_has_newer_revision(rf, staff_user, settings_obj, monkeypatch):
    make_time = Mock(side_effect=[100_000_000, 200_000_000])
    monkeypatch.setattr(facility_scope, "time", SimpleNamespace(time_ns=make_time), raising=False)
    view = OfflineQuickExitStateView.as_view()
    url = reverse("core:offline_quick_exit_state")

    def signed_in_request():
        request = rf.get(url)
        request.user = User.objects.get(pk=staff_user.pk)
        request.session = {}
        return request

    before_change = {}

    def after_other_request_started(request):
        second_response = facility_scope.FacilityScopeMiddleware(view)(signed_in_request())
        before_change.update(json.loads(second_response.content))
        Settings.objects.filter(pk=settings_obj.pk).update(shoulder_surfing_protection_enabled=False)
        return view(request)

    first_response = facility_scope.FacilityScopeMiddleware(after_other_request_started)(signed_in_request())
    after_change = json.loads(first_response.content)

    assert before_change["scope"] == after_change["scope"] == str(staff_user.facility_id)
    assert before_change["enabled"] is True
    assert after_change["enabled"] is False
    assert after_change["revision"] > before_change["revision"]


@pytest.mark.django_db
def test_revision_changes_only_with_persisted_switch_state(client, staff_user, settings_obj, facility):
    client.force_login(staff_user)
    url = reverse("core:offline_quick_exit_state")
    first = client.get(url).json()
    assert client.get(url).json() == first
    Settings.objects.filter(pk=settings_obj.pk).update(shoulder_surfing_protection_enabled=False)
    off = client.get(url).json()
    assert off["revision"] > first["revision"]
    assert off["enabled"] is False
    facility.name = "Changed facility name"
    facility.save()
    assert client.get(url).json() == off
    Settings.objects.filter(pk=settings_obj.pk).update(shoulder_surfing_protection_enabled=True)
    on = client.get(url).json()
    assert on["revision"] > off["revision"]
    assert on["enabled"] is True
    User.objects.filter(pk=staff_user.pk).update(show_quick_exit_button=False)
    hidden = client.get(url).json()
    assert hidden["revision"] > on["revision"]
    assert hidden["enabled"] is True and hidden["button"] is False
    Settings.objects.filter(pk=settings_obj.pk).delete()
    assert client.get(url).json()["revision"] > hidden["revision"]


@pytest.mark.django_db
def test_state_reads_personal_switch_and_revision_from_the_same_snapshot(rf, staff_user, settings_obj):
    request = rf.get(reverse("core:offline_quick_exit_state"))
    request.user = staff_user
    request.session = {}

    def respond(request):
        User.objects.filter(pk=staff_user.pk).update(show_quick_exit_button=False)
        return OfflineQuickExitStateView.as_view()(request)

    response = facility_scope.FacilityScopeMiddleware(respond)(request)
    assert json.loads(response.content)["button"] is False


@pytest.mark.django_db
def test_archiving_during_a_request_does_not_publish_an_active_state(rf, staff_user, settings_obj, facility):
    request = rf.get(reverse("core:offline_quick_exit_state"))
    request.user = staff_user
    request.session = {}

    def respond(request):
        facility.is_active = False
        facility.save(update_fields=["is_active"])
        return OfflineQuickExitStateView.as_view()(request)

    response = facility_scope.FacilityScopeMiddleware(respond)(request)
    state = json.loads(response.content)
    assert state["archived"] is True
    assert "scope" not in state and "url" not in state


@pytest.mark.django_db
@pytest.mark.parametrize("change", ["reactivate", "unassign"])
def test_archive_page_with_a_changed_account_or_facility_revalidates(
    client, staff_user, settings_obj, facility, monkeypatch, change
):
    from core.models import Facility
    from tests.test_quick_exit_facility_switch import _body

    facility.is_active = False
    facility.save(update_fields=["is_active"])
    client.force_login(staff_user)
    original = facility_scope.FacilityScopeMiddleware._archived_switches

    def read(request, own_facility):
        if change == "reactivate":
            Facility.objects.filter(pk=facility.pk).update(is_active=True)
        else:
            User.objects.filter(pk=staff_user.pk).update(facility=None)
        return original(request, own_facility)

    monkeypatch.setattr(facility_scope.FacilityScopeMiddleware, "_archived_switches", staticmethod(read))
    response = client.get(reverse("core:zeitstrom"))
    assert response.status_code == 403
    body = _body(response.content.decode())
    assert "data-quick-exit-enabled" not in body
    assert body["data-quick-exit-state-url"] == reverse("core:offline_quick_exit_state")


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field", "value", "key"),
    [("quick_exit_url", "https://example.org/new", "url"), ("privacy_screen_on_blur", True, "privacyScreen")],
)
def test_revision_also_orders_target_and_privacy_screen(client, staff_user, settings_obj, field, value, key):
    client.force_login(staff_user)
    url = reverse("core:offline_quick_exit_state")
    before = client.get(url).json()
    Settings.objects.filter(pk=settings_obj.pk).update(**{field: value})
    after = client.get(url).json()
    assert after[key] == value
    assert after["revision"] > before["revision"]


@pytest.mark.django_db
def test_rolled_back_switch_does_not_publish_a_revision(client, staff_user, settings_obj):
    from django.db import transaction

    client.force_login(staff_user)
    url = reverse("core:offline_quick_exit_state")
    before = client.get(url).json()
    with transaction.atomic():
        Settings.objects.filter(pk=settings_obj.pk).update(shoulder_surfing_protection_enabled=False)
        transaction.set_rollback(True)
    assert client.get(url).json() == before


@pytest.mark.django_db(transaction=True)
def test_a_reapplied_revision_migration_stays_ahead_of_stored_states(client, staff_user, settings_obj):
    """Browsers keep revisions across a rollback; a recreated sequence must not restart below them."""
    url = reverse("core:offline_quick_exit_state")
    client.force_login(staff_user)
    for enabled in (False, True, False):
        Settings.objects.filter(pk=settings_obj.pk).update(shoulder_surfing_protection_enabled=enabled)
    stored = client.get(url).json()
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate([("core", "0261_settings_shoulder_surfing_protection")])
        MigrationExecutor(connection).migrate([("core", "0262_facility_quick_exit_revision")])
    finally:
        MigrationExecutor(connection).migrate(leaves)
    Settings.objects.filter(pk=settings_obj.pk).update(shoulder_surfing_protection_enabled=True)

    current = client.get(url).json()

    assert (current["scope"], current["account"], current["enabled"]) == (stored["scope"], stored["account"], True)
    assert current["revision"] > stored["revision"], (stored, current)


def _wait_until(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.02)


@pytest.mark.django_db(transaction=True)
def test_accounts_moved_in_opposite_directions_do_not_deadlock(staff_user, second_facility_user):
    """Moving an account locks its old and new facility in the same order for everybody."""
    low, high = sorted([staff_user.facility_id, second_facility_user.facility_id])
    moved_up = staff_user if staff_user.facility_id == low else second_facility_user
    moved_down = second_facility_user if moved_up is staff_user else staff_user
    params = connection.get_connection_params()
    holder, down_connection, up_connection = (connection.get_new_connection(params) for _ in range(3))
    results = {}

    def move(raw, user, target, name):
        try:
            with raw.cursor() as cursor:
                cursor.execute("SET lock_timeout = '10s'")
                cursor.execute("UPDATE core_user SET facility_id = %s WHERE id = %s", [target, user.pk])
            raw.commit()
            results[name] = "committed"
        except Exception as error:  # noqa: BLE001 - the error class is the observation
            raw.rollback()
            results[name] = type(error).__name__

    def waits_for_a_lock(raw):
        with connection.cursor() as cursor:
            cursor.execute("SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", [raw.info.backend_pid])
            row = cursor.fetchone()
        return row is not None and row[0] == "Lock"

    try:
        # Hold the facility both moves need, so that both queue up in a known order.
        with holder.cursor() as cursor:
            cursor.execute("SELECT 1 FROM core_facility WHERE id = %s FOR UPDATE", [high])
        down = threading.Thread(target=move, args=(down_connection, moved_down, low, "down"))
        down.start()
        _wait_until(lambda: waits_for_a_lock(down_connection))
        up = threading.Thread(target=move, args=(up_connection, moved_up, high, "up"))
        up.start()
        _wait_until(lambda: waits_for_a_lock(up_connection))
        holder.rollback()
        down.join(15)
        up.join(15)
    finally:
        for raw in (holder, down_connection, up_connection):
            raw.close()

    assert results == {"down": "committed", "up": "committed"}


@pytest.mark.django_db
def test_restore_advance_puts_revisions_above_those_handed_out_after_the_backup(client, staff_user, settings_obj):
    """A restored backup lowers the revisions; the advance in restore.sh must lift them above devices."""
    url = reverse("core:offline_quick_exit_state")
    client.force_login(staff_user)
    backup = client.get(url).json()
    Settings.objects.filter(pk=settings_obj.pk).update(shoulder_surfing_protection_enabled=False)
    device = client.get(url).json()
    with connection.cursor() as cursor:
        # What loading the dump does: values and sequence go back to the backup, no trigger fires.
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("ALTER TABLE core_facility DISABLE TRIGGER USER")
        cursor.execute("ALTER TABLE core_settings DISABLE TRIGGER USER")
        cursor.execute(
            "UPDATE core_facility SET quick_exit_revision = %s WHERE id = %s",
            [backup["revision"], staff_user.facility_id],
        )
        cursor.execute(
            "UPDATE core_settings SET shoulder_surfing_protection_enabled = true WHERE facility_id = %s",
            [staff_user.facility_id],
        )
        cursor.execute("ALTER TABLE core_settings ENABLE TRIGGER USER")
        cursor.execute("ALTER TABLE core_facility ENABLE TRIGGER USER")
        cursor.execute("SELECT setval('core_quick_exit_revision_seq', %s)", [backup["revision"]])
    restored = client.get(url).json()
    assert restored["enabled"] is True and restored["revision"] < device["revision"]
    helper = Path(django_settings.BASE_DIR).parent / "scripts" / "ops" / "lib" / "quick_exit_revision.sh"
    sql = subprocess.run(
        ["bash", "-c", 'source "$1" && quick_exit_advance_sql "$2"', "_", str(helper), str(device["revision"])],
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    ).stdout

    with connection.cursor() as cursor:
        cursor.execute(sql)
    advanced = client.get(url).json()

    assert advanced["enabled"] is True
    assert advanced["revision"] > device["revision"], (device, advanced)
