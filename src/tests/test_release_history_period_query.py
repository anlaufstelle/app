"""Overlap warnings include older releases; display pagination has no analysis cap."""

import json
import re
from html.parser import HTMLParser
from itertools import combinations
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog
from core.services.dashboard.release_log import build_release_overview
from core.services.saved_list_filters import (
    decode_definition,
    make_definition,
    make_view_definition,
    mutate_saved_filter,
)
from tests.test_navigation_statistics_subnav import _href
from tests.test_report_release_log import _export


@pytest.fixture
def long_release_history(facility, lead_user):
    old = _export(facility, lead_user, "2026-01-01", "2026-12-31", backend="sample-report-1")
    for _ in range(501):
        _export(facility, lead_user, "2025-01-01", "2025-01-31", backend="sample-report-1")
    newest = _export(facility, lead_user, "2026-02-01", "2026-02-28", backend="sample-report-1")
    return old, newest


@pytest.mark.django_db
def test_overlap_query_reaches_beyond_500_releases(facility, long_release_history):
    releases = build_release_overview(facility, limit=1)
    assert len(releases) == 1
    assert releases[0].overlaps == ("sample-report-1 2026-01-01 – 2026-12-31",)


@pytest.mark.django_db
def test_release_view_paginates_without_hiding_old_warnings(client, lead_user, facility, long_release_history):
    client.force_login(lead_user)
    url = reverse("core:statistics_report_releases")
    first = client.get(url)
    assert first.status_code == 200
    assert first.context["page_obj"].paginator.count == 503
    assert first.context["page_obj"].has_next()
    assert len(first.context["releases"]) <= 50
    assert first.context["releases"][0].overlaps
    last = client.get(url, {"page": first.context["page_obj"].paginator.num_pages})
    assert last.status_code == 200
    assert last.context["releases"][-1].overlaps == ("sample-report-1 2026-02-01 – 2026-02-28",)
    assert b"release-limit-note" not in first.content


@pytest.mark.django_db
def test_period_query_keeps_facility_and_artifact_boundaries(facility, other_facility, lead_user):
    _export(other_facility, lead_user, "2026-01-01", "2026-12-31", backend="sample-report-1")
    _export(facility, lead_user, "2026-01-01", "2026-12-31", backend="different-report")
    _export(facility, lead_user, "2026-02-01", "2026-02-28", backend="sample-report-1")
    assert not build_release_overview(facility, limit=1)[0].overlaps


@pytest.mark.django_db
def test_non_release_views_cannot_displace_release_candidates(facility, lead_user):
    _export(facility, lead_user, "2026-01-01", "2026-12-31", backend="sample-report-1")
    AuditLog.objects.create(
        facility=facility,
        user=lead_user,
        action=AuditLog.Action.EXPORT,
        target_type="DatasetExport",
        detail={"date_from": "2026-02-01", "date_to": "2026-02-28"},
    )
    releases = build_release_overview(facility, limit=1)
    assert len(releases) == 1
    assert not releases[0].overlaps


@pytest.mark.django_db
@pytest.mark.parametrize("second_period", [("2026-01-01", "2026-12-31"), ("2026-02-01", "2026-02-28")])
def test_shared_dimension_warns_across_backends(client, facility, lead_user, second_period):
    _export(facility, lead_user, "2026-01-01", "2026-12-31", backend="general-key-figures")
    _export(facility, lead_user, *second_period, backend="quantity-sum")
    releases = build_release_overview(facility, limit=1)
    assert releases[0].overlaps == ("general-key-figures 2026-01-01 – 2026-12-31",)
    client.force_login(lead_user)
    response = client.get(reverse("core:statistics_report_releases"))
    assert response.status_code == 200
    assert "release-overlap" in response.content.decode()
    assert "auch identische Zeiträume gemeldet" in response.content.decode()
    assert "derselben Artefaktfamilie" in response.content.decode()
    assert all(release.overlaps for release in response.context["releases"])


@pytest.mark.django_db
@pytest.mark.parametrize("backends", [("example", "general-key-figures"), ("sample-report-1", "quantity-sum")])
def test_public_downloads_warn_for_shared_event_dimensions(client, facility, lead_user, backends):
    from tests.reporting.test_reporting_quantity_sum import make_type

    make_type(facility, "Counter", report_key="contact")
    day = str(timezone.localdate())
    client.force_login(lead_user)
    for slug in backends:
        response = client.get(
            reverse("core:statistics_report_export"),
            {"backend": slug, "format": "json", "date_from": day, "date_to": day},
        )
        assert response.status_code == 200
    releases = build_release_overview(facility)
    assert len(releases) == 2
    assert all(release.overlaps for release in releases)


@pytest.mark.django_db
@pytest.mark.parametrize("backends", [("example", "general-key-figures"), ("sample-report-1", "quantity-sum")])
@pytest.mark.parametrize("second_period", [("2026-01-01", "2026-12-31"), ("2026-02-01", "2026-02-28")])
def test_related_period_warnings_reach_outside_display(facility, lead_user, backends, second_period):
    _export(facility, lead_user, "2026-01-01", "2026-12-31", backend=backends[0])
    _export(facility, lead_user, *second_period, backend=backends[1])
    releases = build_release_overview(facility, limit=1)
    assert releases[0].overlaps == (f"{backends[0]} 2026-01-01 – 2026-12-31",)


@pytest.mark.django_db
def test_registered_event_dimensions_are_compared_in_release_history(facility, lead_user):
    from core.reporting.data_source import ALL_EVENTS, BANS_IN_PERIOD, MAPPED_EVENTS, TABLE_SPECIFIC, TYPED_EVENTS
    from core.reporting.registry import get_backends

    # Inventory derived from counting populations, including category and bound
    # subsets. Cases and people retain separate counting units.
    event_backends = [
        backend
        for backend in get_backends()
        if backend.population in {ALL_EVENTS, BANS_IN_PERIOD, MAPPED_EVENTS, TABLE_SPECIFIC, TYPED_EVENTS}
    ]
    assert len(event_backends) >= 9
    for first, second in combinations(event_backends, 2):
        _export(facility, lead_user, "2026-01-01", "2026-12-31", backend=first.slug)
        _export(facility, lead_user, "2026-02-01", "2026-02-28", backend=second.slug)
        releases = build_release_overview(facility, limit=2)
        assert f"{first.slug} 2026-01-01 – 2026-12-31" in releases[0].overlaps
        assert f"{second.slug} 2026-02-01 – 2026-02-28" in releases[1].overlaps


@pytest.mark.django_db
@pytest.mark.parametrize(
    "first,second,warns",
    [
        ("client-metrics", "general-key-figures", True),
        ("client-metrics", "quantity-sum", False),
        ("case-metrics", "general-key-figures", False),
        ("case-metrics", "quantity-sum", False),
    ],
)
def test_release_relationships_respect_distinct_counting_units(facility, lead_user, first, second, warns):
    _export(facility, lead_user, "2026-01-01", "2026-12-31", backend=first)
    _export(facility, lead_user, "2026-01-01", "2026-12-31", backend=second)
    releases = build_release_overview(facility)
    assert len(releases) == 2
    assert [bool(release.overlaps) for release in releases] == [warns, warns]


# --- The chosen period survives paging, sorting, searching and filtering (the list itself ignores it) ---

CARRIED_KEYS = ("zeitraum", "period", "von", "bis", "date_from", "date_to", "jahr", "year")
PERIOD = {"zeitraum": "frei", "date_from": "2026-01-01", "date_to": "2026-03-31"}


@pytest.fixture
def two_release_pages(facility, lead_user):
    for _ in range(51):
        _export(facility, lead_user, "2025-01-01", "2025-01-31", backend="sample-report-1")


def _hrefs(content: str) -> list[str]:
    return [match.replace("&amp;", "&") for match in re.findall(r'href="([^"]*)"', content)]


def _query(href: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(href).query)


def _next_page_href(content: str) -> str:
    links = [href for href in _hrefs(content) if _query(href).get("page") == ["2"]]
    assert links, "no link to the second page"
    return links[0]


@pytest.mark.django_db
def test_next_page_link_carries_the_period_and_nothing_else(client, lead_user, two_release_pages):
    client.force_login(lead_user)
    response = client.get(reverse("core:statistics_report_releases"), {**PERIOD, "foo": "bar"})
    assert response.status_code == 200
    assert response.context["page_obj"].has_next()
    query = _query(_next_page_href(response.content.decode()))
    for key, value in PERIOD.items():
        assert query[key] == [value]
    assert "foo" not in query


@pytest.mark.django_db
def test_second_page_keeps_the_period_in_the_tab_links(client, lead_user, two_release_pages):
    client.force_login(lead_user)
    first = client.get(reverse("core:statistics_report_releases"), PERIOD)
    second = client.get(reverse("core:statistics_report_releases") + _next_page_href(first.content.decode()))
    assert second.status_code == 200
    assert second.context["page_obj"].number == 2
    content = second.content.decode()
    for key in ("statistik_uebersicht", "statistik_berichte"):
        query = _query(_href(content, key))
        for name, value in PERIOD.items():
            assert query[name] == [value], f"tab {key} loses {name} after paging"


@pytest.mark.django_db
@pytest.mark.parametrize("key", CARRIED_KEYS)
def test_every_whitelisted_spelling_travels_unchanged(client, lead_user, two_release_pages, key):
    client.force_login(lead_user)
    response = client.get(reverse("core:statistics_report_releases"), {key: "2026"})
    assert _query(_next_page_href(response.content.decode()))[key] == ["2026"]


@pytest.mark.django_db
def test_an_empty_period_parameter_is_not_carried(client, lead_user, two_release_pages):
    client.force_login(lead_user)
    response = client.get(reverse("core:statistics_report_releases"), {"zeitraum": "", "date_from": "2026-01-01"})
    query = _query(_next_page_href(response.content.decode()))
    assert "zeitraum" not in query
    assert query["date_from"] == ["2026-01-01"]


@pytest.mark.django_db
def test_sort_links_carry_the_period(client, lead_user, two_release_pages):
    client.force_login(lead_user)
    response = client.get(reverse("core:statistics_report_releases"), {**PERIOD, "foo": "bar"})
    sort_urls = [c["sort_url"] for c in response.context["list_columns"]["columns"] if c.get("sort_url")]
    assert sort_urls
    for url in sort_urls:
        query = _query(url)
        assert {key: query[key] for key in PERIOD} == {key: [value] for key, value in PERIOD.items()}
        assert "foo" not in query
    assert any(_query(url).get("sort") for url in sort_urls)


@pytest.mark.django_db
def test_search_form_and_filter_bar_carry_the_period(client, lead_user, two_release_pages):
    client.force_login(lead_user)
    response = client.get(reverse("core:statistics_report_releases"), {**PERIOD, "foo": "bar"})
    assert dict(response.context["standard_table_search_params"]).items() >= PERIOD.items()
    assert "foo" not in dict(response.context["standard_table_search_params"])
    assert {key: response.context["standard_table_hidden"][key] for key in PERIOD} == PERIOD
    assert "foo" not in response.context["standard_table_hidden"]
    content = response.content.decode()
    for key, value in PERIOD.items():
        assert f'name="{key}" value="{value}"' in content


@pytest.mark.django_db
def test_removing_the_search_chip_keeps_the_period(client, lead_user, two_release_pages):
    client.force_login(lead_user)
    response = client.get(reverse("core:statistics_report_releases"), {**PERIOD, "q": "sample-report-1"})
    chips = response.context["active_filters"]
    assert [chip["key"] for chip in chips] == ["q"]
    query = _query(chips[0]["remove_url"])
    assert {key: query[key] for key in PERIOD} == {key: [value] for key, value in PERIOD.items()}
    assert "q" not in query


@pytest.mark.django_db
def test_other_lists_with_the_table_mixin_get_no_extra_parameters(client, admin_user):
    client.force_login(admin_user)
    response = client.get(reverse("core:config_doctype_list"), {**PERIOD, "sort": "own:base:name"})
    assert response.status_code == 200
    assert parse_qs(response.context["pagination_params"]) == {"sort": ["own:base:name"], "no_default": ["1"]}
    assert not set(PERIOD) & set(response.context["standard_table_hidden"])
    assert not set(PERIOD) & {key for key, _ in response.context["standard_table_search_params"]}
    for column in response.context["list_columns"]["columns"]:
        assert not set(PERIOD) & set(_query(column.get("sort_url", "")))


@pytest.mark.django_db
def test_saved_view_is_not_changed_by_a_period_in_the_address(client, facility, lead_user):
    saved = mutate_saved_filter(
        facility,
        lead_user,
        "report_releases",
        "create",
        name="Ansicht",
        definition=make_view_definition(
            "report_releases", {}, facility, lead_user, ["own:base:timestamp", "own:base:artifact"], layout={}
        ),
    )
    client.force_login(lead_user)
    base = {"saved": str(saved.pk), "saved_revision": str(saved.revision)}
    plain = client.get(reverse("core:statistics_report_releases"), base)
    assert plain.status_code == 200
    assert plain.context["saved_filter_ui"]["selected"] is not None
    assert not plain.context["saved_filter_ui"]["dirty"]
    with_period = client.get(reverse("core:statistics_report_releases"), {**base, **PERIOD})
    assert with_period.status_code == 200
    assert with_period.context["saved_filter_ui"]["selected"] is not None
    assert not with_period.context["saved_filter_ui"]["dirty"]
    assert _query(_first_sort_url(with_period))["saved"] == [str(saved.pk)]


def _first_sort_url(response) -> str:
    return next(c["sort_url"] for c in response.context["list_columns"]["columns"] if c.get("sort_url"))


class _Markup(HTMLParser):
    """Anchors and hidden form fields of a rendered page, attribute values already unescaped."""

    def __init__(self):
        super().__init__()
        self.anchors: list[dict[str, str]] = []
        self.hidden: list[tuple[str, str, str]] = []  # (form test id, name, value)
        self._forms: list[str] = []

    def handle_starttag(self, tag, attrs):
        attributes = {name: value or "" for name, value in attrs}
        if tag == "a":
            self.anchors.append(attributes)
        elif tag == "form":
            self._forms.append(attributes.get("data-testid") or attributes.get("id", ""))
        elif tag == "input" and attributes.get("type") == "hidden" and self._forms:
            self.hidden.append((self._forms[-1], attributes.get("name", ""), attributes.get("value", "")))

    def handle_endtag(self, tag):
        if tag == "form" and self._forms:
            self._forms.pop()


def _markup(content: str) -> _Markup:
    parsed = _Markup()
    parsed.feed(content)
    return parsed


def _anchor_hrefs(content: str, **attributes: str) -> list[str]:
    return [a["href"] for a in _markup(content).anchors if attributes.items() <= a.items() and "href" in a]


def _hidden_fields(content: str, form: str) -> dict[str, str]:
    return {name: value for owner, name, value in _markup(content).hidden if owner == form}


HOSTILE = '"><script>alert(1)</script>&foo=bar#x'


@pytest.mark.django_db
def test_a_period_value_with_markup_and_separators_stays_one_encoded_parameter(client, lead_user, two_release_pages):
    client.force_login(lead_user)
    response = client.get(
        reverse("core:statistics_report_releases"),
        {"zeitraum": HOSTILE, "q": "sample-report-1", "sort": "own:base:timestamp"},
    )
    assert response.status_code == 200
    content = response.content.decode()
    # No unescaped markup: the value is only ever echoed through attribute escaping.
    assert "<script>alert(1)" not in content
    assert "&quot;&gt;&lt;script&gt;alert(1)&lt;/script&gt;&amp;foo=bar#x" in content
    # One parameter: the "&foo=bar" hidden inside the value never becomes a second one.
    assert _query(_next_page_href(content))["zeitraum"] == [HOSTILE]
    assert all("foo" not in _query(href) for href in _hrefs(content))
    for chip in response.context["active_filters"]:
        assert _query(chip["remove_url"])["zeitraum"] == [HOSTILE]
    for url in _anchor_hrefs(content, **{"data-testid": "list-sort-header"}):
        assert _query(url)["zeitraum"] == [HOSTILE]
    back = _query(_query(_anchor_hrefs(content, **{"data-testid": "configure-list-columns"})[0])["back"][0])
    assert back["zeitraum"] == [HOSTILE]
    assert "foo" not in back
    # Hidden fields carry the decoded value, again without a second field.
    for form in ("standard-table-filters", "search-field-header"):
        fields = _hidden_fields(content, form)
        assert fields["zeitraum"] == HOSTILE, form
        assert "foo" not in fields, form


def _second_page(client, lead_user_params=PERIOD):
    first = client.get(reverse("core:statistics_report_releases"), lead_user_params)
    second = client.get(reverse("core:statistics_report_releases") + _next_page_href(first.content.decode()))
    assert second.context["page_obj"].number == 2
    return second


def _carries_the_period(query: dict[str, list[str]]) -> bool:
    return all(query.get(key) == [value] for key, value in PERIOD.items())


@pytest.mark.django_db
def test_previous_page_link_on_page_two_carries_the_period(client, lead_user, two_release_pages):
    client.force_login(lead_user)
    content = _second_page(client).content.decode()
    previous = _anchor_hrefs(content, **{"aria-label": "Vorherige Seite"})
    assert len(previous) == 1
    query = _query(previous[0])
    assert query["page"] == ["1"]
    assert _carries_the_period(query)


@pytest.mark.django_db
def test_rendered_sort_links_carry_the_period(client, lead_user, two_release_pages):
    client.force_login(lead_user)
    response = client.get(reverse("core:statistics_report_releases"), {**PERIOD, "foo": "bar"})
    links = _anchor_hrefs(response.content.decode(), **{"data-testid": "list-sort-header"})
    assert links
    for href in links:
        assert _carries_the_period(_query(href)), href
        assert "foo" not in _query(href)


@pytest.mark.django_db
def test_header_search_field_alone_carries_the_period(client, lead_user, two_release_pages):
    client.force_login(lead_user)
    response = client.get(reverse("core:statistics_report_releases"), {**PERIOD, "foo": "bar"})
    fields = _hidden_fields(response.content.decode(), "search-field-header")
    assert {key: fields.get(key) for key in PERIOD} == PERIOD
    assert "foo" not in fields


@pytest.mark.django_db
def test_column_editor_back_link_carries_the_period(client, lead_user, two_release_pages):
    client.force_login(lead_user)
    response = client.get(reverse("core:statistics_report_releases"), {**PERIOD, "foo": "bar"})
    context_url = response.context["list_columns"]["configure_url"]
    rendered = _anchor_hrefs(response.content.decode(), **{"data-testid": "configure-list-columns"})
    assert rendered == [context_url]
    back = _query(_query(context_url)["back"][0])
    assert _carries_the_period(back)
    assert "foo" not in back
    # The editor accepts that address and sends the user back to the list with the period.
    editor = client.get(context_url)
    assert editor.status_code == 200
    assert _carries_the_period(_query(editor.context["back_link"]["url"]))


# --- The views menu hands the period on, without it ever becoming part of a saved view ---


@pytest.fixture
def saved_pair(facility, lead_user):
    """A saved filter and a saved view of the release overview."""
    saved_filter = mutate_saved_filter(
        facility,
        lead_user,
        "report_releases",
        "create",
        name="Filter",
        definition=make_definition("report_releases", {}, facility, lead_user),
    )
    saved_view = mutate_saved_filter(
        facility,
        lead_user,
        "report_releases",
        "create",
        name="Ansicht",
        definition=make_view_definition(
            "report_releases", {}, facility, lead_user, ["own:base:timestamp", "own:base:artifact"], layout={}
        ),
    )
    return saved_filter, saved_view


def _period_in(href: str) -> bool:
    return _carries_the_period(_query(href))


def _tab_query(content: str, key: str = "statistik_uebersicht") -> dict[str, list[str]]:
    return _query(_href(content, key))


@pytest.mark.django_db
def test_views_menu_links_carry_the_period(client, lead_user, saved_pair):
    client.force_login(lead_user)
    response = client.get(reverse("core:statistics_report_releases"), {**PERIOD, "foo": "bar", "q": "sample"})
    ui = response.context["saved_filter_ui"]
    hrefs = _hrefs(response.content.decode())
    load_links = [href for href in hrefs if urlsplit(href).path.endswith("/load/")]
    assert len(load_links) == 2
    menu = {
        "create": ui["create_url"],
        "view_create": ui["view_create_url"],
        "manage": ui["manage_url"],
        **{f"load {i}": href for i, href in enumerate(load_links)},
    }
    for name, href in menu.items():
        assert href in hrefs, f"{name} is not rendered"
        assert _period_in(href), f"{name} loses the period"
        assert "foo" not in _query(href), name


@pytest.mark.django_db
def test_reset_link_keeps_the_period(client, lead_user, two_release_pages):
    client.force_login(lead_user)
    response = client.get(reverse("core:statistics_report_releases"), {**PERIOD, "q": "sample-report-1"})
    reset = response.context["saved_filter_ui"]["reset_url"]
    assert _anchor_hrefs(response.content.decode(), **{"data-filter-reset": ""}) == [reset]
    query = _query(reset)
    assert _carries_the_period(query)
    assert query["no_default"] == ["1"]
    assert "q" not in query


@pytest.mark.django_db
def test_save_changes_link_keeps_the_period(client, lead_user, saved_pair):
    _, saved_view = saved_pair
    client.force_login(lead_user)
    response = client.get(
        reverse("core:statistics_report_releases"),
        {**PERIOD, "saved": str(saved_view.pk), "saved_revision": str(saved_view.revision), "q": "sample"},
    )
    ui = response.context["saved_filter_ui"]
    assert ui["dirty"]
    assert _period_in(ui["edit_url"])


@pytest.mark.django_db
def test_loading_a_saved_view_keeps_the_period_for_the_tabs(client, lead_user, saved_pair):
    _, saved_view = saved_pair
    client.force_login(lead_user)
    listing = client.get(reverse("core:statistics_report_releases"), PERIOD)
    load = next(href for href in _hrefs(listing.content.decode()) if str(saved_view.pk) in href)
    response = client.get(load, follow=True)
    assert response.status_code == 200
    assert response.context["saved_filter_ui"]["selected"].pk == saved_view.pk
    assert not response.context["saved_filter_ui"]["dirty"]
    assert _carries_the_period(_tab_query(response.content.decode()))


@pytest.mark.django_db
@pytest.mark.parametrize("view", [False, True])
def test_saving_from_the_menu_returns_with_the_period_and_stores_none(client, facility, lead_user, saved_pair, view):
    client.force_login(lead_user)
    listing = client.get(reverse("core:statistics_report_releases"), PERIOD)
    ui = listing.context["saved_filter_ui"]
    page = client.get(ui["view_create_url"] if view else ui["create_url"])
    assert page.status_code == 200
    assert _period_in(page.context["back_url"])
    response = client.post(
        ui["view_create_url"] if view else ui["create_url"], {"operation": "create", "name": "Neu"}, follow=True
    )
    assert response.status_code == 200
    assert response.context["saved_filter_ui"]["name"] == "Neu"
    assert _carries_the_period(_tab_query(response.content.decode()))
    stored = json.dumps(decode_definition(response.context["saved_filter_ui"]["selected"]))
    assert not any(value in stored for value in (*PERIOD, *PERIOD.values()))
    assert not response.context["saved_filter_ui"]["dirty"]


@pytest.mark.django_db
def test_manage_page_and_its_back_link_keep_the_period(client, lead_user, saved_pair):
    client.force_login(lead_user)
    listing = client.get(reverse("core:statistics_report_releases"), PERIOD)
    page = client.get(listing.context["saved_filter_ui"]["manage_url"])
    assert page.status_code == 200
    assert _period_in(page.context["back_url"])
    detail_links = [href for href in _hrefs(page.content.decode()) if f"/{saved_pair[0].pk}/" in href]
    assert detail_links
    assert all(_period_in(href) for href in detail_links)
    detail = client.get(next(href for href in detail_links if "/load/" not in href))
    assert _period_in(detail.context["back_url"])
    assert _period_in(detail.context["adjust_url"])


@pytest.mark.django_db
def test_a_hostile_period_value_stays_one_parameter_through_the_views_menu(client, lead_user, saved_pair):
    client.force_login(lead_user)
    listing = client.get(reverse("core:statistics_report_releases"), {"zeitraum": HOSTILE})
    content = listing.content.decode()
    assert "<script>alert(1)" not in content
    loads = [href for href in _hrefs(content) if urlsplit(href).path.endswith("/load/")]
    assert len(loads) == 2
    for href in loads:
        assert _query(href) == {"zeitraum": [HOSTILE]}, href
    # Loading hands the value on unchanged, without the "&foo=bar" hidden inside it.
    redirect = client.get(loads[0])
    assert redirect.status_code == 302
    assert _query(redirect["Location"])["zeitraum"] == [HOSTILE]
    assert "foo" not in _query(redirect["Location"])
    manage = client.get(listing.context["saved_filter_ui"]["manage_url"])
    page = manage.content.decode()
    assert "<script>alert(1)" not in page
    assert _hrefs(page)
    for href in _hrefs(page):
        assert "foo" not in _query(href), href


def _detail(kind, pk):
    return reverse("core:saved_filter_detail", kwargs={"list_kind": kind, "pk": pk})


@pytest.mark.django_db
@pytest.mark.parametrize("operation", ["rename", "copy", "set_default", "unset_default"])
def test_actions_on_the_detail_page_keep_the_period(client, facility, lead_user, saved_pair, operation):
    _, saved_view = saved_pair
    if operation == "unset_default":
        mutate_saved_filter(
            facility, lead_user, "report_releases", "set_default", pk=saved_view.pk, revision=saved_view.revision
        )
        saved_view.refresh_from_db()
    client.force_login(lead_user)
    response = client.post(
        _detail("report_releases", saved_view.pk) + "?" + urlencode(PERIOD),
        {"operation": operation, "name": "Neuer Name", "revision": saved_view.revision},
    )
    assert response.status_code == 302
    target = urlsplit(response["Location"])
    assert target.path.startswith("/saved-filters/report_releases/")
    assert target.path.endswith("/") and "/load/" not in target.path
    assert _query(response["Location"]) == {key: [value] for key, value in PERIOD.items()}
    page = client.get(response["Location"])
    assert _period_in(page.context["back_url"])


@pytest.mark.django_db
def test_a_stale_view_redirects_to_its_detail_page_with_the_period(client, lead_user, saved_pair):
    _, saved_view = saved_pair
    client.force_login(lead_user)
    response = client.get(
        reverse("core:statistics_report_releases"),
        {**PERIOD, "saved": str(saved_view.pk), "saved_revision": str(saved_view.revision + 1)},
    )
    assert response.status_code == 302
    assert urlsplit(response["Location"]).path == _detail("report_releases", saved_view.pk)
    assert _query(response["Location"]) == {key: [value] for key, value in PERIOD.items()}


@pytest.mark.django_db
def test_loading_an_invalid_view_redirects_to_its_detail_page_with_the_period(client, lead_user, saved_pair):
    from core.models import SavedListFilter

    saved_filter, _ = saved_pair
    SavedListFilter.objects.filter(pk=saved_filter.pk).update(is_view=True)
    client.force_login(lead_user)
    load = reverse("core:saved_filter_load", kwargs={"list_kind": "report_releases", "pk": saved_filter.pk})
    response = client.get(load, PERIOD)
    assert response.status_code == 302
    assert urlsplit(response["Location"]).path == _detail("report_releases", saved_filter.pk)
    assert _query(response["Location"]) == {key: [value] for key, value in PERIOD.items()}


@pytest.mark.django_db
def test_a_hostile_period_value_stays_one_parameter_through_the_detail_redirect(client, lead_user, saved_pair):
    _, saved_view = saved_pair
    client.force_login(lead_user)
    response = client.post(
        _detail("report_releases", saved_view.pk) + "?" + urlencode({"zeitraum": HOSTILE}),
        {"operation": "rename", "name": "Neu", "revision": saved_view.revision},
    )
    assert response.status_code == 302
    assert _query(response["Location"]) == {"zeitraum": [HOSTILE]}


@pytest.mark.django_db
@pytest.mark.parametrize("params", [{}, PERIOD])
def test_detail_redirects_of_other_lists_are_the_same_with_and_without_a_period(client, facility, lead_user, params):
    from core.models import SavedListFilter

    saved = mutate_saved_filter(
        facility,
        lead_user,
        "clients",
        "create",
        name="Filter",
        definition=make_definition("clients", {}, facility, lead_user),
    )
    client.force_login(lead_user)
    query = ("?" + urlencode(params)) if params else ""
    for operation in ("rename", "copy"):
        response = client.post(
            _detail("clients", saved.pk) + query, {"operation": operation, "name": "Neu", "revision": saved.revision}
        )
        assert response.status_code == 302
        assert urlsplit(response["Location"]).query == "", operation
        saved.refresh_from_db()
    SavedListFilter.objects.filter(pk=saved.pk).update(is_view=True)
    # An invalid selection leads to the detail page without any query, as before.
    for response in (
        client.get(reverse("core:saved_filter_load", kwargs={"list_kind": "clients", "pk": saved.pk}), params),
        client.get(reverse("core:client_list"), {**params, "saved": str(saved.pk)}),
    ):
        assert response.status_code == 302
        assert response["Location"] == _detail("clients", saved.pk)


def test_carried_names_are_never_filter_names_of_the_same_list():
    """Only an extended list may carry names, and none of the saved-filter names it registers.

    A built-in list evaluates names this guard has no source for, so it carries nothing until
    the guard covers the names that list really evaluates.
    """
    from core.models import SavedListFilter
    from core.services.extended_list_tables import EXTENDED_LISTS
    from core.services.saved_list_filters import CARRIED_PARAMS

    kinds = {*SavedListFilter.ListKind.values, *EXTENDED_LISTS}
    assert set(CARRIED_PARAMS) <= kinds
    for kind in kinds - set(EXTENDED_LISTS):
        assert not CARRIED_PARAMS.get(kind), f"{kind}: extend this guard by the names the list evaluates first"
    for kind in EXTENDED_LISTS:
        assert not set(CARRIED_PARAMS.get(kind, ())) & set(EXTENDED_LISTS[kind].saved_filters), kind


@pytest.mark.django_db
def test_a_foreign_parameter_still_blocks_saving_with_a_period(client, lead_user):
    from core.models import SavedListFilter

    client.force_login(lead_user)
    url = reverse("core:saved_filter_create", kwargs={"list_kind": "report_releases"})
    page = client.get(url, {"zeitraum": "frei", "foo": "bar"})
    assert page.context["valid"] is False
    blocked = client.post(url + "?zeitraum=frei&foo=bar", {"operation": "create", "name": "Gesperrt"})
    assert blocked.status_code == 400
    assert not SavedListFilter.objects.filter(owner=lead_user).exists()
    # The period alone does not block it, and is not stored.
    allowed = client.post(url + "?zeitraum=frei", {"operation": "create", "name": "Erlaubt"})
    assert allowed.status_code == 302
    assert SavedListFilter.objects.filter(owner=lead_user).count() == 1


@pytest.mark.django_db
def test_other_lists_keep_their_views_menu_and_saved_filter_pages_unchanged(client, admin_user, lead_user):
    client.force_login(admin_user)
    with_period = client.get(reverse("core:config_doctype_list"), {"sort": "own:base:name", **PERIOD})
    without = client.get(reverse("core:config_doctype_list"), {"sort": "own:base:name"})
    ui = with_period.context["saved_filter_ui"]
    assert ui == without.context["saved_filter_ui"]
    for key in ("create_url", "view_create_url", "manage_url", "reset_url"):
        assert not set(PERIOD) & set(_query(ui[key])), key
    # The page behind the menu does not pick the period up for a list that does not carry it.
    client.force_login(lead_user)
    for kind in ("clients", "cases"):
        manage = client.get(reverse("core:saved_filter_manage", kwargs={"list_kind": kind}), PERIOD)
        assert manage.status_code == 200, kind
        assert not set(PERIOD) & set(_query(manage.context["back_url"])), kind
        assert not set(PERIOD) & set(parse_qs(manage.context["return_query"])), kind


@pytest.mark.django_db
def test_audit_log_export_links_ignore_the_period_names_of_the_statistics_tabs(client, super_admin_user):
    client.force_login(super_admin_user)
    own = {"date_from": "2026-01-01"}
    with_period = client.get(reverse("core:system_audit_list"), {**own, "zeitraum": "frei", "period": "x"})
    without = client.get(reverse("core:system_audit_list"), own)
    assert with_period.status_code == 200
    assert with_period.context["pagination_params"] == without.context["pagination_params"]
    exports = _anchor_hrefs(with_period.content.decode(), **{"data-testid": "system-audit-export-csv"})
    assert exports == _anchor_hrefs(without.content.decode(), **{"data-testid": "system-audit-export-csv"})
    assert set(_query(exports[0])) >= set(own)
    assert not {"zeitraum", "period"} & set(_query(exports[0]))
