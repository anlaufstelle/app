"""Edit the signed-in account's own dashboard layout."""

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views import View

from core.constants import RATELIMIT_MUTATION
from core.forms.dashboard_layout import DashboardLayoutForm
from core.middleware.demo_guard import refuse_demo_change
from core.services.dashboard.layout import (
    DashboardLayoutConflictError,
    dashboard_layout_state,
    save_dashboard_layout,
    widget_catalogue,
)
from core.utils.ratelimit import ratelimit


@method_decorator(
    ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True),
    name="post",
)
class DashboardLayoutView(LoginRequiredMixin, View):
    template_name = "core/dashboard/edit.html"

    def get(self, request):
        return self._render(request)

    def post(self, request):
        user, facility = request.user, request.current_facility
        form = DashboardLayoutForm(request.POST, catalogue=widget_catalogue(user))
        if not form.is_valid():
            return self._render(request, form=form, status=400)

        order = form.cleaned_data["order"]
        selected = set(form.cleaned_data["visible"])
        operation = form.cleaned_data["operation"]
        revision = form.cleaned_data["revision"]
        try:
            if operation in ("save", "reset"):
                if refuse_demo_change(request, None, operation):
                    return redirect("core:dashboard_layout")
                reset = operation == "reset"
                save_dashboard_layout(
                    user, facility, [key for key in order if key in selected], revision=revision, reset=reset
                )
                messages.success(
                    request,
                    _("Rollenstandard wiederhergestellt.") if reset else _("Startseite gespeichert."),
                )
                return redirect(self._back_link(user)["url"])

            if revision != dashboard_layout_state(user, facility)[1]:
                raise DashboardLayoutConflictError
        except DashboardLayoutConflictError:
            form.add_error(None, _("Die Startseite wurde geändert. Prüfen Sie die aktuelle Anordnung."))
            return self._render(request, form=form, status=409)
        except ValidationError as error:
            form.add_error(None, error)
            return self._render(request, form=form, status=400)

        direction, key = operation.split(":")
        index = order.index(key)
        target = index - 1 if direction == "up" else index + 1
        if 0 <= target < len(order):
            order[index], order[target] = order[target], order[index]
        return self._render(request, draft=(order, selected, revision), focused_widget=key)

    @staticmethod
    def _back_link(user):
        if user.is_super_admin:
            return {"url": reverse("core:system_dashboard"), "label": _("Systembereich")}
        return {
            "url": reverse("core:dashboard"),
            "label": _("Arbeitszentrale") if user.sees_arbeitszentrale else _("Startseite"),
        }

    def _render(self, request, *, draft=None, form=None, focused_widget=None, status=200):
        user, facility = request.user, request.current_facility
        if not user.is_super_admin and (facility is None or facility.pk != user.facility_id):
            raise PermissionDenied
        catalogue = widget_catalogue(user)
        if draft is None:
            selected, revision = dashboard_layout_state(user, facility)
            order = [*selected, *(key for key in catalogue if key not in selected)]
            if "bans" in catalogue and "bans" not in selected:
                order.remove("bans")
                order.insert(0, "bans")
        else:
            order, selected, revision = draft
        return render(
            request,
            self.template_name,
            {
                "rows": [{"key": key, "label": catalogue[key], "visible": key in selected} for key in order],
                "layout_revision": revision,
                "focused_widget": focused_widget,
                "form": form,
                "back_link": self._back_link(user),
            },
            status=status,
        )
