"""Facility-scoped article search and transactional publication."""

from dataclasses import dataclass
from urllib.parse import urlencode
from uuid import UUID

from django.contrib.postgres.search import SearchQuery, SearchVector
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.signing import BadSignature, dumps, loads
from django.db import transaction
from django.db.models import Case, F, Q, TextField, Value, When
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Coalesce, Lower
from django.forms import BooleanField
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from core.forms.knowledge import KnowledgeArticleForm
from core.models import KnowledgeArticle, KnowledgeArticleRevision
from core.services.compliance.sensitivity import allowed_sensitivities_for_user, user_can_see_field
from core.services.config import block_ordered_dtf_queryset
from core.services.dynamic_data import format_dynamic_display_value, group_display_fields, validate_data_json
from core.services.dynamic_protection import lock_dynamic_protection
from core.services.events.feed import get_time_range
from core.services.field_filters import (
    apply_field_filters,
    field_filter_chips,
    filterable_fields,
    resolve_field_filters,
    without_chip,
)
from core.services.file_vault.encryption import encrypt_dynamic_data, safe_decrypt
from core.services.knowledge_holds import articles_without_hold, assert_article_unheld
from core.services.knowledge_schema import (
    FIELD_TYPES,
    KNOWLEDGE_BODY,
    KNOWLEDGE_CATEGORY,
    KNOWLEDGE_TITLE,
    article_field_supported,
    ensure_knowledge_schema,
    knowledge_category_label,
    knowledge_field_templates,
    knowledge_types,
)
from core.services.list_periods import PERIOD_KEYS, period_date, period_text, period_url_params, resolve_list_period


class KnowledgeConflictError(ValidationError):
    """The article action is based on an outdated state."""


EDITORIAL_STATUSES = {
    "draft": gettext_lazy("Entwurf"),
    "published": gettext_lazy("Veröffentlicht"),
    "revision": gettext_lazy("Entwurf zur veröffentlichten Fassung"),
    "archived": gettext_lazy("Archiviert"),
}


def published_articles(facility, user, *, query="", category=""):
    title = KeyTextTransform(KNOWLEDGE_TITLE, "published_revision__data_json")
    if getattr(user, "facility_id", None) != getattr(facility, "pk", facility) or not getattr(
        user, "is_assistant_or_above", False
    ):
        return KnowledgeArticle.objects.none()
    articles = (
        articles_without_hold(facility)
        .filter(
            deleted_at__isnull=True,
            archived_at__isnull=True,
            published_revision__published_at__isnull=False,
            document_type__sensitivity__in=allowed_sensitivities_for_user(user),
        )
        .select_related("published_revision", "document_type")
        .order_by(title, "pk")
    )
    if category:
        articles = articles.filter(**{f"published_revision__data_json__{KNOWLEDGE_CATEGORY}": category})
    if query := query.strip()[:200]:
        category_key = KeyTextTransform(KNOWLEDGE_CATEGORY, "published_revision__data_json")
        category_label = Case(
            *(When(category_key=slug, then=Value(label)) for slug, label in category_choices(facility).items()),
            default=category_key,
            output_field=TextField(),
        )
        articles = (
            articles.alias(category_key=category_key)
            .alias(
                terms=SearchVector(
                    title,
                    KeyTextTransform(KNOWLEDGE_BODY, "published_revision__data_json"),
                    category_label,
                    config="simple",
                )
            )
            .filter(terms=SearchQuery(query, config="simple"))
        )
    return articles


def category_choices(facility):
    category = next(field for field in knowledge_field_templates(facility) if field.slug == KNOWLEDGE_CATEGORY)
    return {
        option["slug"]: knowledge_category_label(option["slug"], option["label"]) for option in category.options_json
    }


def editorial_fields(document_type, user):
    return [
        field
        for field in filterable_fields(document_type, user)
        if field.slug not in FIELD_TYPES and article_field_supported(field)
    ]


def editorial_type(facility, identifier):
    try:
        identifier = UUID(str(identifier))
    except ValueError:
        return None
    return knowledge_types(facility).filter(pk=identifier).first()


def editorial_field_scopes(facility, user, document_type=None):
    """Filterable article fields per type: the chosen type, or every article type when none is chosen."""
    types = [document_type] if document_type else knowledge_types(facility).order_by("name", "pk")
    return {doc: fields for doc in types if (fields := editorial_fields(doc, user))}


def editorial_scope_fields(scopes):
    return list({field.pk: field for fields in scopes.values() for field in fields}.values())


def editorial_filter_state(facility, params, user, *, today=None):
    categories = category_choices(facility)
    filters = resolve_list_period(params, today=today)
    if query := params.get("q", "")[:150].strip():
        filters["q"] = query
    if (status := params.get("status")) in EDITORIAL_STATUSES:
        filters["status"] = status
    if (category := params.get("category")) in categories:
        filters["category"] = category
    identifier = params.get("doc_type")
    document_type = editorial_type(facility, identifier) if identifier else None
    if document_type is not None:
        filters["doc_type"] = str(document_type.pk)
    scopes = editorial_field_scopes(facility, user, document_type)
    # Field rules need a known type, or none at all; a changed type (origin marker) drops them.
    if (document_type or not identifier) and params.get("f.doc_type_origin") in (
        None,
        "",
        filters.get("doc_type", ""),
    ):
        for doc, fields in scopes.items():
            filters.update(resolve_field_filters(params, doc, user, fields=fields))
    return filters, categories, document_type, scopes


def annotate_editorial_values(articles):
    return articles.alias(
        data_json=Coalesce("draft_revision__data_json", "published_revision__data_json"),
        editorial_title=KeyTextTransform(KNOWLEDGE_TITLE, "data_json"),
        editorial_category=KeyTextTransform(KNOWLEDGE_CATEGORY, "data_json"),
        editorial_updated_at=Coalesce("archived_at", "draft_revision__created_at", "published_revision__created_at"),
    ).annotate(
        editorial_status=Case(
            When(archived_at__isnull=False, then=Value("archived")),
            When(draft_revision__isnull=True, then=Value("published")),
            When(published_revision__isnull=True, then=Value("draft")),
            default=Value("revision"),
        ),
    )


def filtered_editorial_articles(articles, filters, scopes, user):
    articles = annotate_editorial_values(articles)
    if start := period_date(filters.get("date_from")):
        articles = articles.filter(editorial_updated_at__gte=get_time_range(start)[0])
    if end := period_date(filters.get("date_to")):
        articles = articles.filter(editorial_updated_at__lte=get_time_range(end)[1])
    if query := filters.get("q"):
        articles = articles.filter(editorial_title__icontains=query)
    if status := filters.get("status"):
        articles = articles.filter(editorial_status=status)
    if category := filters.get("category"):
        articles = articles.filter(editorial_category=category)
    if doc_type := filters.get("doc_type"):
        articles = articles.filter(document_type_id=doc_type)
    if rules := {key: value for key, value in filters.items() if key.startswith("f.")}:
        # A rule set matches articles of every type that has all its fields.
        slugs = {key[2:].split(".", 1)[0] for key in rules}
        matches = Q(pk__in=[])
        for doc, fields in scopes.items():
            if slugs <= {field.slug for field in fields}:
                matches |= Q(pk__in=apply_field_filters(articles, doc, user, rules).values("pk"))
        articles = articles.filter(matches)
    return articles.order_by(Lower("editorial_title"), "pk")


def editorial_filter_chips(filters, categories, document_type=None, fields=()):
    url = reverse("core:knowledge_editorial")
    chips = []

    def add(key, label, remaining):
        query = urlencode(period_url_params(remaining), doseq=True)
        chips.append({"key": key, "label": label, "remove_url": f"{url}?{query}" if query else url})

    for key, label, value in (
        ("q", _("Suche"), filters.get("q")),
        ("status", _("Status"), EDITORIAL_STATUSES.get(filters.get("status"))),
        ("category", _("Kategorie"), categories.get(filters.get("category"))),
    ):
        if value:
            add(key, f"{label}: {value}", without_chip(filters, [key]))
    if filters.keys() & PERIOD_KEYS:
        add("period", _("Zeitraum: %(period)s") % {"period": period_text(filters)}, without_chip(filters, PERIOD_KEYS))
    if document_type:
        remaining = {key: value for key, value in filters.items() if key != "doc_type" and not key.startswith("f.")}
        add("doc_type", document_type.name, remaining)
    for chip in field_filter_chips(fields, filters):
        add(chip["keys"][0], chip["label"], without_chip(filters, chip["keys"], chip.get("value")))
    return chips


def has_article_value(value):
    """Input worth keeping: blank text, an empty choice and an unticked checkbox are none, ``0`` is.

    Boolean article fields are checkboxes, so ``False`` only says "not ticked".
    """
    if value is False:
        return False
    return bool(value.strip()) if isinstance(value, str) else value not in (None, [], {})


def _articles_with_assignment_values(document_type, slug):
    """Yield the article of every draft or published revision holding a value under ``slug``.

    Older revisions are not looked at: they keep their value, but no form shows it.
    """
    revisions = (
        KnowledgeArticleRevision.objects.for_facility(document_type.facility_id)
        .filter(article__document_type=document_type, data_json__has_key=slug)
        .filter(Q(article__draft_revision_id=F("pk")) | Q(article__published_revision_id=F("pk")))
        .values_list("article_id", "data_json")
    )
    for article_id, values in revisions.iterator():
        if has_article_value(safe_decrypt(values.get(slug), default=True)):
            yield article_id


def article_assignment_has_values(document_type, slug):
    """Such a value blocks removing the assignment (``protect_knowledge_assignment``)."""
    return next(_articles_with_assignment_values(document_type, slug), None) is not None


def article_assignment_value_count(document_type, slug):
    """Number of articles whose values block removing the assignment."""
    return len(set(_articles_with_assignment_values(document_type, slug)))


def article_extra_fields(article, revision, user):
    """Visible extra field values in the form's block order, grouped like the other read views."""
    assignments = list(block_ordered_dtf_queryset(article.document_type))
    entries = {}
    for assignment in assignments:
        field = assignment.field_template
        if (
            field.slug in FIELD_TYPES
            or not field.is_active
            or not field.show_in_read_views
            or not article_field_supported(field)
            or not user_can_see_field(user, article.document_type.sensitivity, field.sensitivity)
        ):
            continue
        value = safe_decrypt(revision.data_json.get(field.slug), default=_("[verschlüsselt]"))
        if has_article_value(value):
            entries[field.slug] = {"label": field.name, "value": format_dynamic_display_value(value, field)}
    return group_display_fields(assignments, entries)


@dataclass(frozen=True)
class ArticleTypeChange:
    form: KnowledgeArticleForm
    lost_fields: tuple[str, ...] = ()
    confirmation: str = ""


def change_article_type(facility, previous, target, data, *, confirmation=""):
    old_form = KnowledgeArticleForm(data, facility=facility, document_type=previous)
    values = {field.name: field.value() for field in old_form.visible_fields()}
    next_form = KnowledgeArticleForm(facility=facility, document_type=target, initial=values)
    prefilled = data.get("__article_fields_prefilled") == "1"
    lost = {}
    for field in old_form.additional_fields:
        if field.name in next_form.fields:
            continue
        changed = field.field.has_changed(field.initial, field.data)
        has_value = has_article_value(values[field.name])
        if (has_value and (changed or prefilled)) or (changed and isinstance(field.field, BooleanField)):
            lost[field.name] = field.label
    if lost:
        claims = [
            str(facility.pk),
            str(previous.pk) if previous else "",
            str(target.pk) if target else "",
            sorted(lost),
        ]
        salt = "knowledge.article-type-change"
        try:
            confirmed = loads(confirmation, salt=salt) == claims
        except BadSignature:
            confirmed = False
        if not confirmed:
            return ArticleTypeChange(
                KnowledgeArticleForm(facility=facility, document_type=previous, initial=values),
                tuple(lost.values()),
                dumps(claims, salt=salt),
            )
    return ArticleTypeChange(next_form)


def _assert_editor(facility_id, user):
    if not getattr(user, "is_lead_or_admin", False) or user.facility_id != facility_id:
        raise PermissionDenied


def _locked_article(facility_id, article_id, expected_revision):
    article = (
        KnowledgeArticle.objects.for_facility(facility_id)
        .select_for_update()
        .filter(pk=article_id, archived_at__isnull=True, deleted_at__isnull=True)
        .first()
    )
    if article is None or article.latest_revision_id != expected_revision:
        raise KnowledgeConflictError(_("Der Artikel wurde inzwischen geändert. Öffnen Sie den aktuellen Stand erneut."))
    assert_article_unheld(article)
    return article


@transaction.atomic
def save_article(facility, user, values, *, article=None, document_type=None, expected_revision=None, publish=False):
    _assert_editor(facility.pk, user)
    if article is None:
        if expected_revision is not None:
            raise KnowledgeConflictError(
                _("Der Artikel wurde inzwischen geändert. Öffnen Sie den aktuellen Stand erneut.")
            )
        if document_type is None:
            document_type = ensure_knowledge_schema(facility)
        else:
            lock_dynamic_protection(facility.pk)
            document_type = knowledge_types(facility).filter(pk=document_type.pk).first()
            if document_type is None:
                raise ValidationError(_("Wählen Sie einen gültigen Dokumentationstyp für diesen Artikel."))
        article = KnowledgeArticle(facility=facility, document_type=document_type, created_by=user)
    else:
        lock_dynamic_protection(facility.pk)
        article = _locked_article(facility.pk, article.pk, expected_revision)

    latest = article.latest_revision
    form = KnowledgeArticleForm(values, facility=facility, revision=latest, document_type=article.document_type)
    if latest:
        # ``values`` holds every field of the submitted form. One that is missing was not
        # offered there or came back since, so its stored value stays (Refs #3374).
        for name in set(latest.data_json) & set(form.fields) - set(values):
            del form.fields[name]
    if not form.is_valid():
        raise ValidationError(_("Die Artikelfelder haben sich geändert. Prüfen Sie Ihre Eingaben."))
    if article._state.adding:
        article.save()
    previous_draft_id = article.draft_revision_id
    old_data = latest.data_json if latest else {}
    data = {key: value for key, value in old_data.items() if key not in form.fields}
    data.update(validate_data_json(article.document_type, form.values, old_data=old_data))
    data = {key: value for key, value in data.items() if has_article_value(value)}
    revision = KnowledgeArticleRevision.objects.create(
        article=article,
        facility=facility,
        created_by=user,
        data_json=encrypt_dynamic_data(article.document_type, data),
        published_at=timezone.now() if publish else None,
    )
    if publish:
        article.draft_revision = None
        article.published_revision = revision
    else:
        article.draft_revision = revision
    article.save(update_fields=["draft_revision", "published_revision"])
    if previous_draft_id is not None:
        article.revisions.filter(pk=previous_draft_id, published_at__isnull=True).delete()
    return article


@transaction.atomic
def archive_article(article, user, *, expected_revision):
    _assert_editor(article.facility_id, user)
    article = _locked_article(article.facility_id, article.pk, expected_revision)
    article.archived_at = timezone.now()
    article.save(update_fields=["archived_at"])
    return article


@transaction.atomic
def reactivate_article(article, user, *, expected_archived_at):
    _assert_editor(article.facility_id, user)
    article = (
        KnowledgeArticle.objects.for_facility(article.facility_id)
        .select_for_update()
        .filter(pk=article.pk, archived_at=expected_archived_at, deleted_at__isnull=True)
        .first()
    )
    if article is None or article.archived_at is None:
        raise KnowledgeConflictError(_("Der Artikel wurde inzwischen geändert. Öffnen Sie den aktuellen Stand erneut."))
    assert_article_unheld(article)
    article.archived_at = None
    article.save(update_fields=["archived_at"])
