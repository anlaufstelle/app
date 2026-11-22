"""SystemOrganizationView — Read-Only-Ansicht der Organisation."""

from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_http_methods
from django.views.generic import TemplateView

from core.models import Facility, Organization
from core.views.standard_table import StandardTableMixin
from core.views.system.mixins import SystemAuditMixin


@method_decorator(require_http_methods(["GET", "HEAD", "OPTIONS"]), name="dispatch")
class SystemOrganizationView(SystemAuditMixin, StandardTableMixin, TemplateView):
    """Read-Only-Ansicht der Organisation und ihrer Einrichtungen.

    Aktuell ist die Organization-Verwaltung Sache des Django-Admin
    (``/admin-mgmt/``). Diese View dient super_admin als kompakte
    Uebersicht ohne Admin-UI-Overhead. Refs #867.
    """

    template_name = "core/system/organization.html"

    table_kind = "system_organization"
    search_fields = ["name"]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        organization = Organization.objects.first()
        if organization is not None:
            facilities = organization.facilities.all().order_by("name")
        else:
            facilities = Facility.objects.none()

        active = self.request.GET.get("is_active", "")
        if active in ("true", "false"):
            facilities = facilities.filter(is_active=active == "true")
        page = self.paginate(self.table_queryset(facilities), self.request)
        context.update(
            {
                **self.table_context(page, {"is_active": active}),
                "organization": organization,
                "standard_table_search": organization is not None,
                "facilities": page,
                "no_organization_hint": _(
                    "Es ist noch keine Organisation angelegt. Bitte über die Administration einrichten."
                ),
            }
        )
        return context
