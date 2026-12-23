"""Configuration of facility time windows."""

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View

from core.constants import DEFAULT_PAGE_SIZE, RATELIMIT_MUTATION
from core.forms.time_filters import TimeFilterForm
from core.models import TimeFilter
from core.services.config import ConfigDeleteBlocked
from core.services.config.time_filters import delete_time_filter, save_time_filter
from core.services.dynamic_protection import lock_dynamic_protection
from core.utils.ratelimit import ratelimit
from core.views.mixins import FacilityAdminRequiredMixin

LIST_ROUTE = "core:config_time_filter_list"
FORM_TEMPLATE = "core/config/time_filters/form.html"


def _facility_time_filter(request, pk, *, lock=False):
    windows = TimeFilter.objects.for_facility(request.current_facility)
    if lock:
        windows = windows.select_for_update()
    return get_object_or_404(windows, pk=pk)


class ConfigTimeFilterListView(FacilityAdminRequiredMixin, View):
    def get(self, request):
        windows = TimeFilter.objects.for_facility(request.current_facility).order_by("sort_order", "start_time", "pk")
        page = Paginator(windows, DEFAULT_PAGE_SIZE).get_page(request.GET.get("page"))
        return render(request, "core/config/time_filters/list.html", {"page": page})


class ConfigTimeFilterEditView(FacilityAdminRequiredMixin, View):
    def get(self, request, pk=None):
        window = _facility_time_filter(request, pk) if pk is not None else TimeFilter(facility=request.current_facility)
        return render(request, FORM_TEMPLATE, {"form": TimeFilterForm(instance=window), "editing": pk is not None})

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    @transaction.atomic
    def post(self, request, pk=None):
        # Serialize facility-wide label validation with other configuration writes.
        lock_dynamic_protection(request.current_facility.pk, exclusive=True)
        window = (
            _facility_time_filter(request, pk, lock=True)
            if pk is not None
            else TimeFilter(facility=request.current_facility)
        )
        form = TimeFilterForm(request.POST, instance=window)
        if not form.is_valid():
            return render(request, FORM_TEMPLATE, {"form": form, "editing": pk is not None}, status=400)

        window = form.save(commit=False)
        save_time_filter(request, window, form.changed_data)
        messages.success(request, _("Zeitfenster gespeichert."))
        if window.start_time > window.end_time:
            messages.info(request, _("Das Zeitfenster reicht über Mitternacht."))
        return redirect(LIST_ROUTE)


class ConfigTimeFilterToggleActiveView(FacilityAdminRequiredMixin, View):
    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    @transaction.atomic
    def post(self, request, pk):
        lock_dynamic_protection(request.current_facility.pk, exclusive=True)
        window = _facility_time_filter(request, pk, lock=True)
        active = request.POST.get("active")
        if active not in {"0", "1"}:
            return HttpResponseBadRequest(_("Ungültige Zielaktion."))
        new_state = active == "1"
        if window.is_active != new_state:
            window.is_active = new_state
            save_time_filter(request, window, ["is_active"])
        if request.headers.get("HX-Request") == "true":
            return render(request, "core/config/time_filters/_row.html", {"window": window})
        return redirect(LIST_ROUTE)


class ConfigTimeFilterDeleteView(FacilityAdminRequiredMixin, View):
    def get(self, request, pk):
        window = _facility_time_filter(request, pk)
        return render(request, "core/config/time_filters/confirm_delete.html", {"window": window})

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    @transaction.atomic
    def post(self, request, pk):
        lock_dynamic_protection(request.current_facility.pk, exclusive=True)
        window = _facility_time_filter(request, pk, lock=True)
        try:
            delete_time_filter(request, window)
        except ConfigDeleteBlocked as blocked:
            for reason in blocked.reasons:
                messages.error(request, reason)
            return redirect("core:config_time_filter_update", pk=window.pk)
        messages.success(request, _("Zeitfenster gelöscht."))
        return redirect(LIST_ROUTE)
