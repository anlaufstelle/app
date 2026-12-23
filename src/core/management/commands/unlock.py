"""CLI-Tool: Account-Sperre eines Users aufheben.

Refs #867: schreibt einen LOGIN_UNLOCK-AuditLog, sodass nachfolgende
``is_locked``-Pruefungen Fehlversuche vor dem Unlock ignorieren.
``unlocked_by=None`` markiert den CLI-Kontext (vs. Django-Admin-Action).
"""

from contextlib import contextmanager

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils.translation import gettext_lazy as _

from core.models import User
from core.services.security import login_lockout


@contextmanager
def _facility_of(user):
    """Set the facility of the account for the audit entry (Refs #3356).

    No request middleware sets it here, and under the application's database
    role row level security refuses an entry for another facility. The setting
    ends with the transaction; a caller's transaction gets its own value back,
    after an error through the rollback.
    """
    if connection.vendor != "postgresql":
        yield
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('app.current_facility_id', true)")
        caller_facility_id = cursor.fetchone()[0]
        cursor.execute("SELECT set_config('app.current_facility_id', %s, true)", [str(user.facility_id or "")])
        yield
        cursor.execute("SELECT set_config('app.current_facility_id', %s, true)", [caller_facility_id or ""])


class Command(BaseCommand):
    help = str(_("Hebt die Account-Sperre eines Users auf (CLI-Kontext, schreibt AuditLog)."))

    def add_arguments(self, parser):
        parser.add_argument(
            "username",
            help=str(_("Benutzername des zu entsperrenden Accounts.")),
        )

    def handle(self, *args, **options):
        username = options["username"]
        # Refs #3356: read and written under the row lock, so the entry goes to
        # the facility the account is in now.
        with transaction.atomic():
            try:
                user = User.objects.select_for_update(no_key=True).get(username=username)
            except User.DoesNotExist as exc:
                raise CommandError(str(_("Benutzer '%s' existiert nicht. Bitte Username prüfen.")) % username) from exc

            # L14 (Refs #1375): Fuer super_admin ist ``unlock`` ein No-Op (die Rolle
            # ist nie gesperrt) und liefert ``None`` — der Command bleibt idempotent.
            with _facility_of(user):
                entry = login_lockout.unlock(user, unlocked_by=None, ip_address=None, trigger="cli")
        if entry is None:
            message = _("Konten mit der Rolle „%(role)s“ werden nie gesperrt.") % {"role": user.get_role_display()}
            self.stdout.write(self.style.WARNING(str(message)))
            return
        self.stdout.write(self.style.SUCCESS(str(_("Account-Sperre aufgehoben: %s")) % user.username))
