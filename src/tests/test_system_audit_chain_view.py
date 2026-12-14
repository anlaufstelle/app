"""System area page for audit chain breaks and their acknowledgement (Refs #3035)."""

import time
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import transaction
from django.urls import reverse

from core.models import AuditLog
from core.services.audit import audit_event
from core.services.audit.chain import REASON_ANCHOR_UNVERIFIED, verify_chain
from core.services.audit.hwm import HighWaterMarkStore
from core.services.security.sudo_mode import SUDO_SESSION_KEY
from core.services.system import bypass_replication_triggers
from tests.test_audit_chain_acknowledgement import MISMATCH, _acknowledge, _edit, _rows

pytestmark = pytest.mark.django_db

LINKAGE = "prev_hash linkage break (row deleted/inserted)"
PAGE = "core:system_audit_chain"
ACTION = "core:system_audit_chain_acknowledge"


def _broken_chain(facility, user=None):
    rows = [
        audit_event(AuditLog.Action.CLIENT_UPDATE, user=user, facility=facility, detail={"count": i}) for i in range(4)
    ]
    with transaction.atomic(), bypass_replication_triggers():
        AuditLog.objects.filter(pk=rows[1].pk).delete()
    return rows


def _payload(facility, row, chain=None):
    shown = verify_chain(facility)
    key = (str(row.pk), LINKAGE)
    return {
        "chain": chain if chain is not None else (str(facility.pk) if facility else "system"),
        "row_id": key[0],
        "fingerprint": shown.fingerprints[key],
        "predecessor_hash": shown.predecessors[key],
        "justification": "Restore from backup",
    }


def _acks():
    return AuditLog.objects.filter(action=AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED)


@pytest.fixture
def super_client(client, super_admin_user, settings):
    settings.SUDO_MODE_ENABLED = True
    client.force_login(super_admin_user)
    session = client.session
    session["mfa_verified"] = True
    session[SUDO_SESSION_KEY] = int(time.time()) + 900
    session.save()
    return client


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------


def test_page_lists_the_chains_without_verifying(super_client, facility, other_facility):
    response = super_client.get(reverse(PAGE))

    assert response.status_code == 200
    keys = [key for key, _label in response.context["chains"]]
    assert keys[0] == "system"
    assert set(keys[1:]) == {str(facility.pk), str(other_facility.pk)}
    assert "result" not in response.context


def test_page_shows_the_open_breaks_of_the_selected_chain_only(super_client, facility, other_facility, staff_user):
    rows = _broken_chain(facility, staff_user)
    foreign = _broken_chain(other_facility)

    response = super_client.get(reverse(PAGE), {"chain": str(facility.pk)})

    assert response.status_code == 200
    content = response.content.decode()
    assert [item["row_id"] for item in response.context["open_breaks"]] == [str(rows[2].pk)]
    assert response.context["open_breaks"][0]["fingerprint"]
    assert str(rows[2].pk) in content
    assert str(foreign[2].pk) not in content
    assert reverse(ACTION) in content


def test_page_shows_an_acknowledged_break_with_who_and_why(super_client, facility, staff_user):
    rows = _broken_chain(facility, staff_user)
    super_client.post(reverse(ACTION), _payload(facility, rows[2]))

    response = super_client.get(reverse(PAGE), {"chain": str(facility.pk)})

    assert response.context["result"].ok is True
    assert response.context["open_breaks"] == []
    [entry] = response.context["acknowledged_breaks"]
    assert entry["item"].row_id == str(rows[2].pk)
    content = response.content.decode()
    assert "Restore from backup" in content
    assert "testsuperadmin" in content


@pytest.mark.parametrize("chain", ["not-a-uuid", "00000000-0000-4000-8000-000000000000"])
def test_unknown_chain_is_404(super_client, chain):
    assert super_client.get(reverse(PAGE), {"chain": chain}).status_code == 404


def test_page_reports_an_unreadable_anchor_and_still_verifies(super_client, facility, staff_user, settings, tmp_path):
    anchor = tmp_path / "hwm.json"
    anchor.write_text('{"chains": {}, "sig": "forged"}')
    settings.AUDIT_HWM_PATH = str(anchor)
    rows = _broken_chain(facility, staff_user)

    response = super_client.get(reverse(PAGE), {"chain": str(facility.pk)})

    assert response.status_code == 200
    assert response.context["anchor_error"]
    assert [item["row_id"] for item in response.context["open_breaks"]] == [str(rows[2].pk)]


def test_intact_chain_with_an_unverifiable_anchor_is_not_shown_as_intact(
    super_client, facility, staff_user, settings, tmp_path
):
    anchor = tmp_path / "hwm.json"
    anchor.write_text('{"chains": {}, "sig": "forged"}')
    settings.AUDIT_HWM_PATH = str(anchor)
    for i in range(3):
        audit_event(AuditLog.Action.CLIENT_UPDATE, user=staff_user, facility=facility, detail={"count": i})

    response = super_client.get(reverse(PAGE), {"chain": str(facility.pk)})

    assert response.context["result"].ok is True
    content = response.content.decode()
    assert "Kette intakt" not in content
    assert "Anker nicht prüfbar" in content


def _intact(facility, staff_user):
    for i in range(3):
        audit_event(AuditLog.Action.CLIENT_UPDATE, user=staff_user, facility=facility, detail={"count": i})


def test_intact_chain_without_a_configured_anchor_is_not_shown_as_intact(super_client, facility, staff_user, settings):
    settings.AUDIT_HWM_PATH = ""
    _intact(facility, staff_user)

    content = super_client.get(reverse(PAGE), {"chain": str(facility.pk)}).content.decode()

    assert "Kette intakt" not in content
    assert "Kein externer Anker eingerichtet" in content


@pytest.mark.parametrize("anchor_file", [False, True])
def test_intact_chain_without_an_anchored_state_is_not_shown_as_intact(
    super_client, facility, other_facility, staff_user, settings, tmp_path, anchor_file
):
    settings.AUDIT_HWM_PATH = str(tmp_path / "hwm.json")
    if anchor_file:
        store = HighWaterMarkStore.load(str(tmp_path / "hwm.json"))
        store.record(other_facility.pk, 1, "f" * 64, None)
        store.save()
    _intact(facility, staff_user)

    content = super_client.get(reverse(PAGE), {"chain": str(facility.pk)}).content.decode()

    assert "Kette intakt" not in content
    assert "Kein Vergleichsstand" in content


def test_restored_retired_chain_is_not_shown_as_intact(super_client, facility, staff_user, settings, tmp_path):
    settings.AUDIT_HWM_PATH = str(tmp_path / "hwm.json")
    store = HighWaterMarkStore.load(str(tmp_path / "hwm.json"))
    store.record(facility.pk, 1, "f" * 64, None)
    store.retire(facility.pk, reason="Closed", at="2026-01-01T00:00:00+00:00")
    store.save()
    _intact(facility, staff_user)

    content = super_client.get(reverse(PAGE), {"chain": str(facility.pk)}).content.decode()

    assert "Kette intakt" not in content
    assert "als stillgelegt verzeichnet" in content


def test_intact_chain_with_its_anchored_state_is_shown_as_intact(
    super_client, facility, staff_user, settings, tmp_path
):
    from django.core.management import call_command

    settings.AUDIT_HWM_PATH = str(tmp_path / "hwm.json")
    _intact(facility, staff_user)
    call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())

    content = super_client.get(reverse(PAGE), {"chain": str(facility.pk)}).content.decode()

    assert "Kette intakt" in content


def test_page_shows_the_break_reason_in_the_interface_language(super_client, facility, staff_user):
    _broken_chain(facility, staff_user)

    content = super_client.get(reverse(PAGE), {"chain": str(facility.pk)}).content.decode()

    assert "Verkettung unterbrochen (Zeile gelöscht oder eingefügt)" in content
    assert "prev_hash linkage break" not in content


# ---------------------------------------------------------------------------
# Action
# ---------------------------------------------------------------------------


def test_acknowledging_writes_the_audit_row_and_redirects_to_the_chain(super_client, facility, staff_user):
    rows = _broken_chain(facility, staff_user)

    response = super_client.post(reverse(ACTION), _payload(facility, rows[2]))

    assert response.status_code == 302
    assert response.url == f"{reverse(PAGE)}?chain={facility.pk}"
    ack = _acks().get()
    assert ack.facility_id == facility.pk
    assert ack.detail["justification"] == "Restore from backup"
    assert verify_chain(facility).ok is True


def test_system_chain_break_is_acknowledged_in_the_system_chain(super_client):
    rows = _broken_chain(None)

    response = super_client.post(reverse(ACTION), _payload(None, rows[2]))

    assert response.status_code == 302
    assert _acks().get().facility_id is None
    assert verify_chain(None).ok is True


def test_confirmation_of_a_gap_that_grew_since_display_writes_nothing(super_client, facility, staff_user):
    rows = [
        audit_event(AuditLog.Action.CLIENT_UPDATE, user=staff_user, facility=facility, detail={"count": i})
        for i in range(5)
    ]
    with transaction.atomic(), bypass_replication_triggers():
        AuditLog.objects.filter(pk=rows[2].pk).delete()
    page = super_client.get(reverse(PAGE), {"chain": str(facility.pk)})
    [shown] = page.context["open_breaks"]
    content = page.content.decode()
    assert f'name="predecessor_hash" value="{shown["predecessor_hash"]}"' in content
    with transaction.atomic(), bypass_replication_triggers():
        AuditLog.objects.filter(pk=rows[1].pk).delete()

    response = super_client.post(
        reverse(ACTION),
        {
            "chain": str(facility.pk),
            "row_id": shown["row_id"],
            "fingerprint": shown["fingerprint"],
            "predecessor_hash": shown["predecessor_hash"],
            "justification": "Restore from backup",
        },
        follow=True,
    )

    assert not _acks().exists()
    assert "seit der Anzeige geändert" in response.content.decode()


def test_acknowledging_without_an_anchor_says_it_stays_in_the_audit_log(super_client, facility, staff_user, settings):
    settings.AUDIT_HWM_PATH = ""
    rows = _broken_chain(facility, staff_user)

    response = super_client.post(reverse(ACTION), _payload(facility, rows[2]), follow=True)

    content = response.content.decode()
    assert _acks().count() == 1
    assert "Kein externer Anker eingerichtet" in content
    assert "In den externen Anker kommt" not in content


def test_acknowledging_requires_sudo(client, super_admin_user, settings, facility, staff_user):
    settings.SUDO_MODE_ENABLED = True
    client.force_login(super_admin_user)
    session = client.session
    session["mfa_verified"] = True
    session.save()
    rows = _broken_chain(facility, staff_user)

    response = client.post(reverse(ACTION), _payload(facility, rows[2]))

    assert response.status_code == 302
    assert response.url.startswith(reverse("sudo_mode") + "?next=")
    assert not _acks().exists()


def test_break_of_another_facility_cannot_be_acknowledged_under_this_chain(
    super_client, facility, other_facility, staff_user
):
    rows = _broken_chain(facility, staff_user)
    _broken_chain(other_facility)

    response = super_client.post(reverse(ACTION), _payload(facility, rows[2], chain=str(other_facility.pk)))

    assert response.status_code == 302
    assert not _acks().exists()
    assert verify_chain(facility).ok is False


def test_acknowledging_without_justification_changes_nothing(super_client, facility, staff_user):
    rows = _broken_chain(facility, staff_user)
    payload = {**_payload(facility, rows[2]), "justification": "   "}

    response = super_client.post(reverse(ACTION), payload)

    assert response.status_code == 302
    assert not _acks().exists()


@pytest.mark.parametrize("chain", ["", "not-a-uuid", "00000000-0000-4000-8000-000000000000"])
def test_action_with_unknown_chain_changes_nothing(super_client, facility, staff_user, chain):
    rows = _broken_chain(facility, staff_user)

    response = super_client.post(reverse(ACTION), _payload(facility, rows[2], chain=chain))

    assert response.status_code == 302
    assert response.url == reverse(PAGE)
    assert not _acks().exists()


@pytest.mark.parametrize("anchor_state", ["current", "replaced", "invalid"])
def test_web_acknowledgement_rechecks_the_anchored_tail_separately(
    super_client, facility, staff_user, super_admin_user, settings, tmp_path, anchor_state
):
    anchor = tmp_path / "hwm.json"
    settings.AUDIT_HWM_PATH = str(anchor)
    row = _rows(facility, staff_user, n=2)[-1]
    call_command("verify_audit_chain", stdout=StringIO(), stderr=StringIO())
    _edit(row)
    _acknowledge(facility, row, MISMATCH, super_admin_user)

    chain = str(facility.pk)
    page = super_client.get(reverse(PAGE), {"chain": chain})
    entry = next(item for item in page.context["open_breaks"] if item["reason"] == REASON_ANCHOR_UNVERIFIED)
    payload = {field: entry[field] for field in ("row_id", "fingerprint", "predecessor_hash")}
    payload.update(chain=chain, justification="Checked against backup")
    if anchor_state == "replaced":
        HighWaterMarkStore(path=str(anchor), chains={}).save()
    elif anchor_state == "invalid":
        anchor.write_text("invalid")
    before = anchor.read_bytes()

    response = super_client.post(reverse(ACTION), payload)

    assert response.status_code == 302
    assert anchor.read_bytes() == before
    accepted = anchor_state == "current"
    assert _acks().filter(detail__break_reason=REASON_ANCHOR_UNVERIFIED, target_id=str(row.pk)).exists() is accepted
    assert _acks().count() == 1 + int(accepted)
    if accepted:
        after = super_client.get(reverse(PAGE), {"chain": chain})
        assert [item["reason"] for item in after.context["open_breaks"]] == [LINKAGE]


def test_web_acknowledgement_leaves_the_anchor_untouched(super_client, facility, staff_user, settings, tmp_path):
    anchor = tmp_path / "hwm.json"
    settings.AUDIT_HWM_PATH = str(anchor)
    rows = _broken_chain(facility, staff_user)
    HighWaterMarkStore(path=str(anchor), chains={}).save()
    before = anchor.read_bytes()

    super_client.post(reverse(ACTION), _payload(facility, rows[2]))
    super_client.get(reverse(PAGE), {"chain": str(facility.pk)})

    assert _acks().exists()
    assert anchor.read_bytes() == before
    assert [path.name for path in tmp_path.iterdir()] == ["hwm.json"]


def test_web_acknowledgement_does_not_create_a_missing_anchor(super_client, facility, staff_user, settings, tmp_path):
    settings.AUDIT_HWM_PATH = str(tmp_path / "anchor" / "hwm.json")
    rows = _broken_chain(facility, staff_user)

    super_client.post(reverse(ACTION), _payload(facility, rows[2]))

    assert _acks().exists()
    assert not (tmp_path / "anchor").exists()


# ---------------------------------------------------------------------------
# Other roles
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "role_user", ["admin_user", "lead_user", "staff_user", "assistant_user", "facility_less_admin"]
)
def test_other_roles_reach_neither_page_nor_action(client, request, facility, role_user):
    user = request.getfixturevalue(role_user)
    rows = _broken_chain(facility)
    payload = _payload(facility, rows[2])
    client.force_login(user)
    session = client.session
    session["mfa_verified"] = True
    session[SUDO_SESSION_KEY] = int(time.time()) + 900
    session.save()

    page = client.get(reverse(PAGE), {"chain": str(facility.pk)})
    action = client.post(reverse(ACTION), payload)

    assert page.status_code in (403, 404)
    assert action.status_code in (403, 404)
    assert not _acks().exists()


def test_anonymous_user_is_sent_to_login(client, facility):
    rows = _broken_chain(facility)
    payload = _payload(facility, rows[2])

    page = client.get(reverse(PAGE))
    action = client.post(reverse(ACTION), payload)

    assert page.status_code == 302
    assert action.status_code == 302
    assert not _acks().exists()
