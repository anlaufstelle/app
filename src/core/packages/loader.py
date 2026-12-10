"""Idempotenter Paket-Loader mit Report, Savepoints und Dry-Run (M2 P10, Refs #1058).

:func:`load_package` spielt ein validiertes
:class:`~core.packages.schema.Package` (Schema v1 oder v2) gegen **eine** Einrichtung ein. Der
Loader ist bewusst als *Upsert von Hand* gebaut, nicht über
``update_or_create``:

* Djangos ``update_or_create`` schreibt mit ``save(update_fields=…)`` — das
  kollidiert mit der Sonderlogik in :meth:`FieldTemplate.save`
  (FILE/HIGH erzwingen ``is_encrypted``) und würde erzwungene Felder aus dem
  Update ausschließen (E12).
* Wir wollen vor dem Schreiben einen **Diff** (created/updated/unchanged für
  den Report) und ein ``full_clean()`` — letzteres verwandelt Unique-Konflikte
  (z. B. ``(facility, name)``) in eine lesbare ``ValidationError``,
  bevor daraus ein ``IntegrityError`` wird.

Transaktions-Bauform: **ein** äußeres ``transaction.atomic`` über den ganzen
Lauf (Alles-oder-nichts) plus ein **Savepoint je Objekt**. Ohne den inneren
Savepoint würde ein durchgerutschter ``IntegrityError`` die Postgres-
Transaktion vergiften ("current transaction is aborted") und jede weitere
Abfrage im selben Lauf mitreißen — wir wollen aber alle Fehler eines Laufs
sammeln und erst am Ende gebündelt melden.

Semantik-Entscheide (verbindlich, E13–E15):

* **Unveränderlich** (Abweichung ⇒ Fehler, nie stiller Wechsel): ``slug``
  (der Lookup-Key selbst), ``entity_type``, ``system_type`` (Ausnahme:
  ``None`` → Wert ist erlaubt, deckt Bestandsdaten ohne Systemtyp),
  ``field_type``, ``is_encrypted``.
* **Bedingungen** sind deklarativ *wenn vorhanden*: Schlüssel fehlt ⇒
  unangetastet (UI-gepflegte Regeln überleben), ``[]`` ⇒ leeren, sonst
  Wholesale-Replace. Gruppen und Feldzuordnungen sind dagegen additiv —
  v1 entfernt nie etwas, was das Paket nicht mehr erwähnt.
* **``min_value``/``max_value``** sind echtes Tri-State (Refs #1934, Muster
  ``tally_enabled``): Schlüssel fehlt ⇒ unangetastet (UI-gepflegte Grenze
  überlebt), ``null`` ⇒ bewusst gelöscht, Wert ⇒ gesetzt. **Das ist ein
  dokumentierter Semantikwechsel, kein Bugfix an undokumentiertem Verhalten**
  — ``docs/packages.md`` führte ``min_value``/``max_value`` bis dahin
  ausdrücklich in der Rücksync-Tabelle als "wird zurückgesetzt": vorher zog
  ein erneuter Lauf eine weggelassene Grenze **absichtlich** auf ``NULL``
  zurück, jetzt lässt Weglassen den Bestand unangetastet und nur ein
  explizites ``null`` löscht. Gilt trotzdem **sofort** für jedes bestehende
  v1-Paket, ohne ``schema_version``-Bump, weil der Effekt nachweislich
  einseitig schützend ist: die neue Semantik löscht in **keinem** Fall mehr,
  als die alte gelöscht hätte (Weglassen löscht jetzt nie, wo es vorher immer
  löschte; ein explizites ``null`` löscht unverändert in beiden Fassungen).
  ``default.yaml`` selbst zeigt den Praxis-Impact — ``dauer``/``ausgabe``/
  ``rueckgabe`` führen mindestens eine der beiden Grenzen nicht mit
  (Kompatibilitätsentscheid, Task M1-B2/#1934).
* **``default_value``** follows the same tri-state (a semantic change without
  a ``schema_version`` bump, equally one-sided in the protective direction):
  key missing => a default maintained in the configuration UI stays untouched,
  ``null``/``""`` => deliberately cleared, a value => set. Before, every run
  overwrote a maintained default with the model default ``""`` whenever the
  package did not carry the key; now omitting it never clears anything, and
  an explicit ``null`` is accepted as the deliberate clear value (the schema
  used to reject it for this key). A package **value** is an
  ordinary sync-back and always wins: re-applying a package that carries a
  default resets a default that differs from it (for example one changed in the
  configuration UI) to the package value, and a dry run reports that as
  ``updated``. There is no per-field opt-out; a facility that wants to keep its
  own default re-applies no package, or applies its own package file without the
  ``default_value`` key for that field. A number default outside the effective
  bounds (package **or** UI-maintained bound) is a named error, never a
  silently invalid state.
* **Dry-Run** nimmt exakt denselben Code-Pfad und rollt am Ende zurück.

Der Aufrufer stellt den RLS-Kontext bereit. Der Browserdienst arbeitet
in der Einrichtung der angemeldeten Anwendungsbetreuung und protokolliert
bestätigte Importe mit Prüfsummen und Zählern. Das Kommando
``load_package`` prüft die für die Wartung benötigte BYPASSRLS-Rolle vorab.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any, Literal, cast

from django.core.exceptions import ValidationError
from django.db import IntegrityError, models, transaction
from django.utils.translation import gettext_lazy as _

from core.models.document_type import DocumentType
from core.models.document_type_field import DocumentTypeField
from core.models.field_condition import FieldCondition
from core.models.field_group import FieldGroup
from core.models.field_template import FieldTemplate
from core.models.organization import Facility
from core.models.quick_template import QuickTemplate
from core.models.time_filter import TimeFilter
from core.packages.schema import KEY_MISSING, ConditionDef, DocumentTypeDef, FieldTemplateDef, GroupDef, Package
from core.services.compliance.sensitivity import is_article_core_field, validate_explicit_high_field
from core.services.config import conflicting_report_key_field
from core.services.dashboard.quick_templates import CORE_VALUES_KEY, filter_prefilled_data, filter_template_data

if TYPE_CHECKING:
    # Refs #1058 (Review-Haertung, mypy-Schaerfe): nur fuer Typannotationen —
    # ``_StrOrPromise`` existiert zur Laufzeit nicht in ``django.utils.functional``
    # (Stub-only-Alias), ``from __future__ import annotations`` macht den Import
    # ohnehin lazy.
    from django.utils.functional import _StrOrPromise

    from core.models.user import User

_UNFETCHED = object()

# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


@dataclass
class ObjectReport:
    """Was mit den Objekten **einer** Art passiert ist — Bezeichner je Bucket."""

    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    changes: dict[str, dict[str, tuple[Any, Any]]] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return len(self.created) + len(self.updated) + len(self.unchanged) + len(self.kept)


@dataclass
class PackageReport:
    """Ergebnis eines Ladelaufs.

    Bezeichner sind sprechend statt technisch (keine UUIDs), damit die
    CLI-Ausgabe direkt auf das Paket zeigt:

    * ``field_templates`` / ``document_types`` → Slug (``"dauer"``)
    * ``groups`` / ``field_refs`` → ``"<typ-slug>/<gruppen- bzw. vorlagen-slug>"``
    * ``conditions`` → ``"<typ-slug>/<ziel><-<quelle>"``

    ``errors``/``warnings``/``preserved`` sind global (nicht je Objektart) und
    tragen denselben Bezeichner als ersten Tupel-Eintrag.

    ``preserved`` (Refs #1934) ist **keine**
    Warnung — bewusst ein eigener Bucket statt eines weiteren Eintrags in
    ``warnings``. Eine Warnung bei jedem fehlenden Tri-State-Schlüssel würde
    jeden gewöhnlichen Lauf zuspammen, bei dem ein Paket Grenzen einfach nicht
    verwaltet (der Normalfall für die meisten Zahlenfelder); eine Warnung "nur
    beim ersten Auftreten" bräuchte eine persistente Erstlauf-Markierung, die
    hier bewusst NICHT eingeführt wird. ``preserved`` listet daher — jeden Lauf
    neu und zustandslos berechnet, ohne Alarm-Charakter — genau die Fälle, in
    denen ein fehlender Schlüssel tatsächlich einen vorhandenen Bestandswert
    erhält, und macht sie damit von "unverändert, weil paket- und
    Bestandswert gleich sind" unterscheidbar, ohne Rauschen für den
    überwiegenden Regelfall (kein Bestandswert vorhanden, nichts zu erhalten).
    """

    field_templates: ObjectReport = field(default_factory=ObjectReport)
    document_types: ObjectReport = field(default_factory=ObjectReport)
    groups: ObjectReport = field(default_factory=ObjectReport)
    field_refs: ObjectReport = field(default_factory=ObjectReport)
    conditions: ObjectReport = field(default_factory=ObjectReport)
    time_filters: ObjectReport = field(default_factory=ObjectReport)
    quick_templates: ObjectReport = field(default_factory=ObjectReport)
    errors: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[tuple[str, str]] = field(default_factory=list)
    preserved: list[tuple[str, str]] = field(default_factory=list)
    held_back: dict[str, tuple[int | None, int | None]] = field(default_factory=dict)
    rewrite_record_count: int = 0
    rewrite_limit_exceeded: bool = False
    dry_run: bool = False

    def sections(self) -> list[tuple[str, ObjectReport]]:
        """Alle Objektarten in Anwendungsreihenfolge — für die CLI-Ausgabe."""
        return [
            ("field_templates", self.field_templates),
            ("document_types", self.document_types),
            ("groups", self.groups),
            ("field_refs", self.field_refs),
            ("conditions", self.conditions),
            ("time_filters", self.time_filters),
            ("quick_templates", self.quick_templates),
        ]


class PackageLoadError(Exception):
    """Mindestens ein Objekt konnte nicht angewendet werden — alles rollte zurück.

    ``report`` trägt den vollständigen Report des (verworfenen) Laufs, inklusive
    dem, was ohne die Fehler angelegt/aktualisiert worden wäre.
    """

    def __init__(self, report: PackageReport) -> None:
        self.report = report
        super().__init__("\n".join(f"{identifier}: {message}" for identifier, message in report.errors))


class _DryRunRollbackError(Exception):
    """Interner Sentinel: beendet den Lauf nach dem Report ohne zu schreiben (E15)."""


# ---------------------------------------------------------------------------
# Öffentliche API
# ---------------------------------------------------------------------------


def load_package(
    facility: Facility,
    package: Package,
    *,
    dry_run: bool = False,
    apply_retention: bool = False,
    on_existing: Literal["keep", "update"] = "update",
    created_by: User | None = None,
    rewrite_record_limit: int | None = None,
    inactive_prefill_slugs: frozenset[str] = frozenset(),
) -> PackageReport:
    """Load a validated package idempotently, rolling back every row on any error.

    Dry runs use the identical write path and force rollback after validation.
    The exclusive gate covers all configuration rows and the final rewrite.
    """
    if on_existing not in ("keep", "update"):
        raise ValueError(f"Unknown on_existing mode: {on_existing!r}")
    report = PackageReport(dry_run=dry_run)

    def allow_rewrite(targets: models.QuerySet[DocumentType]) -> bool:
        from core.services.dynamic_records import DYNAMIC_DATA_MODELS

        type_ids = list(targets.values_list("pk", flat=True))
        report.rewrite_record_count = sum(
            model.objects.for_facility(facility).filter(document_type_id__in=type_ids).count()
            for model in DYNAMIC_DATA_MODELS
        )
        report.rewrite_limit_exceeded = (
            rewrite_record_limit is not None and report.rewrite_record_count > rewrite_record_limit
        )
        if not report.rewrite_limit_exceeded:
            return True
        message = str(
            _("Für diese Schutzänderung müssen %(count)s Datensätze neu geprüft werden. Verwenden Sie load_package.")
            % {"count": report.rewrite_record_count}
        )
        if dry_run:
            report.warnings.append(("dynamic-records", message))
            return False
        report.errors.append(("dynamic-records", message))
        raise PackageLoadError(report)

    try:
        with transaction.atomic():
            from core.services.dynamic_protection import configuration_batch, lock_dynamic_protection

            lock_dynamic_protection(facility.pk, exclusive=True)
            try:
                with configuration_batch(
                    facility.pk, allow_rewrite=allow_rewrite if rewrite_record_limit is not None else None
                ):
                    _apply_package(
                        facility,
                        package,
                        report,
                        keep=on_existing == "keep",
                        apply_retention=apply_retention,
                        created_by=created_by,
                        inactive_prefill_slugs=inactive_prefill_slugs,
                    )
                    if report.errors:
                        # Raise inside the transaction and batch: failed packages never flush or commit.
                        raise PackageLoadError(report)
            except (ValidationError, IntegrityError) as error:
                # Refs #2598: deferred rewrite failures keep the row-save error contract.
                message = _validation_message(error) if isinstance(error, ValidationError) else str(error).strip()
                report.errors.append(("dynamic-records", message))
                raise PackageLoadError(report) from error
            if dry_run:
                raise _DryRunRollbackError
    except _DryRunRollbackError:
        pass
    return report


# ---------------------------------------------------------------------------
# Anwendung je Objektart
# ---------------------------------------------------------------------------


def _apply_package(
    facility: Facility,
    package: Package,
    report: PackageReport,
    *,
    keep: bool,
    apply_retention: bool,
    created_by: User | None,
    inactive_prefill_slugs: frozenset[str],
) -> None:
    templates = _apply_field_templates(facility, package, report, keep=keep)
    for doc_def in package.document_types:
        doc_type = _apply_document_type(facility, doc_def, report, keep=keep, apply_retention=apply_retention)
        if doc_type is None:
            continue
        groups = _apply_groups(doc_type, doc_def, report)
        fields = _apply_field_refs(doc_type, doc_def, templates, groups, report)
        _apply_conditions(doc_type, doc_def, fields, report)
    if package.time_filters:
        _apply_time_filters(facility, package, report, keep=keep)
    if package.quick_templates:
        _apply_quick_templates(
            facility, package, report, keep=keep, created_by=created_by, inactive_slugs=inactive_prefill_slugs
        )
    # Validate the final configuration, including assignments omitted from the package.
    affected_types = (
        DocumentType.objects.for_facility(facility)
        .filter(
            models.Q(slug__in=report.document_types.created if keep else [d.slug for d in package.document_types])
            | models.Q(fields__field_template__slug__in=report.field_templates.created if keep else templates),
            sensitivity=DocumentType.Sensitivity.HIGH,
        )
        .distinct()
        .prefetch_related("fields__field_template")
    )
    for doc_type in affected_types:
        for assignment in doc_type.fields.all():
            template = assignment.field_template
            try:
                validate_explicit_high_field(
                    doc_type.sensitivity,
                    template.sensitivity,
                    template.name,
                    article_core=is_article_core_field(doc_type, template),
                )
            except ValidationError as error:
                report.errors.append((f"{doc_type.slug}/{template.slug}", _validation_message(error)))


def _apply_comfort_object(
    model: type[models.Model],
    lookup: dict[str, Any],
    desired: dict[str, Any],
    section: ObjectReport,
    report: PackageReport,
    identifier: str,
    *,
    keep: bool,
    create_defaults: dict[str, Any] | None = None,
    adjust_desired: Callable[[Any, dict[str, Any]], dict[str, Any]] | None = None,
) -> None:
    candidates = list(model._default_manager.filter(**lookup).order_by("pk")[:2])
    if len(candidates) > 1:
        report.errors.append((identifier, str(_("Die Zuordnung im Bestand ist mehrdeutig."))))
        return
    existing = candidates[0] if candidates else None
    if adjust_desired is not None and existing is not None:
        desired = adjust_desired(existing, desired)
    if keep and existing is not None:
        _report_kept(section, identifier, _field_changes(existing, desired))
    else:
        if create_defaults and existing is None:
            desired = {**desired, **create_defaults}
        _upsert(model, lookup, desired, section, report, identifier, existing=existing)


def _compose_prefills(
    stored: object, field_values: dict[str, Any] | None, core_values: dict[str, str] | None
) -> dict[str, Any]:
    """Build the stored column from both package entries; ``None`` keeps that stored part."""
    stored = stored if isinstance(stored, dict) else {}
    if field_values is None:
        field_values = {key: value for key, value in stored.items() if key != CORE_VALUES_KEY}
    if core_values is None:
        core_values = stored.get(CORE_VALUES_KEY)
    return {**field_values, CORE_VALUES_KEY: core_values} if core_values else dict(field_values)


def _with_stored_prefills(
    existing: QuickTemplate,
    desired: dict[str, Any],
    *,
    field_values: dict[str, Any] | None,
    core_values: dict[str, str] | None,
) -> dict[str, Any]:
    return {**desired, "prefilled_data": _compose_prefills(existing.prefilled_data, field_values, core_values)}


def _warn_on_discarded_prefills(
    wanted: dict[str, Any], accepted: dict[str, Any], report: PackageReport, prefix: str
) -> None:
    for key, value in wanted.items():
        if key not in accepted or accepted[key] != value:
            report.warnings.append((f"{prefix}.{key}", str(_("Die Vorbelegung wurde ganz oder teilweise verworfen."))))


def _apply_time_filters(facility: Facility, package: Package, report: PackageReport, *, keep: bool) -> None:
    for definition in package.time_filters:
        desired: dict[str, Any] = {"start_time": definition.start_time, "end_time": definition.end_time}
        if definition.is_active is not KEY_MISSING:
            desired["is_active"] = definition.is_active
        if definition.sort_order is not KEY_MISSING:
            desired["sort_order"] = definition.sort_order
        _apply_comfort_object(
            TimeFilter,
            {"facility": facility, "label": definition.label},
            desired,
            report.time_filters,
            report,
            definition.label,
            keep=keep,
        )


def _apply_quick_templates(
    facility: Facility,
    package: Package,
    report: PackageReport,
    *,
    keep: bool,
    created_by: User | None,
    inactive_slugs: frozenset[str],
) -> None:
    doc_types = {
        document_type.slug: document_type
        for document_type in DocumentType.objects.for_facility(facility).filter(
            slug__in={definition.document_type for definition in package.quick_templates}
        )
    }
    for definition in package.quick_templates:
        identifier = f"{definition.document_type}/{definition.name}"
        document_type = doc_types.get(definition.document_type)
        if document_type is None:
            report.errors.append((identifier, str(_("Der Dokumentationstyp konnte nicht angewendet werden."))))
            continue
        desired: dict[str, Any] = {}
        # A package without a prefill entry keeps that stored part (``KEY_MISSING``).
        field_values = core_values = None
        if isinstance(definition.prefilled_data, dict):
            field_values = filter_prefilled_data(
                document_type, definition.prefilled_data, inactive_slugs=inactive_slugs
            )
            _warn_on_discarded_prefills(definition.prefilled_data, field_values, report, identifier)
        if isinstance(definition.core_values, dict):
            filtered = filter_template_data(document_type, {CORE_VALUES_KEY: definition.core_values})
            core_values = filtered.get(CORE_VALUES_KEY, {})
            _warn_on_discarded_prefills(definition.core_values, core_values, report, f"{identifier}.core_values")
        adjust_desired = None
        if field_values is not None or core_values is not None:
            desired["prefilled_data"] = _compose_prefills({}, field_values, core_values)
            adjust_desired = partial(_with_stored_prefills, field_values=field_values, core_values=core_values)
        if definition.is_active is not KEY_MISSING:
            desired["is_active"] = definition.is_active
        if definition.sort_order is not KEY_MISSING:
            desired["sort_order"] = definition.sort_order
        _apply_comfort_object(
            QuickTemplate,
            {"facility": facility, "document_type": document_type, "name": definition.name},
            desired,
            report.quick_templates,
            report,
            identifier,
            keep=keep,
            create_defaults={"created_by": created_by},
            adjust_desired=adjust_desired,
        )


def _upsert[ModelT: models.Model](
    model: type[ModelT],
    lookup: dict[str, Any],
    desired: dict[str, Any],
    section: ObjectReport,
    report: PackageReport,
    identifier: str,
    *,
    existing: ModelT | None | object = _UNFETCHED,
) -> ModelT | None:
    """Ein Objekt anlegen oder seinen deklarativen Diff anwenden.

    ``existing`` kann nach objektspezifischen Vorprüfungen mitgegeben werden,
    damit der Lookup nicht wiederholt wird. Ein fehlgeschlagenes Create liefert
    ``None``; bei einem fehlgeschlagenen Update bleibt das Bestandsobjekt wie
    bisher für abhängige Schritte verwendbar.
    """
    current = (
        model._default_manager.filter(**lookup).first() if existing is _UNFETCHED else cast(ModelT | None, existing)
    )
    if current is None:
        instance = model(**lookup, **desired)
        if not _save(instance, report, identifier):
            return None
        section.created.append(identifier)
        return instance

    _apply_diff(current, desired, section, report, identifier)
    return current


def _apply_field_templates(
    facility: Facility, package: Package, report: PackageReport, *, keep: bool
) -> dict[str, FieldTemplate]:
    """Feldvorlagen upserten; liefert die verwendbaren Vorlagen je Slug."""
    templates: dict[str, FieldTemplate] = {}
    for template_def in sorted(package.field_templates, key=lambda definition: definition.is_active is not False):
        identifier = template_def.slug
        _warn_on_normalized_report_keys(template_def, report, identifier)
        desired = _desired_template_values(template_def)
        lookup = {"facility": facility, "slug": template_def.slug}
        existing = FieldTemplate.objects.filter(**lookup).first()

        if _is_knowledge_core_template(template_def.slug, existing):
            report.errors.append(
                (
                    identifier,
                    str(
                        _(
                            "Diese Kennung ist den Kernfeldern der Wissensdatenbank vorbehalten. "
                            "Die Wissensdatenbank ist nicht Teil eines Konfigurationspakets. "
                            "Entfernen Sie diese Feldvorlage aus der Paketdatei oder wählen Sie sie beim Import ab."
                        )
                    ),
                )
            )
            continue

        if keep and existing is not None:
            _report_kept(report.field_templates, identifier, _field_changes(existing, desired))
            templates[identifier] = existing
            continue

        bounds_conflict = _number_default_bounds_conflict(existing, desired)
        if bounds_conflict is not None:
            report.errors.append((identifier, bounds_conflict))
            continue

        if existing is not None:
            if not _check_disappearing_options(existing, desired, report, identifier):
                continue
            _warn_on_field_sensitivity_downgrade(existing, desired["sensitivity"], report, identifier)
            _note_preserved_template_values(existing, template_def, report, identifier)
            conflicts = _immutable_conflicts(existing, desired, _TEMPLATE_IMMUTABLES)
            conflicts += _report_key_conflicts(existing, template_def.report_key)
            if conflicts:
                # Haertung (Refs #1058, Review-Punkt 3): NICHT in die Erfolgs-Map
                # eintragen — DocumentType-Muster (None + Kinder-Skip) gespiegelt.
                # Abhaengige field_refs sehen ``templates.get(slug) is None`` und
                # melden sich selbst als uebersprungen, statt faelschlich als
                # "created" in den Report zu wandern (das rollt ohnehin zurueck,
                # aber der Report soll nur zeigen, was ein Re-Lauf wirklich taete).
                report.errors.extend((identifier, message) for message in conflicts)
                continue

        template = _upsert(
            FieldTemplate,
            lookup,
            desired,
            report.field_templates,
            report,
            identifier,
            existing=existing,
        )
        if template is not None:
            templates[template_def.slug] = template
    return templates


def _is_knowledge_core_template(slug: str, existing: FieldTemplate | None) -> bool:
    # A new loose template with a core slug blocks the first article type of the facility, and a
    # package must not rewrite the core templates of article types; loose existing ones stay loadable.
    from core.services.knowledge_schema import FIELD_TYPES

    if slug not in FIELD_TYPES:
        return False
    return (
        existing is None
        or existing.document_type_fields.filter(document_type__entity_type=DocumentType.EntityType.KNOWLEDGE).exists()
    )


def _apply_document_type(
    facility: Facility, doc_def: DocumentTypeDef, report: PackageReport, *, keep: bool, apply_retention: bool
) -> DocumentType | None:
    identifier = doc_def.slug
    _warn_on_ignored_keys(doc_def, report, identifier)
    _warn_on_removed_system_types(doc_def, report, identifier)
    _warn_on_normalized_report_keys(doc_def, report, identifier)
    desired: dict[str, Any] = {
        "name": doc_def.name,
        "entity_type": doc_def.entity_type,
        "system_type": doc_def.system_type,
        "sensitivity": doc_def.sensitivity,
        "min_contact_stage": doc_def.min_contact_stage,
    }
    # Refs #1886, E13: Aeltere Pakete ohne Darstellungs-Schluessel duerfen
    # lokale Werte aus der Fach-UI nicht bei jedem Ruecksync auf Modell-
    # Defaults zuruecksetzen. Explizites "" bzw. 0 bleibt dagegen ein Wert.
    if doc_def.icon is not KEY_MISSING:
        desired["icon"] = doc_def.icon
    if doc_def.color is not KEY_MISSING:
        desired["color"] = doc_def.color
    if doc_def.sort_order is not KEY_MISSING:
        desired["sort_order"] = doc_def.sort_order
    # Refs #1637, E13: Fehlt der Schlüssel, bleibt ein im Admin gepflegtes Opt-in erhalten.
    if doc_def.tally_enabled is not None:
        desired["tally_enabled"] = doc_def.tally_enabled
    if doc_def.default_billable is not None:
        desired["default_billable"] = doc_def.default_billable
    # E3 (Refs #1849): NUR aufnehmen, wenn das Paket etwas sagt — siehe
    # ``_report_key_conflicts``.
    if doc_def.report_key is not None:
        desired["report_key"] = doc_def.report_key
    lookup = {"facility": facility, "slug": doc_def.slug}
    existing = DocumentType.objects.filter(**lookup).first()
    for key in ("is_active", "description"):
        value = getattr(doc_def, key)
        if value is not KEY_MISSING:
            desired[key] = value
    if doc_def.retention_days is not KEY_MISSING:
        previous_days = existing.retention_days if existing is not None else None
        retention_days = cast("int | None", doc_def.retention_days)
        if apply_retention:
            desired["retention_days"] = retention_days
        elif previous_days != retention_days:
            report.held_back[identifier] = previous_days, retention_days

    if existing is not None:
        if keep:
            _report_kept_document_type(existing, doc_def, desired, report)
            return None
        conflicts = _immutable_conflicts(existing, desired, _DOCUMENT_TYPE_IMMUTABLES)
        # ``system_type`` ist die Ausnahme von E13: ein Bestandstyp ohne Systemtyp
        # darf einen bekommen (Kompatibilität mit vor-M2-Daten), ein gesetzter darf
        # weder wechseln noch entfernt werden — genau wie ``DocumentType.save()``
        # es selbst erzwingt.
        if existing.system_type and existing.system_type != doc_def.system_type:
            conflicts.append(_immutable_message(_("Systemtyp"), existing.system_type, doc_def.system_type))
        conflicts += _report_key_conflicts(existing, doc_def.report_key)
        if conflicts:
            report.errors.extend((identifier, message) for message in conflicts)
            return None

        _warn_on_doctype_sensitivity_downgrade(existing, desired["sensitivity"], report, identifier)

    doc_type = _upsert(
        DocumentType,
        lookup,
        desired,
        report.document_types,
        report,
        identifier,
        existing=existing,
    )
    changes = report.document_types.changes.get(identifier)
    if doc_type is not None and changes:
        from core.services.system.ban_revision import bump_ban_revision, bump_ban_revision_for_document_type_change

        previous_sensitivity = changes.get("sensitivity", (doc_type.sensitivity,))[0]
        bump_ban_revision_for_document_type_change(doc_type, changes, previous_sensitivity=previous_sensitivity)
        if (
            (system_type_change := changes.get("system_type"))
            and not system_type_change[0]
            and doc_type.system_type == DocumentType.SystemType.BAN
        ):
            bump_ban_revision(facility, [0])
    return doc_type


def _group_values(group: GroupDef) -> dict[str, Any]:
    desired: dict[str, Any] = {
        "name": group.name,
        "sort_order": group.sort_order,
        "is_collapsible": group.is_collapsible,
    }
    if group.start_collapsed is not None:
        desired["start_collapsed"] = group.start_collapsed
    return desired


def _report_kept_document_type(
    doc_type: DocumentType, doc_def: DocumentTypeDef, desired: dict[str, Any], report: PackageReport
) -> None:
    prefix = doc_type.slug
    changes = _field_changes(doc_type, desired)
    has_child_changes = False
    groups = {group.slug: group for group in FieldGroup.objects.filter(document_type=doc_type)}
    for definition in doc_def.groups:
        group_changes = _field_changes(groups.get(definition.slug), _group_values(definition))
        _report_kept(report.groups, f"{prefix}/{definition.slug}", group_changes)
        has_child_changes = has_child_changes or bool(group_changes)

    assignments = {
        assignment.field_template.slug: assignment
        for assignment in DocumentTypeField.objects.filter(document_type=doc_type).select_related(
            "field_template", "field_group"
        )
    }
    for field_ref in doc_def.field_refs:
        assignment_changes = _field_changes(
            assignments.get(field_ref.template_slug),
            {"field_group": field_ref.group_slug, "sort_order": field_ref.sort_order},
        )
        _report_kept(report.field_refs, f"{prefix}/{field_ref.template_slug}", assignment_changes)
        has_child_changes = has_child_changes or bool(assignment_changes)

    if doc_def.conditions is not None:
        existing = FieldCondition.objects.filter(target_field__document_type=doc_type).select_related(
            "target_field__field_template", "depends_on_field__field_template"
        )
        before = sorted(_existing_condition_key(condition) for condition in existing)
        after = sorted(_planned_condition_key(definition) for definition in doc_def.conditions)
        condition_changes = {"conditions": (before, after)} if before != after else {}
        _report_kept(report.conditions, prefix, condition_changes)
        has_child_changes = has_child_changes or bool(condition_changes)

    _report_kept(report.document_types, prefix, changes, has_child_changes=has_child_changes)


def _apply_groups(doc_type: DocumentType, doc_def: DocumentTypeDef, report: PackageReport) -> dict[str, FieldGroup]:
    """Feldgruppen upserten (additiv — nicht erwähnte Gruppen bleiben stehen).

    ``sort_order`` wird 1:1 aus dem Paket übernommen: das Format ist deklarativ,
    und der Wert ist nach ADR-036/#1713 die Position des Gruppen-Blocks in der
    **globalen** Block-Sequenz des Typs (die sich Gruppen und ungruppierte
    Felder teilen).
    """
    groups: dict[str, FieldGroup] = {}
    for group_def in doc_def.groups:
        identifier = f"{doc_def.slug}/{group_def.slug}"
        group = _upsert(
            FieldGroup,
            {"document_type": doc_type, "slug": group_def.slug},
            _group_values(group_def),
            report.groups,
            report,
            identifier,
        )
        if group is not None:
            groups[group_def.slug] = group
    return groups


def _apply_field_refs(
    doc_type: DocumentType,
    doc_def: DocumentTypeDef,
    templates: dict[str, FieldTemplate],
    groups: dict[str, FieldGroup],
    report: PackageReport,
) -> dict[str, DocumentTypeField]:
    """Feldzuordnungen upserten; liefert die Zuordnungen je Feldvorlagen-Slug.

    ``sort_order`` ist dual (ADR-036/#1713): innerhalb einer Gruppe die
    Reihenfolge im Block, ohne Gruppe die eigene Position in der globalen
    Block-Sequenz. Der Loader schreibt den deklarierten Wert unverändert.
    """
    # Reserved-Slug-Guard (Refs #1726): hier ist KEIN eigener Guard nötig. Eine
    # ``field_ref`` kann nur eine Vorlage aus ``templates`` zuordnen, und
    # ``templates`` stammt ausschliesslich aus ``package.field_templates`` (via
    # ``_apply_field_templates``); das Paket-Schema (``_parse_field_template``)
    # lehnt reservierte Slugs bereits beim Parsen ab. Ein ``field_ref`` auf einen
    # reservierten Slug fände die Vorlage also nie in ``templates`` und würde als
    # „Feldvorlage konnte nicht angelegt werden" gemeldet — die Zuordnung einer
    # BESTEHENDEN Reserved-Slug-DB-Vorlage ist über diesen Pfad nicht erreichbar.
    fields: dict[str, DocumentTypeField] = {}
    for ref_def in doc_def.field_refs:
        identifier = f"{doc_def.slug}/{ref_def.template_slug}"
        template = templates.get(ref_def.template_slug)
        if template is None:
            report.errors.append(
                (identifier, str(_("Feldvorlage konnte nicht angelegt werden — Zuordnung übersprungen.")))
            )
            continue
        try:
            validate_explicit_high_field(doc_type.sensitivity, template.sensitivity, template.name)
        except ValidationError as error:
            report.errors.append((identifier, _validation_message(error)))
            continue
        group = None
        if ref_def.group_slug is not None:
            group = groups.get(ref_def.group_slug)
            if group is None:
                report.errors.append(
                    (identifier, str(_("Feldgruppe konnte nicht angelegt werden — Zuordnung übersprungen.")))
                )
                continue

        # E-J (Refs #1849): Feld-Kardinalitaet je (Typ, Berichtsschluessel) —
        # dritte Schicht neben Formular und Service. Der Paketlauf ist der
        # wahrscheinlichste Entstehungsweg einer Doppelbindung: er ordnet
        # mehrere Vorlagen in einem Zug zu, ohne dass jemand hinsieht.
        konflikt = conflicting_report_key_field(doc_type, template)
        if konflikt is not None:
            report.errors.append(
                (
                    identifier,
                    str(
                        _(
                            "Berichtsschlüssel %(key)r ist an diesem Dokumentationstyp bereits durch die "
                            "Feldvorlage %(bestand)r belegt — je Typ ist höchstens eine Feldvorlage je "
                            "Berichtsschlüssel zulässig."
                        )
                        % {"key": template.report_key, "bestand": konflikt.slug}
                    ),
                )
            )
            continue

        desired: dict[str, Any] = {"field_group": group, "sort_order": ref_def.sort_order}
        doc_type_field = _upsert(
            DocumentTypeField,
            {"document_type": doc_type, "field_template": template},
            desired,
            report.field_refs,
            report,
            identifier,
        )
        if doc_type_field is not None:
            fields[ref_def.template_slug] = doc_type_field
    return fields


def _apply_conditions(
    doc_type: DocumentType,
    doc_def: DocumentTypeDef,
    fields: dict[str, DocumentTypeField],
    report: PackageReport,
) -> None:
    """Feldbedingungen deklarativ-wenn-vorhanden anwenden (E14).

    ``FieldCondition`` hat keinen Natural Key — ein zeilenweiser Upsert wäre
    nicht definierbar. Deshalb: Soll- und Ist-Menge normalisiert vergleichen;
    bei Gleichheit passiert **nichts** (sonst wäre kein Lauf je ``unchanged``),
    sonst alles löschen und neu anlegen.
    """
    if doc_def.conditions is None:
        return

    planned: list[tuple[ConditionDef, DocumentTypeField, DocumentTypeField]] = []
    for condition_def in doc_def.conditions:
        identifier = _condition_identifier(doc_def.slug, condition_def.target, condition_def.depends_on)
        target = fields.get(condition_def.target)
        depends_on = fields.get(condition_def.depends_on)
        if target is None or depends_on is None:
            report.errors.append(
                (identifier, str(_("Ziel- oder Quellfeld konnte nicht zugeordnet werden — Bedingung übersprungen.")))
            )
            continue
        planned.append((condition_def, target, depends_on))

    existing = list(
        FieldCondition.objects.filter(target_field__document_type=doc_type).select_related(
            "target_field__field_template", "depends_on_field__field_template"
        )
    )
    existing_keys = sorted(_existing_condition_key(condition) for condition in existing)
    planned_keys = sorted(_planned_condition_key(condition_def) for condition_def, _t, _d in planned)
    if existing_keys == planned_keys:
        report.conditions.unchanged.extend(
            _condition_identifier(doc_def.slug, condition_def.target, condition_def.depends_on)
            for condition_def, _t, _d in planned
        )
        return

    planned_key_set = set(planned_keys)
    for condition in existing:
        if _existing_condition_key(condition) in planned_key_set:
            continue
        report.warnings.append(
            (
                _condition_identifier(
                    doc_def.slug,
                    condition.target_field.field_template.slug,
                    condition.depends_on_field.field_template.slug,
                ),
                str(_("Bestehende Bedingung wurde durch die Paketangabe ersetzt bzw. entfernt.")),
            )
        )
    FieldCondition.objects.filter(target_field__document_type=doc_type).delete()

    for condition_def, target, depends_on in planned:
        identifier = _condition_identifier(doc_def.slug, condition_def.target, condition_def.depends_on)
        condition = FieldCondition(
            target_field=target,
            depends_on_field=depends_on,
            operator=condition_def.operator,
            value=condition_def.value,
            group_index=condition_def.group_index,
        )
        if _save(condition, report, identifier):
            report.conditions.created.append(identifier)


# ---------------------------------------------------------------------------
# Helfer
# ---------------------------------------------------------------------------

# E13: nach dem Anlegen unveränderlich. ``slug`` fehlt hier bewusst — er ist
# der Lookup-Key und kann per Definition nicht abweichen.
_TEMPLATE_IMMUTABLES: dict[str, _StrOrPromise] = {"field_type": _("Feldtyp"), "is_encrypted": _("Verschlüsselung")}
_DOCUMENT_TYPE_IMMUTABLES: dict[str, _StrOrPromise] = {"entity_type": _("Entitätstyp")}


def _desired_template_values(template_def: FieldTemplateDef) -> dict[str, Any]:
    """Soll-Werte einer Feldvorlage — inklusive der Modell-Zwänge.

    ``FieldTemplate.save()`` erzwingt ``is_encrypted`` für Datei-Felder und für
    Sensibilität ``high``. Ohne dieselbe Normalisierung hier wäre ein Paket mit
    ``field_type: file`` ohne ``is_encrypted: true`` beim **zweiten** Lauf ein
    Immutabilitäts-Konflikt gegen die eigene erste Anwendung.
    """
    is_encrypted = (
        template_def.is_encrypted
        or template_def.field_type == FieldTemplate.FieldType.FILE
        or template_def.sensitivity == DocumentType.Sensitivity.HIGH
    )
    desired: dict[str, Any] = {
        "name": template_def.name,
        "field_type": template_def.field_type,
        "is_required": template_def.is_required,
        "is_encrypted": is_encrypted,
        "sensitivity": template_def.sensitivity,
        # Kopien: die Dicts im (frozen) Def dürfen nie mit dem ORM geteilt werden.
        "options_json": [dict(option) for option in template_def.options],
        "help_text": template_def.help_text,
    }
    # Tri-state like ``min_value``/``max_value`` below: only take the key when
    # the package carries it, so a default maintained in the configuration UI
    # survives a re-run. ``null``/``""`` arrive as ``""`` and clear it on purpose.
    if template_def.default_value is not KEY_MISSING:
        desired["default_value"] = template_def.default_value
    # Refs #1934, Tri-State analog ``tally_enabled`` (E13): NUR aufnehmen, wenn
    # das Paket den Schlüssel überhaupt trägt (``KEY_MISSING`` = fehlt, Bestand
    # bleibt unangetastet). Ein aufgenommenes ``None`` löscht eine bestehende
    # Grenze bewusst — bei der Neuanlage bleibt das Modellfeld dann einfach auf
    # seinem Konstruktor-Default (ebenfalls ``None``), das Verhalten ist also
    # für Neuanlagen deckungsgleich, unabhängig davon, ob der Schlüssel fehlt
    # oder explizit ``null`` ist.
    for key in (
        "is_active",
        "stopwatch_enabled",
        "show_in_read_views",
        "show_as_badge",
        "is_searchable",
        "is_filterable",
    ):
        value = getattr(template_def, key)
        if value is not KEY_MISSING:
            desired[key] = value
    if template_def.min_value is not KEY_MISSING:
        desired["min_value"] = template_def.min_value
    if template_def.max_value is not KEY_MISSING:
        desired["max_value"] = template_def.max_value
    # E3 (Refs #1849): NUR aufnehmen, wenn das Paket etwas sagt — siehe
    # ``_report_key_conflicts``.
    if template_def.report_key is not None:
        desired["report_key"] = template_def.report_key
    return desired


def _immutable_conflicts(
    instance: models.Model, desired: dict[str, Any], immutables: dict[str, _StrOrPromise]
) -> list[str]:
    """Meldungen für alle unveränderlichen Felder, die abweichen würden."""
    conflicts: list[str] = []
    for attribute, label in immutables.items():
        current = getattr(instance, attribute)
        wanted = desired[attribute]
        if current != wanted:
            conflicts.append(_immutable_message(label, current, wanted))
    return conflicts


def _immutable_message(label: Any, current: Any, wanted: Any) -> str:
    return str(
        _("%(label)s ist nach dem Anlegen unveränderlich (Bestand: %(current)r, Paket: %(wanted)r).")
        % {"label": label, "current": current, "wanted": wanted}
    )


def _apply_diff(
    instance: models.Model,
    desired: dict[str, Any],
    section: ObjectReport,
    report: PackageReport,
    identifier: str,
) -> None:
    """Nur bei echter Abweichung schreiben — sonst ``unchanged`` melden."""
    changed = _field_changes(instance, desired)
    if not changed:
        section.unchanged.append(identifier)
        return
    for attribute in changed:
        setattr(instance, attribute, desired[attribute])
    if _save(instance, report, identifier):
        section.updated.append(identifier)
        section.changes[identifier] = changed


def _field_changes(instance: models.Model | None, desired: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    changes = {}
    for attribute, value in desired.items():
        previous = getattr(instance, attribute, None)
        old = previous.slug if isinstance(previous, FieldGroup) else previous
        new = value.slug if isinstance(value, FieldGroup) else value
        if old != new:
            changes[attribute] = old, new
    return changes


def _report_kept(
    section: ObjectReport, identifier: str, changes: dict[str, tuple[Any, Any]], *, has_child_changes: bool = False
) -> None:
    if changes or has_child_changes:
        section.kept.append(identifier)
        section.changes[identifier] = changes
    else:
        section.unchanged.append(identifier)


def _save(instance: models.Model, report: PackageReport, identifier: str) -> bool:
    """``full_clean()`` + ``save()`` in einem eigenen Savepoint.

    Der Savepoint ist Pflicht: ein ``IntegrityError`` würde die umgebende
    Postgres-Transaktion sonst als *aborted* markieren, und jede weitere
    Abfrage dieses Laufs (auch die harmlosen Lookups) liefe auf einen
    ``InternalError`` statt auf einen sammelbaren Fehler.
    """
    try:
        with transaction.atomic():
            instance.full_clean()
            instance.save()
    except ValidationError as error:
        report.errors.append((identifier, _validation_message(error)))
        return False
    except IntegrityError as error:
        report.errors.append((identifier, str(error).strip()))
        return False
    return True


def _validation_message(error: ValidationError) -> str:
    """``ValidationError`` lesbar machen (feldbezogen wie feldlos)."""
    if hasattr(error, "error_dict"):
        return "; ".join(
            f"{field_name}: {' '.join(messages)}" for field_name, messages in sorted(error.message_dict.items())
        )
    return " ".join(error.messages)


def _warn_on_ignored_keys(doc_def: DocumentTypeDef, report: PackageReport, identifier: str) -> None:
    """Warnen, wenn das Paket Schlüssel setzt, die v1 nicht mehr anwendet (Refs #1749).

    Kein Fehler: Bestands-Pakete sollen weiter laden (ADR-040 — bewusst kein
    ``schema_version``-2-Cutover). Aber auch kein Silent-Drop: wer ``category``
    im Paket pflegt, soll im Report sehen, dass der Wert nichts mehr bewirkt
    und aus dem Paket entfernt werden kann.
    """
    if not doc_def.ignored_keys:
        return
    report.warnings.append(
        (
            identifier,
            str(
                _(
                    "Diese Schlüssel gibt es im Datenmodell nicht mehr und sie werden ignoriert: "
                    "%(keys)s. Sie können aus dem Paket entfernt werden."
                )
                % {"keys": ", ".join(doc_def.ignored_keys)}
            ),
        )
    )


def _report_key_conflicts(instance: models.Model, gewuenscht: str | None) -> list[str]:
    """E13 fuer den Berichtsschluessel (E3, Refs #1849, Konzept #1847 §2.1).

    **leer→gesetzt erlaubt, gesetzt→anders Fehler.** Dieselbe Regel wie am
    Modell-Guard, nur mit lesbarer Report-Meldung statt ``ValidationError``.

    Ein FEHLENDER (bzw. ``null``) Schluessel im Paket heisst „keine Angabe" und
    laesst den Bestand unangetastet — bewusst anders als bei ``system_type``,
    wo ein fehlender Schluessel gegen einen gesetzten Bestandswert ein Fehler
    ist. Der Grund ist der Zeitpunkt: ``system_type`` gibt es seit Schema v1,
    ``report_key`` kommt mit E3 dazu, und der Backfill vergibt ihn an
    **Bestandszeilen**. Waere das Weglassen ein Fehler, machte E3 jedes bereits
    veroeffentlichte Fremdpaket gegen eine aktualisierte Instanz unladbar —
    ohne dass das Paket etwas falsch macht. Ein Entfernen laesst sich damit
    nicht ausdruecken; das ist kein Verlust, weil es ohnehin verboten ist.

    ``getattr`` mit Default: die Funktion laeuft gegen beide Traeger.
    """
    bestand = getattr(instance, "report_key", None)
    if gewuenscht is None or not bestand or bestand == gewuenscht:
        return []
    return [_immutable_message(_("Berichtsschlüssel"), bestand, gewuenscht)]


def _warn_on_removed_system_types(doc_def: DocumentTypeDef, report: PackageReport, identifier: str) -> None:
    """Warnen, wenn ein entfallener ``system_type`` weggelassen wurde (E4, Refs #1850).

    Kein Fehler — das Alt-Paket bleibt ladbar (Werte-Ebenen-Toleranz, Konzept
    #1847 §E3.8 auf der Systemtyp-Achse). Aber auch kein stiller Wegfall: wer
    ``system_type: medical`` pflegt, soll im Report lesen, dass der Wert nicht
    angekommen ist und wo die Zuordnung heute steht. Dieselbe Linie wie
    :func:`_warn_on_ignored_keys` und
    :func:`_warn_on_normalized_report_keys`.
    """
    for alt in doc_def.removed_system_types:
        report.warnings.append(
            (
                identifier,
                str(
                    _(
                        "Der Systemtyp %(alt)r ist entfallen und wurde nicht übernommen — die "
                        "Berichtszuordnung trägt seither der Berichtsschlüssel (report_key)."
                    )
                    % {"alt": alt}
                ),
            )
        )


def _warn_on_normalized_report_keys(definition, report: PackageReport, identifier: str) -> None:
    """Warnen, wenn ein „ehemals gueltiger" Berichtswert uebersetzt wurde (Refs #1849).

    Kein Fehler — das Paket bleibt ladbar (Werte-Ebenen-Toleranz, Konzept #1847
    §E3.8). Aber auch kein Silent-Rewrite: wer ``report_key: note`` pflegt,
    soll im Report sehen, dass daraus der Sentinel geworden ist. Dieselbe Linie
    wie :func:`_warn_on_ignored_keys`.
    """
    for alt, neu in definition.normalized_report_keys:
        report.warnings.append(
            (
                identifier,
                str(
                    _(
                        "Der Berichtsschlüssel %(alt)r ist ein ehemals gültiger Wert und wurde auf "
                        "%(neu)r normalisiert. Im Paket direkt %(neu)r eintragen."
                    )
                    % {"alt": alt, "neu": neu}
                ),
            )
        )


def _check_disappearing_options(
    existing: FieldTemplate, desired: dict[str, Any], report: PackageReport, identifier: str
) -> bool:
    """Block removal of referenced options; warn only for unused removals."""
    from core.services.option_usage import option_slugs, validate_option_changes

    missing = sorted(option_slugs(existing.options_json) - option_slugs(desired["options_json"]))
    if not missing:
        return True
    try:
        validate_option_changes(
            existing, desired["options_json"], default_value=desired.get("default_value", existing.default_value)
        )
    except ValidationError as error:
        report.errors.append((identifier, _validation_message(error)))
        return False
    report.warnings.append(
        (
            identifier,
            str(
                _(
                    "Diese Options-Slugs fehlen im Paket und verschwinden aus der Feldvorlage: %(slugs)s. "
                    "Bereits erfasste Werte behalten den Slug — im Paket besser „is_active: false“ setzen "
                    "statt die Option zu entfernen."
                )
                % {"slugs": ", ".join(missing)}
            ),
        )
    )
    return True


def _warn_on_field_sensitivity_downgrade(
    existing: FieldTemplate, desired_sensitivity: str, report: PackageReport, identifier: str
) -> None:
    """Warnen, wenn das Paket die EFFEKTIVE Sensibilität einer Vorlage senkt (Refs #1727).

    Absenkung ist per E13 erlaubt, senkt aber rückwirkend die Lese-Schranke
    bereits erfasster Werte. Maßgeblich ist die **effektive** Sensibilität
    ``effective_sensitivity`` = max(Typ, Feld) — nicht der rohe Feldwert: Frei
    (``""``) heißt „erbt vom Typ", nicht Rang 0. Ein Wechsel ``elevated`` →
    ``""`` an einer Vorlage, die nur an ``elevated``-Typen hängt, senkt effektiv
    **nichts** (Final-Review G Refs #1058 warnte hier fälschlich). Deshalb:
    Warnung nur, wenn für MINDESTENS EINEN referenzierenden Dokumentationstyp die
    effektive Sensibilität sinkt. Ohne Referenz (Vorlage noch nirgends
    zugeordnet) bleibt der konservative Roh-Vergleich (``""`` ⇒ Rang 0).
    """
    # Funktionslokal (Schichtregel): der Loader haengt sonst modulweit am
    # Service-Layer, obwohl er nur die Sensibilitaets-Helfer braucht.
    from core.services.compliance.sensitivity import SENSITIVITY_RANK, effective_sensitivity

    old_field = existing.sensitivity
    new_field = desired_sensitivity
    # Referenzierende Typen (DB-Query im Loader ist ok — er laeuft mit DB-Zugriff
    # und Bypass-Kontext). Distinct auf die Typ-Sensibilitaeten reicht.
    type_sensitivities = list(
        DocumentType.objects.for_facility(existing.facility_id)
        .filter(fields__field_template=existing)
        .values_list("sensitivity", flat=True)
        .distinct()
    )
    if type_sensitivities:
        downgraded = any(
            effective_sensitivity(ts, new_field) < effective_sensitivity(ts, old_field) for ts in type_sensitivities
        )
    else:
        # Refs #1991 (bewusste Abweichung): hier bleibt der Default 0 stehen,
        # weil der Roh-Vergleich ohne Typ-Referenz genau die im Docstring
        # festgehaltene Regel „``""`` ⇒ Rang 0" braucht. Es ist zudem kein
        # Lese-Gate, sondern eine Warn-Heuristik fuer die Betreiber-Meldung;
        # die fail-closed ``sensitivity_rank`` wuerde ``""`` zum „unbekannten"
        # Hoechstrang machen und die Warnung ins Gegenteil verkehren.
        ranks: dict[str, int] = {str(level): rank for level, rank in SENSITIVITY_RANK.items()}
        downgraded = ranks.get(new_field, 0) < ranks.get(old_field, 0)
    if downgraded:
        _emit_sensitivity_downgrade_warning(report, identifier, old_field, new_field)


def _note_preserved_template_values(
    existing: FieldTemplate, template_def: FieldTemplateDef, report: PackageReport, identifier: str
) -> None:
    """Operator visibility for the tri-state keys (Refs #1934) — deliberately
    **not** a warning.

    A warning "key missing" would spam every run in which a package simply does
    not manage a bound or a default — the normal case for most number fields,
    not a defect. This function therefore records an entry in
    :attr:`PackageReport.preserved` **only** when an existing value is actually
    kept (key missing in the package AND the stored value is set) — no entry
    when there is nothing to keep (stored value already empty) or when the
    package carries the key (then it is an ordinary ``unchanged``/``updated``
    case, not "untouched because unmentioned").
    """
    preserved_bits = []
    if template_def.min_value is KEY_MISSING and existing.min_value is not None:
        preserved_bits.append(f"min_value={existing.min_value!r}")
    if template_def.max_value is KEY_MISSING and existing.max_value is not None:
        preserved_bits.append(f"max_value={existing.max_value!r}")
    if template_def.default_value is KEY_MISSING and existing.default_value:
        preserved_bits.append(f"default_value={existing.default_value!r}")
    if not preserved_bits:
        return
    report.preserved.append(
        (
            identifier,
            str(
                _("Unverändert, weil das Paket den Schlüssel nicht führt — Bestand bleibt: %(werte)s.")
                % {"werte": ", ".join(preserved_bits)}
            ),
        )
    )


def _number_default_bounds_conflict(existing: FieldTemplate | None, desired: dict[str, Any]) -> str | None:
    """Message when the effective number default would fall outside the effective bounds.

    "Effective" merges the package values with what stays untouched on an
    existing template, so a bound maintained in the configuration UI that
    excludes the package default (or a package bound that excludes a UI-kept
    default) is reported by name instead of surfacing as a bare model error.
    Anything that is not a plain integer default is left to ``full_clean``.
    """
    if desired["field_type"] != FieldTemplate.FieldType.NUMBER:
        return None
    default = desired.get("default_value", existing.default_value if existing else "")
    try:
        value = int(str(default).strip())
    except ValueError:
        return None
    minimum = desired.get("min_value", existing.min_value if existing else None)
    maximum = desired.get("max_value", existing.max_value if existing else None)
    if (minimum is None or value >= minimum) and (maximum is None or value <= maximum):
        return None
    return str(
        _(
            "Der Default-Wert %(value)s liegt außerhalb der Grenzen dieser Feldvorlage "
            "(min_value=%(minimum)s, max_value=%(maximum)s). Entweder die Grenzen in der "
            "Einrichtung anpassen oder den Default-Wert im Paket ändern."
        )
        % {"value": value, "minimum": minimum, "maximum": maximum}
    )


def _warn_on_doctype_sensitivity_downgrade(
    existing: DocumentType, desired_sensitivity: str, report: PackageReport, identifier: str
) -> None:
    """Warnen, wenn das Paket die effektive Sensibilität eines Typs senkt (Refs #1727).

    Die effektive Sensibilität des Typs SELBST ist sein eigener Rang (kein
    Feld-Override): sinkt er, fällt die Ereignis-Sichtbarkeitsschranke, und für
    jedes zugeordnete Feld, das vom Typ erbt (``sensitivity=""``) oder darunter
    liegt, sinkt zusätzlich die effektive Feld-Schranke max(Typ, Feld). Analog
    zum Feld-Pfad über ``effective_sensitivity`` formuliert; ``DocumentType.
    sensitivity`` ist nie ``""``, daher ist der Typ-Rang hier deckungsgleich mit
    dem bisherigen Roh-Vergleich.
    """
    from core.services.compliance.sensitivity import effective_sensitivity

    old_type = existing.sensitivity
    new_type = desired_sensitivity
    # Typ-Ebene (effektiv = eigener Rang) ODER mindestens ein zugeordnetes Feld,
    # dessen effektive Schranke sinkt. Das ``or`` kurzschliesst die Feld-Query,
    # sobald schon die Typ-Ebene sinkt (bzw. bei Anhebung/Gleichstand pruefen wir
    # die Felder — dort kann dann ohnehin nichts sinken).
    type_drops = effective_sensitivity(new_type) < effective_sensitivity(old_type)
    if type_drops or any(
        effective_sensitivity(new_type, fs) < effective_sensitivity(old_type, fs)
        for fs in existing.fields.values_list("field_template__sensitivity", flat=True)
    ):
        _emit_sensitivity_downgrade_warning(report, identifier, old_type, new_type)


def _emit_sensitivity_downgrade_warning(report: PackageReport, identifier: str, current: str, desired: str) -> None:
    """Gemeinsame Warn-Meldung für Feld-/Typ-Sensibilitäts-Absenkung."""
    report.warnings.append(
        (
            identifier,
            str(
                _(
                    "Zugriffsschranke gesenkt: Sensibilität geht von „%(current)s“ auf „%(desired)s“ "
                    "zurück. Bereits erfasste Werte werden damit für zusätzliche Rollen sichtbar."
                )
                % {"current": current or "normal", "desired": desired or "normal"}
            ),
        )
    )


def _condition_identifier(doc_type_slug: str, target: str, depends_on: str) -> str:
    return f"{doc_type_slug}/{target}<-{depends_on}"


def _planned_condition_key(condition_def: ConditionDef) -> tuple[str, str, str, str, int]:
    return (
        condition_def.target,
        condition_def.depends_on,
        condition_def.operator,
        _json_key(condition_def.value),
        condition_def.group_index,
    )


def _existing_condition_key(condition: FieldCondition) -> tuple[str, str, str, str, int]:
    return (
        condition.target_field.field_template.slug,
        condition.depends_on_field.field_template.slug,
        condition.operator,
        _json_key(condition.value),
        condition.group_index,
    )


def _json_key(value: Any) -> str:
    """Stabile, sortierbare Repräsentation eines JSON-Werts für den Mengenvergleich."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False)
