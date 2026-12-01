"""Store the card layout separately from reporting availability."""

from hashlib import sha256

from django.utils.translation import gettext as _

from core.models import AuditLog, ReportDisplaySetting
from core.reporting.presentation import (
    Presentation,
    bar_chart_fields,
    effective_columns,
    selectable_columns,
    stored_columns_value,
    stored_report_display,
)
from core.reporting.registry import get_available_backends, get_backends
from core.services.audit import log_audit_event
from core.services.dynamic_protection import configuration_write


class StaleReportDisplayError(ValueError):
    pass


def report_display_layout(facility, slugs):
    """Return {slug: visible} in configured order, then unconfigured slugs."""
    configured = dict(
        ReportDisplaySetting.objects.for_facility(facility)
        .filter(report_slug__in=slugs)
        .exclude(sort_order__isnull=True, is_visible=True)
        .order_by("sort_order", "report_slug")
        .values_list("report_slug", "is_visible")
    )
    for slug in sorted(slugs):
        configured.setdefault(slug, True)
    return configured


def report_display_revision(facility, layout):
    return sha256(repr((facility.pk, tuple(layout.items()))).encode()).hexdigest()


def ordered_report_cards(facility, *, available_backends=None):
    if available_backends is None:
        available_backends = get_available_backends(facility)
    backends = {backend.slug: backend for backend in available_backends}
    return [backends[slug] for slug, visible in report_display_layout(facility, backends).items() if visible]


def save_report_display(request, order, visible, revision):
    facility = request.current_facility
    slugs = {backend.slug for backend in get_backends()}
    visible_slugs = set(visible)
    if len(order) != len(slugs) or set(order) != slugs or len(visible) != len(visible_slugs) or visible_slugs - slugs:
        raise ValueError(_("Die übergebenen Berichte stimmen nicht mit der Berichtsliste überein."))

    with configuration_write(facility.pk):
        before = report_display_layout(facility, slugs)
        if revision != report_display_revision(facility, before):
            raise StaleReportDisplayError(
                _("Die Berichtskarten wurden inzwischen geändert. Prüfen Sie den aktuellen Stand.")
            )

        changed_visibility = [slug for slug in order if before[slug] != (slug in visible_slugs)]
        reordered = list(before) != order
        if not reordered and not changed_visibility:
            return

        settings = [
            ReportDisplaySetting(
                facility=facility, report_slug=slug, is_visible=slug in visible_slugs, sort_order=index
            )
            for index, slug in enumerate(order)
        ]
        ReportDisplaySetting.objects.bulk_create(
            settings,
            update_conflicts=True,
            unique_fields=["facility", "report_slug"],
            update_fields=["is_visible", "sort_order"],
        )
        if reordered:
            log_audit_event(
                request,
                AuditLog.Action.CONFIG_UPDATE,
                target_type="ReportDisplaySetting",
                detail={"operation": "report_card_order", "changed_fields": ["sort_order"]},
            )
        for setting in settings:
            if setting.report_slug in changed_visibility:
                detail = {"backend": setting.report_slug, "changed_fields": ["is_visible"]}
                if setting.is_visible:
                    detail["report_card_reshown"] = setting.report_slug
                log_audit_event(request, AuditLog.Action.CONFIG_UPDATE, target_obj=setting, detail=detail)


def report_columns_revision(facility, backend, columns, presentation):
    return sha256(repr((facility.pk, backend.slug, tuple(columns), str(presentation))).encode()).hexdigest()


def save_report_columns(request, backend, order, visible, revision, *, presentation=None, reset=False):
    facility = request.current_facility
    default_order = [spec.key for spec in selectable_columns(backend)]
    allowed = set(default_order)
    if not allowed:
        raise ValueError(_("Die Spalten dieses Berichts sind fest vorgegeben."))
    if reset:
        columns, stored = [], []
    else:
        selected = set(visible)
        if set(order) != allowed or len(order) != len(allowed) or selected - allowed or len(visible) != len(selected):
            raise ValueError(_("Die übergebenen Spalten stimmen nicht mit dem Bericht überein."))
        if not selected:
            raise ValueError(_("Wählen Sie mindestens eine Berichtsspalte aus."))
        if backend.value_columns and not selected & backend.value_columns:
            raise ValueError(_("Wählen Sie mindestens eine Spalte mit Zahlen aus."))
        columns = [key for key in order if key in selected]
        if columns == default_order:
            columns = []
        stored = stored_columns_value(order, selected) if columns else []

    with configuration_write(facility.pk):
        prior_columns, prior_presentation = stored_report_display(facility, backend)
        if revision != report_columns_revision(facility, backend, prior_columns, prior_presentation):
            raise StaleReportDisplayError(
                _("Die Berichtsdarstellung wurde inzwischen geändert. Prüfen Sie den aktuellen Stand.")
            )

        allowed_presentations = {Presentation.TABLE}
        if bar_chart_fields(backend, effective_columns(backend, columns)):
            allowed_presentations.add(Presentation.BAR)
        if reset:
            presentation = Presentation.TABLE
        elif presentation is None:
            presentation = prior_presentation if prior_presentation in allowed_presentations else Presentation.TABLE
        elif presentation not in allowed_presentations:
            raise ValueError(_("Diese Darstellung ist mit den gewählten Berichtsspalten nicht verfügbar."))

        changed_fields = [
            field
            for field, before, after in (
                ("columns", prior_columns, columns),
                ("presentation", prior_presentation, presentation),
            )
            if before != after
        ]
        if not changed_fields:
            return
        setting, _created = ReportDisplaySetting.objects.update_or_create(
            facility=facility, report_slug=backend.slug, defaults={"columns": stored, "presentation": presentation}
        )
        log_audit_event(
            request,
            AuditLog.Action.CONFIG_UPDATE,
            target_obj=setting,
            detail={"backend": backend.slug, "changed_fields": changed_fields},
        )
