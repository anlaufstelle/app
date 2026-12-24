"""Facility-scoped knowledge articles and their editorial workflow."""

from collections import defaultdict
from datetime import timedelta
from functools import cached_property
from urllib.parse import urlencode
from uuid import UUID

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.core.signing import BadSignature, dumps, loads
from django.db.models import Q
from django.forms import DateTimeField, UUIDField
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views import View
from django.views.decorators.vary import vary_on_headers
from django.views.generic import TemplateView

from core.constants import DEFAULT_PAGE_SIZE, RATELIMIT_MUTATION
from core.forms.dynamic import document_type_label
from core.forms.knowledge import KnowledgeArticleForm, KnowledgeStatisticForm, KnowledgeTypeForm
from core.models import DocumentType, KnowledgeArticleRevision, Settings
from core.services.compliance.sensitivity import allowed_sensitivities_for_user
from core.services.dashboard.quick_templates import apply_template, get_template_for_user
from core.services.dynamic_data import withhold_unoffered_fields
from core.services.facility import ensure_settings_for_facility
from core.services.field_filters import field_filter_controls
from core.services.field_measures import measure_fields
from core.services.knowledge import (
    EDITORIAL_STATUSES,
    KnowledgeConflictError,
    annotate_editorial_values,
    archive_article,
    article_extra_fields,
    category_choices,
    change_article_type,
    editorial_filter_chips,
    editorial_filter_state,
    editorial_scope_fields,
    filtered_editorial_articles,
    published_articles,
    reactivate_article,
    save_article,
)
from core.services.knowledge_deletion import delete_article, pending_article_request, purge_article, restore_article
from core.services.knowledge_holds import articles_without_hold
from core.services.knowledge_markdown import render_article_markdown
from core.services.knowledge_schema import knowledge_types
from core.services.knowledge_statistic import UNCATEGORIZED, get_knowledge_statistic
from core.services.list_columns import list_column_context
from core.services.list_ordering import apply_list_ordering, preserve_ordering, preserve_ordering_links
from core.services.list_periods import period_segments, period_url_params, reversed_period_reasons
from core.services.saved_list_filters import (
    preserve_saved_filter_chips,
    preserve_saved_selection,
    saved_filter_context,
    saved_filter_guard,
)
from core.services.system.settings import get_default_document_type
from core.utils.ratelimit import ratelimit
from core.views._quick_template_choices import render_quick_template_form
from core.views.mixins import AssistantOrAboveRequiredMixin, FacilityAdminRequiredMixin, LeadOrAdminRequiredMixin
from core.views.standard_table import StandardTableMixin


class KnowledgeScopeMixin:
    @cached_property
    def facility(self):
        facility = self.request.current_facility
        if facility is None:
            raise PermissionDenied
        return facility

    def editorial_articles(self):
        return (
            articles_without_hold(self.facility)
            .filter(
                deleted_at__isnull=True,
                document_type__sensitivity__in=allowed_sensitivities_for_user(self.request.user),
            )
            .select_related("draft_revision", "published_revision", "document_type")
        )

    @cached_property
    def facility_settings(self):
        try:
            return self.facility.settings
        except Settings.DoesNotExist:
            ensure_settings_for_facility(self.facility)
            return Settings.objects.get(facility=self.facility)

    def trashed_articles(self):
        return (
            articles_without_hold(self.facility)
            .filter(deleted_at__isnull=False)
            .select_related("draft_revision", "published_revision", "deleted_by")
        )


@method_decorator(vary_on_headers("HX-Request", "HX-Target"), name="get")
class KnowledgeListView(KnowledgeScopeMixin, TemplateView):
    @cached_property
    def is_result_request(self):
        return (
            self.request.headers.get("HX-Request") == "true"
            and self.request.headers.get("HX-Target") == "knowledge-results"
        )

    def get_template_names(self):
        if self.is_result_request:
            return [self.results_template_name]
        return super().get_template_names()

    def get_context_data(self, **kwargs):
        return {
            **super().get_context_data(**kwargs),
            "q": self.request.GET.get("q", "")[:150].strip(),
            "partial": self.is_result_request,
        }


class KnowledgeIndexView(AssistantOrAboveRequiredMixin, KnowledgeListView):
    template_name = "core/knowledge/index.html"
    results_template_name = "core/knowledge/_results.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        q = context["q"]
        by_category = defaultdict(list)
        definitions = category_choices(self.facility)
        category = self.request.GET.get("category", "")
        category = category if category in definitions else ""
        for article in published_articles(self.facility, self.request.user, query=q, category=category):
            by_category[article.published_revision.category].append(article)
        groups = [
            (definitions.get(category, category) or _("Ohne Kategorie"), articles)
            for category, articles in by_category.items()
        ]
        groups.sort(key=lambda group: str(group[0]).casefold())
        for _category, articles in groups:
            articles.sort(key=lambda article: article.published_revision.title.casefold())
        return {
            **context,
            "categories": definitions,
            "category": category,
            "filter_params": {"category": category} if category else {},
            "groups": groups,
            "result_count": sum(len(articles) for _category, articles in groups),
        }


class KnowledgeStatisticView(LeadOrAdminRequiredMixin, KnowledgeScopeMixin, TemplateView):
    template_name = "core/knowledge/statistic.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        categories = category_choices(self.facility)
        categories[UNCATEGORIZED] = _("Ohne Kategorie")
        document_types = {
            str(document_type.pk): document_type_label(document_type)
            for document_type in knowledge_types(self.facility).order_by("name", "pk")
        }
        fields = {field.slug: field for field in measure_fields(knowledge_types(self.facility), self.request.user)}
        form = KnowledgeStatisticForm(
            self.request.GET,
            categories=categories,
            document_types=document_types,
            measures={slug: field.name for slug, field in fields.items()},
        )
        context.update(
            form=form,
            statistic=None,
            back_link={"url": reverse("core:knowledge_editorial"), "label": _("Redaktion")},
        )
        if not form.is_valid():
            form.fields[next(iter(form.errors))].widget.attrs["autofocus"] = True
            return context

        date_from, date_to = form.dates(timezone.localdate())
        statistic = get_knowledge_statistic(
            self.facility,
            date_from,
            date_to,
            categories=categories,
            document_types=document_types,
            category=form.cleaned_data["category"],
            document_type=form.cleaned_data["document_type"],
            measure=fields.get(form.cleaned_data["measure"]),
        )
        return {
            **context,
            "statistic": statistic,
            # The time series shows the sum of a chosen measure, else the number of articles.
            "series": statistic["measure"] or statistic,
            "date_from": statistic["date_from"],
            "date_to": date_to,
        }


def _rendered(article, revision, user):
    html, toc = render_article_markdown(revision.body)
    return {
        "revision": revision,
        "html": html,
        "toc": toc,
        "category": revision.category_label,
        "additional_fields": article_extra_fields(article, revision, user),
    }


class KnowledgeArticleView(AssistantOrAboveRequiredMixin, KnowledgeScopeMixin, TemplateView):
    template_name = "core/knowledge/article.html"

    def get_context_data(self, **kwargs):
        if self.request.user.is_lead_or_admin:
            articles = self.editorial_articles().filter(
                Q(archived_at__isnull=False) | Q(published_revision__published_at__isnull=False)
            )
        else:
            articles = published_articles(self.facility, self.request.user)
        article = get_object_or_404(articles, pk=self.kwargs["pk"])
        revision = article.latest_revision if article.archived_at else article.published_revision
        return {
            **super().get_context_data(**kwargs),
            "article": article,
            **_rendered(article, revision, self.request.user),
        }


class KnowledgeEditorialView(LeadOrAdminRequiredMixin, KnowledgeListView):
    template_name = "core/knowledge/editorial.html"
    results_template_name = "core/knowledge/_editorial_table.html"

    def get(self, request, *args, **kwargs):
        if response := saved_filter_guard(request, "knowledge", load_default=True):
            return response
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        request = self.request
        today = timezone.localdate()
        filters, categories, document_type, scopes = editorial_filter_state(
            self.facility, request.GET, request.user, today=today
        )
        articles = filtered_editorial_articles(self.editorial_articles(), filters, scopes, request.user)
        articles = apply_list_ordering(articles, request, "knowledge")
        page = Paginator(articles, DEFAULT_PAGE_SIZE).get_page(request.GET.get("page"))
        fields = editorial_scope_fields(scopes)
        chips = editorial_filter_chips(filters, categories, document_type, fields)
        preserve_saved_filter_chips(request, preserve_ordering_links(request, chips))
        params = preserve_saved_selection(request, preserve_ordering(request, period_url_params(filters)))
        request.list_ordering_params = params
        segments, period_extra = period_segments(params, base_url=reverse("core:knowledge_editorial"), today=today)
        preserve_saved_filter_chips(request, [*segments, period_extra], url_key="url")
        return {
            **context,
            **list_column_context(request, "knowledge", page),
            **saved_filter_context(request, "knowledge", filters),
            "categories": categories,
            "article_types": knowledge_types(self.facility),
            "document_type": document_type,
            "field_controls": field_filter_controls(fields, filters),
            "field_filter_context": {"entity_type": "knowledge"},
            "status_labels": EDITORIAL_STATUSES,
            "editorial_filters": filters,
            "empty_list_reasons": reversed_period_reasons(filters),
            "period_segments": segments,
            "period_extra": period_extra,
            "filter_panel_open": not filters.get("range") and ("date_from" in filters or "date_to" in filters),
            "list_search_param_pairs": [
                (key, item)
                for key, value in params.items()
                if key != "q"
                for item in (value if isinstance(value, list) else [value])
            ],
            "active_filters": chips,
            "active_filter_count": len(chips),
            "page": page,
            "rows": [
                (
                    article,
                    categories.get(article.latest_revision.category),
                    EDITORIAL_STATUSES[article.editorial_status],
                )
                for article in page
            ],
            "result_count": page.paginator.count,
            "pagination_params": urlencode(params, doseq=True),
        }


def _see_other(view_name, **kwargs):
    response = redirect(view_name, **kwargs)
    response.status_code = 303
    return response


@method_decorator(vary_on_headers("HX-Request", "HX-Target"), name="get")
class KnowledgeEditView(LeadOrAdminRequiredMixin, KnowledgeScopeMixin, View):
    template_name = "core/knowledge/edit.html"

    @cached_property
    def article(self):
        if "pk" not in self.kwargs:
            return None
        articles = self.editorial_articles()
        if self.request.method != "POST":
            articles = articles.filter(archived_at__isnull=True)
        return get_object_or_404(articles, pk=self.kwargs["pk"])

    @cached_property
    def _available_types(self):
        return list(knowledge_types(self.facility)[:2])

    def _selection(self, *, data=None, document_type=None):
        return KnowledgeTypeForm(data, facility=self.facility, initial={"document_type": document_type})

    def _render(
        self, form, *, document_type=None, selection=None, change=None, status=200, current=None, template=None
    ):
        partial = (
            self.request.headers.get("HX-Request") == "true"
            and self.request.headers.get("HX-Target") == "knowledge-editor"
        )
        context = {
            "form": form,
            "article": self.article,
            "current": current,
            "document_type": document_type,
            "type_selection": selection,
            "type_change": change,
        }
        if partial:
            return render(self.request, "core/knowledge/_editor.html", context)
        if not self.article:
            return render_quick_template_form(
                self.request,
                self.template_name,
                context,
                DocumentType.EntityType.KNOWLEDGE,
                applied=template,
                status=status,
            )
        return render(self.request, self.template_name, context, status=status)

    def get(self, request, **kwargs):
        if (
            self.article is None
            and request.headers.get("HX-Request") == "true"
            and request.headers.get("HX-Target") == "knowledge-fields"
        ):
            selection = self._selection(data=request.GET)
            valid = selection.is_valid()
            if request.GET.get("document_type") and not valid:
                return HttpResponseBadRequest()
            document_type = selection.cleaned_data.get("document_type") if valid else None
            form = KnowledgeArticleForm(facility=self.facility, document_type=document_type)
            return render(
                request,
                "core/knowledge/_type_fields.html",
                {"form": form, "document_type": document_type, "type_marker": True},
            )

        revision = self.article.latest_revision if self.article else None
        template = None
        if self.article:
            document_type = self.article.document_type
        else:
            # The editorial list link passes its type filter as ``doc_type``; ``document_type`` is the alias.
            requested = self._selection(
                data={"document_type": request.GET.get("document_type") or request.GET.get("doc_type", "")}
            )
            document_type = requested.cleaned_data["document_type"] if requested.is_valid() else None
            template = get_template_for_user(
                request.user, self.facility, request.GET.get("template"), entity_type=DocumentType.EntityType.KNOWLEDGE
            )
            # A quick template is the more explicit choice and keeps its own type.
            if template:
                document_type = template.document_type
            elif document_type is None and len(self._available_types) == 1:
                document_type = self._available_types[0]
            elif document_type is None and self._available_types:
                document_type = get_default_document_type(
                    self.facility, DocumentType.EntityType.KNOWLEDGE, user=request.user
                )
        selection = (
            self._selection(document_type=document_type)
            if not self.article and len(self._available_types) > 1
            else None
        )
        form = KnowledgeArticleForm(
            facility=self.facility,
            revision=revision,
            document_type=document_type,
            initial=apply_template(template) if template else None,
        )
        return self._render(form, document_type=document_type, selection=selection, template=template)

    def _create_type(self, data, action):
        if len(self._available_types) < 2:
            return (self._available_types[0] if self._available_types else None), None, None

        previous_selection = self._selection(data={"document_type": data.get("__article_fields_type", "")})
        previous = previous_selection.cleaned_data["document_type"] if previous_selection.is_valid() else None
        selection = self._selection(data=data)
        target = selection.cleaned_data["document_type"] if selection.is_valid() else None
        if target is None and action != "keep_type":
            return previous, selection, change_article_type(self.facility, previous, previous, data)
        if action == "keep_type":
            target = previous
            selection = self._selection(document_type=previous)
        if not target or target != previous or action in {"load_fields", "confirm_type", "keep_type"}:
            change = change_article_type(
                self.facility,
                previous,
                target,
                data,
                confirmation=data.get("__article_type_confirmation", "") if action == "confirm_type" else "",
            )
            loaded_type = previous if change.lost_fields else target
            return loaded_type, selection, change
        return target, selection, None

    # The limit stays outermost so TestRateLimitOnAllMutations can prove it; a vary
    # wrapper around dispatch would hide it. Vary is applied per handler instead.
    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    @method_decorator(vary_on_headers("HX-Request", "HX-Target"))
    def post(self, request, **kwargs):
        article = self.article
        action = request.POST.get("action", "draft")
        saves_article = action in {"draft", "publish"}
        if not saves_article and (article or action not in {"load_fields", "confirm_type", "keep_type"}):
            return HttpResponseBadRequest()
        selection = None
        if article:
            document_type = article.document_type
        else:
            document_type, selection, change = self._create_type(request.POST, action)
            if change is not None:
                return self._render(
                    change.form,
                    document_type=document_type,
                    selection=selection,
                    change=change,
                    status=400 if saves_article else 200,
                )
        if not saves_article:
            return HttpResponseBadRequest()
        form = KnowledgeArticleForm(
            request.POST,
            facility=self.facility,
            revision=article.latest_revision if article else None,
            document_type=document_type,
        )
        if article:
            withhold_unoffered_fields(form)
        if article and article.archived_at:
            return self._render(form, document_type=document_type, status=409, current=article)
        if not form.is_valid():
            return self._render(form, document_type=document_type, selection=selection, status=400)
        try:
            article = save_article(
                self.facility,
                request.user,
                form.values,
                article=article,
                document_type=document_type,
                expected_revision=form.cleaned_data["revision"],
                publish=action == "publish",
            )
        except KnowledgeConflictError as exc:
            current = self.editorial_articles().filter(pk=article.pk).first() if article else None
            if current is None:
                form.add_error(None, exc)
            return self._render(form, document_type=document_type, selection=selection, status=409, current=current)
        except ValidationError as exc:
            form.add_error(None, exc)
            return self._render(form, document_type=document_type, selection=selection, status=400)
        if action == "publish":
            messages.success(request, _("Artikel veröffentlicht."))
            return _see_other("core:knowledge_detail", pk=article.pk)
        messages.success(request, _("Entwurf gespeichert."))
        return _see_other("core:knowledge_edit", pk=article.pk)


class KnowledgeHistoryView(LeadOrAdminRequiredMixin, KnowledgeScopeMixin, TemplateView):
    template_name = "core/knowledge/history.html"

    def get_context_data(self, **kwargs):
        article = get_object_or_404(self.editorial_articles(), pk=self.kwargs["pk"])
        history = (
            KnowledgeArticleRevision.objects.for_facility(self.facility)
            .filter(article=article, published_at__isnull=False)
            .select_related("created_by")
            .order_by("-published_at", "-id")
        )
        raw = self.request.GET.get("version")
        if raw:
            try:
                version = UUID(raw)
            except ValueError as exc:
                raise Http404 from exc
            revision = get_object_or_404(history, pk=version)
        else:
            revision = (
                article.latest_revision
                if article.archived_at
                else (article.published_revision or article.latest_revision)
            )
        return {
            **super().get_context_data(**kwargs),
            "article": article,
            "history": history,
            **_rendered(article, revision, self.request.user),
        }


class KnowledgeArchiveView(LeadOrAdminRequiredMixin, KnowledgeScopeMixin, View):
    template_name = "core/knowledge/archive.html"

    def _render(self, article, *, status=200, conflict=False):
        return render(self.request, self.template_name, {"article": article, "conflict": conflict}, status=status)

    def get(self, request, pk):
        article = get_object_or_404(self.editorial_articles(), pk=pk, archived_at__isnull=True)
        return self._render(article)

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, pk):
        article = get_object_or_404(self.editorial_articles(), pk=pk)
        try:
            revision = UUIDField().clean(request.POST.get("revision"))
        except ValidationError:
            return HttpResponseBadRequest()
        try:
            archive_article(article, request.user, expected_revision=revision)
        except KnowledgeConflictError:
            return self._render(get_object_or_404(self.editorial_articles(), pk=pk), status=409, conflict=True)
        except ValidationError as exc:
            messages.error(request, exc.message)
        else:
            messages.success(request, _("Artikel archiviert."))
        return _see_other("core:knowledge_editorial")


class KnowledgeReactivateView(LeadOrAdminRequiredMixin, KnowledgeScopeMixin, View):
    template_name = "core/knowledge/reactivate.html"

    def get(self, request, pk):
        article = get_object_or_404(self.editorial_articles(), pk=pk)
        return render(request, self.template_name, {"article": article})

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, pk):
        article = get_object_or_404(self.editorial_articles(), pk=pk)
        try:
            archived_at = DateTimeField().clean(request.POST.get("archived_at"))
        except ValidationError:
            return HttpResponseBadRequest()
        try:
            reactivate_article(article, request.user, expected_archived_at=archived_at)
        except ValidationError as exc:
            messages.error(request, exc.message)
        else:
            messages.success(request, _("Artikel reaktiviert."))
        return _see_other("core:knowledge_editorial")


def _action_token(request, action, *values):
    return dumps([request.user.pk, action, *map(str, values)], salt="knowledge-delete")


def _confirmed(request, action, *values):
    try:
        snapshot = loads(request.POST.get("token", ""), salt="knowledge-delete", max_age=900)
    except BadSignature:
        return False
    return snapshot == [request.user.pk, action, *map(str, values)]


class KnowledgeDeleteView(LeadOrAdminRequiredMixin, KnowledgeScopeMixin, View):
    def _render(self, request, article, requires_approval, *, status=200, error=""):
        cancel_route = "core:knowledge_detail" if article.archived_at else "core:knowledge_edit"
        pending = pending_article_request(article)
        heading = _("Artikel-Löschantrag") if requires_approval or pending else _("In den Papierkorb verschieben")
        return render(
            request,
            "core/knowledge/delete_confirm.html",
            {
                "article": article,
                "requires_approval": requires_approval,
                "pending": pending,
                "heading": heading,
                "action_token": _action_token(
                    request, "trash", article.pk, article.latest_revision_id, article.archived_at, requires_approval
                ),
                "cancel_route": cancel_route,
                "reason": request.POST.get("reason", ""),
                "error": error,
            },
            status=status,
        )

    def get(self, request, pk):
        article = get_object_or_404(self.editorial_articles(), pk=pk)
        return self._render(request, article, self.facility_settings.knowledge_deletion_requires_approval)

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, pk):
        article = get_object_or_404(self.editorial_articles(), pk=pk)
        requires_approval = self.facility_settings.knowledge_deletion_requires_approval
        if not _confirmed(request, "trash", pk, article.latest_revision_id, article.archived_at, requires_approval):
            return self._render(
                request,
                article,
                requires_approval,
                status=409,
                error=_(
                    "Die Bestätigung ist abgelaufen oder der Artikel wurde geändert. Prüfen Sie die Aktion erneut."
                ),
            )
        try:
            delete_article(
                article, request.user, requires_approval=requires_approval, reason=request.POST.get("reason", "")
            )
        except KnowledgeConflictError as exc:
            messages.error(request, exc.message)
            return _see_other("core:knowledge_delete", pk=pk)
        except ValidationError as exc:
            return self._render(request, article, requires_approval, status=400, error=exc.message)

        if requires_approval:
            messages.success(
                request, _("Artikel-Löschantrag gestellt. Eine zweite berechtigte Person muss entscheiden.")
            )
            return _see_other("core:deletion_request_list")
        messages.success(request, _("Artikel in den Papierkorb verschoben."))
        return _see_other("core:knowledge_editorial")


class KnowledgeTrashView(FacilityAdminRequiredMixin, KnowledgeScopeMixin, StandardTableMixin, TemplateView):
    template_name = "core/knowledge/trash.html"

    table_kind = "knowledge_trash"
    search_fields = ["draft_revision__title", "published_revision__title"]

    def get_context_data(self, **kwargs):
        days = self.facility_settings.knowledge_trash_days
        articles = annotate_editorial_values(self.trashed_articles()).order_by("-deleted_at", "pk")
        page = self.paginate(self.table_queryset(articles), self.request)
        rows = []
        for article in page:
            try:
                deadline = article.deleted_at + timedelta(days=days)
            except OverflowError:
                deadline = None
            rows.append((article, EDITORIAL_STATUSES[article.editorial_status], deadline))
        return {**super().get_context_data(**kwargs), **self.table_context(page), "page": page, "rows": rows}


class KnowledgeRestoreView(FacilityAdminRequiredMixin, KnowledgeScopeMixin, View):
    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, pk):
        article = get_object_or_404(self.trashed_articles(), pk=pk)
        try:
            deleted_at = DateTimeField().clean(request.POST.get("deleted_at"))
        except ValidationError:
            return HttpResponseBadRequest()
        try:
            article = restore_article(article, request.user, expected_deleted_at=deleted_at)
        except ValidationError as exc:
            messages.error(request, exc.message)
            return _see_other("core:knowledge_trash")
        messages.success(request, _("Artikel wiederhergestellt."))
        route = "knowledge_detail" if article.archived_at or article.published_revision_id else "knowledge_edit"
        return _see_other(f"core:{route}", pk=pk)


class KnowledgePurgeView(FacilityAdminRequiredMixin, KnowledgeScopeMixin, View):
    def get(self, request, pk):
        article = get_object_or_404(self.trashed_articles(), pk=pk)
        return render(
            request,
            "core/knowledge/delete_confirm.html",
            {
                "article": article,
                "action_token": _action_token(request, "purge", pk, article.deleted_at),
                "purge": True,
                "heading": _("Artikel endgültig löschen"),
            },
        )

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, pk):
        article = get_object_or_404(self.trashed_articles(), pk=pk)
        if not _confirmed(request, "purge", pk, article.deleted_at):
            messages.error(request, _("Die Bestätigung ist abgelaufen oder der Papierkorbeintrag wurde geändert."))
            return _see_other("core:knowledge_purge", pk=pk)
        try:
            purge_article(article, request.user, expected_deleted_at=article.deleted_at)
        except ValidationError as exc:
            messages.error(request, exc.message)
        else:
            messages.success(request, _("Artikel endgültig gelöscht."))
        return _see_other("core:knowledge_trash")
