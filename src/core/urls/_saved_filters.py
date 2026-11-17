"""Personal saved-list-filter routes share the core namespace."""

from django.urls import path

from core.views.saved_list_filters import SavedFilterView

urlpatterns = [
    path(
        "<str:list_kind>/",
        SavedFilterView.as_view(mode="manage", http_method_names=["get", "head", "options"]),
        name="saved_filter_manage",
    ),
    path("<str:list_kind>/new/", SavedFilterView.as_view(mode="create"), name="saved_filter_create"),
    path("<str:list_kind>/<uuid:pk>/", SavedFilterView.as_view(mode="detail"), name="saved_filter_detail"),
    path(
        "<str:list_kind>/<uuid:pk>/load/",
        SavedFilterView.as_view(mode="load", http_method_names=["get", "head", "options"]),
        name="saved_filter_load",
    ),
    path("<str:list_kind>/<uuid:pk>/edit/", SavedFilterView.as_view(mode="edit"), name="saved_filter_edit"),
]
