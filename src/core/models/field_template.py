"""Feldvorlage — Definition eines dynamischen Eingabefeldes."""

import uuid

from django.core.exceptions import ValidationError
from django.db import models
from django.utils.translation import gettext_lazy as _

from core.models.document_type import DocumentType
from core.models.field_template_manager import FieldTemplateManager
from core.models.mixins import SluggedModel, validate_protection_literals
from core.models.report_key import ReportKeyMixin
from core.models.slug import _RESERVED_SLUGS, _SLUG_RE

ENCRYPTION_LOCKED_MESSAGE = _("Die Verschlüsselung dieser Feldvorlage kann nicht abgeschaltet werden.")
ENCRYPTION_IRREVERSIBLE_HINT = _("Nach dem Speichern lässt sich die Verschlüsselung nicht mehr abschalten.")


class FieldTemplate(ReportKeyMixin, SluggedModel):
    """Template for an input field within a document type."""

    class FieldType(models.TextChoices):
        TEXT = "text", _("Text")
        TEXTAREA = "textarea", _("Textbereich")
        LINK = "link", _("Link")
        NUMBER = "number", _("Zahl")
        DATE = "date", _("Datum")
        TIME = "time", _("Uhrzeit")
        BOOLEAN = "boolean", _("Ja/Nein")
        SELECT = "select", _("Auswahl")
        MULTI_SELECT = "multi_select", _("Mehrfachauswahl")
        FILE = "file", _("Datei")

    objects = FieldTemplateManager()

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    facility = models.ForeignKey(
        "core.Facility",
        on_delete=models.CASCADE,
        related_name="field_templates",
        verbose_name=_("Einrichtung"),
    )
    name = models.CharField(max_length=200, verbose_name=_("Name"))
    slug = models.SlugField(
        max_length=120,
        verbose_name=_("Slug"),
        help_text=_("Stabiler Identifier — wird als Key in data_json verwendet. Nach Erstellung unveränderbar."),
    )
    field_type = models.CharField(
        max_length=20,
        choices=FieldType.choices,
        default=FieldType.TEXT,
        verbose_name=_("Feldtyp"),
    )
    min_value = models.IntegerField(
        null=True,
        blank=True,
        verbose_name=_("Minimalwert"),
        help_text=_("Nur für Zahlenfelder. Leer = keine Untergrenze."),
    )
    max_value = models.IntegerField(
        null=True,
        blank=True,
        verbose_name=_("Maximalwert"),
        help_text=_("Nur für Zahlenfelder. Leer = keine Obergrenze."),
    )
    stopwatch_enabled = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name=_("Stoppuhr anbieten"),
        help_text=_(
            "Nur für Zahlenfelder. Beim Anlegen eines Kontakts misst eine Stoppuhr die Dauer "
            "und trägt sie in ganzen Minuten ein."
        ),
    )
    is_required = models.BooleanField(default=False, verbose_name=_("Pflichtfeld"))
    is_encrypted = models.BooleanField(default=False, verbose_name=_("Verschlüsselt"))
    show_in_read_views = models.BooleanField(
        default=True,
        verbose_name=_("In Leseansichten anzeigen"),
        help_text=_(
            "Gilt für Details, Kontaktvorschauen und Offline-Leseansichten. "
            "Bearbeitung, Auskunft und Auswertungen behalten die Werte."
        ),
    )
    show_as_badge = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name=_("Feldwerte in Listen als Badge anzeigen"),
        help_text=_("Gilt für eingeblendete Feldspalten in den Listen für Personen, Kontakte und Fälle."),
    )
    is_searchable = models.BooleanField(
        default=True,
        verbose_name=_("In Freitextsuche berücksichtigen"),
        help_text=_(
            "Nur unverschlüsselte Werte mit wirksamer Sensibilität Normal werden durchsucht. "
            "Bestehende Suchindizes werden beim Speichern aktualisiert."
        ),
    )
    is_filterable = models.BooleanField(
        default=True,
        verbose_name=_("Als Feldfilter anbieten"),
        help_text=_(
            "Gilt unabhängig von Anzeige und Freitextsuche. Feldart, Aktivität, Verschlüsselung "
            "und Rollenberechtigung begrenzen die Filterbarkeit weiterhin."
        ),
    )
    sensitivity = models.CharField(
        max_length=20,
        choices=DocumentType.Sensitivity.choices,
        blank=True,
        default="",
        verbose_name=_("Sensibilität"),
        help_text=_("Feld-Level Sichtbarkeit. Leer = erbt vom Dokumentationstyp."),
    )
    options_json = models.JSONField(
        blank=True,
        default=list,
        verbose_name=_("Optionen (JSON)"),
    )
    default_value = models.TextField(
        blank=True,
        default="",
        verbose_name=_("Default-Wert"),
        help_text=_(
            "Wird beim Neu-Anlegen eines Ereignisses vorgeblendet. "
            "Leer lassen = kein Default. Für SELECT/MULTI_SELECT: Option-Slug(s) "
            "(mehrere durch Komma trennen). Für FILE nicht unterstützt."
        ),
    )
    help_text = models.CharField(
        max_length=200,
        blank=True,
        verbose_name=_("Hilfetext"),
    )
    is_active = models.BooleanField(
        default=True,
        verbose_name=_("Aktiv"),
        help_text=_(
            "Deaktivierte Feldvorlagen werden in Formularen nicht mehr angezeigt. "
            "Bestehende Werte in Events bleiben erhalten (Soft-Delete-Alternative zum Hard-Delete)."
        ),
    )

    class Meta:
        verbose_name = _("Feldvorlage")
        verbose_name_plural = _("Feldvorlagen")
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["facility", "name"],
                name="unique_facility_fieldtemplate_name",
            ),
            models.UniqueConstraint(
                fields=["facility", "slug"],
                name="unique_facility_fieldtemplate_slug",
            ),
        ]

    def slug_sibling_queryset(self):
        """Slug ist je Facility eindeutig."""
        return FieldTemplate.objects.filter(facility=self.facility).exclude(pk=self.pk)

    def clean(self):
        from core.services.dynamic_protection import validate_configuration_facility
        from core.services.knowledge_schema import validate_knowledge_template

        super().clean()
        validate_configuration_facility(self, self.facility_id)
        previous = (
            None if self._state.adding else type(self).objects.for_facility(self.facility_id).filter(pk=self.pk).first()
        )
        validate_knowledge_template(self, previous)
        self._validate_explicit_high_types()
        if self.slug and not _SLUG_RE.fullmatch(self.slug):
            raise ValidationError({"slug": _("Nur a-z, 0-9 und Bindestriche erlaubt.")})
        # Refs #1726: reservierter Slug (fester Formularfeld-Name) — nur beim
        # Anlegen, damit hypothetische Bestands-Vorlagen mit reserviertem Slug
        # (Migrations-Inventur meldet sie, benennt aber nicht um) weiter
        # bearbeitbar bleiben; save() ist der Backstop für ``.create()``.
        if self._state.adding and self.slug in _RESERVED_SLUGS:
            raise ValidationError(
                {"slug": _("Der Slug „%(slug)s“ kollidiert mit einem festen Formularfeld.") % {"slug": self.slug}}
            )
        from core.services.config.mutations import validate_field_condition_source_change, validate_field_type_change

        validate_field_type_change(self, previous)
        validate_field_condition_source_change(self, previous)
        self._validate_number_range()
        self._validate_option_changes()
        self._validate_default_value()
        self._validate_high_sensitivity_requires_encryption()

    def _validate_option_changes(self, *, update_fields=None):
        """Validate only options and defaults that this write will persist."""
        from core.services.option_usage import validate_option_changes

        if update_fields is not None and "options_json" not in update_fields:
            return
        previous = type(self).objects.filter(pk=self.pk).first()
        if previous is None:
            return
        default_value = self.default_value
        if update_fields is not None and "default_value" not in update_fields:
            default_value = previous.default_value
        validate_option_changes(previous, self.options_json, default_value=default_value)

    def _validate_number_range(self):
        """Wertebereiche und die Stoppuhr gelten ausschließlich für ganze Zahlenfelder."""
        errors = {}
        if self.field_type != self.FieldType.NUMBER:
            if self.min_value is not None:
                errors["min_value"] = _("Minimal- und Maximalwert sind nur für Zahlenfelder zulässig.")
            if self.max_value is not None:
                errors["max_value"] = _("Minimal- und Maximalwert sind nur für Zahlenfelder zulässig.")
            if self.stopwatch_enabled:
                errors["stopwatch_enabled"] = _("Die Stoppuhr ist nur für Zahlenfelder zulässig.")
        elif self.min_value is not None and self.max_value is not None and self.min_value > self.max_value:
            message = _("Der Minimalwert darf nicht größer als der Maximalwert sein.")
            errors["min_value"] = message
            errors["max_value"] = message
        if errors:
            raise ValidationError(errors)

    def _validate_high_sensitivity_requires_encryption(self):
        # Refs #733: HIGH-Sensitivity-Felder muessen
        # verschluesselt sein — sonst landet Art.-9-relevanter Inhalt im
        # Klartext-JSONB und entgegen der Sensitivity-Logik im Backup.
        if self.sensitivity == DocumentType.Sensitivity.HIGH and not self.is_encrypted:
            raise ValidationError({"is_encrypted": _("Felder mit Sensibilität=Hoch müssen verschlüsselt sein.")})

    def _validate_default_value(self):
        """Refs #907: delegiert an die Field-Type-Registry.

        Pre-Check ``allows_default=False`` (Datei) raised einen klaren
        Fehler, bevor der typspezifische Validator drankommt.
        """
        from core.services.system import get_spec

        raw = (self.default_value or "").strip()
        if not raw:
            return
        spec = get_spec(self.field_type)
        if not spec.allows_default:
            raise ValidationError({"default_value": _("Für Datei-Felder ist kein Default-Wert zulässig.")})
        spec.validate_default(
            raw,
            {
                "options_json": self.options_json,
                "min_value": self.min_value,
                "max_value": self.max_value,
            },
        )

    def _validate_persisted_number_default_range(self):
        """Schliesst den direkten Save-Bypass nur für Zahlenbereiche."""
        if self.field_type != self.FieldType.NUMBER:
            return
        raw = (self.default_value or "").strip()
        if not raw:
            return
        try:
            value = int(raw)
        except ValueError:
            # Direkte Saves haben historisch nur die Bereichs-Konfiguration,
            # nicht die gesamte Default-Syntax validiert.
            return
        from core.services.system import validate_number_value

        validate_number_value(value, self.min_value, self.max_value, error_key="default_value")

    def _check_immutable_fields(self, orig):
        # E3 (Refs #1849): Vertrag von ``ReportKeyMixin`` — leer→gesetzt bleibt
        # erlaubt, gesetzt→anders/weg nicht. Die Feldvorlage hatte bis hier gar
        # keinen Unveraenderbarkeits-Guard (nur der Slug ueber ``SluggedModel``).
        self._check_report_key_immutable(orig)

    def _check_new_slug(self):
        # Refs #1726: Backstop für Nicht-Form-Pfade (``.create()``/Seed/Bulk,
        # die clean() umgehen) — greift für explizite UND auto-generierte
        # Slugs, damit kein dynamisches Feld einen festen Formularfeld-Namen
        # belegt.
        if self.slug in _RESERVED_SLUGS:
            raise ValidationError(
                _("Der Slug „%(slug)s“ kollidiert mit einem festen Formularfeld.") % {"slug": self.slug}
            )

    def _validate_explicit_high_types(self, sensitivity=None, *, document_types=None):
        """Reject inheritance using current assigned types or the caller's locked rows."""
        from core.services.compliance.sensitivity import is_article_core_field, validate_explicit_high_field

        level = self.sensitivity if sensitivity is None else sensitivity
        if level != "":
            return
        if document_types is None:
            document_types = (
                DocumentType.objects.for_facility(self.facility_id)
                .filter(fields__field_template_id=self.pk)
                .order_by("pk")
            )
        for doc_type in document_types:
            try:
                validate_explicit_high_field(
                    doc_type.sensitivity, level, self.name, article_core=is_article_core_field(doc_type, self)
                )
            except ValidationError as error:
                raise ValidationError({"sensitivity": error.messages}) from error

    def save(self, *args, **kwargs):
        """Normalize protection and atomically rewrite assigned records."""
        from core.services.dynamic_protection import (
            configuration_write,
            rewrite_dynamic_records,
            validate_configuration_facility,
            validate_configuration_save,
        )

        validate_configuration_save(self, kwargs.get("update_fields"))
        validate_protection_literals(self, "sensitivity", "is_encrypted")
        validate_configuration_facility(self, self.facility_id)
        self._validate_number_range()
        self._validate_persisted_number_default_range()
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = frozenset(kwargs["update_fields"])
        with configuration_write(self.facility_id):
            # Refs #2519: check used option slugs while the configuration lock holds.
            self._validate_option_changes(update_fields=kwargs.get("update_fields"))
            previous = (
                FieldTemplate.objects.for_facility(self.facility_id)
                .select_for_update(no_key=True, of=("self",))
                .filter(pk=self.pk)
                .first()
            )
            from core.services.config.mutations import (
                validate_field_condition_source_change,
                validate_field_type_change,
                validate_report_key_activation,
            )
            from core.services.knowledge_schema import validate_knowledge_template

            validate_knowledge_template(self, previous, kwargs.get("update_fields"))
            validate_field_type_change(self, previous, update_fields=kwargs.get("update_fields"))
            persisted_fields = kwargs.get("update_fields")
            active = self.is_active
            report_key = self.report_key
            field_type = self.field_type
            level = self.sensitivity
            if previous is not None and persisted_fields is not None:
                if "is_active" not in persisted_fields:
                    active = previous.is_active
                if "report_key" not in persisted_fields:
                    report_key = previous.report_key
                if "field_type" not in persisted_fields:
                    field_type = previous.field_type
                if "sensitivity" not in persisted_fields:
                    level = previous.sensitivity
            validate_report_key_activation(self, report_key, is_active=active)
            document_types = (
                DocumentType.objects.for_facility(self.facility_id)
                .filter(fields__field_template_id=self.pk)
                .order_by("pk")
                .select_for_update(no_key=True, of=("self",))
            )
            self._validate_explicit_high_types(level, document_types=document_types)
            # Refs #1270, #2525: normalize before persistence and the rewrite.
            if field_type == self.FieldType.FILE or level == DocumentType.Sensitivity.HIGH:
                self.is_encrypted = True
                if kwargs.get("update_fields") is not None:
                    kwargs["update_fields"] = {*kwargs["update_fields"], "is_encrypted"}
            persisted_encrypted = self.is_encrypted
            if (
                previous is not None
                and kwargs.get("update_fields") is not None
                and "is_encrypted" not in kwargs["update_fields"]
            ):
                persisted_encrypted = previous.is_encrypted
            if previous is not None and previous.is_encrypted and not persisted_encrypted:
                raise ValidationError({"is_encrypted": ENCRYPTION_LOCKED_MESSAGE})
            validate_field_condition_source_change(self, previous, update_fields=kwargs.get("update_fields"))
            super().save(*args, **kwargs)
            if previous is not None and (previous.sensitivity, previous.is_encrypted) != (level, persisted_encrypted):
                rewrite_dynamic_records(
                    DocumentType.objects.for_facility(self.facility_id)
                    .filter(fields__field_template=self)
                    .order_by("pk")
                )
            elif (
                previous is not None
                and (persisted_fields is None or "is_searchable" in persisted_fields)
                and previous.is_searchable != self.is_searchable
            ):
                from core.services.search_index import rebuild_search_indexes

                rebuild_search_indexes(self.facility, document_type_ids=[doc_type.pk for doc_type in document_types])
            if persisted_encrypted:
                from core.services.free_text_review import remove_target_reviews

                remove_target_reviews(self)

    def delete(self, *args, **kwargs):
        from core.services.dynamic_protection import configuration_write

        with configuration_write(self.facility_id):
            return super().delete(*args, **kwargs)

    @property
    def choices(self):
        """Options as (value, label) tuples. Schema: [{"slug": "x", "label": "X"}]."""
        if not self.options_json:
            return []
        return [(o["slug"], o["label"]) for o in self.options_json if o.get("is_active", True)]

    def get_default_initial(self):
        """Cast ``default_value`` (String) in den passenden Python-Typ fürs Form-Initial.

        Refs #907: delegiert an die Field-Type-Registry —
        jeder ``parse_default``-Helper ist fail-safe (liefert ``None``
        bei nicht-parsbarem Input).
        """
        from core.services.system import get_spec

        raw = (self.default_value or "").strip()
        if not raw:
            return None
        return get_spec(self.field_type).parse_default(raw)

    def __str__(self):
        return f"{self.facility.name} — {self.name} ({self.get_field_type_display()})"
