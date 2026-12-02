"""Export a validated configuration package from the maintenance role."""

from pathlib import Path

import yaml
from django.core.management.base import BaseCommand, CommandError

from core.management.commands.export_facility import Command as FacilityExportCommand
from core.packages.schema import PackageValidationError
from core.services.packages.export import export_package, package_to_yaml
from core.services.system import has_rls_bypass_context as _has_rls_bypass_context


class Command(BaseCommand):
    help = "Exportiert das Konfigurationspaket (YAML, Schema v2) einer Einrichtung."

    def add_arguments(self, parser):
        parser.add_argument("--facility", required=True, help="UUID oder Name der Einrichtung.")
        parser.add_argument("--output", help="Zielpfad. Ohne Angabe Ausgabe auf stdout.")
        parser.add_argument("--document-type", action="append", help="Typ-Slug. Mehrfach möglich.")
        parser.add_argument("--field-template", action="append", help="Feldvorlagen-Slug. Mehrfach möglich.")

    def handle(self, *args, **options):
        if not _has_rls_bypass_context():
            raise CommandError("export_package erfordert eine Admin-Rolle mit RLS-Bypass-Kontext.")
        facility = FacilityExportCommand()._resolve_facility(options["facility"])
        try:
            package = export_package(
                facility,
                document_types=options["document_type"],
                field_templates=options["field_template"],
            )
            content = package_to_yaml(package)
            if options["output"]:
                Path(options["output"]).write_text(content, encoding="utf-8")
            else:
                self.stdout.write(content, ending="")
        except (PackageValidationError, yaml.YAMLError, OSError) as exc:
            raise CommandError(str(exc)) from exc
