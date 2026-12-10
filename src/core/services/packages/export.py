"""Deterministic schema v2 export of a facility's importable configuration."""

from __future__ import annotations

import json
import re
import warnings
from collections import Counter
from collections.abc import Collection
from typing import TYPE_CHECKING, Any

import yaml
from django.utils import timezone
from django.utils.translation import gettext as _

from core.models import (
    DocumentType,
    DocumentTypeField,
    FieldCondition,
    FieldGroup,
    FieldTemplate,
    QuickTemplate,
    TimeFilter,
)
from core.packages.schema import PackageValidationError, parse_package
from core.packages.yaml_io import safe_load_unique
from core.services.config.block_order import iter_blocks_in_order
from core.services.dashboard.quick_templates import (
    filter_prefilled_data,
    template_core_fields,
    template_form_defaults,
)
from core.services.knowledge_schema import FIELD_TYPES, without_knowledge_core_templates
from core.services.system.health import app_versions

if TYPE_CHECKING:
    from datetime import time

    from django.db import models

    from core.models.organization import Facility


EXPORT_FIELDS: dict[type[models.Model], tuple[str, ...]] = {
    DocumentType: (
        "slug",
        "name",
        "entity_type",
        "system_type",
        "sensitivity",
        "description",
        "is_active",
        "min_contact_stage",
        "retention_days",
        "report_key",
        "sort_order",
        "color",
        "icon",
        "tally_enabled",
        "default_billable",
    ),
    FieldTemplate: (
        "slug",
        "name",
        "field_type",
        "sensitivity",
        "is_active",
        "report_key",
        "min_value",
        "max_value",
        "default_value",
        "is_required",
        "is_encrypted",
        "show_in_read_views",
        "show_as_badge",
        "is_searchable",
        "is_filterable",
        "stopwatch_enabled",
        "help_text",
    ),
    DocumentTypeField: ("sort_order",),
    FieldGroup: ("slug", "name", "sort_order", "is_collapsible", "start_collapsed"),
    FieldCondition: ("operator", "value", "group_index"),
    QuickTemplate: ("name", "sort_order", "is_active"),
    TimeFilter: ("label", "is_active", "sort_order"),
}


class PackageExportWarning(UserWarning):
    """A legacy configuration value needed normalization for the package."""


def _values(record: models.Model) -> dict[str, Any]:
    return {key: getattr(record, key) for key in EXPORT_FIELDS[type(record)]}


def _positions(orders: list[int], identifier: str) -> list[int]:
    if len(set(orders)) == len(orders):
        return orders
    warnings.warn(
        f"{identifier}: Doppelte Sortierpositionen wurden für den Export neu nummeriert.",
        PackageExportWarning,
        stacklevel=2,
    )
    return list(range(len(orders)))


def _serialize_type(kind: DocumentType) -> tuple[dict[str, Any], set[str]]:
    blocks = iter_blocks_in_order(kind)
    positions = _positions(
        [block["group" if block["kind"] == "group" else "field"].sort_order for block in blocks], kind.slug
    )
    groups: list[dict[str, Any]] = []
    refs: list[dict[str, Any]] = []
    for block, position in zip(blocks, positions, strict=True):
        if block["kind"] == "group":
            group = block["group"]
            groups.append({**_values(group), "sort_order": position})
            fields = block["fields"]
            inner = _positions([item.sort_order for item in fields], f"{kind.slug}/{group.slug}")
            refs.extend(
                {
                    **_values(item),
                    "template_slug": item.field_template.slug,
                    "group_slug": group.slug,
                    "sort_order": order,
                }
                for item, order in zip(fields, inner, strict=True)
            )
        else:
            item = block["field"]
            refs.append({**_values(item), "template_slug": item.field_template.slug, "sort_order": position})

    conditions = (
        FieldCondition.objects.filter(
            target_field__document_type=kind, target_field__document_type__facility_id=kind.facility_id
        )
        .select_related("target_field__field_template", "depends_on_field__field_template")
        .order_by(
            "target_field__field_template__slug",
            "group_index",
            "depends_on_field__field_template__slug",
            "operator",
            "pk",
        )
    )
    condition_rows = [
        {
            **_values(condition),
            "target": condition.target_field.field_template.slug,
            "depends_on": condition.depends_on_field.field_template.slug,
        }
        for condition in conditions
    ]
    condition_rows.sort(
        key=lambda row: (
            row["target"],
            row["group_index"],
            row["depends_on"],
            row["operator"],
            json.dumps(row["value"], sort_keys=True),
        )
    )
    data = {**_values(kind), "groups": groups, "field_refs": refs, "conditions": condition_rows}
    return data, {ref["template_slug"] for ref in refs}


def _template_data(template: FieldTemplate) -> dict[str, Any]:
    return {
        **_values(template),
        "options": [{**option, "is_active": option.get("is_active", True)} for option in template.options_json or []],
    }


def _clock_string(value: time, identifier: str) -> str:
    if value.second or value.microsecond:
        raise PackageValidationError([(identifier, _("Das Paketformat unterstützt Uhrzeiten mit Minutengenauigkeit."))])
    return value.strftime("%H:%M")


def _reject_duplicate_quick_templates(presets: Collection[QuickTemplate]) -> None:
    """Name stored duplicates readably; the package identifies quick templates by type and name."""
    counts = Counter((preset.document_type, preset.name) for preset in presets)
    duplicates = [identity for identity, count in counts.items() if count > 1]
    if duplicates:
        raise PackageValidationError(
            [
                (
                    "",
                    _(
                        "Die Schnellvorlage „%(name)s“ ist am Dokumentationstyp „%(type)s“ mehrfach vorhanden. "
                        "Benennen Sie sie unter Verwaltung → Schnellvorlagen um, damit jeder Name je Typ nur "
                        "einmal vorkommt."
                    )
                    % {"name": name, "type": kind.name},
                )
                for kind, name in duplicates
            ]
        )


def _prefill_entries(preset: QuickTemplate) -> dict[str, Any]:
    entries: dict[str, Any] = {
        "prefilled_data": filter_prefilled_data(preset.document_type, preset.prefilled_data),
    }
    # Types with fixed creation fields always carry the entry, so that applying a backup clears values
    # an import added; other types keep their entries unchanged.
    if template_core_fields(preset.document_type):
        entries["core_values"] = template_form_defaults(preset)
    return entries


def export_package(
    facility: Facility,
    *,
    document_types: Collection[str] | None = None,
    field_templates: Collection[str] | None = None,
    include_time_filters: bool = True,
    include_prefilled: bool = True,
    include_quick_templates: bool = True,
    same_facility_backup: bool = False,
) -> dict[str, Any]:
    """Export complete or selected configuration without changing the facility."""
    kinds = DocumentType.objects.for_facility(facility).exclude(entity_type=DocumentType.EntityType.KNOWLEDGE)
    templates = without_knowledge_core_templates(FieldTemplate.objects.for_facility(facility))
    selected_templates = set(field_templates or ())
    partial = document_types is not None or field_templates is not None
    if partial:
        kinds = kinds.filter(slug__in=document_types or ())

    kind_rows, kind_ids = [], []
    for kind in kinds.order_by("sort_order", "slug"):
        data, dependencies = _serialize_type(kind)
        kind_rows.append(data)
        kind_ids.append(kind.pk)
        selected_templates.update(dependencies)
    if partial:
        templates = templates.filter(slug__in=selected_templates)
        missing_types = sorted(set(document_types or ()) - {item["slug"] for item in kind_rows})
        missing_templates = sorted(selected_templates - set(templates.values_list("slug", flat=True)))
        if missing_types or missing_templates:
            raise PackageValidationError(
                [
                    (
                        "document_types",
                        _("Dokumentationstyp %(slug)s ist für den Paketexport nicht verfügbar.") % {"slug": repr(slug)},
                    )
                    for slug in missing_types
                ]
                + [
                    (
                        "field_templates",
                        _("Feldvorlage %(slug)s ist für den Paketexport nicht verfügbar.") % {"slug": repr(slug)},
                    )
                    for slug in missing_templates
                ]
            )

    if not same_facility_backup:
        reserved = templates.filter(slug__in=FIELD_TYPES).order_by("slug").values_list("slug", flat=True)
        errors = [
            (
                "field_templates",
                _(
                    "Die Feldvorlage %(slug)s nutzt eine reservierte Kennung und kann nicht in eine andere "
                    "Einrichtung übernommen werden. Wählen Sie diese Vorlage und die darauf verweisenden "
                    "Dokumentationstypen beim Export ab."
                )
                % {"slug": repr(slug)},
            )
            for slug in reserved
        ]
        if errors:
            raise PackageValidationError(errors)

    shifts = (
        TimeFilter.objects.for_facility(facility).order_by("sort_order", "label", "pk") if include_time_filters else ()
    )
    presets = (
        (
            QuickTemplate.objects.for_facility(facility)
            .filter(document_type_id__in=kind_ids)
            .select_related("document_type")
            .order_by("sort_order", "document_type__slug", "name", "pk")
        )
        if include_quick_templates
        else ()
    )
    _reject_duplicate_quick_templates(presets)
    return {
        "schema_version": 2,
        "package": {
            "name": "Einrichtungskonfiguration",
            "origin": "facility",
            "app_version": app_versions()["app_version"],
            "exported_at": timezone.now().isoformat(),
        },
        "field_templates": [_template_data(template) for template in templates.order_by("slug")],
        "document_types": kind_rows,
        "time_filters": [
            {
                **_values(shift),
                "start_time": _clock_string(shift.start_time, f"{shift.label}.start_time"),
                "end_time": _clock_string(shift.end_time, f"{shift.label}.end_time"),
            }
            for shift in shifts
        ],
        "quick_templates": [
            {
                **_values(preset),
                "document_type": preset.document_type.slug,
                # Without prefills the keys are left out: an empty mapping would clear them on import.
                **(_prefill_entries(preset) if include_prefilled else {}),
            }
            for preset in presets
        ],
    }


class _PackageDumper(yaml.SafeDumper):
    pass


def _represent_string(dumper, value):
    style = '"' if re.fullmatch(r"[0-9]{2}:[0-9]{2}", value) else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_PackageDumper.add_representer(str, _represent_string)


def package_to_yaml(package: dict[str, Any]) -> str:
    """Return YAML only after checking it with the production reader and parser."""
    rendered = yaml.dump(package, Dumper=_PackageDumper, allow_unicode=True, sort_keys=False)
    parse_package(safe_load_unique(rendered))
    return rendered
