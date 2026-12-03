"""Tests für den management-command `load_package` (M2 P11, Refs #1058).

Der Command ist die Operator-CLI um das bereits P10-getestete Schema/Loader-
Paar (`core.packages.schema.parse_package` / `core.packages.loader.load_package`).
Hier wird NICHT erneut die Fach-Logik geprüft (Idempotenz, Immutables,
Dry-Run-Rollback — das deckt `test_packages_loader.py` ab), sondern nur die
CLI-Fassade: Datei-/YAML-/Facility-/Schema-/Apply-Fehlerpfade landen als
`CommandError`, und die Report-Ausgabe ist robust gegenüber nicht-eindeutigen
Bezeichnern (siehe P10-Review-Hinweis: Bedingungs-Bezeichner können bei
Teiländerungen mehrfach im selben Bucket auftauchen).
"""

from __future__ import annotations

import io
import uuid
from pathlib import Path
from typing import Any

import pytest
import yaml
from django.core.management import CommandError, call_command

from core.models import DocumentType, DocumentTypeField, FieldCondition, FieldGroup, FieldTemplate

_MINI_PACKAGE: dict[str, Any] = {
    "schema_version": 1,
    "field_templates": [
        {"slug": "dauer", "name": "Dauer", "field_type": "number"},
    ],
    "document_types": [
        {
            "slug": "kontakt",
            "name": "Kontakt",
            "entity_type": "event",
            "field_refs": [{"template_slug": "dauer"}],
        }
    ],
}


def _write_yaml(tmp_path: Path, data: Any, name: str = "package.yaml") -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _run(
    *,
    facility: Any,
    file: Path | str | None = None,
    package: str | None = None,
    default: bool = False,
    dry_run: bool = False,
) -> str:
    out = io.StringIO()
    options = {
        "facility": str(facility),
        "package": package,
        "default": default,
        "dry_run": dry_run,
        "stdout": out,
    }
    if file is not None:
        options["file"] = str(file)
    call_command("load_package", **options)
    return out.getvalue()


def _counts() -> tuple[int, int, int, int, int]:
    return (
        FieldTemplate.objects.count(),
        DocumentType.objects.count(),
        FieldGroup.objects.count(),
        DocumentTypeField.objects.count(),
        FieldCondition.objects.count(),
    )


@pytest.mark.django_db
class TestRoundtrip:
    def test_v2_command_reports_retention_and_requires_the_flag(self, tmp_path, facility):
        raw = {**_MINI_PACKAGE, "schema_version": 2}
        raw["document_types"] = [{**raw["document_types"][0], "retention_days": 40}]
        path = _write_yaml(tmp_path, raw)

        output = _run(file=path, facility=facility.pk)
        stored = DocumentType.objects.get(facility=facility, slug="kontakt")
        assert stored.retention_days is None
        assert "Zurückgehaltene Aufbewahrungsfristen (1)" in output
        assert "kontakt: None → 40" in output

        approved = io.StringIO()
        call_command("load_package", "--apply-retention", file=str(path), facility=str(facility.pk), stdout=approved)
        stored.refresh_from_db()
        assert stored.retention_days == 40
        assert "kontakt · retention_days: None → 40" in approved.getvalue()

    def test_first_run_creates_and_reports_angelegt(self, tmp_path, facility):
        path = _write_yaml(tmp_path, _MINI_PACKAGE)

        output = _run(file=path, facility=facility.id)

        assert "angelegt" in output
        assert FieldTemplate.objects.filter(facility=facility, slug="dauer").exists()
        assert DocumentType.objects.filter(facility=facility, slug="kontakt").exists()

    def test_second_run_reports_unveraendert(self, tmp_path, facility):
        path = _write_yaml(tmp_path, _MINI_PACKAGE)
        _run(file=path, facility=facility.id)

        output = _run(file=path, facility=facility.id)

        assert "unverändert" in output

    def test_preserved_number_range_gets_its_own_report_line(self, tmp_path, facility):
        """Betreiber-Sichtbarkeit ohne Dauerwarnung (Refs #1934): eine per
        Konfigurationsoberfläche
        gesetzte Grenze, die das Paket nicht erwähnt, bekommt in der
        CLI-Ausgabe eine eigene, konkrete Zeile — außerhalb von
        "Warnungen"."""
        path = _write_yaml(tmp_path, _MINI_PACKAGE)
        _run(file=path, facility=facility.id)
        dauer = FieldTemplate.objects.get(facility=facility, slug="dauer")
        dauer.min_value = 5
        dauer.full_clean()
        dauer.save()

        output = _run(file=path, facility=facility.id)

        assert "Unangetastete Bestandswerte (1):" in output
        assert "dauer: " in output
        assert "min_value=5" in output
        assert "Warnungen" not in output


@pytest.mark.django_db
class TestDryRun:
    def test_dry_run_writes_nothing(self, tmp_path, facility):
        path = _write_yaml(tmp_path, _MINI_PACKAGE)
        before = _counts()

        output = _run(file=path, facility=facility.id, dry_run=True)

        assert _counts() == before
        assert "Dry-Run" in output

    def test_dry_run_with_apply_errors_still_raises_command_error(self, tmp_path, facility):
        """P10-Review-Hinweis: Dry-Run mit Fehlern raist ebenfalls — nicht als
        "kann nicht fehlschlagen" behandeln."""
        FieldTemplate.objects.create(facility=facility, slug="dauer", name="Dauer", field_type="text")
        conflicting = dict(_MINI_PACKAGE)
        conflicting["field_templates"] = [{"slug": "dauer", "name": "Dauer", "field_type": "number"}]
        path = _write_yaml(tmp_path, conflicting)
        before = _counts()

        with pytest.raises(CommandError):
            _run(file=path, facility=facility.id, dry_run=True)

        assert _counts() == before


@pytest.mark.django_db
class TestFileErrors:
    def test_missing_file_raises_command_error(self, tmp_path, facility):
        missing = tmp_path / "nicht-da.yaml"
        with pytest.raises(CommandError):
            _run(file=missing, facility=facility.id)

    def test_invalid_yaml_syntax_raises_command_error(self, tmp_path, facility):
        path = tmp_path / "kaputt.yaml"
        path.write_text("field_templates: [{slug: dauer, name: Dauer\n", encoding="utf-8")

        with pytest.raises(CommandError):
            _run(file=path, facility=facility.id)

    def test_duplicate_yaml_key_raises_command_error(self, tmp_path, facility):
        """Härtung Refs #1727: Duplikat-Keys (mit ``yaml.safe_dump`` nicht
        erzeugbar → roher Text) sind ein Fehler, kein stiller Last-Write-Wins."""
        path = tmp_path / "dup.yaml"
        path.write_text(
            "schema_version: 1\nfield_templates:\n  - slug: dauer\n    name: Dauer\n    name: Dauer 2\n",
            encoding="utf-8",
        )
        with pytest.raises(CommandError):
            _run(file=path, facility=facility.id)

    def test_yaml_list_top_level_raises_command_error(self, tmp_path, facility):
        path = _write_yaml(tmp_path, ["a", "b"])

        with pytest.raises(CommandError):
            _run(file=path, facility=facility.id)

    @pytest.mark.parametrize(
        ("payload", "message"),
        [
            (b"a: &base []\nb: *base\n", r"Alias.*Zeile 2"),
            (b"#" * (512 * 1024 + 1), "512 KiB"),
            (b"key: \xff", "UTF-8"),
        ],
    )
    def test_rejects_unsupported_yaml_before_loading(self, tmp_path, facility, payload, message):
        path = tmp_path / "unsupported.yaml"
        path.write_bytes(payload)

        with pytest.raises(CommandError, match=message):
            _run(file=path, facility=facility.id)


@pytest.mark.django_db
class TestFacilityErrors:
    def test_unknown_facility_uuid_raises_command_error(self, tmp_path, facility):
        path = _write_yaml(tmp_path, _MINI_PACKAGE)
        unknown = uuid.uuid4()

        with pytest.raises(CommandError):
            _run(file=path, facility=unknown)

    def test_malformed_facility_uuid_raises_command_error(self, tmp_path, facility):
        path = _write_yaml(tmp_path, _MINI_PACKAGE)

        with pytest.raises(CommandError):
            _run(file=path, facility="keine-uuid")


@pytest.mark.django_db
class TestSchemaErrors:
    def test_unknown_key_raises_command_error_with_path(self, tmp_path, facility):
        broken = {
            "schema_version": 1,
            "field_templates": [{"slug": "dauer", "name": "Dauer", "bogus_key": 1}],
        }
        path = _write_yaml(tmp_path, broken)

        with pytest.raises(CommandError, match=r"field_templates\[0\]\.bogus_key"):
            _run(file=path, facility=facility.id)


@pytest.mark.django_db
class TestApplyErrors:
    def test_immutable_conflict_raises_command_error_and_applies_nothing(self, tmp_path, facility):
        FieldTemplate.objects.create(facility=facility, slug="dauer", name="Dauer alt", field_type="text")
        conflicting = dict(_MINI_PACKAGE)
        conflicting["field_templates"] = [{"slug": "dauer", "name": "Dauer neu", "field_type": "number"}]
        path = _write_yaml(tmp_path, conflicting)

        with pytest.raises(CommandError):
            _run(file=path, facility=facility.id)

        template = FieldTemplate.objects.get(facility=facility, slug="dauer")
        assert template.name == "Dauer alt"
        assert not DocumentType.objects.filter(facility=facility, slug="kontakt").exists()


@pytest.mark.django_db
class TestReportRobustness:
    def test_duplicate_condition_identifiers_are_counted_and_listed_without_dedup(self, tmp_path, facility):
        """P10-Review-Hinweis: Conditions-Bezeichner können Duplikate tragen
        (zwei Bedingungen mit demselben Ziel-/Quellfeld, anderem Operator) —
        die Ausgabe darf sie weder deduplizieren noch die Zählung daran vorbei
        rechnen."""
        package = {
            "schema_version": 1,
            "field_templates": [
                {"slug": "dauer", "name": "Dauer", "field_type": "number"},
                {"slug": "notiz", "name": "Notiz", "field_type": "textarea"},
            ],
            "document_types": [
                {
                    "slug": "kontakt",
                    "name": "Kontakt",
                    "entity_type": "event",
                    # Distinkte Blockpositionen: seit Härtung Refs #1727 dürfen
                    # zwei freie Felder nicht beide auf Default-Position 0 liegen.
                    "field_refs": [
                        {"template_slug": "dauer", "sort_order": 0},
                        {"template_slug": "notiz", "sort_order": 1},
                    ],
                    "conditions": [
                        {"target": "notiz", "depends_on": "dauer", "operator": "greater_than", "value": 5},
                        {"target": "notiz", "depends_on": "dauer", "operator": "less_than", "value": 100},
                    ],
                }
            ],
        }
        path = _write_yaml(tmp_path, package)

        output = _run(file=path, facility=facility.id)

        assert FieldCondition.objects.count() == 2
        assert output.count("kontakt/notiz<-dauer") == 2
        assert "angelegt (2)" in output


@pytest.mark.django_db
class TestRlsBypassGuard:
    """Final-Review A (Refs #1058): ``load_package`` schreibt in fünf
    FORCE-RLS-Tabellen (``core_documenttype``, ``core_fieldtemplate``,
    ``core_documenttypefield``, ``core_fieldgroup``, ``core_fieldcondition``).
    Ohne Bypass-Kontext läuft der Loader RLS-blind: Bestands-Lookups liefern 0
    Zeilen, der erste INSERT stirbt an einer ``ProgrammingError`` (SQLSTATE
    42501), die weder ``_save()`` noch die CLI fängt — roher Traceback statt
    Report. Fail-loud wie bei den Schwester-Commands (``enforce_retention``
    Refs #1016, ``detect_breaches`` Refs #1512)."""

    def test_aborts_loud_without_bypass_context(self, monkeypatch, tmp_path, facility):
        from core.management.commands import load_package as cmd

        monkeypatch.setattr(cmd, "_has_rls_bypass_context", lambda: False)
        path = _write_yaml(tmp_path, _MINI_PACKAGE)

        with pytest.raises(CommandError, match="RLS"):
            _run(file=path, facility=facility.id)

        assert not DocumentType.objects.filter(facility=facility, slug="kontakt").exists()

    def test_dry_run_also_aborts_without_bypass_context(self, monkeypatch, tmp_path, facility):
        """Auch der Dry-Run liest Bestand — ein RLS-blinder Lauf meldete sonst
        jedes Objekt fälschlich als „angelegt“."""
        from core.management.commands import load_package as cmd

        monkeypatch.setattr(cmd, "_has_rls_bypass_context", lambda: False)
        path = _write_yaml(tmp_path, _MINI_PACKAGE)

        with pytest.raises(CommandError, match="RLS"):
            _run(file=path, facility=facility.id, dry_run=True)

    def test_runs_through_with_bypass_context(self, monkeypatch, tmp_path, facility):
        from core.management.commands import load_package as cmd

        monkeypatch.setattr(cmd, "_has_rls_bypass_context", lambda: True)
        path = _write_yaml(tmp_path, _MINI_PACKAGE)

        output = _run(file=path, facility=facility.id)

        assert "Import abgeschlossen" in output
        assert DocumentType.objects.filter(facility=facility, slug="kontakt").exists()


@pytest.mark.django_db
class TestDefaultCatalogOption:
    """Refs #1883: Standardkatalog ohne Pfadangabe einspielen.

    Deckt die Bestandsluecke, die ``setup_facility`` nicht erreicht: eine
    bereits existierende Einrichtung bekommt den mitgelieferten Katalog ueber
    denselben, bereits RLS-geguardeten Operator-Command — statt ueber einen
    handgetippten Container-Pfad auf ``core/packages/default.yaml``.
    """

    def test_default_flag_loads_the_bundled_catalog(self, facility):
        out = io.StringIO()
        call_command("load_package", default=True, facility=str(facility.id), stdout=out)

        assert DocumentType.objects.filter(facility=facility, entity_type="event").exists()
        assert "Import abgeschlossen" in out.getvalue()

    def test_default_reports_and_updates_existing_comfort_objects(self, facility):
        from datetime import time

        from core.services.facility_bootstrap import ensure_facility_baseline

        ensure_facility_baseline(facility)
        shift = facility.time_filters.get(label="Frühdienst")
        template = facility.quick_templates.get(name="Kurzkontakt")
        shift.start_time = time(7)
        shift.save(update_fields=["start_time"])
        template.prefilled_data = {"dauer": 10}
        template.save(update_fields=["prefilled_data"])
        ensure_facility_baseline(facility)
        shift.refresh_from_db()
        template.refresh_from_db()
        assert (shift.start_time, template.prefilled_data) == (time(7), {"dauer": 10})

        preview = _run(facility=facility.pk, default=True, dry_run=True)
        assert "Zeitfenster:" in preview and "Schnellvorlagen:" in preview
        assert "Frühdienst · start_time" in preview and "Kurzkontakt · prefilled_data" in preview
        shift.refresh_from_db()
        assert shift.start_time == time(7)

        _run(facility=facility.pk, default=True)
        shift.refresh_from_db()
        template.refresh_from_db()
        assert (shift.start_time, template.prefilled_data) == (time(8), {"dauer": 5})

    def test_file_and_default_are_mutually_exclusive(self, tmp_path, facility):
        path = _write_yaml(tmp_path, _MINI_PACKAGE)

        with pytest.raises(CommandError, match="--file"):
            call_command("load_package", file=str(path), default=True, facility=str(facility.id))

    def test_neither_file_nor_default_aborts(self, facility):
        with pytest.raises(CommandError, match="--file"):
            call_command("load_package", facility=str(facility.id))

    def test_default_alias_and_named_default_share_the_dry_run_path(self, facility):
        before = _counts()

        alias_output = _run(default=True, facility=facility.id, dry_run=True)
        named_output = _run(package="default", facility=facility.id, dry_run=True)

        assert _counts() == before
        assert "Dry-Run" in alias_output
        assert "Dry-Run" in named_output
        assert "Import abgeschlossen" not in alias_output
        assert "Import abgeschlossen" not in named_output

    def test_package_is_mutually_exclusive_with_file_and_default(self, tmp_path, facility):
        path = _write_yaml(tmp_path, _MINI_PACKAGE)

        with pytest.raises(CommandError, match="--file, --default und --package"):
            _run(file=path, package="default", facility=facility.id)
        with pytest.raises(CommandError, match="--file, --default und --package"):
            _run(default=True, package="default", facility=facility.id)

    def test_unknown_named_package_lists_available_packages(self, facility):
        with pytest.raises(CommandError, match="Verfügbare Pakete: default"):
            _run(package="missing", facility=facility.id)


@pytest.fixture
def bundled_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from core.packages import catalog

    (tmp_path / "probe.yaml").write_text(yaml.safe_dump(_MINI_PACKAGE), encoding="utf-8")
    monkeypatch.setattr(catalog, "_package_root", lambda: tmp_path)
    catalog._package_data_cache.clear()
    yield
    catalog._package_data_cache.clear()


@pytest.fixture
def broken_bundled_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from core.packages import catalog

    (tmp_path / "broken.yaml").write_text(
        "field_templates: [{slug: dauer, name: Dauer\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(catalog, "_package_root", lambda: tmp_path)
    catalog._package_data_cache.clear()
    yield
    catalog._package_data_cache.clear()


@pytest.mark.django_db
class TestNamedDomainPackage:
    def test_invalid_catalog_yaml_becomes_a_command_error(self, broken_bundled_probe, facility):
        with pytest.raises(CommandError) as excinfo:
            _run(package="broken", facility=facility.id)

        assert "core/packages/broken.yaml" in str(excinfo.value)
        assert "while parsing" in str(excinfo.value)

    def test_foreign_slug_aborts_even_in_dry_run(self, bundled_probe, facility):
        DocumentType.objects.create(
            facility=facility,
            slug="fremder-typ",
            name="Fremder Typ",
            is_active=False,
        )
        before = _counts()

        with pytest.raises(CommandError, match=r"Ersatz, kein Zusatz.*fremder-typ"):
            _run(package="probe", facility=facility.id, dry_run=True)

        assert _counts() == before
        assert not FieldTemplate.objects.for_facility(facility).filter(slug="dauer").exists()

    def test_second_run_of_the_same_named_package_is_allowed(self, bundled_probe, facility):
        _run(package="probe", facility=facility.id)
        before = _counts()

        output = _run(package="probe", facility=facility.id)

        assert _counts() == before
        assert "unverändert" in output

    def test_default_keeps_resync_semantics_with_foreign_slugs(self, facility):
        DocumentType.objects.create(facility=facility, slug="fremder-typ", name="Fremder Typ")

        output = _run(package="default", facility=facility.id, dry_run=True)

        assert "Dry-Run" in output


@pytest.mark.django_db
class TestServiceAndAudit:
    """Refs #2835: the command shares the write path and the audit of the import page.

    No person acts on the command line, so the entry carries no user — the
    convention of the other maintenance commands (``export_facility``,
    ``enforce_retention``, ``unlock``).
    """

    @staticmethod
    def _imports():
        from core.models import AuditLog

        return AuditLog.objects.filter(action=AuditLog.Action.CONFIG_IMPORT)

    def test_real_run_uses_the_service_and_writes_one_import_entry(self, monkeypatch, tmp_path, facility):
        import hashlib

        from core.management.commands import load_package as cmd

        calls = []
        original = cmd.apply_package_from_command

        def spy(*args, **kwargs):
            calls.append(kwargs)
            return original(*args, **kwargs)

        monkeypatch.setattr(cmd, "apply_package_from_command", spy)
        path = _write_yaml(tmp_path, _MINI_PACKAGE)

        _run(file=path, facility=facility.id)

        assert len(calls) == 1
        entry = self._imports().get()
        assert (entry.user_id, entry.facility_id, entry.target_type, entry.target_id) == (
            None,
            facility.pk,
            "Facility",
            str(facility.pk),
        )
        assert entry.detail == {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "counts": {
                name: {
                    "created": int(name in {"field_templates", "document_types", "field_refs"}),
                    "updated": 0,
                    "unchanged": 0,
                    "kept": 0,
                }
                for name in (
                    "field_templates",
                    "document_types",
                    "groups",
                    "field_refs",
                    "conditions",
                    "time_filters",
                    "quick_templates",
                )
            },
            "on_existing": "update",
            "apply_retention": False,
            "command": "load_package",
            "operation": "applied",
        }

    def test_dry_run_writes_no_import_entry(self, tmp_path, facility):
        _run(file=_write_yaml(tmp_path, _MINI_PACKAGE), facility=facility.id, dry_run=True)

        assert not self._imports().exists()

    def test_failed_run_is_recorded_as_rejected_and_applies_nothing(self, tmp_path, facility):
        FieldTemplate.objects.create(facility=facility, slug="dauer", name="Dauer alt", field_type="text")
        conflicting = dict(_MINI_PACKAGE)
        conflicting["field_templates"] = [{"slug": "dauer", "name": "Dauer neu", "field_type": "number"}]

        with pytest.raises(CommandError, match="nichts wurde übernommen"):
            _run(file=_write_yaml(tmp_path, conflicting), facility=facility.id)

        assert not DocumentType.objects.filter(facility=facility, slug="kontakt").exists()
        assert self._imports().get().detail["operation"] == "rejected"

    def test_catalog_run_names_the_package_and_hashes_the_shipped_file(self, facility):
        import hashlib

        from core.packages.catalog import read_catalog_package

        out = io.StringIO()
        call_command("load_package", "--apply-retention", default=True, facility=str(facility.id), stdout=out)

        detail = self._imports().get().detail
        assert detail["sha256"] == hashlib.sha256(read_catalog_package("default")).hexdigest()
        assert (detail["source"], detail["package_name"]) == ("catalog", "default")
        assert detail["apply_retention"] is True

    def test_large_package_is_not_bound_to_the_browser_limit(self, monkeypatch, tmp_path, facility):
        from core.services.packages import apply

        monkeypatch.setattr(apply, "MAX_REQUEST_PACKAGE_OBJECTS", 1)

        output = _run(file=_write_yaml(tmp_path, _MINI_PACKAGE), facility=facility.id)

        assert "Import abgeschlossen" in output
        assert DocumentType.objects.filter(facility=facility, slug="kontakt").exists()
