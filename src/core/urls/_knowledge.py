"""Knowledge routes in the core namespace."""

from django.urls import path

from core.views.knowledge import (
    KnowledgeArchiveView,
    KnowledgeArticleView,
    KnowledgeDeleteView,
    KnowledgeEditorialView,
    KnowledgeEditView,
    KnowledgeHistoryView,
    KnowledgeIndexView,
    KnowledgePurgeView,
    KnowledgeReactivateView,
    KnowledgeRestoreView,
    KnowledgeStatisticView,
    KnowledgeTrashView,
)
from core.views.knowledge_holds import KnowledgeHoldDismissView, KnowledgeHoldListView, KnowledgeHoldView

urlpatterns = [
    path("", KnowledgeIndexView.as_view(), name="knowledge_index"),
    path("editorial/", KnowledgeEditorialView.as_view(), name="knowledge_editorial"),
    path("new/", KnowledgeEditView.as_view(), name="knowledge_create"),
    path("<uuid:pk>/", KnowledgeArticleView.as_view(), name="knowledge_detail"),
    path("<uuid:pk>/edit/", KnowledgeEditView.as_view(), name="knowledge_edit"),
    path("<uuid:pk>/versions/", KnowledgeHistoryView.as_view(), name="knowledge_history"),
    path("<uuid:pk>/archive/", KnowledgeArchiveView.as_view(), name="knowledge_archive"),
    path("<uuid:pk>/reactivate/", KnowledgeReactivateView.as_view(), name="knowledge_reactivate"),
]

urlpatterns += [
    path("statistic/", KnowledgeStatisticView.as_view(), name="knowledge_statistic"),
    path("editorial/legal-holds/", KnowledgeHoldListView.as_view(), name="knowledge_hold_list"),
    path("<uuid:pk>/legal-hold/", KnowledgeHoldView.as_view(), name="knowledge_hold"),
    path(
        "<uuid:pk>/legal-hold/<uuid:hold_pk>/dismiss/",
        KnowledgeHoldDismissView.as_view(),
        name="knowledge_hold_dismiss",
    ),
    path("trash/", KnowledgeTrashView.as_view(), name="knowledge_trash"),
    path("<uuid:pk>/delete/", KnowledgeDeleteView.as_view(), name="knowledge_delete"),
    path("trash/<uuid:pk>/restore/", KnowledgeRestoreView.as_view(), name="knowledge_restore"),
    path("trash/<uuid:pk>/purge/", KnowledgePurgeView.as_view(), name="knowledge_purge"),
]
