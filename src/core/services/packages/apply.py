"""Request boundary for facility-scoped configuration package imports and exports."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils.translation import gettext as _

from core.models import AuditLog, User
from core.packages.catalog import list_packages
from core.packages.loader import PackageLoadError, PackageReport, load_package
from core.services.audit import log_audit_event
from core.services.dynamic_protection import ConfigurationRewriteTimeoutError, interactive_configuration_rewrite

if TYPE_CHECKING:
    from django.http import HttpRequest

    from core.models.organization import Facility
    from core.packages.schema import Package

MAX_REQUEST_PACKAGE_OBJECTS = 500
MAX_REQUEST_REWRITE_RECORDS = 1_000


def _request_facility(request: HttpRequest) -> tuple[Facility, User]:
    facility = getattr(request, "current_facility", None)
    user = request.user
    if facility is None or not isinstance(user, User) or not user.is_facility_admin or user.facility_id != facility.pk:
        raise PermissionDenied
    return facility, user


def _validated_checksum(value: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[a-f0-9]{64}", value) is None:
        raise ValueError("Expected a lowercase SHA-256 checksum")
    return value


def _object_count(package: Package) -> int:
    return (
        len(package.field_templates)
        + len(package.document_types)
        + len(package.time_filters)
        + len(package.quick_templates)
        + sum(len(template.options) for template in package.field_templates)
        + sum(
            len(definition.groups) + len(definition.field_refs) + len(definition.conditions or ())
            for definition in package.document_types
        )
    )


def apply_package(
    request: HttpRequest,
    package: Package,
    *,
    dry_run: bool,
    on_existing: Literal["keep", "update", "copy"],
    apply_retention: bool,
    source_sha256: str,
    backup_sha256: str | None = None,
    catalog_name: str | None = None,
    inactive_prefill_slugs: frozenset[str] = frozenset(),
) -> PackageReport:
    """Apply to the request's facility and audit each authenticated write attempt."""
    facility, user = _request_facility(request)
    checksum = _validated_checksum(source_sha256)
    backup = _validated_checksum(backup_sha256) if backup_sha256 is not None else None
    if catalog_name is not None and catalog_name not in list_packages():
        raise ValueError("Expected a shipped catalog package name")
    error = None
    with transaction.atomic():
        try:
            if _object_count(package) > MAX_REQUEST_PACKAGE_OBJECTS:
                rejected = PackageReport(dry_run=dry_run)
                rejected.errors.append(
                    (
                        "package",
                        _("Im Browser sind höchstens %(limit)s Konfigurationsobjekte je Paket erlaubt.")
                        % {"limit": MAX_REQUEST_PACKAGE_OBJECTS},
                    )
                )
                raise PackageLoadError(rejected)
            with interactive_configuration_rewrite(), transaction.atomic():
                report = load_package(
                    facility,
                    package,
                    dry_run=dry_run,
                    on_existing="keep" if on_existing == "copy" else on_existing,
                    apply_retention=apply_retention,
                    created_by=user,
                    rewrite_record_limit=MAX_REQUEST_REWRITE_RECORDS,
                    inactive_prefill_slugs=inactive_prefill_slugs if on_existing == "copy" else frozenset(),
                )
                if on_existing == "copy" and any(section.updated for _, section in report.sections()):
                    report.errors.append(("package", _("Die Kopie würde bestehende Konfiguration ändern.")))
                    raise PackageLoadError(report)
        except PackageLoadError as exc:
            error = exc
            report = exc.report
        except ConfigurationRewriteTimeoutError as exc:
            report = PackageReport(dry_run=dry_run, errors=[("dynamic-records", exc.messages[0])])
            error = PackageLoadError(report)
        if not dry_run:
            log_audit_event(
                request,
                AuditLog.Action.CONFIG_IMPORT,
                target_obj=facility,
                detail={
                    "sha256": checksum,
                    **({"backup_sha256": backup} if backup is not None else {}),
                    **({"source": "catalog", "package_name": catalog_name} if catalog_name is not None else {}),
                    "counts": {
                        name: {
                            "created": len(section.created),
                            "updated": len(section.updated),
                            "unchanged": len(section.unchanged),
                            "kept": len(section.kept),
                        }
                        for name, section in report.sections()
                    },
                    "on_existing": on_existing,
                    "apply_retention": apply_retention,
                    "operation": "rejected" if error is not None else "applied",
                },
            )
    if error is not None:
        raise error
    return report


def audit_package_export(request: HttpRequest, package: Package, *, sha256: str) -> None:
    """Record the checked output without names, fields or exported content."""
    facility, _user = _request_facility(request)
    log_audit_event(
        request,
        AuditLog.Action.CONFIG_EXPORT,
        target_obj=facility,
        detail={"sha256": _validated_checksum(sha256), "counts": {"objects": _object_count(package)}},
    )
