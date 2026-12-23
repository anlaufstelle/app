"""Admin fuer WorkItem + DeletionRequest (Refs #785, #958).

A DeletionRequest is shown only: it is filed, approved and rejected in the
service layer, and a second person decides about it as it was filed.
"""

from django.contrib import admin
from unfold.admin import ModelAdmin

from core.admin.mixins import AccountNameAdminMixin, FacilityScopedAdminMixin, ReadOnlyDomainAdminMixin
from core.admin_site import anlaufstelle_admin_site
from core.models import DeletionRequest, WorkItem


@admin.register(WorkItem, site=anlaufstelle_admin_site)
class WorkItemAdmin(AccountNameAdminMixin, ReadOnlyDomainAdminMixin, ModelAdmin):
    list_display = ("title", "item_type", "status", "priority", "assigned_to", "facility")
    list_filter = ("status", "priority", "item_type", "facility")
    search_fields = ("title",)
    raw_id_fields = ("client", "created_by", "assigned_to")


@admin.register(DeletionRequest, site=anlaufstelle_admin_site)
class DeletionRequestAdmin(AccountNameAdminMixin, FacilityScopedAdminMixin, ModelAdmin):
    list_display = ("target_type", "target_id", "status", "requested_by", "created_at")
    list_filter = ("status",)
    readonly_fields = (
        "facility",
        "target_type",
        "target_id",
        "merge_into",
        "stage_downgrade",
        "reason",
        "status",
        "requested_by",
        "reviewed_by",
        "created_at",
        "reviewed_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        """Nobody changes a filed request, not even a field that is added to the model later (Refs #3359).

        The kind of a request follows from its fields: without
        ``stage_downgrade`` or ``merge_into`` it asks for a deletion. And the
        form would write the whole row back, over a decision made meanwhile.
        """
        return False

    def has_delete_permission(self, request, obj=None):
        return False
