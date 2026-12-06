"""Facility module definitions and their effective availability."""

from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _


@dataclass(frozen=True)
class FacilityModule:
    field: str
    label: str | Promise
    help_text: str | Promise
    parent: str | None = None
    default: bool = True


FILE_VAULT_DISABLED_VALUE = _("Datei (Modul ausgeschaltet)")
FILE_VAULT_DISABLED = _("Das Modul „Dateien“ ist ausgeschaltet.")


MODULES = {
    "clients": FacilityModule(
        "feature_clients",
        _("Personen"),
        _("Personenakten bearbeiten und Kontakte Personen zuordnen. Neue Kontakte bleiben ohne das Modul anonym."),
    ),
    "cases": FacilityModule("feature_cases", _("Fälle"), _("Fallakten anzeigen und bearbeiten."), parent="clients"),
    "episodes": FacilityModule(
        "feature_episodes", _("Episoden"), _("Phasen der Fallarbeit dokumentieren."), parent="cases"
    ),
    "goals": FacilityModule(
        "feature_goals",
        _("Wirkungsziele"),
        _("Wirkungsziele und Meilensteine in Fallakten bearbeiten."),
        parent="cases",
    ),
    # No route of its own: the module adds fields to the case file and form (Refs #2807).
    "time_budget": FacilityModule(
        "feature_time_budget",
        _("Zeitbudget"),
        _("Geplante Zeit am Fall festhalten und mit der Dauer der Kontakte vergleichen."),
        parent="cases",
        default=False,
    ),
    "workitems": FacilityModule(
        "feature_workitems", _("Aufgaben"), _("Aufgaben und Wiedervorlagen anzeigen und bearbeiten.")
    ),
    "file_vault": FacilityModule(
        "feature_file_vault", _("Dateien"), _("Dateien hochladen, anzeigen und herunterladen.")
    ),
    "handover": FacilityModule("feature_handover", _("Übergabe"), _("Schichtübersicht und Übergabenotizen anzeigen.")),
}


DOCUMENT_TYPE_MODULES = {"client": "clients", "case": "cases", "episode": "episodes", "workitem": "workitems"}
# Personal list settings (columns, saved filters) follow the module of their list.
LIST_KIND_MODULES = {
    "clients": "clients",
    "clients_trash": "clients",
    "cases": "cases",
    "cases_trash": "cases",
    "workitems": "workitems",
    "attachments": "file_vault",
}


def module_ancestors(key: str) -> tuple[str, ...]:
    ancestors = []
    while parent := MODULES[key].parent:
        ancestors.append(parent)
        key = parent
    return tuple(ancestors)


def active_modules(settings) -> frozenset[str]:
    configured = {key for key, module in MODULES.items() if getattr(settings, module.field, module.default)}
    return frozenset(key for key in configured if configured.issuperset(module_ancestors(key)))


def facility_features(facility) -> frozenset[str]:
    if facility is None:
        return frozenset()
    return active_modules(getattr(facility, "settings", None))


def module_enabled(facility, key: str) -> bool:
    return key in facility_features(facility)


def ensure_module_enabled(facility_id, key: str) -> frozenset[str]:
    """Fail closed in a service: read the facility's switches fresh, not from a cached relation.

    Returns the active modules of that one read, so the caller needs no second one.
    """
    from core.models import Settings

    active = active_modules(Settings.objects.filter(facility_id=facility_id).first())
    if key not in active:
        raise ValidationError(_("Das Modul „%(module)s“ ist ausgeschaltet.") % {"module": MODULES[key].label})
    return active
