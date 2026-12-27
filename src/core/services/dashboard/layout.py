"""Role defaults and personal dashboard layouts."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils.crypto import salted_hmac
from django.utils.translation import gettext_lazy as _

from core.models import DocumentType, PersonalDashboardLayout, User
from core.modules import DOCUMENT_TYPE_MODULES
from core.services.dashboard.quick_templates import can_use_templates

# Widget key -> (template area, heading, fallback route, fallback label). One
# start-page block is offered per template area; stored layouts carry these keys.
QUICK_TEMPLATE_WIDGETS = {
    "quick_templates": (
        DocumentType.EntityType.EVENT,
        _("Schnellvorlagen Kontakte"),
        "core:event_create",
        _("Kontakt dokumentieren"),
    ),
    "quick_templates_clients": (
        DocumentType.EntityType.CLIENT,
        _("Schnellvorlagen Personen"),
        "core:client_create",
        _("Person anlegen"),
    ),
    "quick_templates_cases": (
        DocumentType.EntityType.CASE,
        _("Schnellvorlagen Fälle"),
        "core:case_create",
        _("Fall anlegen"),
    ),
    "quick_templates_episodes": (
        DocumentType.EntityType.EPISODE,
        _("Schnellvorlagen Episoden"),
        "core:case_list",
        _("Zum Fallbereich"),
    ),
    "quick_templates_tasks": (
        DocumentType.EntityType.WORKITEM,
        _("Schnellvorlagen Aufgaben"),
        "core:workitem_create",
        _("Aufgabe erstellen"),
    ),
    "quick_templates_articles": (
        DocumentType.EntityType.KNOWLEDGE,
        _("Schnellvorlagen Artikel"),
        "core:knowledge_create",
        _("Artikel anlegen"),
    ),
}

# The operational roles start with the figures, the tally and the feed. Their ban
# widget is optional: the red figure in "metrics" opens the same details.
ROLE_DEFAULTS = {
    User.Role.ASSISTANT: (
        "metrics",
        "tally",
        "feed",
        "quick_templates",
        "critical_events",
        "my_reminders",
        "pinned_views",
        "recently_edited",
        "handover",
        "tasks",
    ),
    User.Role.STAFF: (
        "metrics",
        "tally",
        "feed",
        "my_tasks",
        "critical_events",
        "my_reminders",
        "quick_templates",
        "pinned_views",
        "recently_edited",
        "handover",
        "tasks",
    ),
    User.Role.FACILITY_ADMIN: (
        "metrics",
        "tally",
        "feed",
        "critical_events",
        "my_reminders",
        "quick_templates",
        "pinned_views",
        "recently_edited",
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
    User.Role.ASSISTANT: ("bans", "my_tasks", "day_window"),
    User.Role.STAFF: ("bans", "day_window"),
    User.Role.FACILITY_ADMIN: ("bans", "my_tasks", "day_window"),
    User.Role.LEAD: (
        "quick_templates",
        "my_reminders",
        "pinned_views",
        "recently_edited",
        "critical_events",
        "day_window",
    ),
}
WIDGET_LABELS = {
    "bans": _("Hausverbote"),
    "metrics": _("Kennzahlen"),
    "my_tasks": _("Meine Aufgaben"),
    "my_reminders": _("Meine Wiedervorlagen"),
    "pinned_views": _("Angeheftete Ansichten"),
    "recently_edited": _("Zuletzt bearbeitet"),
    "critical_events": _("Kritische Ereignisse"),
    "day_window": _("Tag und Schicht"),
    "tasks": _("Team-Aufgaben"),
    "tally": _("Strichliste"),
    **{key: label for key, (_entity, label, _route, _fallback) in QUICK_TEMPLATE_WIDGETS.items()},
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
    "bans": "clients",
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
    } | {
        key: label
        for key, (entity_type, label, _route, _fallback) in QUICK_TEMPLATE_WIDGETS.items()
        if can_use_templates(user, entity_type)
        and (entity_type not in DOCUMENT_TYPE_MODULES or DOCUMENT_TYPE_MODULES[entity_type] in user.facility_features)
    }


def _role_widget_keys(user):
    """Every widget the role may hold, whether or not its module is switched on."""
    return {
        *ROLE_DEFAULTS[user.role],
        *OPTIONAL_WIDGETS.get(user.role, ()),
        *(key for key, (entity_type, *_rest) in QUICK_TEMPLATE_WIDGETS.items() if can_use_templates(user, entity_type)),
    }


def _keep_hidden_widgets(stored, widgets, allowed):
    """Put widgets the editor could not show back at their stored position."""
    hidden_widget_keys = WIDGET_MODULES.keys() | QUICK_TEMPLATE_WIDGETS.keys()
    kept = list(widgets)
    for index, key in enumerate(stored):
        if isinstance(key, str) and key in hidden_widget_keys and key not in allowed and key not in kept:
            kept.insert(index, key)
    return kept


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
    role_keys = _role_widget_keys(user)
    if not visible and any(not isinstance(key, str) or key not in role_keys for key in source):
        # A selection saved under another role may keep no widget of the
        # current one; the role default applies instead of an empty page. Any
        # widget foreign to this role marks such a selection. A deliberately
        # empty selection stays empty, even if it still holds hidden widgets of
        # this role's switched-off modules.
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
                # The first save starts from the role default, so its hidden widgets keep their place too.
                preferences.create(
                    owner=user,
                    facility=None if user.is_super_admin else facility,
                    widgets=_keep_hidden_widgets(ROLE_DEFAULTS[user.role], widgets, allowed),
                )
            else:
                stored = current.widgets if isinstance(current.widgets, list) else []
                current.widgets = _keep_hidden_widgets(stored, widgets, allowed)
                current.revision += 1
                current.save(update_fields=["widgets", "revision"])
    except IntegrityError as exc:
        raise DashboardLayoutConflictError from exc
