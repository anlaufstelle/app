"""Formular fuer einrichtungsweite Einstellungen im Verwaltungs-Hub (#1885)."""

from __future__ import annotations

from typing import cast

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from core.forms.dynamic import document_type_label
from core.forms.form_state import FormStateForm
from core.forms.mixins import TailwindFormMixin
from core.models import DocumentType, LegalHold, Settings
from core.models.settings import DEFAULT_DOCUMENT_TYPE_FIELDS, K_ANONYMITY_MIN, LEGAL_HOLD_SETTINGS
from core.modules import MODULES, module_ancestors
from core.reporting.external_report import effective_k_threshold, k_threshold_warning
from core.services.system.settings import validate_clients_disable

_MODULE_GROUP_TITLE = _("Module")

_FIELD_GROUPS = (
    (
        _("Allgemein und Komfort"),
        ("facility_full_name", "search_trigram_threshold"),
    ),
    (_MODULE_GROUP_TITLE, tuple(module.field for module in MODULES.values())),
    (_("Dokumentationstypen"), tuple(DEFAULT_DOCUMENT_TYPE_FIELDS.values())),
    (
        _("Sicherheit"),
        ("session_timeout_minutes", "session_absolute_hours", "mfa_enforced_facility_wide"),
    ),
    (
        _("Datenschutz und Fristen"),
        (
            "retention_anonymous_days",
            "retention_identified_days",
            "retention_qualified_days",
            "retention_activities_days",
            # Refs #2042: direkt hinter der Aktivitaeten-Frist — beide regeln
            # die Aufbewahrung von Betriebsspuren neben der Fallakte.
            "retention_handover_notes_days",
            "retention_personal_notes_days",
            "client_trash_days",
            "knowledge_deletion_requires_approval",
            "knowledge_trash_days",
            "auditlog_retention_months",
            "deletion_request_retention_days",
            # ADR-050 D3/D8 (Refs #2065): direkt hinter der Audit-Frist — beide
            # beantworten dieselbe Frage („wie lange bleibt Rechenschaft
            # lesbar") und teilen sich den Vorgabewert 24.
            "eventhistory_detail_months",
            "eventhistory_chronicle_months",
            "retention_auto_approve_after_defer",
            "retention_max_defer_count",
            "retention_rejected_retry_days",
            "retention_open_case_inactive_days",
            "retention_urgency_red_days",
            "retention_urgency_yellow_days",
            "retention_use_k_anonymization",
            "k_anonymity_threshold",
        ),
    ),
    # Refs #2136 (N-2): eigene Gruppe statt Anhaengen an "Sicherheit". Die
    # Sicherheits-Gruppe regelt, wie lange eine Sitzung lebt und wer sich wie
    # anmeldet; diese beiden Felder regeln, was jemand SIEHT, der neben der
    # Fachkraft steht. Verschiedene Fragen, verschiedene Zielgruppen (Frauenhaus/
    # Awareness) — und die Wahl der Fluchtseite ist eine Entscheidung, die eine
    # Einrichtung bewusst treffen soll, nicht eine, die zwischen zwei
    # Sitzungs-Timeouts untergeht.
    (
        _("Mitschauen-Schutz"),
        ("shoulder_surfing_protection_enabled", "quick_exit_url", "privacy_screen_on_blur"),
    ),
    (_("Legal Holds"), tuple(LEGAL_HOLD_SETTINGS.values())),
    (_("Dateien"), ("allowed_file_types", "max_file_size_mb", "max_storage_mb")),
)


# Corrected wording on the form instead of the model, so no help_text migration is needed.
AUTO_APPROVE_AFTER_DEFER_HELP = _(
    "Wenn ausdrücklich aktiviert (standardmäßig aus), werden Löschvorschläge nach Erreichen der maximalen "
    "Zurückstellungszahl und Ablauf der Wiedervorlage ohne zweite Person freigegeben. "
    "Es zählen nur Zurückstellungen durch Personen mit dem Recht „Löschbestätigung“, "
    "wenn kein Aufschub desselben Vorschlags mehr läuft."
)
SHOULDER_SURFING_PROTECTION_HELP = _(
    "Gilt für alle Konten der Einrichtung. Ausgeschaltet entfallen Knopf „Verlassen“, Tastenkürzel und "
    "Sichtschutz auf Seiten, deren Stand die eigene Sitzung bestätigt hat; Zieladresse und "
    "Sichtschutz-Einstellung bleiben gespeichert. Nach jeder Änderung auf dem Gerät zeigen offene Seiten "
    "den Knopf, bis die eigene Sitzung den Stand bestätigt; offline bis zum Neuladen."
)
HANDOVER_RETENTION_HELP = _("Übergabenotizen werden auch bei ausgeschaltetem Modul nach dieser Frist gelöscht.")


# Retention periods of the settings the audit log period is compared with:
# field name -> (days per unit, whether 0 means "kept without limit").
_DAYS_PER_MONTH = 30
_RETENTION_PERIODS = {
    "retention_anonymous_days": (1, False),
    "retention_identified_days": (1, False),
    "retention_qualified_days": (1, False),
    "retention_activities_days": (1, False),
    "retention_handover_notes_days": (1, False),
    "retention_personal_notes_days": (1, False),
    "client_trash_days": (1, False),
    "knowledge_trash_days": (1, False),
    "deletion_request_retention_days": (1, False),
    "eventhistory_detail_months": (_DAYS_PER_MONTH, True),
    "eventhistory_chronicle_months": (_DAYS_PER_MONTH, True),
}


PROTECTION_SWITCH = "shoulder_surfing_protection_enabled"


class AlwaysSubmittedCheckbox(forms.CheckboxInput):
    """Checkbox that also posts ``false`` when unchecked (Refs #3098)."""

    def render(self, name, value, attrs=None, renderer=None):
        checkbox = super().render(name, value, attrs, renderer)
        return format_html('<input type="hidden" name="{}" value="false">{}', name, checkbox)


class ProtectionSwitchForm(forms.ModelForm):
    """Keep the stored switch when a form does not carry it at all.

    A settings page opened before the field existed has no checkbox for it. Read as
    "unchecked", saving it would turn the protection off for every account.
    """

    def clean(self):
        cleaned = super().clean() or {}
        if PROTECTION_SWITCH in self.fields and self.add_prefix(PROTECTION_SWITCH) not in self.data:
            # The instance still holds the stored value here, and the model default
            # when settings are being added.
            cleaned[PROTECTION_SWITCH] = getattr(self.instance, PROTECTION_SWITCH)
        return cleaned


class SettingsAdminForm(FormStateForm, ProtectionSwitchForm):
    """The same rule for the settings page of the Django admin, which refuses an outdated page too (Refs #3359)."""

    form_state_salt = "core.admin.settings.form_state"
    form_state_conflict = _(
        "Die Einstellungen wurden geändert, seit Sie diese Seite geöffnet haben, oder der Formularstand ist "
        "ungültig. Es wurde nichts gespeichert. Öffnen Sie die Einstellungen erneut und tragen Sie Ihre Änderung "
        "noch einmal ein."
    )

    def form_state_errors(self):
        """Name the settings that differ from the stored ones: the own entries and what was changed meanwhile."""
        labels = ", ".join(str(self.fields[name].label) for name in self.changed_data)
        differing = [_("Abweichend vom gespeicherten Stand: %(fields)s.") % {"fields": labels}] if labels else []
        return [*super().form_state_errors(), *differing]

    class Meta:
        model = Settings
        fields = "__all__"
        widgets = {PROTECTION_SWITCH: AlwaysSubmittedCheckbox}


class FacilitySettingsForm(TailwindFormMixin, ProtectionSwitchForm):
    """Alle fachlich editierbaren ``Settings``-Felder, ohne Facility-Scope."""

    FIELD_GROUPS = _FIELD_GROUPS
    MODULE_GROUP_TITLE = _MODULE_GROUP_TITLE
    module_child_fields = frozenset(module.field for module in MODULES.values() if module.parent)

    class Meta:
        model = Settings
        fields = tuple(field for _title, fields in _FIELD_GROUPS for field in fields)
        widgets = {PROTECTION_SWITCH: AlwaysSubmittedCheckbox}
        help_texts = {
            "retention_auto_approve_after_defer": AUTO_APPROVE_AFTER_DEFER_HELP,
            "retention_handover_notes_days": HANDOVER_RETENTION_HELP,
            "shoulder_surfing_protection_enabled": SHOULDER_SURFING_PROTECTION_HELP,
        }

    def __init__(self, *args, facility, **kwargs):
        super().__init__(*args, **kwargs)
        self.facility = facility
        for key, module in MODULES.items():
            field = self.fields[module.field]
            field.label = str(module.label)
            field.help_text = str(module.help_text)
            if module.parent:
                # The switch is disabled while its parent module is off; the description names the reason.
                requirement = _("Nur verfügbar, wenn das Modul „%(parent)s“ eingeschaltet ist.") % {
                    "parent": MODULES[module.parent].label
                }
                field.help_text = f"{field.help_text} {requirement}"
            field.widget.attrs["data-module-parents"] = " ".join(
                MODULES[parent].field for parent in module_ancestors(key)
            )
        self.fields["retention_max_defer_count"].widget.attrs["min"] = 1
        document_types = DocumentType.objects.for_facility(facility).order_by("sort_order", "name")
        for entity_type, field_name in DEFAULT_DOCUMENT_TYPE_FIELDS.items():
            current_id = getattr(self.instance, f"{field_name}_id")
            default_field = cast(forms.ModelChoiceField, self.fields[field_name])
            default_field.queryset = document_types.filter(
                Q(is_active=True) | Q(pk=current_id), entity_type=entity_type
            )
            default_field.empty_label = _("Kein Standard-Dokumentationstyp")
            default_field.label_from_instance = document_type_label  # type: ignore[method-assign, assignment]

    def clean(self):
        cleaned = super().clean() or {}
        for key, module in MODULES.items():
            if any(not cleaned.get(MODULES[parent].field) for parent in module_ancestors(key)):
                cleaned[module.field] = getattr(self.instance, module.field)
        if self.instance.feature_clients and not cleaned.get("feature_clients"):
            try:
                validate_clients_disable(self.facility)
            except ValidationError as exc:
                self.add_error("feature_clients", exc)
        return cleaned

    @property
    def grouped_fields(self):
        """Gruppen samt gebundenen Feldern fuer das semantische Fieldset-Markup."""
        return tuple((title, tuple(self[name] for name in names)) for title, names in self.FIELD_GROUPS if names)

    def _current_value(self, name):
        """Value the page is about to save (bound and valid) or the stored value.

        A rejected value is never used: model validation runs after ``construct_instance``
        has written the posted value to the in-memory instance, so the stored value is read
        from ``initial``, which the form built from the instance before validation.
        """
        cleaned = getattr(self, "cleaned_data", None)
        if self.is_bound and cleaned is not None and name in cleaned:
            return cleaned[name]
        if name in self.initial:
            return self.initial[name]
        return getattr(self.instance, name)

    @property
    def setting_warnings(self) -> list:
        """Risk notes for values that are allowed but weaken data protection."""
        warnings = []
        disabled = {target: field for target, field in LEGAL_HOLD_SETTINGS.items() if not self._current_value(field)}
        if disabled:
            active_targets = set(
                LegalHold.objects.for_facility(self.facility)
                .filter(target_type__in=disabled, dismissed_at__isnull=True)
                .exclude(expires_at__lt=timezone.localdate())
                .order_by()
                .values_list("target_type", flat=True)
                .distinct()
            )
            for target, field in disabled.items():
                if target in active_targets:
                    warnings.append(
                        _("%(label)s: Bestehende Legal Holds bleiben aktiv.") % {"label": self.fields[field].label}
                    )

        k = self._current_value("k_anonymity_threshold")
        if k is not None and k < K_ANONYMITY_MIN:
            warnings.append(
                _(
                    "Die gespeicherte k-Anonymitäts-Schwelle %(k)s liegt unter dem zulässigen Minimum "
                    "%(minimum)s. Berichte rechnen mit k = %(default)s, bis ein gültiger Wert gespeichert ist."
                )
                % {"k": k, "minimum": K_ANONYMITY_MIN, "default": effective_k_threshold(k)}
            )
        if k is not None and (low_k := k_threshold_warning(effective_k_threshold(k))) is not None:
            warnings.append(low_k)
        audit = self._audit_retention_warning()
        if audit is not None:
            warnings.append(audit)
        return warnings

    def _audit_retention_warning(self):
        """Warn when the audit log is pruned before the longest retention period ends.

        Compared are the periods of the settings and the own period of every event
        document type of the facility (active or not, as retention enforces it).
        ``auditlog_retention_months = 0`` keeps the audit log without limit and never
        warns; a retention period of ``0`` that means "kept without limit" is the
        longest period of all.
        """
        audit_months = self._current_value("auditlog_retention_months")
        if not audit_months:
            return None
        audit_days = audit_months * _DAYS_PER_MONTH
        longest_name: str | None = None
        longest_days: int | None = 0
        for name, (days_per_unit, zero_is_unlimited) in _RETENTION_PERIODS.items():
            value = self._current_value(name)
            if value is None:
                continue
            days = None if (value == 0 and zero_is_unlimited) else value * days_per_unit
            if days is None:
                longest_name, longest_days = name, None
                break
            if days > longest_days:
                longest_name, longest_days = name, days
        longest_label = None
        if longest_days is not None:
            longest_type = (
                DocumentType.objects.filter(
                    facility=self.facility,
                    entity_type=DocumentType.EntityType.EVENT,
                    retention_days__gt=longest_days,
                )
                .order_by("-retention_days", "name")
                .first()
            )
            if longest_type is not None:
                longest_days = longest_type.retention_days
                longest_label = _("Dokumentationstyp %(name)s") % {"name": longest_type.name}
        if longest_label is None and longest_name is not None:
            longest_label = getattr(Settings._meta.get_field(longest_name), "verbose_name", longest_name)
        if longest_label is None or (longest_days is not None and audit_days >= longest_days):
            return None
        period = _("unbegrenzt") if longest_days is None else _("%(days)s Tage") % {"days": longest_days}
        return _(
            "Die Audit-Log-Frist (%(audit_days)s Tage) ist kürzer als die längste Fach-Frist "
            "„%(field)s“ (%(period)s). Audit-Spuren werden gelöscht, während die zugehörigen "
            "Fachdaten noch bestehen können; lückenlos bleibt das Audit-Log nur mit 0."
        ) % {
            "audit_days": audit_days,
            "field": longest_label,
            "period": period,
        }
