"""Sudo-gated package import with a signed draft and verified preview."""

from __future__ import annotations

import hashlib
import logging
import secrets
import time

import yaml
from django.contrib import messages
from django.core import signing
from django.db import OperationalError, transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import content_disposition_header
from django.utils.translation import gettext as _
from django.views import View

from core.constants import RATELIMIT_MUTATION
from core.forms.packages import PackageImportSelectionForm, PackageUploadForm
from core.models import DocumentType, FieldTemplate
from core.packages.catalog import UnknownPackageError, list_packages, parse_catalog_package
from core.packages.loader import PackageLoadError
from core.packages.schema import PackageValidationError, parse_package
from core.packages.yaml_io import MAX_PACKAGE_BYTES, safe_load_unique
from core.services.dynamic_protection import (
    ConfigurationRewriteTimeoutError,
    interactive_configuration_rewrite,
    lock_dynamic_protection,
)
from core.services.packages.apply import audit_aborted_import, audit_package_export
from core.services.packages.import_preview import (
    current_backup,
    import_report,
    package_source,
    plan_import,
    preview_fingerprint,
    preview_report,
    snapshot_preview,
)
from core.services.security import RequireSudoModeMixin
from core.utils.deadlock import is_deadlock
from core.utils.ratelimit import ratelimit
from core.views.mixins import FacilityAdminRequiredMixin

logger = logging.getLogger(__name__)

_DRAFT_KEY = "configuration_package_import"
_DRAFT_SALT = "core.config.package_import"
_DRAFT_AGE = 30 * 60


def _start_draft(request, **source):
    draft = {
        **source,
        "nonce": secrets.token_urlsafe(24),
        "user": str(request.user.pk),
        "facility": str(request.current_facility.pk),
        "expires_at": time.time() + _DRAFT_AGE,
    }
    request.session[_DRAFT_KEY] = draft
    return draft


def _token_payload(request, draft):
    return {
        "nonce": draft["nonce"],
        "user": str(request.user.pk),
        "facility": str(request.current_facility.pk),
        "fingerprint": draft.get("fingerprint"),
    }


def _token(request, draft):
    return signing.dumps(_token_payload(request, draft), salt=_DRAFT_SALT)


def _draft(request, token=None):
    draft = request.session.get(_DRAFT_KEY)
    if not draft:
        return None
    if draft["expires_at"] <= time.time():
        request.session.pop(_DRAFT_KEY, None)
        return None
    if draft.get("user") != str(request.user.pk) or draft.get("facility") != str(request.current_facility.pk):
        return None
    if token is not None:
        try:
            payload = signing.loads(token, salt=_DRAFT_SALT, max_age=_DRAFT_AGE)
        except signing.BadSignature:
            return None
        if payload != _token_payload(request, draft):
            return None
    return draft


def aborted_message():
    """What the import and the copy of a type say after PostgreSQL aborted them (``40P01``)."""
    return _(
        "Es wurde nichts übernommen: Gleichzeitig wurde etwas anderes in der Einrichtung geändert. "
        "Bitte versuchen Sie es erneut."
    )


class PackageImportView(FacilityAdminRequiredMixin, RequireSudoModeMixin, View):
    def get(self, request):
        draft = _draft(request)
        if draft is None:
            return self._upload_page(request, PackageUploadForm())
        if "fingerprint" in draft:
            return self._preview(request, draft)
        return self._selection(request, draft)

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request):
        action = request.POST.get("action", "upload")
        if action == "upload":
            return self._upload(request)
        draft = _draft(request, request.POST.get("draft", ""))
        if draft is None:
            form = PackageUploadForm({})
            form.add_error(None, _("Die Importvorschau ist abgelaufen oder ungültig. Laden Sie das Paket erneut hoch."))
            return self._upload_page(request, form, status=400)
        if action == "select":
            return self._selection(request, draft)
        if action == "preview":
            form = self._selection_form(request, draft, request.POST)
            if not form.is_valid():
                return self._selection(request, draft, form=form)
            draft = {
                key: value
                for key, value in draft.items()
                if key in {"source", "source_sha256", "catalog_name", "expires_at", "nonce", "user", "facility"}
            }
            draft["selection"] = form.cleaned_data
            request.session[_DRAFT_KEY] = draft
            return self._preview(request, draft)
        if action == "backup" and "backup" in draft:
            return self._download_backup(request, draft)
        if action == "confirm" and "fingerprint" in draft:
            return self._confirm(request, draft)
        if action == "cancel":
            request.session.pop(_DRAFT_KEY, None)
            return redirect("core:config_package_catalog" if "catalog_name" in draft else "core:config_package_import")
        return HttpResponse(status=400)

    def _upload_page(self, request, form, *, status=200):
        return render(request, "core/config/packages/import_upload.html", {"form": form}, status=status)

    def _upload(self, request):
        form = PackageUploadForm(request.POST, request.FILES)
        if not form.is_valid():
            return self._upload_page(request, form)
        raw = form.cleaned_data["file"].read(MAX_PACKAGE_BYTES + 1)
        try:
            parse_package(safe_load_unique(raw))
        except (PackageValidationError, yaml.YAMLError) as exc:
            form.add_error("file", _("Paket-YAML ist ungültig. %(reason)s") % {"reason": str(exc)})
            return self._upload_page(request, form)
        draft = _start_draft(request, source=raw.decode("utf-8"), source_sha256=hashlib.sha256(raw).hexdigest())
        return self._selection(request, draft)

    def _selection_form(self, request, draft, data=None, *, package=None):
        if package is None:
            package = parse_package(self._source(draft)[0])
        existing = {}
        if "catalog_name" in draft:
            facility = request.current_facility
            existing = {
                "existing_types": set(DocumentType.objects.for_facility(facility).values_list("slug", flat=True)),
                "existing_fields": set(FieldTemplate.objects.for_facility(facility).values_list("slug", flat=True)),
            }
        return PackageImportSelectionForm(data, package=package, initial=draft.get("selection"), **existing)

    def _selection(self, request, draft, *, form=None):
        package = parse_package(self._source(draft)[0])
        if form is None:
            form = self._selection_form(request, draft, package=package)
        return render(
            request,
            "core/config/packages/import_selection.html",
            {
                "form": form,
                "draft_token": _token(request, draft),
                "has_time_filters": bool(package.time_filters),
                "has_quick_templates": bool(package.quick_templates),
                "catalog_label": _(package.package.name) if "catalog_name" in draft and package.package else "",
            },
        )

    def _source(self, draft):
        try:
            return package_source(draft)
        except UnknownPackageError as exc:
            raise Http404 from exc

    def _preview_page(self, request, draft, report, *, has_backup, error=None):
        return render(
            request,
            "core/config/packages/import_preview.html",
            {
                "report": report,
                "sections": report.sections() if report is not None else (),
                "draft_token": _token(request, draft),
                "has_backup": has_backup,
                "copy_mode": draft["selection"]["on_existing"] == "copy",
                "preview_error": error,
                "can_confirm": has_backup
                and report is not None
                and not report.errors
                and not report.rewrite_limit_exceeded,
            },
        )

    def _preview(self, request, draft):
        try:
            with interactive_configuration_rewrite(), transaction.atomic():
                lock_dynamic_protection(request.current_facility.pk, exclusive=True)
                raw, checksum = self._source(draft)
                package, draft = plan_import(request, draft, raw, checksum)
                report = preview_report(request, draft, package)
                backup = current_backup(request.current_facility)
                updated = snapshot_preview(draft, report, backup)
        except (PackageValidationError, ConfigurationRewriteTimeoutError, yaml.YAMLError) as exc:
            return self._preview_page(request, draft, None, has_backup=False, error=str(exc))
        except OperationalError as exc:
            if not is_deadlock(exc):
                raise
            return self._preview_page(request, draft, None, has_backup=False, error=aborted_message())
        if draft.get("fingerprint") and updated["fingerprint"] != draft["fingerprint"]:
            messages.warning(request, _("Die Konfiguration hat sich geändert. Prüfen Sie die aktualisierte Vorschau."))
        elif draft.get("fingerprint") == updated["fingerprint"]:
            updated = draft
        request.session[_DRAFT_KEY] = updated
        return self._preview_page(request, updated, report, has_backup=True)

    def _confirm(self, request, draft):
        report = None
        try:
            with interactive_configuration_rewrite(), transaction.atomic():
                lock_dynamic_protection(request.current_facility.pk, exclusive=True)
                raw, checksum = self._source(draft)
                package, draft = plan_import(request, draft, raw, checksum)
                report = preview_report(request, draft, package)
                backup = current_backup(request.current_facility)
                if preview_fingerprint(report, backup, draft) != draft["fingerprint"]:
                    updated = snapshot_preview(draft, report, backup)
                    request.session[_DRAFT_KEY] = updated
                    messages.warning(
                        request, _("Die Konfiguration hat sich geändert. Prüfen Sie die aktualisierte Vorschau.")
                    )
                    return self._preview_page(request, updated, report, has_backup=True)
                if report.errors or report.rewrite_limit_exceeded:
                    return self._preview_page(request, draft, report, has_backup=True)
                try:
                    result = import_report(request, draft, package, dry_run=False)
                except PackageLoadError as exc:
                    return self._preview_page(request, draft, exc.report, has_backup=True)
                except Exception as exc:
                    if is_deadlock(exc):
                        raise
                    # Returning inside the block commits the rejected CONFIG_IMPORT the
                    # service wrote after rolling back the configuration (Refs #2835).
                    logger.exception("Configuration package import failed unexpectedly")
                    return self._preview_page(
                        request,
                        draft,
                        report,
                        has_backup=True,
                        error=_("Die Übernahme ist fehlgeschlagen. Es wurde nichts geändert."),
                    )
        except (PackageValidationError, ConfigurationRewriteTimeoutError, yaml.YAMLError) as exc:
            return self._preview_page(request, draft, report, has_backup=False, error=str(exc))
        except OperationalError as exc:
            if not is_deadlock(exc):
                raise
            # A writer with another lock order, such as the deletion of an account,
            # closed a cycle. Everything of this attempt is rolled back, also an
            # entry the service wrote. The page shows the preview again; the
            # import is not repeated on its own (Refs #3359).
            self._audit_aborted(request, draft)
            messages.error(request, aborted_message())
            return redirect("core:config_package_import")
        request.session.pop(_DRAFT_KEY, None)
        types = DocumentType.objects.for_facility(request.current_facility).filter(
            slug__in=result.document_types.created + result.document_types.updated
        )
        return render(
            request,
            "core/config/packages/import_result.html",
            {"report": result, "sections": result.sections(), "document_types": types},
        )

    def _audit_aborted(self, request, draft):
        audit_aborted_import(
            request,
            on_existing=draft["selection"]["on_existing"],
            apply_retention=draft["selection"]["apply_retention"],
            source_sha256=draft["source_sha256"],
            backup_sha256=draft["backup_sha256"],
            catalog_name=draft.get("catalog_name"),
        )

    def _download_backup(self, request, draft):
        # The backup is a full configuration export, so it is audited like one.
        audit_package_export(request, parse_package(safe_load_unique(draft["backup"])), sha256=draft["backup_sha256"])
        name = f"konfiguration-vor-import-{timezone.localdate().isoformat()}.yaml"
        return HttpResponse(
            draft["backup"].encode("utf-8"),
            content_type="application/x-yaml; charset=utf-8",
            headers={"Content-Disposition": content_disposition_header(True, name), "Cache-Control": "no-store"},
        )


class PackageCatalogView(FacilityAdminRequiredMixin, RequireSudoModeMixin, View):
    def get(self, request, name=None):
        available = list_packages()
        if name is not None:
            if name not in available:
                raise Http404
            available = [name]
        packages = [(slug, parse_catalog_package(slug)) for slug in available]
        return render(request, "core/config/packages/catalog.html", {"packages": packages})

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, name=None):
        if name not in list_packages():
            raise Http404
        _start_draft(request, catalog_name=name)
        return redirect("core:config_package_import")
