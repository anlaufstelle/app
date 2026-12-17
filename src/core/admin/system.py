"""Admin fuer AuditLog, Settings, StatisticsSnapshot (Refs #785, #958).

AuditLog und StatisticsSnapshot sind append-only/read-only; Settings hat ein
spezielles save_model fuer SETTINGS_CHANGE-AuditLog (Refs #893).
"""

from django.contrib import admin
from django.db import transaction
from django.db.models import Q
from unfold.admin import ModelAdmin

from core.admin.mixins import AccountNameAdminMixin, FacilityScopedAdminMixin, search_terms
from core.admin_site import anlaufstelle_admin_site
from core.forms.facility_settings import SettingsAdminForm
from core.models import AuditLog, Settings, StatisticsSnapshot
from core.models.settings import DEFAULT_DOCUMENT_TYPE_FIELDS
from core.services.account_labels import facility_audit_detail, visible_account_q


@admin.register(AuditLog, site=anlaufstelle_admin_site)
class AuditLogAdmin(AccountNameAdminMixin, FacilityScopedAdminMixin, ModelAdmin):
    list_display = ("action", "user", "actor", "target_type", "target_id", "timestamp", "facility")
    list_filter = ("action", "facility")
    date_hierarchy = "timestamp"
    readonly_fields = (
        "facility",
        "user",
        # Refs #1369: handelnder Admin bei ziel-attribuierten Privileg-Events.
        "actor",
        "action",
        "target_type",
        "target_id",
        "detail",
        "ip_address",
        "timestamp",
    )
    search_fields = ("user__username", "actor__username", "target_type", "detail")

    @admin.display(description=AuditLog._meta.get_field("detail").verbose_name)
    def account_detail(self, obj):
        return facility_audit_detail(obj)

    def get_fields(self, request, obj=None):
        fields = super().get_fields(request, obj)
        if self._names_all_accounts(request):
            return fields
        return list(dict.fromkeys("account_detail" if name == "detail" else name for name in fields))

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        return fields if self._names_all_accounts(request) else [*fields, "account_detail"]

    def get_search_results(self, request, queryset, search_term):
        if self._names_all_accounts(request) or not search_term:
            return super().get_search_results(request, queryset, search_term)
        # Refs #3316: hidden names and the detail of their rows find nothing.
        # As in Django's search, every word has to match one of the fields.
        facility = getattr(request, "current_facility", None)
        shown = (Q(user__isnull=True) | visible_account_q("user__", facility)) & (
            Q(actor__isnull=True) | visible_account_q("actor__", facility)
        )
        for term in search_terms(search_term):
            queryset = queryset.filter(
                self.visible_account_match(request, term, ("user", "actor"))
                | Q(target_type__icontains=term)
                | (Q(detail__icontains=term) & shown)
            )
        # Every lookup follows a foreign key: no row matches twice.
        return queryset, False

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Settings, site=anlaufstelle_admin_site)
class SettingsAdmin(FacilityScopedAdminMixin, ModelAdmin):
    # Updates retain their specialized SETTINGS_CHANGE entry.
    admin_audit_save_actions = ("create",)
    form = SettingsAdminForm

    list_display = (
        "facility",
        "facility_full_name",
        "session_timeout_minutes",
        # Refs #1868: absolutes Sitzungs-Maximum direkt neben dem
        # Inaktivitaets-Fenster — die beiden Werte haengen zusammen (Cap muss
        # groesser sein) und sollen ohne Detailaufruf vergleichbar sein.
        "session_absolute_hours",
        "allowed_file_types",
        "max_file_size_mb",
    )

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        from core.forms.facility_settings import AUTO_APPROVE_AFTER_DEFER_HELP

        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        if field is not None and db_field.name == "retention_auto_approve_after_defer":
            field.help_text = AUTO_APPROVE_AFTER_DEFER_HELP
        return field

    def has_add_permission(self, request):
        # Only allow if there are facilities without settings
        from core.models import Facility

        facilities_without = Facility.objects.filter(settings__isnull=True)
        return facilities_without.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    @transaction.atomic
    def save_model(self, request, obj, form, change):
        """Write a SETTINGS_CHANGE audit entry for every Settings update.

        Take the protection gates before the row lock, persistence and audit
        (Refs #2525).
        """
        from core.services.system import log_settings_change, snapshot_settings
        from core.services.system.settings import lock_settings_protection

        lock_settings_protection(obj, *(getattr(obj, name) for name in DEFAULT_DOCUMENT_TYPE_FIELDS.values()))
        before = snapshot_settings(Settings.objects.select_for_update().get(pk=obj.pk)) if change else {}
        super().save_model(request, obj, form, change)
        if change:
            log_settings_change(obj, request.user, before, actor=request.user)


@admin.register(StatisticsSnapshot, site=anlaufstelle_admin_site)
class StatisticsSnapshotAdmin(FacilityScopedAdminMixin, ModelAdmin):
    list_display = ("facility", "year", "month", "updated_at")
    list_filter = ("facility", "year")
    readonly_fields = (
        "id",
        "facility",
        "year",
        "month",
        "data",
        "backend_data",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
