"""CLI-Tool: Markiert einen erfolgreichen Restore-Test im AuditLog.

Refs #919: Das Compliance-Dashboard zeigt, ob ein Restore-Test
durchgefuehrt wurde — DSGVO Art. 32 Abs. 1 lit. c verlangt die
*Wiederherstellbarkeit*, nicht nur die Existenz eines Backups. Da der
Restore-Test ein Operator-Workflow ist (frische DB anlegen, Backup
einspielen, Smoke-Queries), kann der Code ihn nicht selbst durchfuehren.
Stattdessen schreibt der Operator nach jedem dokumentierten Test einen
AuditLog-Eintrag ``RESTORE_VERIFIED``, der den juengsten Lauf belegt.

Beispiel:

    python manage.py mark_restore_verified \\
        --note "Restore aus Backup vom 2026-05-16, gegen anlaufstelle_restore_test"

``--media-scope`` records what the restore showed about media (Refs #3342).
``scripts/ops/restore-drill.sh`` passes the scope it checked. Without it the
proof makes no claim about media.

``facility=None`` wird gesetzt (System-Event). ``--user`` ist optional —
default ist ``unset``, was den Eintrag ohne User-Bezug schreibt
(Operator-CLI, keine Login-Session).
"""

from __future__ import annotations

from django.core.management.base import BaseCommand
from django.utils.translation import gettext_lazy as _

from core.models import AuditLog
from core.services.audit import audit_event
from core.services.compliance._types import RestoreMediaScope


class Command(BaseCommand):
    help = str(_("Markiert einen erfolgreichen Restore-Test im AuditLog (Refs #919)."))

    def add_arguments(self, parser):
        parser.add_argument(
            "--note",
            type=str,
            default="",
            help="Optionale Notiz zum Restore-Test (z.B. Quelle-Backup, Ziel-DB).",
        )
        parser.add_argument(
            "--media-scope",
            choices=[scope.value for scope in RestoreMediaScope],
            default=None,
            help=(
                "What this restore showed about media: every attachment found in the media archive "
                "(media_verified) or no attachments in the restored database (no_attachments)."
            ),
        )

    def handle(self, *args, **options):
        note = options.get("note") or ""
        detail: dict = {"note": note} if note else {}
        if options["media_scope"] is not None:
            detail["media_scope"] = options["media_scope"]

        entry = audit_event(
            AuditLog.Action.RESTORE_VERIFIED,
            user=None,
            facility=None,
            target_type="RestoreVerification",
            detail=detail,
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"OK  RESTORE_VERIFIED-Eintrag geschrieben (id={entry.pk}, timestamp={entry.timestamp.isoformat()})."
            )
        )
        if not note:
            self.stdout.write(
                self.style.WARNING("WARN Kein --note angegeben — empfohlen für spätere Nachvollziehbarkeit.")
            )
