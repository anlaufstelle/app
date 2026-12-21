"""The bulk toggle of field templates against an alarm scan and an audit prune (Refs #3331).

Three transactions on three facilities A, B and C, in the order of their
chain lock keys:

* the toggle over A and B holds chain A and ``ROW EXCLUSIVE`` on
  ``core_auditlog`` since its first audit row and then asks for chain B;
* the alarm scan of B holds chain B and asks for chain C, where an account of
  B worked before and still has failed sign-ins;
* the prune of C holds chain C and asks for ``SHARE ROW EXCLUSIVE`` on
  ``core_auditlog`` to open the append-only trigger.

A writer of several chains therefore has to hold all of them before its first
audit row. PostgreSQL may abort any of the three. If it aborts the scan, the
alarm of the short window can be lost for good, so both the toggle and the
scan are covered as the aborted side.
"""

from datetime import timedelta
from uuid import UUID

import pytest
from django.utils import timezone

from core.admin.documents import FieldTemplateAdmin
from core.admin_site import anlaufstelle_admin_site
from core.models import AuditLog, Facility, FieldTemplate, Settings, User
from core.retention.audit_pruning import prune_auditlog
from core.services.audit import audit_event
from core.services.audit.chain import advisory_lock_id, advisory_lock_name, verify_chain
from core.services.compliance.breach_detection import run_all_detections
from tests._lock_cycle_helpers import Session, run_sessions

TOGGLE, SCAN, PRUNE = "toggle", "scan", "prune"

# The session released last closes the cycle. Only its own deadlock check can
# find it then: the checks of the two others run after their lock timeout.
_FIRST_CHECK = "1s"
_NO_CHECK = "60s"


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("aborted", "release"),
    [(TOGGLE, (SCAN, PRUNE, TOGGLE)), (SCAN, (PRUNE, TOGGLE, SCAN))],
    ids=["toggle aborted", "scan aborted"],
)
def test_toggle_alarm_scan_and_prune_all_commit(rf, organization, super_admin_user, settings, aborted, release):
    facilities = [
        Facility.objects.create(pk=UUID(int=number, version=4), name=f"Lock order {number}", organization=organization)
        for number in range(1, 4)
    ]
    a, b, c = sorted(facilities, key=lambda facility: advisory_lock_id(facility.pk))
    templates = [
        FieldTemplate.objects.create(
            facility=facility, name="Contact", field_type=FieldTemplate.FieldType.TEXT, is_active=True
        )
        for facility in (a, b)
    ]
    policy, _ = Settings.objects.update_or_create(facility=c, defaults={"auditlog_retention_months": 24})
    expired = AuditLog.objects.create(
        facility=c, action=AuditLog.Action.LOGIN, timestamp=timezone.now() - timedelta(days=1200)
    )
    account = User.objects.create_user(username="moving-account", role=User.Role.STAFF, facility=c)
    audit_event(AuditLog.Action.LOGIN_FAILED, user=account, facility=c)
    account.facility = b
    account.save(update_fields=["facility"])
    for _ in range(settings.BREACH_FAILED_LOGIN_THRESHOLD):
        audit_event(AuditLog.Action.LOGIN_FAILED, user=account, facility=b)

    def toggle():
        request = rf.post("/admin/core/fieldtemplate/")
        request.user = super_admin_user
        request.current_facility = None
        admin = FieldTemplateAdmin(FieldTemplate, anlaufstelle_admin_site)
        selected = FieldTemplate.objects.filter(pk__in=[template.pk for template in templates])
        return admin._bulk_set_active(request, selected, is_active=False)

    def scan():
        return [(alarm.facility_id, alarm.user_id, alarm.detail["kind"]) for alarm in run_all_detections(b)]

    def check(name):
        return _FIRST_CHECK if name == aborted else _NO_CHECK

    chain_b = [advisory_lock_name(b.pk)]
    results = run_sessions(
        Session(
            TOGGLE,
            toggle,
            park_after=lambda sql, params: sql.startswith('INSERT INTO "core_auditlog"'),
            deadlock_timeout=check(TOGGLE),
        ),
        Session(
            SCAN,
            scan,
            park_after=lambda sql, params: "pg_advisory_xact_lock(hashtext(" in sql and list(params) == chain_b,
            deadlock_timeout=check(SCAN),
        ),
        Session(
            PRUNE,
            lambda: prune_auditlog(c, policy),
            park_before=lambda sql, params: sql.startswith("ALTER TABLE core_auditlog DISABLE TRIGGER"),
            deadlock_timeout=check(PRUNE),
        ),
        release=release,
    )

    assert results == {
        TOGGLE: 2,
        SCAN: [(b.pk, account.pk, "failed_login_burst")],
        PRUNE: {"count": 1},
    }
    assert not AuditLog.objects.filter(pk=expired.pk).exists()
    assert not FieldTemplate.objects.filter(pk__in=[template.pk for template in templates], is_active=True).exists()
    toggled = AuditLog.objects.filter(action=AuditLog.Action.CONFIG_UPDATE, target_type="FieldTemplate")
    assert set(toggled.values_list("target_id", "facility_id")) == {
        (str(template.pk), template.facility_id) for template in templates
    }
    alarms = AuditLog.objects.filter(action=AuditLog.Action.SECURITY_VIOLATION, user=account)
    assert alarms.count() == 1
    for facility in facilities:
        chain = verify_chain(facility)
        assert chain.ok, chain.breaks
