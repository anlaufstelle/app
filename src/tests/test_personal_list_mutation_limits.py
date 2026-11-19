"""Personal list preferences obey the shared mutation and HTTP-method contracts."""

from types import SimpleNamespace
from uuid import UUID

import pytest
from django.core.cache import cache
from django.test import RequestFactory
from django.urls import resolve, reverse
from django_ratelimit.core import get_usage
from django_ratelimit.exceptions import Ratelimited

from core.constants import RATELIMIT_MUTATION

ROUTES = (
    "list_columns",
    "saved_filter_manage",
    "saved_filter_create",
    "saved_filter_detail",
    "saved_filter_load",
    "saved_filter_edit",
)


def request_for(route, method):
    kwargs = {"list_kind": "events"}
    if route in ("saved_filter_detail", "saved_filter_load", "saved_filter_edit"):
        kwargs["pk"] = UUID(int=1)
    url = reverse("core:" + route, kwargs=kwargs)
    request = RequestFactory().generic(method, url)
    request.user = SimpleNamespace(pk=UUID(int=2), is_authenticated=True, is_assistant_or_above=True)
    return request, resolve(url)


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_unsupported_mutations_return_405_without_loading_preferences(route, method):
    request, match = request_for(route, method)
    response = match.func(request, **match.kwargs)
    assert response.status_code == 405
    assert method not in response.headers["Allow"].split(", ")


@pytest.mark.parametrize("route", ["saved_filter_manage", "saved_filter_load"])
def test_read_only_routes_reject_post_without_loading_preferences(route):
    request, match = request_for(route, "POST")
    response = match.func(request, **match.kwargs)
    assert response.status_code == 405
    assert response.headers["Allow"] == "GET, HEAD, OPTIONS"


@pytest.mark.parametrize(
    "route,group",
    [
        ("list_columns", "core.views.list_columns.ListColumnsView.post"),
        ("saved_filter_create", "core.views.saved_list_filters.SavedFilterView.post"),
        ("saved_filter_detail", "core.views.saved_list_filters.SavedFilterView.post"),
        ("saved_filter_edit", "core.views.saved_list_filters.SavedFilterView.post"),
    ],
)
def test_exhausted_user_quota_blocks_before_loading_preferences(route, group, settings, monkeypatch):
    settings.RATELIMIT_ENABLE = True
    monkeypatch.setattr("django_ratelimit.core.time", SimpleNamespace(time=lambda: 1_800_000_000))
    cache.clear()
    request, match = request_for(route, "POST")
    try:
        limit = int(RATELIMIT_MUTATION.split("/")[0])
        for _ in range(limit):
            usage = get_usage(request, group=group, key="user", rate=RATELIMIT_MUTATION, method="POST", increment=True)
            assert not usage["should_limit"]
        with pytest.raises(Ratelimited):
            match.func(request, **match.kwargs)
    finally:
        cache.clear()
