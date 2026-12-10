"""Select and compare configuration package content before importing it."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict

from django.core.serializers.json import DjangoJSONEncoder

from core.packages.catalog import read_catalog_package
from core.packages.loader import PackageLoadError
from core.packages.schema import parse_package
from core.packages.yaml_io import safe_load_unique
from core.services.packages.apply import apply_package
from core.services.packages.copy import prepare_package_copy
from core.services.packages.export import export_package, package_to_yaml


def _select_package_data(raw, selection):
    """Keep explicitly selected objects and the field templates required by their types."""
    result = dict(raw)
    if selection["scope"] == "selected":
        kinds = set(selection["document_types"])
        fields = set(selection["field_templates"])
        result["document_types"] = [kind for kind in raw.get("document_types", []) if kind["slug"] in kinds]
        fields.update(ref["template_slug"] for kind in result["document_types"] for ref in kind.get("field_refs", []))
        result["field_templates"] = [field for field in raw.get("field_templates", []) if field["slug"] in fields]
    else:
        kinds = {kind["slug"] for kind in raw.get("document_types", [])}

    if not selection["include_time_filters"]:
        result.pop("time_filters", None)
    if selection["include_quick_templates"] and "quick_templates" in raw:
        result["quick_templates"] = [
            # Omitting the keys keeps stored values; an empty mapping would clear them.
            quick
            if selection["include_prefilled"]
            else {key: value for key, value in quick.items() if key not in ("prefilled_data", "core_values")}
            for quick in raw["quick_templates"]
            if quick["document_type"] in kinds
        ]
    else:
        result.pop("quick_templates", None)
    return result


def package_source(draft):
    if "catalog_name" in draft:
        raw = read_catalog_package(draft["catalog_name"])
        return safe_load_unique(raw), hashlib.sha256(raw).hexdigest()
    return safe_load_unique(draft["source"]), draft["source_sha256"]


def import_report(request, draft, package, *, dry_run):
    return apply_package(
        request,
        package,
        dry_run=dry_run,
        on_existing=draft["selection"]["on_existing"],
        apply_retention=draft["selection"]["apply_retention"],
        source_sha256=draft["source_sha256"],
        backup_sha256=draft.get("backup_sha256") if not dry_run else None,
        catalog_name=draft.get("catalog_name"),
        inactive_prefill_slugs=frozenset(draft.get("inactive_prefill_slugs", ())),
    )


def preview_report(request, draft, package):
    try:
        return import_report(request, draft, package, dry_run=True)
    except PackageLoadError as exc:
        return exc.report


def plan_import(request, draft, raw, checksum):
    draft = {**draft, "source_sha256": checksum}
    selected = _select_package_data(raw, draft["selection"])
    package = parse_package(selected)
    if draft["selection"]["on_existing"] == "copy":
        # The keep preview reports differences even when an update would fail immutable-field validation.
        comparison = {**draft, "selection": {**draft["selection"], "on_existing": "keep"}}
        differences = preview_report(request, comparison, package)
        package, types, fields = prepare_package_copy(request.current_facility, selected, differences)
        draft.update(
            copy_sources={"types": sorted(types), "fields": sorted(fields)},
            inactive_prefill_slugs=sorted(slug for slug, _ in fields.values()),
        )
    return package, draft


def _fingerprint(value):
    stable = json.dumps(value, cls=DjangoJSONEncoder, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(stable.encode("utf-8")).hexdigest()


def preview_fingerprint(report, backup, draft):
    checksum = draft["source_sha256"]
    if "copy_sources" in draft:
        return _fingerprint(
            {
                "source_sha256": checksum,
                "copies": draft["copy_sources"],
                "counts": {
                    name: [len(section.created), len(section.updated), len(section.kept), len(section.unchanged)]
                    for name, section in report.sections()
                },
                "errors": len(report.errors),
                "warnings": len(report.warnings),
                "holdbacks": len(report.held_back),
            }
        )
    content = {**backup, "package": {key: value for key, value in backup["package"].items() if key != "exported_at"}}
    return _fingerprint({"report": asdict(report), "configuration": content, "source_sha256": checksum})


def current_backup(facility):
    return export_package(facility, same_facility_backup=True)


def snapshot_preview(draft, report, backup):
    content = package_to_yaml(backup)
    return {
        **draft,
        "fingerprint": preview_fingerprint(report, backup, draft),
        "backup": content,
        "backup_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
    }
