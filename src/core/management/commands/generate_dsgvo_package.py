"""Generate DSGVO documentation package for a facility."""

import shutil
from datetime import UTC
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone
from django.utils.text import slugify

from core.models import Facility
from core.services.client import DOCUMENTS, package_state, render_document


class Command(BaseCommand):
    help = "Generate DSGVO documentation package (Markdown files) for a facility."

    def add_arguments(self, parser):
        parser.add_argument("--facility", required=True, help="Facility name")
        parser.add_argument(
            "--output-dir",
            default=".",
            help="Directory in which every run creates a new package directory (default: current dir)",
        )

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

        try:
            package_dir = _write_package(output_dir, facility, documents)
        except OSError as exc:
            raise CommandError(f"No package written to {output_dir}: {exc}") from exc

        for _content, filename in documents:
            self.stdout.write(self.style.SUCCESS(f"  {filename}"))
        self.stdout.write(self.style.SUCCESS(f"\n{len(documents)} documents generated in {package_dir}"))


def _write_package(output_dir: Path, facility: Facility, documents: list[tuple[str, str]]) -> Path:
    """Write one package as a new directory below ``output_dir`` and return its path (Refs #3366).

    The documents go into a hidden directory first; renaming it is the one
    step that makes the package visible. Every run gets a directory of its
    own, so nothing has to be replaced: earlier packages and foreign files
    stay as they are, and runs at the same time never share a directory. The
    primary key separates facilities whose names give the same short name.
    If a name is already taken, the run fails with an ``OSError``. On Linux
    the renaming replaces an empty directory of the same name. The hidden
    ``.partial`` directory stays behind if the process is killed, or if a run
    fails and its cleanup fails as well. A failed run also leaves the output
    directory and the parents it created, and no later run removes any of this.
    """
    short_name = slugify(facility.name)[:50].strip("-") or "facility"
    created_at = timezone.now().astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    package_dir = output_dir / f"gdpr-package-{short_name}-{facility.pk}-{created_at}"
    partial_dir = output_dir / f".{package_dir.name}.partial"

    output_dir.mkdir(parents=True, exist_ok=True)
    # Outside the cleanup below: a directory that already exists is not ours to remove.
    partial_dir.mkdir()
    try:
        for content, filename in documents:
            (partial_dir / filename).write_text(content, encoding="utf-8")
        partial_dir.rename(package_dir)
    except BaseException:
        shutil.rmtree(partial_dir, ignore_errors=True)
        raise
    return package_dir
