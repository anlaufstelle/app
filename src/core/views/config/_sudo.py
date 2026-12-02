"""Full-page Sudo return destinations for write actions on a type's field board."""

from django.urls import reverse
from django.views import View

from core.services.security import RequireSudoModeMixin
from core.views.mixins import FacilityAdminRequiredMixin


class SudoFieldBoardView(FacilityAdminRequiredMixin, RequireSudoModeMixin, View):
    def get_sudo_return_url(self):
        return reverse("core:config_doctype_detail", kwargs={"pk": self.kwargs["pk"]})

    def get_sudo_redirect_path(self, request):
        return self.get_sudo_return_url()
