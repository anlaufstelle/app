"""Knowledge routes in the core namespace."""

from django.urls import path

from core.views.knowledge import (
    KnowledgeArchiveView,
    KnowledgeArticleView,
    KnowledgeEditorialView,
    KnowledgeEditView,
    KnowledgeHistoryView,
    KnowledgeIndexView,
    KnowledgeReactivateView,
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
