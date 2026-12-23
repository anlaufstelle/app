"""Management-Command: ``detect_breaches`` (Refs #685).

Faehrt die Heuristiken aus ``services/breach_detection`` ueber alle
Facilities und schreibt SECURITY_VIOLATION-AuditLog-Eintraege fuer
neue Findings. Geeignet als Cron-Job (z.B. stuendlich).
"""

import logging
from functools import partial
from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import AuditLog, Facility
from core.services.audit import audit_event
from core.services.compliance import run_all_detections, run_system_detections
from core.services.compliance.breach_detection import (
    _chain_scope,
    _independent_step,
    _webhook_configured,
    count_failed_webhook_deliveries,
    raise_first_error,
)

# Refs #1016/#1070/#1512: zentrale Fail-Loud-Pruefung in services/system/_db_admin —
# als Modul-Name re-exportiert, damit Tests sie auf Command-Ebene patchen koennen.
from core.services.system import has_rls_bypass_context as _has_rls_bypass_context

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Heuristik-basierte Breach-Detection über alle Facilities (Refs #685)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--facility",
            type=str,
            default=None,
            help=(
                "Check a single facility, given by name. This selects whose log is checked, not who is warned: "
                "a sign-in warning goes to the place responsible for the account, its current facility first. "
                "If an account reached the threshold in both logs after a move, the former facility gets no "
                "second warning of its own, even if the run was started for it."
            ),
        )

    def handle(self, *args, **options):
        # Refs #1512: like enforce_retention (Refs #1016 A1.1) and
        # verify_audit_chain (Refs #1070), fail loud instead of scanning
        # 0 facilities/rows RLS-blind and wrongly reporting "Keine neuen
        # Breach-Findings.". The compliance cron MUST run as a role with
        # BYPASSRLS (admin).
        if not _has_rls_bypass_context():
            raise CommandError(
                "detect_breaches läuft als RLS-gefilterte App-Rolle ohne Bypass-Kontext "
                "(weder SUPERUSER/BYPASSRLS-Rolle noch app.is_super_admin-GUC). Abbruch — sonst "
                "sähe der Lauf 0 Facilities/Zeilen und meldete fälschlich 'Keine neuen "
                "Breach-Findings.' (Refs #1512)."
            )
        run_id = str(uuid4())
        facility_name = options["facility"]
        facilities = Facility.objects.all()
        if facility_name:
            facilities = facilities.filter(name=facility_name)
            # Refs #2068 (a) / Cross-Review Finding 4: CommandError statt
            # stderr+return. Ein ``return`` beendete den Lauf mit Exit-Code 0 —
            # ein Tippfehler im Cron-``--facility`` sah damit wie ein
            # erfolgreicher Lauf aus, obwohl gar nichts verarbeitet wurde.
            # Vorbild ist ``generate_dsgvo_package``, das das schon richtig
            # macht. Mehrfach-Treffer sind seit dem UNIQUE auf
            # ``Facility.name`` unmoeglich; bleibt genau dieser 0-Treffer-Fall.
            if not facilities.exists():
                raise CommandError(f"Facility '{facility_name}' not found.")

        total = 0
        collected: dict | None = None if facility_name else {}
        # A failing detector or facility stops no other step: the run checks the rest, sends
        # what it stored and then ends with its first error (Refs #3360). Inside an outer
        # transaction no statement could follow an error, so there it ends the run at once.
        errors: list | None = [] if transaction.get_autocommit() else None
        processed = 0
        for facility in facilities:
            processed += 1
            entries = run_all_detections(facility, run_id=run_id, collect=collected, errors=errors)
            total += len(entries)
            for entry in entries:
                self._report(entry)

        # Refs #1368: installationsweite Heuristiken (Bursts gegen unbekannte
        # Usernames haben keine Facility) — einmal pro Lauf, nicht je Facility.
        # Nur beim Voll-Lauf (ohne ``--facility``-Einschraenkung).
        if not facility_name:
            for entry in run_system_detections(run_id=run_id, collected=collected, errors=errors):
                total += 1
                self._report(entry)

        if total:
            self.stdout.write(self.style.WARNING(f"{total} neue Breach-Finding(s) — siehe Audit-Log."))
        elif not errors:
            self.stdout.write(self.style.SUCCESS("Keine neuen Breach-Findings."))

        failed_steps = len(errors or ())
        self.stdout.write(
            f"Run coverage: processed={processed}, skipped=0, failed={failed_steps}, "
            f"system_scan={not bool(facility_name)}."
        )
        finish = partial(
            self._finish, run_id, processed=processed, findings=total, full_scan=not facility_name, errors=errors
        )
        if errors is None and _webhook_configured():
            # The webhooks follow the commit of their alarms; the run's result
            # follows them, so it reports no success before they were sent
            # (Refs #3316). Without an outer transaction that is now, and asking
            # the database for one could hide the first error (Refs #3360).
            transaction.on_commit(finish)
        else:
            finish()

    def _report(self, entry):
        """Name the chain that recorded the alarm, not the scan that found its candidate (Refs #3316)."""
        chain = entry.facility.name if entry.facility_id is not None else "system"
        self.stdout.write(
            f"  [{chain}] {entry.detail.get('kind')} - count={entry.detail.get('count')} (audit_id={entry.pk})"
        )

    @staticmethod
    def _finish(run_id, *, processed, findings, full_scan, errors):
        """Record the outcome of the run, then end it with its first error, if any.

        A failed step marks a full scan as failed at once, with the number of
        failed steps; without a marker the overview would report the job only
        hours later, as overdue (Refs #3360).
        """
        failed_steps = len(errors or ())
        with _independent_step(errors):
            # Refs #2719: every finding is recorded first; a failed webhook delivery
            # then turns the run red instead of ending as a quiet log warning.
            # The command's transaction-local RLS bypass can expire before this callback.
            with _chain_scope(None):
                failed_deliveries = count_failed_webhook_deliveries(run_id)
                # Refs #2583: a filtered scan omits the system heuristics and cannot prove cron health.
                if full_scan:
                    audit_event(
                        AuditLog.Action.BREACH_SCAN_COMPLETED,
                        user=None,
                        facility=None,
                        target_type="BreachScanRun",
                        detail={
                            "run_id": run_id,
                            "facilities": processed,
                            "findings": findings,
                            "job_run": {
                                "scope": "installation",
                                "status": "failed" if failed_deliveries or failed_steps else "success",
                                "processed": processed,
                                "skipped": 0,
                                "failed": failed_steps,
                            },
                        },
                    )
            if failed_deliveries:
                message = (
                    f"Breach webhook delivery failed {failed_deliveries} time(s); the findings are in the audit log. "
                    "Check BREACH_NOTIFICATION_WEBHOOK_URL and the cron egress network (ops runbook section 6.5b)."
                )
                if errors:
                    # The run ends with an earlier error, and the step logs only class and stack of
                    # this one. Its text names no more than a number (Refs #3360).
                    logger.error(message)
                raise CommandError(message)
        raise_first_error(errors)
