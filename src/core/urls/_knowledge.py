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
    LegacyKnowledgeRedirectView,
)

urlpatterns = [
    path("", KnowledgeIndexView.as_view(), name="knowledge_index"),
    path("redaktion/", KnowledgeEditorialView.as_view(), name="knowledge_editorial"),
    path("neu/", KnowledgeEditView.as_view(), name="knowledge_create"),
    path("<uuid:pk>/", KnowledgeArticleView.as_view(), name="knowledge_detail"),
    path("<uuid:pk>/bearbeiten/", KnowledgeEditView.as_view(), name="knowledge_edit"),
    path("<uuid:pk>/versionen/", KnowledgeHistoryView.as_view(), name="knowledge_history"),
    path("<uuid:pk>/archivieren/", KnowledgeArchiveView.as_view(), name="knowledge_archive"),
    path("<uuid:pk>/reaktivieren/", KnowledgeReactivateView.as_view(), name="knowledge_reactivate"),
]

legacy_urlpatterns = [
    path(str(route.pattern), LegacyKnowledgeRedirectView.as_view(pattern_name=f"core:{route.name}"))
    for route in urlpatterns
]

urlpatterns += [
    path("statistic/", KnowledgeStatisticView.as_view(), name="knowledge_statistic"),
    path("papierkorb/", KnowledgeTrashView.as_view(), name="knowledge_trash"),
    path("<uuid:pk>/loeschen/", KnowledgeDeleteView.as_view(), name="knowledge_delete"),
    path("papierkorb/<uuid:pk>/wiederherstellen/", KnowledgeRestoreView.as_view(), name="knowledge_restore"),
    path("papierkorb/<uuid:pk>/endgueltig-loeschen/", KnowledgePurgeView.as_view(), name="knowledge_purge"),
]
