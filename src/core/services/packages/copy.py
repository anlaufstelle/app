"""Copy document configuration through the same package transactions as import."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from core.models import AuditLog, DocumentType, FieldTemplate
from core.models.slug import _RESERVED_SLUGS, generate_unique_slug
from core.packages.loader import PackageLoadError, load_package
from core.packages.schema import PackageValidationError, parse_package
from core.services.audit import log_audit_event
from core.services.config.copy_name import unique_copy_name
from core.services.dynamic_protection import lock_dynamic_protection
from core.services.packages.export import export_package


def rename_package(
    data: dict[str, Any],
    type_copies: dict[str, tuple[str, str]],
    field_copies: dict[str, tuple[str, str]],
    *,
    deactivate_fields: bool,
) -> dict[str, Any]:
    package = deepcopy(data)
    field_slugs = {old: new for old, (new, _) in field_copies.items()}
    type_slugs = {old: new for old, (new, _) in type_copies.items()}
    for field in package.get("field_templates", []):
        if field["slug"] in field_copies:
            field["slug"], field["name"] = field_copies[field["slug"]]
            if deactivate_fields:
                field["is_active"] = False
    for kind in package.get("document_types", []):
        if kind["slug"] in type_copies:
            kind["slug"], kind["name"] = type_copies[kind["slug"]]
            kind["is_active"] = False
        for ref in kind.get("field_refs", []):
            ref["template_slug"] = field_slugs.get(ref["template_slug"], ref["template_slug"])
        for condition in kind.get("conditions", []):
            condition["target"] = field_slugs.get(condition["target"], condition["target"])
            condition["depends_on"] = field_slugs.get(condition["depends_on"], condition["depends_on"])
    for quick in package.get("quick_templates", []):
        quick["document_type"] = type_slugs.get(quick["document_type"], quick["document_type"])
        if "prefilled_data" in quick:
            values = quick["prefilled_data"]
            quick["prefilled_data"] = {field_slugs.get(key, key): value for key, value in values.items()}
    return package


def rename_document_type(
    data: dict[str, Any],
    *,
    slug: str,
    name: str,
    field_copies: dict[str, tuple[str, str]],
    include_fields: bool,
    include_conditions: bool,
) -> dict[str, Any]:
    """Retarget a single exported type and its references without mutating the input."""
    package = rename_package(
        data, {data["document_types"][0]["slug"]: (slug, name)}, field_copies, deactivate_fields=False
    )
    kind = package["document_types"][0]
    if not include_fields:
        kind.update(groups=[], field_refs=[], conditions=[])
        package["field_templates"] = []
        for quick in package["quick_templates"]:
            quick["prefilled_data"] = {}
    elif not include_conditions:
        kind["conditions"] = []
    return package


def _copy_names(queryset, entries, copied):
    reserved_names = {entry["name"] for entry in entries}
    reserved_slugs = _RESERVED_SLUGS.union(entry["slug"] for entry in entries)
    result = {}
    for entry in entries:
        old_slug = entry["slug"]
        if old_slug not in copied:
            continue
        name = unique_copy_name(queryset, entry["name"], reserved_names=reserved_names)
        slug = generate_unique_slug(old_slug, queryset, reserved=reserved_slugs)
        result[old_slug] = (slug, name)
        reserved_names.add(name)
        reserved_slugs = reserved_slugs.union((slug,))
    return result


def prepare_package_copy(facility, data, report):
    """Allocate copies for changed definitions and existing types that reference them."""
    fields = _copy_names(
        FieldTemplate.objects.for_facility(facility), data.get("field_templates", []), set(report.field_templates.kept)
    )
    existing = set(report.document_types.unchanged + report.document_types.kept)
    kinds = data.get("document_types", [])
    needs_copy = set(report.document_types.kept)
    needs_copy.update(
        kind["slug"]
        for kind in kinds
        if kind["slug"] in existing and any(ref["template_slug"] in fields for ref in kind.get("field_refs", []))
    )
    types = _copy_names(DocumentType.objects.for_facility(facility), kinds, needs_copy)
    prepared = rename_package({**data, "schema_version": 2}, types, fields, deactivate_fields=True)
    return parse_package(prepared), types, fields


@transaction.atomic
def copy_document_type(
    request,
    source,
    *,
    name=None,
    include_fields=True,
    include_conditions=True,
    include_quick_templates=False,
    clone_fields=False,
):
    facility, user = request.current_facility, request.user
    if facility is None or not user.is_facility_admin or user.facility_id != facility.pk:
        raise PermissionDenied
    if not include_fields and (include_conditions or clone_fields):
        raise ValidationError(_("Bedingungen und eigene Feldvorlagen benötigen Feldzuordnungen."))
    lock_dynamic_protection(facility.pk, exclusive=True)
    kinds = DocumentType.objects.for_facility(facility)
    source = kinds.exclude(entity_type=DocumentType.EntityType.KNOWLEDGE).filter(pk=source.pk).first()
    if source is None:
        raise ValidationError(_("Der Dokumentationstyp ist nicht mehr verfügbar."))
    name = name or unique_copy_name(kinds, source.name)
    if kinds.filter(name=name).exists():
        raise ValidationError(_("Dieser Name ist bereits vergeben."))
    slug = generate_unique_slug(name, kinds, reserved=_RESERVED_SLUGS)
    source_package = export_package(
        facility,
        document_types=[source.slug],
        include_time_filters=False,
        include_quick_templates=include_quick_templates,
    )
    field_copies = {}
    if clone_fields:
        templates = FieldTemplate.objects.for_facility(facility)
        reserved_names: set[str] = set()
        reserved_slugs = set(_RESERVED_SLUGS)
        for field in source_package["field_templates"]:
            source_slug = field["slug"]
            if source_slug in _RESERVED_SLUGS:
                raise ValidationError(
                    _("Der Slug „%(slug)s“ kollidiert mit einem festen Formularfeld.") % {"slug": source_slug}
                )
            field_name = unique_copy_name(templates, field["name"], reserved_names=reserved_names)
            field_slug = generate_unique_slug(field_name, templates, reserved=frozenset(reserved_slugs))
            field_copies[source_slug] = field_slug, field_name
            reserved_names.add(field_name)
            reserved_slugs.add(field_slug)

    data = rename_document_type(
        source_package,
        slug=slug,
        name=name,
        field_copies=field_copies,
        include_fields=include_fields,
        include_conditions=include_conditions,
    )
    try:
        package = parse_package(data)
    except PackageValidationError as exc:
        raise ValidationError(str(exc)) from exc
    report = load_package(facility, package, on_existing="keep", apply_retention=True, created_by=user)
    expected_fields = {new_slug for new_slug, _ in field_copies.values()}
    if (
        report.document_types.created != [slug]
        or set(report.field_templates.created) != expected_fields
        or any(section.updated for _, section in report.sections())
    ):
        report.errors.append((slug, _("Die Kopie würde bestehende Konfiguration ändern.")))
        raise PackageLoadError(report)
    copied = kinds.get(slug=slug)
    log_audit_event(
        request,
        AuditLog.Action.CONFIG_CREATE,
        target_obj=copied,
        detail={"operation": "copy", "counts": {name: len(section.created) for name, section in report.sections()}},
    )
    return copied
