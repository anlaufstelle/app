from django.http import HttpResponse
from django.template.loader import render_to_string
from django.views import View

from core.context_processors import review_counts, workitem_counts
from core.views.mixins import AssistantOrAboveRequiredMixin


class NavigationBadgesView(AssistantOrAboveRequiredMixin, View):
    http_method_names = ["get", "head", "options"]

    def get(self, request):
        counts = workitem_counts(request) | review_counts(request)
        return HttpResponse(render_to_string("partials/_nav_badges_refresh.html", counts))
