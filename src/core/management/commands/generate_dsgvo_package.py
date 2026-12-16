"""Generate DSGVO documentation package for a facility."""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from core.models import Facility
from core.services.client import DOCUMENTS, package_state, render_document


class Command(BaseCommand):
    help = "Generate DSGVO documentation package (Markdown files) for a facility."

    def add_arguments(self, parser):
        parser.add_argument("--facility", required=True, help="Facility name")
        parser.add_argument("--output-dir", default=".", help="Output directory (default: current dir)")

    def handle(self, *args, **options):
        facility_name = options["facility"]
        output_dir = Path(options["output_dir"])

        try:
            facility_id = Facility.objects.values_list("pk", flat=True).get(name=facility_name)
        except Facility.DoesNotExist as exc:
            raise CommandError(f'Facility "{facility_name}" not found.') from exc

        # Refs #3317: no request middleware sets the facility here. Under the
        # regular app role, row level security would hide the settings and the
        # time budget records, and the documents would describe a wrong state
        # with its hash. Scope the transaction to the facility before the first
        # read; all documents are rendered before any file is written.
        # The package state is read once, from one snapshot when this is the
        # outermost transaction: a record committed in between would otherwise
        # give the documents of one package different states and hashes.
        nested = connection.in_atomic_block
        postgresql = connection.vendor == "postgresql"
        with transaction.atomic():
            if postgresql:
                with connection.cursor() as cursor:
                    if not nested:
                        cursor.execute("SET LOCAL TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                    cursor.execute("SELECT current_setting('app.current_facility_id', true)")
                    caller_facility_id = cursor.fetchone()[0]
                    cursor.execute("SELECT set_config('app.current_facility_id', %s, true)", [str(facility_id)])
            facility = Facility.objects.get(pk=facility_id)
            state = package_state(facility)
            documents = [render_document(slug, facility, state) for slug in DOCUMENTS]
            if postgresql:
                # A transaction-local setting ends with the transaction, not with
                # the savepoint of a nested run: give the caller its facility
                # context back. On an error the rollback restores it.
                with connection.cursor() as cursor:
                    cursor.execute("SELECT set_config('app.current_facility_id', %s, true)", [caller_facility_id or ""])

        output_dir.mkdir(parents=True, exist_ok=True)

        for content, filename in documents:
            filepath = output_dir / filename
            filepath.write_text(content, encoding="utf-8")
            self.stdout.write(self.style.SUCCESS(f"  {filename}"))

        self.stdout.write(self.style.SUCCESS(f"\n{len(DOCUMENTS)} documents generated in {output_dir}"))
