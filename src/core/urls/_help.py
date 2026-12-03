"""URL patterns for authenticated in-app help (Refs #2043)."""

from django.urls import path

from core.views.help import HelpPageView

urlpatterns = [
    path("help/", HelpPageView.as_view(), name="help_overview"),
    path("help/<slug:slug>/", HelpPageView.as_view(), name="help_page"),
]
