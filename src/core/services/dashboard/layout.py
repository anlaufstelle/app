"""Role defaults and personal dashboard layouts."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils.crypto import salted_hmac
from django.utils.translation import gettext_lazy as _

from core.models import PersonalDashboardLayout, User

ROLE_DEFAULTS = {
    User.Role.ASSISTANT: (
        "bans",
        "tally",
        "quick_templates",
        "feed",
        "critical_events",
        "my_reminders",
        "pinned_views",
        "recently_edited",
        "handover",
        "tasks",
        "metrics",
    ),
    User.Role.STAFF: (
        "bans",
        "metrics",
        "my_tasks",
        "tally",
        "critical_events",
        "my_reminders",
        "quick_templates",
        "pinned_views",
        "recently_edited",
        "feed",
        "handover",
        "tasks",
    ),
    User.Role.FACILITY_ADMIN: (
        "bans",
        "metrics",
        "tally",
        "critical_events",
        "my_reminders",
        "quick_templates",
        "pinned_views",
        "recently_edited",
        "feed",
        "handover",
        "tasks",
        "administration",
    ),
    User.Role.LEAD: ("deletion_requests", "retention", "statistics", "storage"),
    User.Role.SUPER_ADMIN: (
        "system_health",
        "system_jobs",
        "system_organization",
        "critical_events",
        "system_audit",
        "system_counts",
        "system_roles",
        "system_facilities",
    ),
}
OPTIONAL_WIDGETS = {
    User.Role.ASSISTANT: ("my_tasks",),
    User.Role.FACILITY_ADMIN: ("my_tasks",),
    User.Role.LEAD: ("quick_templates", "my_reminders", "pinned_views", "recently_edited", "critical_events"),
}
WIDGET_LABELS = {
    "bans": _("Hausverbote"),
    "metrics": _("Kennzahlen"),
    "my_tasks": _("Meine Aufgaben"),
    "my_reminders": _("Meine Wiedervorlagen"),
    "pinned_views": _("Angeheftete Ansichten"),
    "recently_edited": _("Zuletzt bearbeitet"),
    "critical_events": _("Kritische Ereignisse"),
    "tasks": _("Team-Aufgaben"),
    "tally": _("Strichliste"),
    "quick_templates": _("Schnellvorlagen Kontakte"),
    "feed": _("Feed"),
    "handover": _("Übergabe"),
    "administration": _("Verwaltung"),
    "deletion_requests": _("Löschanträge"),
    "retention": _("Löschvorschläge"),
    "statistics": _("Statistik"),
    "storage": _("Speicher"),
    "system_health": _("System-Status"),
    "system_jobs": _("Hintergrundjobs"),
    "system_organization": _("Organisation"),
    "system_audit": _("Audit-Aktivität (24 h)"),
    "system_counts": _("Kennzahlen"),
    "system_roles": _("Benutzer pro Rolle"),
    "system_facilities": _("Einrichtungen"),
}


WIDGET_MODULES = {
    "handover": "handover",
    "storage": "file_vault",
    "my_tasks": "workitems",
    "my_reminders": "workitems",
    "tasks": "workitems",
}


class DashboardLayoutConflictError(Exception):
    """The editor no longer reflects the current scope or stored layout."""


def widget_catalogue(user):
    return {
        key: WIDGET_LABELS[key]
        for key in (*ROLE_DEFAULTS[user.role], *OPTIONAL_WIDGETS.get(user.role, ()))
        if key not in WIDGET_MODULES or WIDGET_MODULES[key] in user.facility_features
    }


def _has_facility_scope(user, facility):
    return facility is not None and user.facility_id == facility.pk


def _preferences(user, facility):
    scope = None if user.is_super_admin else facility
    return PersonalDashboardLayout.objects.for_facility(scope).filter(owner_id=user.pk)


def _revision(user, facility, preference):
    scope = None if user.is_super_admin or facility is None else facility.pk
    revision = preference.revision if preference else 0
    identity = preference.pk if preference else None
    return salted_hmac(
        "dashboard-layout",
        f"{user.pk}:{scope}:{user.role}:{identity}:{revision}:{sorted(user.facility_features)}",
        algorithm="sha256",
    ).hexdigest()


def dashboard_layout_state(user, facility):
    preference = (
        _preferences(user, facility).first() if user.is_super_admin or _has_facility_scope(user, facility) else None
    )
    allowed = widget_catalogue(user)
    source = (
        preference.widgets
        if preference is not None and isinstance(preference.widgets, list)
        else ROLE_DEFAULTS[user.role]
    )
    visible = tuple(dict.fromkeys(key for key in source if isinstance(key, str) and key in allowed))
    if not visible and source:
        # A selection saved under another role may keep no widget of the
        # current one; the role default applies instead of an empty page. A
        # deliberately empty selection stays empty.
        visible = tuple(key for key in ROLE_DEFAULTS[user.role] if key in allowed)
    return visible, _revision(user, facility, preference)


def dashboard_widgets(user, facility):
    visible, _ = dashboard_layout_state(user, facility)
    return visible


def save_dashboard_layout(user, facility, widgets, *, revision, reset=False):
    if not user.is_super_admin and not _has_facility_scope(user, facility):
        raise PermissionDenied
    allowed = widget_catalogue(user)
    if (
        not isinstance(widgets, (list, tuple))
        or any(not isinstance(key, str) or key not in allowed for key in widgets)
        or len(widgets) != len(set(widgets))
    ):
        raise ValidationError(_("Ungültige Auswahl für die Startseite."))

    preferences = _preferences(user, facility)
    try:
        with transaction.atomic():
            current = preferences.select_for_update().first()
            if revision != _revision(user, facility, current):
                raise DashboardLayoutConflictError
            if reset:
                if current is not None:
                    current.delete()
            elif current is None:
                preferences.create(
                    owner=user,
                    facility=None if user.is_super_admin else facility,
                    widgets=widgets,
                )
            else:
                stored = current.widgets if isinstance(current.widgets, list) else []
                hidden = [key for key in WIDGET_MODULES if key not in allowed and key in stored]
                current.widgets = [*widgets, *hidden]
                current.revision += 1
                current.save(update_fields=["widgets", "revision"])
    except IntegrityError as exc:
        raise DashboardLayoutConflictError from exc
