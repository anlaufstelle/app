"""Facility-scoped data for the work widgets shared by the dashboards."""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from core.models import DocumentType, TimeFilter
from core.services.dashboard.focus_box import dashboard_my_reminders
from core.services.dashboard.layout import QUICK_TEMPLATE_WIDGETS
from core.services.dashboard.quick_templates import list_templates_for_user, template_url
from core.services.dashboard.recently_edited import dashboard_recently_edited
from core.services.day_window import dashboard_day_window
from core.services.events.feed import events_for_feed_read
from core.services.saved_list_filters import dashboard_pinned_views


def _critical_events(facility, user):
    now = timezone.now()
    return (
        events_for_feed_read(facility, user)
        .filter(
            document_type__system_type__in=DocumentType.SystemType.values,
            occurred_at__range=(now - timedelta(hours=24), now),
        )
        .select_related("document_type", "client")
        .order_by("-occurred_at", "-pk")[:5]
    )


def _quick_template_panels(widgets, facility, user):
    panels = {}
    links_by_type = {}
    for widget in widgets:
        config = QUICK_TEMPLATE_WIDGETS.get(widget)
        if config is None:
            continue
        entity_type, label, fallback_route, fallback_label = config
        links_by_type[entity_type] = []
        panels[widget] = {
            "id": f"dashboard-{widget.replace('_', '-')}",
            "label": label,
            "links": links_by_type[entity_type],
            "fallback_url": reverse(fallback_route),
            "fallback_label": fallback_label,
        }
    if panels:
        # One query for all shown blocks; a single block filters by its area.
        entity_type = next(iter(links_by_type)) if len(links_by_type) == 1 else None
        for template in list_templates_for_user(user, facility, entity_type=entity_type):
            links = links_by_type.get(template.document_type.entity_type)
            if links is not None:
                links.append(
                    {"title": template.name, "type_name": template.document_type.name, "url": template_url(template)}
                )
    return panels


def dashboard_widget_context(widgets, request, *, time_filters=None):
    facility, user = request.current_facility, request.user
    if facility is None or user.facility_id != facility.pk:
        return {}

    context = {"quick_template_panels": _quick_template_panels(widgets, facility, user)}
    if "my_reminders" in widgets:
        context["my_reminders"] = dashboard_my_reminders(facility, user)
    if "pinned_views" in widgets:
        context["pinned_views"] = dashboard_pinned_views(facility, user)
    if "recently_edited" in widgets:
        context["recently_edited"] = dashboard_recently_edited(facility, user)
    if "critical_events" in widgets:
        context["critical_events"] = _critical_events(facility, user)
    if "day_window" in widgets:
        if time_filters is None:
            time_filters = TimeFilter.objects.for_facility(facility).filter(is_active=True).order_by("sort_order", "pk")
        context["day_window"] = dashboard_day_window(request.GET, time_filters)
    return context
