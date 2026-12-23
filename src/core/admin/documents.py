"""Admin fuer DocumentType, FieldTemplate, QuickTemplate, TimeFilter (Refs #785, #958)."""

import logging

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.options import ActionLocation
from django.contrib.admin.utils import unquote
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import ProtectedError, RestrictedError
from django.shortcuts import redirect
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin, TabularInline

from core.admin.mixins import DeletionOvertakenError, FacilityScopedAdminMixin, FixedFacilityAdminMixin
from core.admin_site import anlaufstelle_admin_site
from core.forms.config import FieldTemplateForm, validate_slugifiable_name
from core.models import AuditLog, DocumentType, DocumentTypeField, FieldGroup, FieldTemplate, QuickTemplate, TimeFilter
from core.services.audit import log_audit_event
from core.services.audit.chain import lock_chains
from core.services.config.time_filters import time_filter_delete_blockers
from core.services.dynamic_protection import lock_dynamic_protection, lock_dynamic_protection_many
from core.utils.formatting import exact_time_pair

logger = logging.getLogger(__name__)


class DocumentTypeFieldInlineForm(forms.ModelForm):
    """Validate against the parent target under the admin configuration lock."""

    def _post_clean(self):
        # The parent form has already validated this instance before the formset.
        self.instance._validated_inline_parent = self.cleaned_data.get("document_type")
        try:
            super()._post_clean()
        finally:
            del self.instance._validated_inline_parent


class DocumentTypeFieldInline(TabularInline):
    model = DocumentTypeField
    form = DocumentTypeFieldInlineForm
    extra = 1
    autocomplete_fields = ("field_template",)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        """``field_group``-Dropdown auf den Parent-DocumentType scopen (Refs #1711).

        Ohne dieses Scoping listet der Django-Admin ALLE FieldGroups (auch
        fremder Facilities/DocumentTypes) — irrefuehrende UX (das Modell-
        ``clean()`` verhindert das Speichern zwar serverseitig, s. dort).
        Pflege der Gruppen laeuft primaer ueber die Config-UI; der Admin
        bleibt Super-Admin-Fallback. ``DocumentTypeAdmin.get_form`` legt das
        Parent-Objekt vorher auf ``request._doctype_parent_obj`` ab — im
        Add-View (neuer, noch ungespeicherter DocumentType) ist das ``None``
        und das Dropdown bleibt entsprechend leer (es gibt noch keine
        Gruppen).
        """
        if db_field.name == "field_group":
            parent = getattr(request, "_doctype_parent_obj", None)
            kwargs["queryset"] = (
                FieldGroup.objects.filter(document_type=parent) if parent else FieldGroup.objects.none()
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class ConfigurationSelectionAdminMixin(FacilityScopedAdminMixin):
    """Lock the selected rows after all gates, before deletion audit (Refs #2525)."""

    def _lock_form_configuration(self, request, object_id=None):
        """Acquire the exclusive gate before form validation and the audit of the saved row."""
        if request.method != "POST":
            return
        try:
            if object_id is not None:
                facility_id = (
                    self.get_queryset(request)
                    .filter(pk=unquote(object_id))
                    .values_list("facility_id", flat=True)
                    .first()
                )
            elif request.user.is_super_admin:
                facility_field = self.model._meta.get_field("facility")
                facility_id = facility_field.target_field.to_python(request.POST.get("facility"))
                if not facility_field.remote_field.model.objects.filter(pk=facility_id).exists():
                    return
            else:
                facility_id = getattr(getattr(request, "current_facility", None), "pk", None)
        except ValidationError:
            # Invalid identifiers remain the responsibility of the admin form.
            return
        if facility_id is not None:
            lock_dynamic_protection(facility_id, exclusive=True)

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        # ``change_view`` and ``add_view`` wrote the read entry before, in a
        # transaction of its own as on every other admin page; a failed one
        # denies the page before anything is shown or saved. In the
        # transaction of the save it held the system chain lock while the
        # saved row waited for the chain of its facility, and the alarm scan
        # takes both in key order (Refs #3359).
        with transaction.atomic():
            self._lock_form_configuration(request, object_id)
            return super().changeform_view(request, object_id, form_url, extra_context)

    @transaction.atomic
    def delete_queryset(self, request, queryset):
        if getattr(request, "_locked_bulk_deletion", None) is not None:
            # The confirmed action took the gates, the rows and the chain locks
            # before Django got here; no row lock may follow them (Refs #3331).
            super().delete_queryset(request, queryset)
            return
        selection = list(queryset.order_by("pk").values_list("pk", "facility_id"))
        # Rows of a facility that is gone by now are not read again below (Refs #3331).
        lock_dynamic_protection_many({facility_id for _pk, facility_id in selection}, exclusive=True, skip_missing=True)
        locked = list(
            queryset.filter(pk__in=[pk for pk, _facility_id in selection])
            .order_by("pk")
            .select_for_update(of=("self",))
        )
        super().delete_queryset(request, queryset.filter(pk__in=[obj.pk for obj in locked]))


class _FreeNameForm(forms.ModelForm):
    """Refuse a name that another record of the facility has, at the name (Refs #3359).

    The change form shows the facility read-only. Django then leaves it out of
    the validation, and with it the constraint of name and facility, which the
    database refuses. ``changeform_view`` holds the exclusive gate, so no other
    writer of the configuration takes the name before the form is saved.
    """

    name_taken = None

    def clean(self):
        cleaned_data = super().clean()
        facility = self.cleaned_data.get("facility")
        facility_id = self.instance.facility_id if facility is None else facility.pk
        name = self.cleaned_data.get("name")
        if name and facility_id is not None:
            others = self._meta.model.objects.for_facility(facility_id).exclude(pk=self.instance.pk)
            if others.filter(name=name).exists():
                self.add_error("name", self.name_taken)
        return cleaned_data


class DocumentTypeAdminForm(_FreeNameForm):
    name_taken = _("Ein Dokumentationstyp mit diesem Namen existiert in dieser Einrichtung bereits.")

    class Meta:
        model = DocumentType
        fields = "__all__"

    def clean_name(self):
        # The slug of a new type is made from its name, and saving fails
        # without one. The rule of the configuration page (Refs #3359).
        name = self.cleaned_data["name"]
        return validate_slugifiable_name(name) if self.instance._state.adding else name


@admin.register(DocumentType, site=anlaufstelle_admin_site)
class DocumentTypeAdmin(ConfigurationSelectionAdminMixin, ModelAdmin):
    # Existing save audit also accompanies the banner revision hook.
    admin_audit_save_actions = ()
    form = DocumentTypeAdminForm

    list_display = (
        "name",
        "sensitivity",
        "system_type",
        "tally_enabled",
        "facility",
        "is_active",
        "sort_order",
    )
    list_filter = ("sensitivity", "is_active", "tally_enabled", "facility", "system_type")
    search_fields = ("name",)
    inlines = [DocumentTypeFieldInline]

    def formfield_for_choice_field(self, db_field, request, **kwargs):
        if db_field.name == "entity_type":
            kwargs["choices"] = [
                choice for choice in db_field.choices if choice[0] != DocumentType.EntityType.KNOWLEDGE
            ]
        return super().formfield_for_choice_field(db_field, request, **kwargs)

    def get_inline_instances(self, request, obj=None):
        if obj and obj.entity_type == DocumentType.EntityType.KNOWLEDGE:
            return []
        return super().get_inline_instances(request, obj)

    def get_readonly_fields(self, request, obj=None):
        readonly = self.readonly_fields
        if obj and obj.entity_type == DocumentType.EntityType.KNOWLEDGE:
            readonly = (*readonly, "is_active", "system_type", "tally_enabled")
        if obj and obj.system_type:
            readonly = (*readonly, "system_type")
        if obj and obj.report_key:
            # E3 (Refs #1849), Entscheid E-K: gesperrt wird NUR ein bereits
            # gesetzter Berichtsschluessel — leer→gesetzt bleibt auch hier der
            # Reparaturpfad. Dieselbe Mechanik wie ``system_type``: Django
            # schliesst ``readonly_fields`` von ``modelform_factory`` aus, ein
            # POST kann den Guard also gar nicht mehr erreichen. Ohne diese
            # Zeile leerte JEDER Change-Speichervorgang im Admin das Feld (der
            # POST traegt es nicht) und liefe in den Guard — HTTP 500 auf einer
            # voellig unbeteiligten Aenderung.
            readonly = (*readonly, "report_key")
        if obj:
            # Refs #1058, B-1: slug/entity_type sind nach dem
            # Anlegen unveraenderlich (Guard in DocumentType.save()). Ohne
            # readonly waeren beide im Change-ModelForm editierbar — Django
            # schliesst readonly_fields dagegen von modelform_factory aus
            # (dieselbe Mechanik wie system_type oben), also kann eine
            # Aenderung ueber die Admin-UI den Guard gar nicht mehr erreichen
            # und den vormals unabgefangenen ValidationError->HTTP-500 ausloesen.
            readonly = (*readonly, "facility", "slug", "entity_type")
        return readonly

    def delete_model(self, request, obj):
        """Answer an entry that arrived after the confirmed page was checked as every overtaken deletion (Refs #3360).

        Writers of entries hold the shared gate, for which the deletion waits
        only behind that check.
        """
        try:
            super().delete_model(request, obj)
        except (ProtectedError, RestrictedError) as exc:
            raise DeletionOvertakenError from exc

    def save_model(self, request, obj, form, change):
        """Refs #1917: Banner-Revision auch am Admin-Fallback bumpen.

        Der Django-Admin ist der per #1637 bewusst erhaltene technische
        Fallback und laeuft an ``core.services.config.save_document_type``
        vorbei — ohne diesen Hook blieben ``is_active``-/``sensitivity``-
        Edits an einem Ban-Typ fuer offene Zeitstroeme unsichtbar (staler
        Banner bis zum Reload). Zusaetzlich abgedeckt: das Setzen von
        ``system_type`` leer→ban (der Reparaturpfad — ein GESETZTER Wert ist
        readonly), das saemtliche Alt-Events des Typs neu ins Banner hebt.
        Der Admin-Change-View laeuft in ``transaction.atomic`` — Bump und
        Save teilen sich denselben Commit.

        Refs #2023: Der Fallback bleibt bewusst am Service vorbei — #1637 hat
        den Django-Admin als **technische** Notfallebene erhalten, die gerade
        nicht an der Fach-Formularvalidierung und am Facility-Request-Scope des
        Config-UI haengen soll. Was daran fehlte, war nur die Rechenschaftszeile:
        eine Aenderung an Sensibilitaet, Aktiv-Status oder Berichtsschluessel
        wirkt auf Sichtbarkeit und Auswertung derselben Daten, egal ueber
        welchen der beiden Wege sie lief. Deshalb entsteht hier dieselbe
        ``CONFIG_CREATE``/``CONFIG_UPDATE``-Zeile wie in
        ``services/config/mutations.save_document_type`` — Vokabel und
        ``detail``-Form absichtlich identisch, sonst muesste eine Auswertung
        unter /audit/ zwei Schreibweisen desselben Vorgangs kennen.
        """
        previous_sensitivity = form.initial.get("sensitivity", "") if change else ""
        changed_fields = list(form.changed_data)
        super().save_model(request, obj, form, change)
        # Wie im Config-Service: die Zeile entsteht bei JEDEM Speichervorgang,
        # auch wenn ``changed_fields`` leer ist. Der Beleg ist hier "wer hat
        # diesen Typ wann ueber die Notfallebene angefasst", nicht nur "was hat
        # sich geaendert" — und die leere Liste sagt genau das aus.
        log_audit_event(
            request,
            AuditLog.Action.CONFIG_UPDATE if change else AuditLog.Action.CONFIG_CREATE,
            target_obj=obj,
            detail={"name": obj.name, "changed_fields": changed_fields},
            facility=obj.facility,
            actor=request.user,
        )
        if not change:
            return
        from core.services.system.ban_revision import (
            bump_ban_revision,
            bump_ban_revision_for_document_type_change,
        )

        bump_ban_revision_for_document_type_change(
            obj,
            changed_fields,
            previous_sensitivity=previous_sensitivity,
        )
        if "system_type" in changed_fields and obj.system_type == DocumentType.SystemType.BAN:
            bump_ban_revision(obj.facility, [0])

    def get_form(self, request, obj=None, **kwargs):
        """Parent-DocumentType fuer den Inline-Scope auf dem Request merken.

        Refs #1711: ``DocumentTypeFieldInline.formfield_for_foreignkey`` liest
        ``request._doctype_parent_obj``, um das ``field_group``-Dropdown auf
        die Gruppen dieses DocumentType zu beschraenken. Django ruft
        ``get_form`` (Haupt-Formular) vor den Inline-Formsets auf — der Wert
        steht rechtzeitig zur Verfuegung.
        """
        request._doctype_parent_obj = obj
        form = super().get_form(request, obj, **kwargs)
        if obj is None:
            # Refs #1058, B-1, Zweitwirkung: slug ist beim
            # Anlegen kein readonly-Feld (es existiert ja noch kein Wert), war
            # aber als normales (Pflicht-)Feld im Add-ModelForm vorhanden — ein
            # Admin haette ihn von Hand tippen muessen statt die Model-
            # Auto-Generierung (``DocumentType.save()``) greifen zu lassen.
            # Ganz aus dem Add-Formular nehmen: kein POST-Wert -> ``save()``
            # generiert ihn automatisch aus dem Namen (Muster FieldTemplate).
            form.base_fields.pop("slug", None)
        return form


class FieldTemplateAdminForm(_FreeNameForm):
    name_taken = _("Eine Feldvorlage mit diesem Namen existiert in dieser Einrichtung bereits.")

    class Meta:
        model = FieldTemplate
        fields = "__all__"
        help_texts = FieldTemplateForm.Meta.help_texts


@admin.register(FieldTemplate, site=anlaufstelle_admin_site)
class FieldTemplateAdmin(ConfigurationSelectionAdminMixin, ModelAdmin):
    form = FieldTemplateAdminForm

    list_display = (
        "name",
        "slug",
        "field_type",
        "is_active",
        "is_required",
        "is_encrypted",
        "sensitivity",
        "facility",
    )
    list_filter = ("is_active", "field_type", "is_encrypted", "sensitivity", "is_required", "facility")
    search_fields = ("name",)
    fields = (
        "facility",
        "name",
        "slug",
        "field_type",
        "is_required",
        "is_encrypted",
        "show_in_read_views",
        "is_searchable",
        "is_filterable",
        "sensitivity",
        "options_json",
        "default_value",
        "report_key",
        "help_text",
        "is_active",
    )
    actions = ("deactivate_selected", "activate_selected")

    def get_readonly_fields(self, request, obj=None):
        readonly = self.readonly_fields
        if obj:
            readonly = (*readonly, "facility", "slug")
            if obj.is_encrypted:
                readonly = (*readonly, "is_encrypted")
        # E3 (Refs #1849), Entscheid E-K — dieselbe Regel wie am
        # Dokumentationstyp: gesperrt erst, wenn ein Wert dasteht.
        if obj and obj.report_key:
            readonly = (*readonly, "report_key")
        return readonly

    # Let the deletion transaction roll back Django's log before reporting the refusal.
    def delete_view(self, request, object_id, extra_context=None):
        try:
            return super().delete_view(request, object_id, extra_context)
        except ProtectedError as exc:
            messages.error(request, str(exc.args[0]))
            return redirect("admin:core_fieldtemplate_changelist")

    def response_action(self, request, queryset, action_location=ActionLocation.CHANGE_LIST):
        try:
            return super().response_action(request, queryset, action_location)
        except ProtectedError as exc:
            messages.error(request, str(exc.args[0]))
            return redirect("admin:core_fieldtemplate_changelist")

    def _bulk_set_active(self, request, queryset, *, is_active: bool) -> int:
        """Toggle selected templates atomically and audit only real changes.

        Take every facility gate in advisory-key order before any type/template
        row or audit lock (Refs #2525). Read the changed rows after acquiring the
        gates so concurrent toggles cannot produce stale counts or audit entries.
        Validate report bindings before the conditional bulk update; unrelated
        model validation/normalization remains unnecessary (Refs #2023, #2574).

        Audit locks have their own namespace. Take all of them in the order of
        their actual keys before the first audit row: after that row this
        action holds ROW EXCLUSIVE on ``core_auditlog`` and waiting for another
        chain could close a cycle with the alarm scan and the audit prune
        (Refs #3331). The rows follow the same order.
        The row lock stays ``FOR NO KEY UPDATE``: the toggle changes no key
        column, so referencing inserts keep their deferred FK checks free.
        """
        with transaction.atomic():
            facility_ids = queryset.order_by().values_list("facility_id", flat=True).distinct()
            # Behind the gates the rows are read again; those of a facility that
            # was deleted meanwhile are gone with it (Refs #3331).
            lock_dynamic_protection_many(facility_ids, exclusive=True, skip_missing=True)
            affected = list(
                queryset.select_for_update(no_key=True, of=("self",))
                .filter(is_active=not is_active)
                .order_by("facility_id", "pk")
            )
            if not affected:
                return 0
            if is_active:
                from core.services.config.mutations import validate_report_key_activation

                activating_ids = [obj.pk for obj in affected]
                for obj in affected:
                    validate_report_key_activation(obj, obj.report_key, is_active=True, activating_ids=activating_ids)
            chain_order = lock_chains({obj.facility_id for obj in affected})
            affected.sort(key=lambda obj: chain_order.index(obj.facility_id))
            updated = FieldTemplate.objects.filter(
                pk__in=[obj.pk for obj in affected],
                is_active=not is_active,
            ).update(is_active=is_active)
            if updated != len(affected):
                logger.error(
                    "FieldTemplate bulk %s: %d locked templates but %d updated rows; audit and state may diverge",
                    "activation" if is_active else "deactivation",
                    len(affected),
                    updated,
                )
            for obj in affected:
                log_audit_event(
                    request,
                    AuditLog.Action.CONFIG_UPDATE,
                    target_obj=obj,
                    actor=request.user,
                    detail={"name": obj.name, "changed_fields": ["is_active"], "bulk": True},
                    facility=obj.facility,
                )
        return updated

    @admin.action(description=_("Ausgewählte Feldvorlagen deaktivieren"))
    def deactivate_selected(self, request, queryset):
        updated = self._bulk_set_active(request, queryset, is_active=False)
        messages.success(request, _("%(count)s Feldvorlage(n) deaktiviert.") % {"count": updated})

    @admin.action(description=_("Ausgewählte Feldvorlagen aktivieren"))
    def activate_selected(self, request, queryset):
        try:
            updated = self._bulk_set_active(request, queryset, is_active=True)
        except ValidationError as error:
            for message in error.messages:
                messages.error(request, message)
            return
        messages.success(request, _("%(count)s Feldvorlage(n) aktiviert.") % {"count": updated})


@admin.register(QuickTemplate, site=anlaufstelle_admin_site)
class QuickTemplateAdmin(FixedFacilityAdminMixin, ModelAdmin):
    """Filter prefilled values using fresh configuration before persistence and audit."""

    list_display = ("name", "document_type", "facility", "is_active", "sort_order")
    list_filter = ("is_active", "facility", "document_type")
    search_fields = ("name",)
    autocomplete_fields = ("document_type",)
    readonly_fields = ("created_at",)
    # Authorship is set on creation and kept; no account choice (Refs #3316).
    exclude = ("created_by",)

    @transaction.atomic
    def save_model(self, request, obj, form, change):
        from core.services.dashboard.quick_templates import filter_template_data

        if not request.user.is_super_admin and (facility := getattr(request, "current_facility", None)) is not None:
            obj.facility = facility
        lock_dynamic_protection(obj.facility_id, exclusive=True)
        obj.document_type = DocumentType.objects.for_facility(obj.facility_id).get(pk=obj.document_type_id)
        obj.prefilled_data = filter_template_data(obj.document_type, obj.prefilled_data or {})
        if not change and obj.created_by_id is None:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)


class TimeFilterAdminForm(forms.ModelForm):
    """Leave a time alone that the form sends back as it was shown (Refs #3353).

    The time fields show no fractions of a second. The configuration page
    writes changed columns only; here the record itself keeps its times, so
    that the confirmation and the history name the stored ones as well.
    """

    class Meta:
        model = TimeFilter
        fields = "__all__"

    def clean(self):
        cleaned_data = super().clean()
        for name in ("start_time", "end_time"):
            if name in self.cleaned_data and name not in self.changed_data:
                self.cleaned_data[name] = getattr(self.instance, name)
        return cleaned_data


@admin.register(TimeFilter, site=anlaufstelle_admin_site)
class TimeFilterAdmin(ConfigurationSelectionAdminMixin, FixedFacilityAdminMixin, ModelAdmin):
    form = TimeFilterAdminForm
    list_display = ("label", "shown_start_time", "shown_end_time", "is_active", "facility")
    list_filter = ("is_active", "facility")

    # Django shows a time with hours and minutes only; the list names the
    # stored seconds like the configuration page (Refs #3353).
    @admin.display(description=TimeFilter._meta.get_field("start_time").verbose_name, ordering="start_time")
    def shown_start_time(self, obj):
        return exact_time_pair(obj.start_time, obj.end_time)[0]

    @admin.display(description=TimeFilter._meta.get_field("end_time").verbose_name, ordering="end_time")
    def shown_end_time(self, obj):
        return exact_time_pair(obj.start_time, obj.end_time)[1]

    def undeletable_reasons(self, request, pks):
        return time_filter_delete_blockers(self.get_queryset(request).filter(pk__in=pks))

    def report_undeletable(self, request, undeletable):
        """Pass over the shifts with handover notes and say why (Refs #3344)."""
        for reason in undeletable.values():
            self.message_user(request, reason, messages.ERROR)
