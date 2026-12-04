"""Tests für ``core.retention.audit_pruning.prune_auditlog`` (Refs #129 Teil B, Refs #733).

Verifiziert die AuditLog-Retention:
- Alte AuditLog-Eintraege werden geloescht
- Junge bleiben erhalten
- ``--dry-run`` loescht nichts
- ``auditlog_retention_months=0`` ist No-op
- Trigger ``auditlog_immutable`` ist nach Pruning weiterhin aktiv
"""

from datetime import UTC, datetime, timedelta

import pytest
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from core.models import AuditLog, Settings
from core.retention.audit_pruning import prune_auditlog
from core.services.audit.chain import compute_entry_hash, verify_chain


@pytest.mark.django_db(transaction=True)
@pytest.mark.postgres
class TestPruneAuditlog:
    def _create_log_with_timestamp(self, facility, ts, action=AuditLog.Action.LOGIN):
        """Erstellt AuditLog und ueberschreibt timestamp via Raw SQL.

        ``timestamp = auto_now_add`` ist beim Insert nicht steuerbar — fuer
        Tests, die alte Eintraege simulieren, brauchen wir Raw SQL. Trigger
        kurz deaktivieren, da er auch UPDATE blockt.
        """
        log = AuditLog.objects.create(facility=facility, action=action)
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute("ALTER TABLE core_auditlog DISABLE TRIGGER auditlog_immutable")
            try:
                # Backdate the row and relink the whole chain in its new order,
                # one UPDATE per row: the prune only deletes rows that
                # authenticate and link to their predecessor (Refs #2717,
                # finding no. 9).
                rows = list(AuditLog.objects.filter(facility_id=log.facility_id))
                for row in rows:
                    if row.pk == log.pk:
                        row.timestamp = ts
                previous = ""
                for row in sorted(rows, key=lambda row: (row.timestamp, row.pk)):
                    entry_hash = compute_entry_hash(row, previous)
                    cur.execute(
                        "UPDATE core_auditlog SET timestamp = %s, prev_hash = %s, entry_hash = %s WHERE id = %s",
                        [row.timestamp, previous, entry_hash, str(row.pk)],
                    )
                    previous = entry_hash
                log.refresh_from_db()
            finally:
                # ENABLE ALWAYS: gehaerteter Ruhezustand aus Migration 0107 (A1.4,
                # Refs #1026); ein einfaches ENABLE wuerde auf 'O' zurueckstufen.
                cur.execute("ALTER TABLE core_auditlog ENABLE ALWAYS TRIGGER auditlog_immutable")
        assert verify_chain(log.facility_id).ok, "backdated chain must be intact"
        return log

    def test_prune_deletes_entries_older_than_cutoff(self, facility, settings_obj):
        settings_obj.auditlog_retention_months = 24
        settings_obj.save()
        now = timezone.now()
        old = self._create_log_with_timestamp(facility, now - timedelta(days=24 * 31))
        young = self._create_log_with_timestamp(facility, now - timedelta(days=10))

        result = prune_auditlog(facility, settings_obj, now=now, dry_run=False)

        assert result["count"] == 1
        assert not AuditLog.objects.filter(pk=old.pk).exists()
        assert AuditLog.objects.filter(pk=young.pk).exists()

    def test_prune_uses_calendar_months_not_30day_approx(self, facility, settings_obj):
        """A6.4 (Refs #1024 / #1016): Cutoff = N Kalendermonate, nicht N*30 Tage.

        Bei 24 Monaten weicht die 30-Tage-Naeherung (720 Tage) um ~10 Tage von
        der kalendergenauen Grenze (730 Tage, da 2024 Schaltjahr) ab. Ein
        Eintrag in diesem Fenster ist juenger als die Frist und darf NICHT
        geloescht werden — sonst wird zu frueh anonymisiert/geloescht (DSGVO
        Art. 5: Speicherbegrenzung, aber kein vorzeitiges Loeschen von
        Nachweisen).
        """
        settings_obj.auditlog_retention_months = 24
        settings_obj.save()
        now = datetime(2026, 6, 4, 12, 0, tzinfo=UTC)
        # 725 Tage alt: jenseits der 30-Tage-Naeherung (720), aber innerhalb
        # der kalendergenauen 24-Monats-Frist (now - 24M = 2024-06-04) -> bleibt.
        borderline = self._create_log_with_timestamp(facility, now - timedelta(days=725))

        result = prune_auditlog(facility, settings_obj, now=now, dry_run=False)

        assert result["count"] == 0
        assert AuditLog.objects.filter(pk=borderline.pk).exists(), (
            "Eintrag innerhalb der kalendergenauen 24-Monats-Frist wurde "
            "faelschlich geloescht — 30-Tage-Naeherung statt Kalendermonat?"
        )

    def test_prune_exempts_security_violation_and_retention_marker(self, facility, settings_obj):
        """A6.3 (Refs #1024 / #1016): SECURITY_VIOLATION (Breach-Forensik) und
        RETENTION_RUN_COMPLETED (Compliance-Dashboard-Marker) werden NICHT
        gepruned.

        Sonst verschwinden Sicherheitsnachweise mit der Routine-Frist und das
        Retention-Dashboard kippt mangels Marker auf 'UNKNOWN'. Beide Aktionen
        tragen System-Metadaten, keine Klient-PII — die längere Aufbewahrung ist
        gerechtfertigt.
        """
        settings_obj.auditlog_retention_months = 24
        settings_obj.save()
        now = timezone.now()
        old_ts = now - timedelta(days=24 * 31)
        generic = self._create_log_with_timestamp(facility, old_ts)
        viol = self._create_log_with_timestamp(facility, old_ts, AuditLog.Action.SECURITY_VIOLATION)
        marker = self._create_log_with_timestamp(facility, old_ts, AuditLog.Action.RETENTION_RUN_COMPLETED)

        result = prune_auditlog(facility, settings_obj, now=now, dry_run=False)

        assert result["count"] == 1, "Nur der generische LOGIN-Eintrag darf gepruned werden."
        assert not AuditLog.objects.filter(pk=generic.pk).exists()
        assert AuditLog.objects.filter(pk=viol.pk).exists(), "SECURITY_VIOLATION muss erhalten bleiben."
        assert AuditLog.objects.filter(pk=marker.pk).exists(), "RETENTION_RUN_COMPLETED muss erhalten bleiben."

    def test_prune_is_scoped_to_target_facility(self, facility, second_facility, settings_obj):
        """A1.4-Umfeld / T12: ``prune_auditlog`` laeuft unter der BYPASSRLS-
        Wartungs-/Owner-Rolle — RLS greift dort NICHT (Refs #1026). Die
        Facility-Isolation haengt damit allein am Python-Filter
        ``filter(facility=...)``. Regression: das Pruning einer Facility darf die
        AuditLogs einer ANDEREN Facility niemals loeschen.
        """
        settings_obj.auditlog_retention_months = 24
        settings_obj.save()
        # Zweite Facility mit gleicher, ebenfalls abgelaufener Frist — waere ohne
        # korrektes Scoping ein Loeschkandidat.
        Settings.objects.create(facility=second_facility, auditlog_retention_months=24)
        now = timezone.now()
        old_a = self._create_log_with_timestamp(facility, now - timedelta(days=24 * 31))
        old_b = self._create_log_with_timestamp(second_facility, now - timedelta(days=24 * 31))

        result = prune_auditlog(facility, settings_obj, now=now, dry_run=False)

        assert result["count"] == 1, "Nur der Eintrag der Ziel-Facility darf gepruned werden."
        assert not AuditLog.objects.filter(pk=old_a.pk).exists()
        assert AuditLog.objects.filter(pk=old_b.pk).exists(), (
            "Fremd-Facility-AuditLog wurde faelschlich gepruned — Facility-Scoping-Regression. "
            "Die BYPASSRLS-Wartungsrolle umgeht RLS; nur der Python-Filter schuetzt."
        )

    def test_prune_dry_run_does_not_delete(self, facility, settings_obj):
        settings_obj.auditlog_retention_months = 24
        settings_obj.save()
        now = timezone.now()
        old = self._create_log_with_timestamp(facility, now - timedelta(days=24 * 31))

        result = prune_auditlog(facility, settings_obj, now=now, dry_run=True)

        assert result["count"] == 1
        assert AuditLog.objects.filter(pk=old.pk).exists(), "Dry-Run darf nichts loeschen — Count nur als Vorschau."

    def test_prune_disabled_when_months_zero(self, facility, settings_obj):
        settings_obj.auditlog_retention_months = 0
        settings_obj.save()
        now = timezone.now()
        old = self._create_log_with_timestamp(facility, now - timedelta(days=10 * 365))

        result = prune_auditlog(facility, settings_obj, now=now, dry_run=False)

        assert result["count"] == 0
        assert AuditLog.objects.filter(pk=old.pk).exists()

    def test_trigger_active_after_pruning(self, facility, settings_obj):
        # Sicherheitsrelevant: prune_auditlog umgeht den Trigger
        # transaktional. Nach dem Lauf MUSS er wieder greifen — sonst
        # waere AuditLog-Immutability-Schutz weg.
        settings_obj.auditlog_retention_months = 24
        settings_obj.save()
        now = timezone.now()
        self._create_log_with_timestamp(facility, now - timedelta(days=24 * 31))

        prune_auditlog(facility, settings_obj, now=now, dry_run=False)

        # Trigger muss wieder aktiv sein — Raw UPDATE muss scheitern.
        new_log = AuditLog.objects.create(facility=facility, action=AuditLog.Action.LOGIN)
        with pytest.raises(DatabaseError) as excinfo, transaction.atomic(), connection.cursor() as cur:
            cur.execute(
                "UPDATE core_auditlog SET action = %s WHERE id = %s",
                ["logout", str(new_log.pk)],
            )
        assert "immutable" in str(excinfo.value).lower()

    def test_trigger_tgenabled_stays_always_after_pruning(self, facility, settings_obj):
        """A1.4 (Refs #1026) + Refs #781 (C-13): Nach dem Pruning muss der Trigger
        wieder im gehaerteten Ruhezustand ``ENABLE ALWAYS`` (``pg_trigger.tgenabled
        = 'A'``, Migration 0107) stehen.

        ``prune_auditlog`` umgeht den Trigger transaktional per Owner-DDL
        (``ALTER TABLE ... DISABLE TRIGGER`` + Re-``ENABLE ALWAYS``) in EINEM
        ``transaction.atomic()``. Bricht der Lauf vor dem Commit ab, rollt die
        Transaktion das DISABLE mit zurueck — der Trigger bleibt aktiv (die
        SIGKILL-Sorge aus #781 ist damit abgedeckt). Im Erfolgsfall wird der
        Vorzustand ('A') exakt wiederhergestellt.
        """
        settings_obj.auditlog_retention_months = 24
        settings_obj.save()
        now = timezone.now()
        self._create_log_with_timestamp(facility, now - timedelta(days=24 * 31))

        prune_auditlog(facility, settings_obj, now=now, dry_run=False)

        with connection.cursor() as cur:
            cur.execute(
                "SELECT tgenabled FROM pg_trigger WHERE tgname = %s",
                ["auditlog_immutable"],
            )
            row = cur.fetchone()
        assert row is not None, "Trigger 'auditlog_immutable' fehlt"
        assert row[0] == "A", (
            f"pg_trigger.tgenabled fuer auditlog_immutable ist '{row[0]}', "
            "erwartet 'A' (ENABLE ALWAYS). Refs #1026 — der Wartungspfad stellt "
            "den gehaerteten Trigger-Ruhezustand nach dem Bypass wieder her."
        )
