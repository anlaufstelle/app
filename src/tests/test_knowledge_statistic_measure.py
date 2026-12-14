"""Measure selection of the article statistic: sums and averages of number fields (Refs #3032)."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import translation

from core.forms.knowledge import KnowledgeStatisticForm
from core.models import (
    DocumentType,
    DocumentTypeField,
    FieldTemplate,
    KnowledgeArticle,
    KnowledgeArticleRevision,
    Settings,
    User,
)
from core.retention.legal_holds import create_hold_for_target
from core.services.field_measures import format_measure_value, measure_fields
from core.services.knowledge import archive_article, save_article
from core.services.knowledge_schema import assign_knowledge_core_fields, ensure_knowledge_schema

pytestmark = pytest.mark.django_db

DAY = datetime(2025, 3, 10, 9, tzinfo=UTC)
QUERY = {"period": "custom", "date_from": "2025-03-01", "date_to": "2025-03-31"}


@pytest.fixture
def minutes(facility):
    return FieldTemplate.objects.create(
        facility=facility, name="Erstellungsdauer in Minuten", field_type="number", is_filterable=True
    )


@pytest.fixture
def article_type(facility, minutes):
    document_type = ensure_knowledge_schema(facility)
    DocumentTypeField.objects.create(document_type=document_type, field_template=minutes, sort_order=3)
    return document_type


def _knowledge_type(facility, name, *fields):
    document_type = DocumentType.objects.create(
        facility=facility, entity_type=DocumentType.EntityType.KNOWLEDGE, name=name
    )
    assign_knowledge_core_fields(document_type)
    for position, field in enumerate(fields, start=3):
        DocumentTypeField.objects.create(document_type=document_type, field_template=field, sort_order=position)
    return document_type


def _publish(facility, user, document_type, minutes, value, *, category="checklisten", day=DAY, article=None):
    values = {"artikel-titel": "Anleitung", "artikel-kategorie": category, "artikel-inhalt": "Text"}
    if value is not None:
        values[minutes.slug] = str(value)
    article = save_article(
        facility,
        user,
        values,
        publish=True,
        article=article,
        document_type=document_type,
        expected_revision=article.latest_revision_id if article else None,
    )
    KnowledgeArticleRevision.objects.filter(pk=article.published_revision_id).update(published_at=day)
    return article


def _statistic(client, user, measure, **extra):
    client.force_login(user)
    response = client.get(reverse("core:knowledge_statistic"), {**QUERY, "measure": measure.slug, **extra})
    assert response.status_code == 200
    return response


def _rows(rows):
    return {row.label: (row.articles, row.with_value, row.sum, row.average) for row in rows}


def _tile(response, testid):
    content = response.content.decode()
    start = content.index(f'data-testid="{testid}"')
    return content[content.index(">", start) + 1 : content.index("</", start)].strip()


def test_sum_average_and_value_count_split_by_category_type_author_and_day(
    client, facility, lead_user, admin_user, minutes, article_type
):
    admin_user.display_name = "Artikelautorin"
    admin_user.save(update_fields=["display_name"])
    guide = _knowledge_type(facility, "Anleitung", minutes)
    _publish(facility, lead_user, article_type, minutes, 10, category="checklisten")
    _publish(
        facility, admin_user, article_type, minutes, 20, category="ablaeufe", day=datetime(2025, 3, 11, tzinfo=UTC)
    )
    _publish(facility, admin_user, guide, minutes, None, category="checklisten")

    statistic = _statistic(client, lead_user, minutes).context["statistic"]

    assert statistic["total"] == 3
    measure = statistic["measure"]
    assert (measure["sum"], measure["average"], measure["with_value"]) == (30, 15, 2)
    assert isinstance(measure["average"], Decimal)
    assert _rows(measure["by_category"]) == {"Checklisten": (2, 1, 10, 10), "Abläufe": (1, 1, 20, 20)}
    by_type = _rows(measure["by_document_type"])
    assert by_type[article_type.name] == (2, 2, 30, 15)
    assert by_type["Anleitung"] == (1, 0, None, None)
    authors = _rows(statistic["by_author"])
    assert authors["testlead"] == (1, 1, 10, 10)
    assert authors["Artikelautorin"] == (2, 1, 20, 20)
    assert measure["trend"][:3] == [(date(2025, 3, 1), 0), (date(2025, 3, 2), 0), (date(2025, 3, 3), 0)]
    trend = dict(measure["trend"])
    assert trend[date(2025, 3, 10)] == 10
    assert trend[date(2025, 3, 11)] == 20
    assert sum(trend.values()) == 30
    assert measure["trend_max"] == 20


def test_page_without_measure_keeps_the_existing_shape_and_lists_authors(client, facility, lead_user, article_type):
    _publish(facility, lead_user, article_type, None, None)
    client.force_login(lead_user)

    response = client.get(reverse("core:knowledge_statistic"), QUERY)

    statistic = response.context["statistic"]
    assert statistic["measure"] is None
    assert all(len(row) == 2 for key in ("by_category", "by_document_type") for row in statistic[key])
    assert [(row.label, row.articles, row.sum, row.average) for row in statistic["by_author"]] == [
        ("testlead", 1, None, None)
    ]
    content = response.content.decode()
    assert "Nach Autor/in" in content
    assert 'data-testid="article-statistic-total"' in content
    assert "article-statistic-measure-sum" not in content


def test_later_version_value_counts_but_first_publication_dates_it(client, facility, lead_user, minutes, article_type):
    article = _publish(facility, lead_user, article_type, minutes, 10)
    _publish(facility, lead_user, article_type, minutes, 45, article=article, day=datetime(2025, 5, 2, tzinfo=UTC))

    statistic = _statistic(client, lead_user, minutes).context["statistic"]

    assert statistic["total"] == 1
    assert statistic["measure"]["sum"] == 45
    assert dict(statistic["measure"]["trend"])[date(2025, 3, 10)] == 45
    later = client.get(
        reverse("core:knowledge_statistic"),
        {"period": "custom", "date_from": "2025-05-01", "date_to": "2025-05-31", "measure": minutes.slug},
    )
    assert later.context["statistic"]["total"] == 0
    assert later.context["statistic"]["measure"]["sum"] is None


def test_recategorized_article_keeps_count_and_sum_in_one_row(client, facility, lead_user, minutes, article_type):
    article = _publish(facility, lead_user, article_type, minutes, 10, category="checklisten")
    _publish(
        facility,
        lead_user,
        article_type,
        minutes,
        30,
        category="ablaeufe",
        article=article,
        day=datetime(2025, 4, 1, tzinfo=UTC),
    )

    statistic = _statistic(client, lead_user, minutes).context["statistic"]

    assert _rows(statistic["measure"]["by_category"]) == {"Checklisten": (1, 1, 30, 30)}
    assert statistic["by_category"] == [("Checklisten", 1)]
    filtered = _statistic(client, lead_user, minutes, category="checklisten").context["statistic"]
    assert (filtered["total"], filtered["measure"]["sum"]) == (1, 30)
    assert _statistic(client, lead_user, minutes, category="ablaeufe").context["statistic"]["total"] == 0


def test_values_that_are_no_numbers_and_zero(client, facility, lead_user, minutes, article_type):
    zero = _publish(facility, lead_user, article_type, minutes, 0)
    text = _publish(facility, lead_user, article_type, minutes, 7)
    flag = _publish(facility, lead_user, article_type, minutes, 7)
    nested = _publish(facility, lead_user, article_type, minutes, 7)
    for article, bad in ((text, "viel"), (flag, True), (nested, [3])):
        revision = article.published_revision
        revision.data_json[minutes.slug] = bad
        revision.save(update_fields=["data_json"])
    _publish(facility, lead_user, article_type, minutes, 4)

    measure = _statistic(client, lead_user, minutes).context["statistic"]["measure"]

    assert zero.published_revision.data_json[minutes.slug] == 0
    assert (measure["sum"], measure["with_value"], measure["average"]) == (4, 2, 2)


def test_measure_without_any_value_shows_no_sum_and_no_error(client, facility, lead_user, minutes, article_type):
    _publish(facility, lead_user, article_type, minutes, None)
    _publish(facility, lead_user, article_type, minutes, None)

    response = _statistic(client, lead_user, minutes)

    measure = response.context["statistic"]["measure"]
    assert (measure["sum"], measure["average"], measure["with_value"]) == (None, None, 0)
    assert _tile(response, "article-statistic-measure-with-value") == "0 von 2"
    assert _tile(response, "article-statistic-measure-sum") == "—"
    assert _tile(response, "article-statistic-measure-average") == "—"
    assert not response.context["form"].errors


def test_measure_of_another_type_than_the_type_filter_gives_zero_of_n(
    client, facility, lead_user, minutes, article_type
):
    other_minutes = FieldTemplate.objects.create(
        facility=facility, name="Prüfaufwand", field_type="number", is_filterable=True
    )
    guide = _knowledge_type(facility, "Anleitung", other_minutes)
    _publish(facility, lead_user, article_type, minutes, 12)
    _publish(facility, lead_user, guide, other_minutes, 5)

    response = _statistic(client, lead_user, other_minutes, document_type=article_type.pk)

    assert not response.context["form"].errors
    assert _tile(response, "article-statistic-measure-with-value") == "0 von 1"
    assert response.context["statistic"]["measure"]["sum"] is None
    matching = _statistic(client, lead_user, other_minutes, document_type=guide.pk)
    assert _tile(matching, "article-statistic-measure-with-value") == "1 von 1"


def test_unknown_measure_is_a_form_error(client, facility, lead_user, minutes, article_type):
    client.force_login(lead_user)
    for value in ("unknown-slug", "-", minutes.slug.upper() + "x"):
        response = client.get(reverse("core:knowledge_statistic"), {**QUERY, "measure": value})
        assert response.context["form"].has_error("measure")
        assert response.context["statistic"] is None
        assert b'aria-invalid="true"' in response.content
    assert not client.get(reverse("core:knowledge_statistic"), {**QUERY, "measure": ""}).context["form"].errors


def test_measure_choices_follow_the_filter_rule_and_list_each_field_once(
    client, facility, other_facility, lead_user, minutes, article_type
):
    second = _knowledge_type(facility, "Anleitung", minutes)
    no_filter = FieldTemplate.objects.create(
        facility=facility, name="Ohne Haken", field_type="number", is_filterable=False
    )
    inactive = FieldTemplate.objects.create(
        facility=facility, name="Inaktiv", field_type="number", is_filterable=True, is_active=False
    )
    secret = FieldTemplate.objects.create(
        facility=facility, name="Verschlüsselt", field_type="number", is_filterable=True, is_encrypted=True
    )
    text = FieldTemplate.objects.create(facility=facility, name="Text", field_type="text", is_filterable=True)
    foreign = FieldTemplate.objects.create(
        facility=other_facility, name="Fremd", field_type="number", is_filterable=True
    )
    on_other_type = FieldTemplate.objects.create(
        facility=facility, name="Nur am Handbuch", field_type="number", is_filterable=True
    )
    _knowledge_type(facility, "Handbuch", on_other_type)
    for field in (no_filter, inactive, secret, text):
        DocumentTypeField.objects.create(document_type=second, field_template=field, sort_order=9)
    # Assigning another facility's template is refused by validation; a stray row must still stay out.
    DocumentTypeField.objects.bulk_create(
        [DocumentTypeField(document_type=second, field_template=foreign, sort_order=9)]
    )
    event_type = DocumentType.objects.create(facility=facility, name="Kontakt")
    event_only = FieldTemplate.objects.create(
        facility=facility, name="Nur Ereignis", field_type="number", is_filterable=True
    )
    DocumentTypeField.objects.create(document_type=event_type, field_template=event_only)

    fields = measure_fields(DocumentType.objects.filter(entity_type="knowledge", facility=facility), lead_user)

    assert [field.name for field in fields] == ["Erstellungsdauer in Minuten", "Nur am Handbuch"]
    client.force_login(lead_user)
    form = client.get(reverse("core:knowledge_statistic")).context["form"]
    assert list(form.fields["measure"].choices) == [
        ("", "Anzahl Artikel"),
        (minutes.slug, "Erstellungsdauer in Minuten"),
        (on_other_type.slug, "Nur am Handbuch"),
    ]
    assert str(form["measure"].label) == "Kennzahl"
    typed = client.get(reverse("core:knowledge_statistic"), {"document_type": article_type.pk}).context["form"]
    assert [value for value, _ in typed.fields["measure"].choices] == ["", minutes.slug, on_other_type.slug]


def test_number_field_of_another_facility_is_neither_offered_nor_evaluated(
    client, facility, other_facility, lead_user, minutes, article_type
):
    foreign_field = FieldTemplate.objects.create(
        facility=other_facility, name="Fremdfeld Wegezeit", field_type="number", is_filterable=True
    )
    foreign_type = _knowledge_type(other_facility, "Fremdtyp", foreign_field)
    foreign_owner = User.objects.create_user(
        username="foreign-measure-owner", role=User.Role.LEAD, facility=other_facility
    )
    # Short numbers can also occur in the page's UUIDs and CSRF tokens.
    foreign_value = 7_392_581_406_271
    _publish(other_facility, foreign_owner, foreign_type, foreign_field, foreign_value)
    _publish(facility, lead_user, article_type, minutes, 5)
    assert foreign_field.slug != minutes.slug
    client.force_login(lead_user)
    url = reverse("core:knowledge_statistic")

    own = client.get(url, QUERY)
    assert [value for value, _ in own.context["form"].fields["measure"].choices] == ["", minutes.slug]
    assert b"Fremdfeld" not in own.content
    assert b"Fremdtyp" not in own.content

    refused = client.get(url, {**QUERY, "measure": foreign_field.slug})
    assert refused.context["form"].has_error("measure")
    assert refused.context["statistic"] is None
    assert b"Fremdfeld" not in refused.content
    assert 'data-testid="article-statistic-measure-sum"' not in refused.content.decode()

    measured = _statistic(client, lead_user, minutes)
    assert measured.context["statistic"]["total"] == 1
    assert measured.context["statistic"]["measure"]["sum"] == 5
    assert _tile(measured, "article-statistic-measure-sum") == "5"
    assert b"Fremdfeld" not in measured.content
    for response in (own, refused, measured):
        assert str(foreign_value).encode() not in response.content
        assert format_measure_value(foreign_value).encode() not in response.content


def test_new_number_field_appears_without_further_setup(client, facility, lead_user, minutes, article_type):
    extra = FieldTemplate.objects.create(facility=facility, name="Wegezeit", field_type="number", is_filterable=True)
    client.force_login(lead_user)
    assert extra.slug not in [
        v for v, _ in client.get(reverse("core:knowledge_statistic")).context["form"].fields["measure"].choices
    ]
    DocumentTypeField.objects.create(document_type=article_type, field_template=extra, sort_order=4)
    assert extra.slug in [
        v for v, _ in client.get(reverse("core:knowledge_statistic")).context["form"].fields["measure"].choices
    ]


def test_form_accepts_only_given_measures():
    form = KnowledgeStatisticForm({"measure": "x"}, categories={}, document_types={}, measures={"x": "Dauer"})
    assert form.is_valid()
    assert form.cleaned_data["measure"] == "x"
    assert not KnowledgeStatisticForm(
        {"measure": "y"}, categories={}, document_types={}, measures={"x": "Dauer"}
    ).is_valid()
    assert not KnowledgeStatisticForm({"measure": "x"}, categories={}, document_types={}).is_valid()


def test_held_article_is_missing_from_sums_too(
    client, facility, lead_user, admin_user, settings_obj, minutes, article_type
):
    held = _publish(facility, lead_user, article_type, minutes, 100)
    _publish(facility, lead_user, article_type, minutes, 5)
    Settings.objects.for_facility(facility).update(legal_hold_article_enabled=True)
    create_hold_for_target(
        facility,
        target_type="KnowledgeArticle",
        target_id=held.pk,
        user=admin_user,
        reason="AZ 12",
        review_on=date(2030, 1, 1),
    )

    statistic = _statistic(client, lead_user, minutes).context["statistic"]

    assert statistic["total"] == 1
    assert (statistic["measure"]["sum"], statistic["measure"]["with_value"]) == (5, 1)
    assert dict(statistic["measure"]["trend"])[date(2025, 3, 10)] == 5
    assert sum(row.articles for row in statistic["by_author"]) == 1


def test_deleted_article_and_other_facility_are_missing_from_sums(
    client, facility, lead_user, minutes, article_type, foreign_knowledge_article
):
    gone = _publish(facility, lead_user, article_type, minutes, 100)
    KnowledgeArticle.objects.filter(pk=gone.pk).update(deleted_at=datetime(2025, 4, 1, tzinfo=UTC))
    _publish(facility, lead_user, article_type, minutes, 5)
    KnowledgeArticleRevision.objects.filter(pk=foreign_knowledge_article.published_revision_id).update(published_at=DAY)

    statistic = _statistic(client, lead_user, minutes).context["statistic"]

    assert (statistic["total"], statistic["measure"]["sum"]) == (1, 5)


def test_archived_article_counts_with_its_value_like_in_the_count(client, facility, lead_user, minutes, article_type):
    archived = _publish(facility, lead_user, article_type, minutes, 100)
    archive_article(archived, lead_user, expected_revision=archived.latest_revision_id)
    _publish(facility, lead_user, article_type, minutes, 5)
    assert KnowledgeArticle.objects.get(pk=archived.pk).archived_at is not None

    statistic = _statistic(client, lead_user, minutes).context["statistic"]

    assert statistic["total"] == 2
    measure = statistic["measure"]
    assert (measure["sum"], measure["average"], measure["with_value"]) == (105, Decimal("52.5"), 2)
    assert _rows(measure["by_category"])["Checklisten"] == (2, 2, 105, Decimal("52.5"))


def test_article_without_a_published_version_counts_but_has_no_value(
    client, facility, lead_user, minutes, article_type
):
    orphan = _publish(facility, lead_user, article_type, minutes, 100)
    KnowledgeArticle.objects.filter(pk=orphan.pk).update(published_revision=None)
    _publish(facility, lead_user, article_type, minutes, 5)

    response = _statistic(client, lead_user, minutes)

    statistic = response.context["statistic"]
    assert statistic["total"] == 2
    measure = statistic["measure"]
    assert (measure["sum"], measure["average"], measure["with_value"]) == (5, 5, 1)
    assert _rows(measure["by_category"])["Checklisten"] == (2, 1, 5, 5)
    assert _tile(response, "article-statistic-measure-with-value") == "1 von 2"


def test_authors_without_account_in_the_facility_share_one_dash_row(
    client, facility, lead_user, admin_user, second_facility_user, minutes, article_type
):
    mine = _publish(facility, lead_user, article_type, minutes, 10)
    foreign = _publish(facility, lead_user, article_type, minutes, 20)
    deleted = _publish(facility, lead_user, article_type, minutes, 30)
    system = _publish(facility, lead_user, article_type, minutes, 40)
    KnowledgeArticle.objects.filter(pk=foreign.pk).update(created_by=second_facility_user)
    KnowledgeArticle.objects.filter(pk=deleted.pk).update(created_by=None)
    system_account = User.objects.create_user(username="system-admin", role=User.Role.FACILITY_ADMIN, facility=None)
    KnowledgeArticle.objects.filter(pk=system.pk).update(created_by=system_account)

    authors = _rows(_statistic(client, lead_user, minutes).context["statistic"]["by_author"])

    assert authors == {"testlead": (1, 1, 10, 10), "—": (3, 3, 90, 30)}
    assert mine.created_by == lead_user
    assert "second" not in str(authors) and "system" not in str(authors)
    plain = client.get(reverse("core:knowledge_statistic"), QUERY).context["statistic"]["by_author"]
    assert {row.label: row.articles for row in plain} == {"testlead": 1, "—": 3}


def test_two_accounts_with_the_same_name_stay_two_rows(client, facility, lead_user, admin_user, minutes, article_type):
    for user in (lead_user, admin_user):
        user.display_name = "Alex"
        user.save(update_fields=["display_name"])
        _publish(facility, user, article_type, minutes, 10)

    authors = _statistic(client, lead_user, minutes).context["statistic"]["by_author"]

    assert [(row.label, row.articles) for row in authors] == [("Alex", 1), ("Alex", 1)]


@pytest.mark.parametrize(
    ("value", "expected_de", "expected_en"),
    [
        (None, "—", "—"),
        (Decimal("0"), "0", "0"),
        (Decimal("1840"), "1.840", "1,840"),
        (Decimal("46.0"), "46", "46"),
        (Decimal("46.04"), "46", "46"),
        (Decimal("46.05"), "46,1", "46.1"),
        (Decimal("2.25"), "2,3", "2.3"),
        (Decimal("2.249"), "2,2", "2.2"),
        (Decimal("-0.5"), "-0,5", "-0.5"),
        (Decimal("1234567.5"), "1.234.567,5", "1,234,567.5"),
    ],
)
def test_measure_numbers_use_at_most_one_decimal_in_the_language_format(value, expected_de, expected_en):
    with translation.override("de"):
        assert format_measure_value(value) == expected_de
    with translation.override("en"):
        assert format_measure_value(value) == expected_en


def test_page_shows_tiles_columns_and_trend_in_the_language_format(client, facility, lead_user, minutes, article_type):
    _publish(facility, lead_user, article_type, minutes, 1800)
    _publish(facility, lead_user, article_type, minutes, 41)
    _publish(facility, lead_user, article_type, minutes, None)

    response = _statistic(client, lead_user, minutes)

    assert _tile(response, "article-statistic-measure-sum") == "1.841"
    assert _tile(response, "article-statistic-measure-average") == "920,5"
    assert _tile(response, "article-statistic-measure-with-value") == "2 von 3"
    content = response.content.decode()
    assert "Summe im Zeitverlauf" in content
    assert "Artikel im Zeitverlauf" not in content
    assert "Nach Autor/in" in content
    assert content.count('<th scope="col" class="px-3 py-2 text-right">Summe</th>') == 4
    assert content.count('<span aria-hidden="true">Ø</span><span class="sr-only">Durchschnitt</span>') == 3
    assert "<abbr" not in content
    assert content.count('<td class="px-3 py-2 text-right font-mono">') >= 4 * 2
    assert 'value="1841.000000"' in content


def _with_large_counts(monkeypatch):
    """Let the statistic report counts of 1000 and more without creating that many articles."""
    from core.views import knowledge as knowledge_views

    original = knowledge_views.get_knowledge_statistic

    def inflate(row):
        # A row is a pair without a measure and a BreakdownRow with one (or in the author table).
        return row._replace(articles=1200) if hasattr(row, "articles") else (row[0], 1200)

    def inflated(*args, **kwargs):
        statistic = original(*args, **kwargs)
        statistic["total"] = 1200
        groups = [statistic["by_author"], statistic["by_category"], statistic["by_document_type"]]
        if statistic["measure"]:
            statistic["measure"]["with_value"] = 1100
            groups += [statistic["measure"]["by_category"], statistic["measure"]["by_document_type"]]
        for rows in groups:
            rows[:] = [inflate(row) for row in rows]
        return statistic

    monkeypatch.setattr(knowledge_views, "get_knowledge_statistic", inflated)


def test_counts_of_the_measure_view_are_grouped_like_sum_and_average(
    client, facility, lead_user, minutes, article_type, monkeypatch
):
    _publish(facility, lead_user, article_type, minutes, 1800)
    _with_large_counts(monkeypatch)

    response = _statistic(client, lead_user, minutes)

    content = response.content.decode()
    assert _tile(response, "article-statistic-measure-with-value") == "1.100 von 1.200"
    assert content.count('<td class="px-3 py-2 text-right font-mono">1.200</td>') == 3
    assert ">1200<" not in content


def test_counts_of_the_page_without_a_measure_stay_ungrouped(
    client, facility, lead_user, minutes, article_type, monkeypatch
):
    _publish(facility, lead_user, article_type, minutes, 1800)
    _with_large_counts(monkeypatch)
    client.force_login(lead_user)

    response = client.get(reverse("core:knowledge_statistic"), QUERY)

    content = response.content.decode()
    assert _tile(response, "article-statistic-total") == "1200"
    assert content.count('<td class="px-3 py-2 text-right font-mono">1200</td>') == 3
    assert "1.200" not in content


def test_roles_below_lead_do_not_get_the_page_with_a_measure(
    client, facility, staff_user, assistant_user, minutes, article_type
):
    url = reverse("core:knowledge_statistic")
    assert client.get(url, {"measure": minutes.slug}).status_code == 302
    for user in (staff_user, assistant_user):
        client.force_login(user)
        assert client.get(url, {"measure": minutes.slug}).status_code == 403


def test_admin_gets_the_measure_page(client, facility, admin_user, lead_user, minutes, article_type):
    _publish(facility, lead_user, article_type, minutes, 8)
    assert _statistic(client, admin_user, minutes).context["statistic"]["measure"]["sum"] == 8


def _bulk_articles(facility, document_type, minutes, count, authors):
    articles = KnowledgeArticle.objects.bulk_create(
        KnowledgeArticle(facility=facility, document_type=document_type, created_by=authors[i % len(authors)])
        for i in range(count)
    )
    revisions = KnowledgeArticleRevision.objects.bulk_create(
        KnowledgeArticleRevision(
            facility=facility,
            article=article,
            published_at=DAY,
            data_json={
                "artikel-titel": f"A{i}",
                "artikel-kategorie": ("checklisten", "ablaeufe")[i % 2],
                "artikel-inhalt": "Text",
                minutes.slug: i,
            },
        )
        for i, article in enumerate(articles)
    )
    for article, revision in zip(articles, revisions, strict=True):
        article.published_revision = revision
    KnowledgeArticle.objects.bulk_update(articles, ["published_revision"])


def test_query_count_does_not_depend_on_the_number_of_articles(client, facility, lead_user, minutes, article_type):
    authors = User.objects.bulk_create(
        User(username=f"author{i}", role=User.Role.LEAD, facility=facility) for i in range(40)
    )
    client.force_login(lead_user)
    url = reverse("core:knowledge_statistic")

    def measure_queries(measure):
        with CaptureQueriesContext(connection) as queries:
            response = client.get(url, {**QUERY, "measure": measure})
        assert response.status_code == 200
        return response, len(queries)

    measure_queries(minutes.slug)  # warm the per-process caches
    for measure in (minutes.slug, ""):
        _bulk_articles(facility, article_type, minutes, 5, authors[:5])
        small_response, small = measure_queries(measure)
        _bulk_articles(facility, article_type, minutes, 195, authors)
        large_response, large = measure_queries(measure)
        assert small_response.context["statistic"]["total"] < large_response.context["statistic"]["total"]
        assert len(large_response.context["statistic"]["by_author"]) > len(
            small_response.context["statistic"]["by_author"]
        )
        assert large == small
        assert large <= 25
        KnowledgeArticle.objects.filter(document_type=article_type).delete()
