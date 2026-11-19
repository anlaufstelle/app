"""Reviewed list actions retain the normal core namespace."""

from django.urls import path

from core.views.list_bulk import ListBulkExecuteView, ListBulkReviewView

urlpatterns = [
    path("<str:list_kind>/review/", ListBulkReviewView.as_view(), name="list_bulk_review"),
    path("<str:list_kind>/execute/", ListBulkExecuteView.as_view(), name="list_bulk_execute"),
]
