"""Read and administer secured article versions within their facility."""

from uuid import UUID

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponseNotFound
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import ListView

from core.constants import DEFAULT_PAGE_SIZE, RATELIMIT_MUTATION
from core.forms.legal_holds import ArticleHoldForm, HoldDismissalForm
from core.models import AuditLog, KnowledgeArticle
from core.retention.legal_holds import create_hold_for_target, dismiss_legal_hold, legal_hold_enabled
from core.services.audit import audit_retention_decision
from core.services.knowledge_holds import ARTICLE_HOLD, article_holds, held_field_values
from core.utils.ratelimit import ratelimit
from core.views.facility_legal_holds import attach_hold_target_links
from core.views.knowledge import KnowledgeScopeMixin
from core.views.mixins import FacilityAdminRequiredMixin
from core.views.standard_table import StandardTableMixin


class KnowledgeHoldListView(FacilityAdminRequiredMixin, KnowledgeScopeMixin, StandardTableMixin, ListView):
    template_name = "core/knowledge/hold_list.html"
    paginate_by = DEFAULT_PAGE_SIZE

    table_kind = "knowledge_holds"
    search_fields = ["target_id"]

    def get_queryset(self):
        return self.table_queryset(article_holds(self.facility).order_by("review_on", "pk"))

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        attach_hold_target_links(context["object_list"], self.request)
        return {**context, **self.table_context(context["page_obj"])}


@method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True), name="post")
class KnowledgeHoldView(FacilityAdminRequiredMixin, KnowledgeScopeMixin, View):
    template_name = "core/knowledge/hold.html"

    def _article(self, pk, *, lock=False):
        articles = KnowledgeArticle.objects.for_facility(self.facility)
        if lock:
            articles = articles.select_for_update()
        return get_object_or_404(articles, pk=pk)

    def _active_hold(self, article):
        return article_holds(self.facility).filter(target_id=article.pk).first()

    def _render(self, article, *, hold=None, form=None, status=200):
        context = {"article_id": article.pk, "hold": hold}
        if hold is None:
            if not legal_hold_enabled(self.facility, ARTICLE_HOLD, settings=self.facility_settings):
                return HttpResponseNotFound()
            context["form"] = form if form is not None else ArticleHoldForm()
        else:
            revisions = article.revisions.defer("data_json").order_by("-created_at", "-pk")
            context["page_obj"] = Paginator(revisions, DEFAULT_PAGE_SIZE).get_page(self.request.GET.get("page"))
            context["dismiss_form"] = form if form is not None else HoldDismissalForm()
        return render(self.request, self.template_name, context, status=status)

    @transaction.atomic
    def get(self, request, pk):
        article = self._article(pk, lock=True)
        hold = self._active_hold(article)
        if hold is None or "version" not in request.GET:
            return self._render(article, hold=hold)
        try:
            version_id = UUID(request.GET["version"])
        except ValueError as exc:
            raise Http404 from exc
        revision = get_object_or_404(article.revisions, pk=version_id)
        audit_retention_decision(
            self.facility,
            target_type=ARTICLE_HOLD,
            target_id=pk,
            action=AuditLog.Action.LEGAL_HOLD,
            category="legal_hold_version_read",
            user=request.user,
            hold_id=str(hold.pk),
            revision_id=str(revision.pk),
        )
        return render(
            request,
            self.template_name,
            {
                "article_id": article.pk,
                "hold": hold,
                "selected_revision": revision,
                "fields": held_field_values(hold.article_schema, revision, request.user, article),
            },
        )

    def post(self, request, pk):
        article = self._article(pk)
        form = ArticleHoldForm(request.POST)
        if not form.is_valid():
            return self._render(article, form=form, status=400)
        try:
            create_hold_for_target(
                self.facility, target_type=ARTICLE_HOLD, target_id=pk, user=request.user, **form.cleaned_data
            )
        except ValidationError as exc:
            form.add_error(None, exc)
            return self._render(article, form=form, status=409)
        except IntegrityError as exc:
            if getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None) != "unique_active_legal_hold":
                raise
        return redirect("core:knowledge_hold", pk=pk)


@method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True), name="post")
class KnowledgeHoldDismissView(KnowledgeHoldView):
    http_method_names = ["post"]

    def post(self, request, pk, hold_pk):
        article = self._article(pk)
        hold = get_object_or_404(article_holds(self.facility), pk=hold_pk, target_id=pk)
        form = HoldDismissalForm(request.POST)
        if not form.is_valid():
            return self._render(article, hold=hold, form=form, status=400)
        try:
            dismiss_legal_hold(hold, request.user, **form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
            return self._render(article, hold=hold, form=form, status=409)
        messages.success(request, _("Legal Hold wurde aufgehoben. Der Artikel liegt im Archiv."))
        return redirect("core:knowledge_hold_list")
