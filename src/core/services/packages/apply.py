"""Request boundary for facility-scoped configuration package imports and exports."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from typing import TYPE_CHECKING, Literal

from django.core.exceptions import PermissionDenied
from django.db import OperationalError, transaction
from django.utils.translation import gettext as _

from core.models import AuditLog, User
from core.packages.catalog import list_packages
from core.packages.loader import PackageLoadError, PackageReport, load_package
from core.services.audit import audit_event, log_audit_event
from core.services.dynamic_protection import ConfigurationRewriteTimeoutError, interactive_configuration_rewrite
from core.utils.deadlock import is_deadlock

if TYPE_CHECKING:
    from django.http import HttpRequest

    from core.models.organization import Facility
    from core.packages.schema import Package

logger = logging.getLogger(__name__)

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


def _request_audit_writer(request: HttpRequest, facility: Facility) -> Callable[..., object]:
    return lambda *, detail: log_audit_event(request, AuditLog.Action.CONFIG_IMPORT, target_obj=facility, detail=detail)


def audit_aborted_import(
    request: HttpRequest,
    *,
    on_existing: Literal["keep", "update", "copy"],
    apply_retention: bool,
    source_sha256: str,
    backup_sha256: str | None = None,
    catalog_name: str | None = None,
) -> None:
    """Record an import whose whole transaction was rolled back, as a rejected one (Refs #3359)."""
    facility, _user = _request_facility(request)
    with transaction.atomic():
        _write_import_audit(
            _request_audit_writer(request, facility),
            PackageReport(dry_run=False),
            checksum=_validated_checksum(source_sha256),
            backup=_validated_checksum(backup_sha256) if backup_sha256 is not None else None,
            catalog_name=catalog_name,
            on_existing=on_existing,
            apply_retention=apply_retention,
            rejected=True,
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
    """Apply to the request's facility and audit each authenticated write attempt.

    The entry belongs to the transaction of the caller. A caller that rolls
    it back because the database aborted the import records the attempt with
    :func:`audit_aborted_import` instead.
    """
    facility, user = _request_facility(request)
    return _apply_and_audit(
        facility,
        package,
        _request_audit_writer(request, facility),
        dry_run=dry_run,
        on_existing=on_existing,
        apply_retention=apply_retention,
        source_sha256=source_sha256,
        backup_sha256=backup_sha256,
        catalog_name=catalog_name,
        created_by=user,
        object_limit=MAX_REQUEST_PACKAGE_OBJECTS,
        rewrite_record_limit=MAX_REQUEST_REWRITE_RECORDS,
        interactive=True,
        inactive_prefill_slugs=inactive_prefill_slugs,
    )


def apply_package_from_command(
    facility: Facility,
    package: Package,
    *,
    dry_run: bool,
    apply_retention: bool,
    source_sha256: str,
    catalog_name: str | None = None,
) -> PackageReport:
    """Apply from ``load_package`` with the same write path and audit as the import page.

    The maintenance run keeps its bypass role and has no browser limits: no
    object limit, no rewrite limit and no request timeout. No person acts, so
    the ``CONFIG_IMPORT`` entry carries no user, like the other maintenance
    commands (``export_facility``, ``enforce_retention``), and names the
    command (``command: load_package``, the key ``setup_facility`` uses too).

    Only management commands may call this: it takes any facility and checks
    no permission (guard ``TestPackageCommandEntryGuard``).
    """
    return _apply_and_audit(
        facility,
        package,
        lambda *, detail: audit_event(
            AuditLog.Action.CONFIG_IMPORT,
            user=None,
            facility=facility,
            target_obj=facility,
            detail={**detail, "command": "load_package"},
        ),
        dry_run=dry_run,
        on_existing="update",
        apply_retention=apply_retention,
        source_sha256=source_sha256,
        catalog_name=catalog_name,
    )


@contextmanager
def _recorded_when_aborted(write_rejection: Callable[[], None]) -> Iterator[None]:
    """Record a run the database aborted at its own entry, when nothing of it is left (Refs #3359).

    An error of the import itself is recorded inside the transaction and raised
    behind it, so it does not come through here. The deadlock wins over a
    failure to write its entry, which is logged.
    """
    try:
        yield
    except OperationalError as exc:
        if is_deadlock(exc):
            try:
                with transaction.atomic():
                    write_rejection()
            except Exception:
                logger.exception("CONFIG_IMPORT entry for an aborted package import could not be written")
        raise


def _apply_and_audit(
    facility: Facility,
    package: Package,
    write_audit: Callable[..., object],
    *,
    dry_run: bool,
    on_existing: Literal["keep", "update", "copy"],
    apply_retention: bool,
    source_sha256: str,
    backup_sha256: str | None = None,
    catalog_name: str | None = None,
    created_by: User | None = None,
    object_limit: int | None = None,
    rewrite_record_limit: int | None = None,
    interactive: bool = False,
    inactive_prefill_slugs: frozenset[str] = frozenset(),
) -> PackageReport:
    """Shared core: one ``CONFIG_IMPORT`` per real run, none in a dry run (Refs #2835).

    Every real run that reaches this point leaves an entry: an applied one, a
    rejection by the loader or a limit, and also an unexpected error, written
    after the configuration writes were rolled back. If that entry cannot be
    written either (for instance a facility the RLS context does not allow, or
    a detail the strict audit policy refuses), the original error wins and the
    audit failure is logged. ``BaseException`` such as a keyboard interrupt is
    not caught: everything is rolled back and no entry is written. A run the
    database aborts at its own entry is recorded behind the rollback (Refs #3359).
    """
    checksum = _validated_checksum(source_sha256)
    backup = _validated_checksum(backup_sha256) if backup_sha256 is not None else None
    if catalog_name is not None and catalog_name not in list_packages():
        raise ValueError("Expected a shipped catalog package name")
    error: Exception | None = None
    unexpected = False

    def write_import_audit(report: PackageReport, *, rejected: bool) -> None:
        _write_import_audit(
            write_audit,
            report,
            checksum=checksum,
            backup=backup,
            catalog_name=catalog_name,
            on_existing=on_existing,
            apply_retention=apply_retention,
            rejected=rejected,
        )

    # The import page records an aborted run itself, behind its own transaction (``audit_aborted_import``).
    when_aborted = (
        nullcontext()
        if interactive or dry_run
        else _recorded_when_aborted(lambda: write_import_audit(PackageReport(dry_run=False), rejected=True))
    )
    with when_aborted, transaction.atomic():
        try:
            if object_limit is not None and _object_count(package) > object_limit:
                rejected = PackageReport(dry_run=dry_run)
                rejected.errors.append(
                    (
                        "package",
                        _("Im Browser sind höchstens %(limit)s Konfigurationsobjekte je Paket erlaubt.")
                        % {"limit": object_limit},
                    )
                )
                raise PackageLoadError(rejected)
            with interactive_configuration_rewrite() if interactive else nullcontext(), transaction.atomic():
                report = load_package(
                    facility,
                    package,
                    dry_run=dry_run,
                    on_existing="keep" if on_existing == "copy" else on_existing,
                    apply_retention=apply_retention,
                    created_by=created_by,
                    rewrite_record_limit=rewrite_record_limit,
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
        except Exception as exc:
            # The inner savepoint is rolled back; record the attempt, then re-raise it.
            report = PackageReport(dry_run=dry_run)
            error = exc
            unexpected = True
        if not dry_run:
            try:
                with transaction.atomic():
                    write_import_audit(report, rejected=error is not None)
            except Exception:
                if not unexpected:
                    raise
                # The original error wins; the failed audit write must not disappear either.
                logger.exception("CONFIG_IMPORT entry for a failed package import could not be written")
    if error is not None:
        raise error
    return report


def _write_import_audit(
    write_audit: Callable[..., object],
    report: PackageReport,
    *,
    checksum: str,
    backup: str | None,
    catalog_name: str | None,
    on_existing: str,
    apply_retention: bool,
    rejected: bool,
) -> None:
    write_audit(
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
            "operation": "rejected" if rejected else "applied",
        }
    )


def audit_package_export(request: HttpRequest, package: Package, *, sha256: str) -> None:
    """Record the checked output without names, fields or exported content."""
    facility, _user = _request_facility(request)
    log_audit_event(
        request,
        AuditLog.Action.CONFIG_EXPORT,
        target_obj=facility,
        detail={"sha256": _validated_checksum(sha256), "counts": {"objects": _object_count(package)}},
    )
