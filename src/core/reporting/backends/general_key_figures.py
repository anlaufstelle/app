"""Live general figures using the existing external disclosure pipeline."""

from django.utils.translation import gettext_lazy as _

from core.modules import module_enabled
from core.reporting.base import CompletenessIssue, DatasetBackend, DatasetResult, FieldSpec
from core.reporting.data_source import POPULATION_NOTES, TABLE_SPECIFIC
from core.reporting.external_report import build_external_report
from core.reporting.registry import register_backend


@register_backend("general-key-figures")
class GeneralKeyFiguresBackend(DatasetBackend):
    name = _("Allgemeine Kennzahlen")
    disclosure_dimensions = frozenset({"event_counts", "person_counts"})
    value_columns = frozenset({"count"})
    population = TABLE_SPECIFIC
    fixed_columns = frozenset({"table", "population"})
    description = _("Zeigt Kontakte und Personen nach Kontaktstufe, Dokumentationstyp und Altersgruppe.")

    def get_field_specs(self) -> list[FieldSpec]:
        return [
            FieldSpec("table", _("Tabelle")),
            FieldSpec("label", _("Kennzahl")),
            FieldSpec("count", _("Anzahl")),
            FieldSpec("population", _("Grundgesamtheit")),
        ]

    def get_table_labels(self) -> dict[str, str]:
        """Name the external report's tables for presentation."""
        return {
            "total_contacts": _("Gesamtkontakte"),
            "unique_clients": _("Unterschiedliche Personen"),
            "by_contact_stage": _("Kontakte nach Kontaktstufe"),
            "by_document_type": _("Kontakte nach Dokumentationstyp"),
            "by_age_cluster": _("Kontakte nach Altersgruppe"),
        }

    def build_dataset(self, facility, date_from, date_to) -> DatasetResult:
        """Project only counts already protected by build_external_report."""
        report = build_external_report(facility, date_from, date_to)
        if not module_enabled(facility, "clients"):
            for key in ("unique_clients", "by_contact_stage", "by_age_cluster"):
                report.pop(key, None)
                report["metadata"]["populations"].pop(key, None)
        populations = report["metadata"]["populations"]
        records = []

        def append(table, label, count):
            records.append(
                {
                    "table": table,
                    "label": label,
                    "count": count,
                    "population": str(POPULATION_NOTES[populations[table]]),
                }
            )

        append("total_contacts", self.get_table_labels()["total_contacts"], report["total_contacts"])
        if "unique_clients" in report:
            append("unique_clients", self.get_table_labels()["unique_clients"], report["unique_clients"])
        stage_labels = {
            "anonym": _("Anonym"),
            "identifiziert": _("Nur Pseudonym"),
            "qualifiziert": _("Mit Zusatzangaben"),
        }
        for stage, count in report.get("by_contact_stage", {}).items():
            append("by_contact_stage", stage_labels[stage], count)
        for row in report.get("by_document_type", []):
            append("by_document_type", row["name"], row["count"])
        for row in report.get("by_age_cluster", []):
            append("by_age_cluster", row["label"], row["count"])
        return DatasetResult(
            "aggregate",
            records,
            {**report, "k_anonymity_threshold": report["metadata"]["k_anonymity_threshold"]},
            self._suppressed_table_notes(report),
        )

    @staticmethod
    def _suppressed_table_notes(report) -> list[CompletenessIssue]:
        """Say so when the disclosure guard dropped a whole breakdown.

        The guard removes the table; without a note the file would read like
        "no data" although there were data. The messages carry no number.
        """
        notes = []
        if not report.get("by_document_type") and report["total_contacts"] is None:
            notes.append(
                CompletenessIssue(
                    "document_types_suppressed",
                    _("Angaben nach Dokumentationstyp unterdrückt (k-Anonymität)."),
                    severity="info",
                )
            )
        if "unique_clients" in report and report["unique_clients"] is None and not report.get("by_age_cluster"):
            notes.append(
                CompletenessIssue(
                    "age_clusters_suppressed",
                    _("Angaben nach Altersgruppe unterdrückt (k-Anonymität)."),
                    severity="info",
                )
            )
        return notes

    def prepare_export(self, facility, result: DatasetResult) -> DatasetResult:
        """The external report is already protected; never suppress it twice."""
        return result
