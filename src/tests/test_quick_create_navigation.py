"""Direct creation links and separate pin controls in both navigations (Refs #2870)."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import AnonymousUser
from django.middleware.csrf import get_token
from django.template.loader import render_to_string
from django.test.html import parse_html
from django.urls import reverse

_VARIANTS = ("desktop", "mobile")
_TARGETS = {
    "event": "core:event_create",
    "client": "core:client_create",
    "workitem": "core:workitem_create",
    "case": "core:case_create",
}


def _elements(element):
    for child in element.children:
        if not isinstance(child, str):
            yield child
            yield from _elements(child)


def _find(element, attribute, value=None):
    return [
        child
        for child in _elements(element)
        if attribute in dict(child.attributes) and (value is None or dict(child.attributes)[attribute] == value)
    ]


def _one(element, attribute, value=None):
    matches = _find(element, attribute, value)
    assert len(matches) == 1, (attribute, value, len(matches))
    return matches[0]


def _navigation(rf, user, facility, variant):
    request = rf.get(reverse("core:zeitstrom"))
    request.user = user
    request.current_facility = facility
    html = render_to_string(
        f"partials/_navigation_{variant}.html",
        {"request": request, "user": user, "current_facility": facility, "csrf_token": get_token(request)},
    )
    return parse_html(html)


@pytest.mark.django_db
@pytest.mark.parametrize("variant", _VARIANTS)
@pytest.mark.parametrize(
    ("user_fixture", "expected"),
    [
        (None, ()),
        ("super_admin_user", ()),
        ("assistant_user", ("event",)),
        ("staff_user", tuple(_TARGETS)),
        ("lead_user", tuple(_TARGETS)),
        ("admin_user", tuple(_TARGETS)),
    ],
)
def test_only_allowed_creation_links_and_pins_are_offered(request, rf, facility, variant, user_fixture, expected):
    user = request.getfixturevalue(user_fixture) if user_fixture else AnonymousUser()
    navigation = _navigation(rf, user, facility, variant)
    pins = _find(navigation, "data-quick-create-pin")

    assert [dict(pin.attributes)["data-quick-create-pin"] for pin in pins] == list(expected)
    if not expected:
        assert not _find(navigation, "data-testid", f"quick-create-{variant}")
        assert not _find(navigation, "data-quick-create-primary")
        for url_name in _TARGETS.values():
            assert not _find(navigation, "href", reverse(url_name))
        return

    actions = _one(navigation, "data-quick-create-actions")
    links = _find(actions, "data-quick-create-action")
    assert [dict(link.attributes)["data-quick-create-action"] for link in links] == list(expected)
    for link in links:
        attributes = dict(link.attributes)
        assert link.name == "a"
        assert attributes["href"] == reverse(_TARGETS[attributes["data-quick-create-action"]])


@pytest.mark.django_db
@pytest.mark.parametrize("variant", _VARIANTS)
def test_pin_controls_are_non_submit_siblings_of_the_direct_links(rf, staff_user, facility, variant):
    navigation = _navigation(rf, staff_user, facility, variant)
    rows = _find(navigation, "data-quick-create-row")
    assert len(rows) == len(_TARGETS)

    for row in rows:
        link = _one(row, "data-quick-create-action")
        pin = _one(row, "data-quick-create-pin")
        attributes = dict(pin.attributes)
        direct_children = [child for child in row.children if not isinstance(child, str)]

        assert link in direct_children
        assert pin in direct_children
        assert not _find(link, "data-quick-create-pin")
        assert pin.name == "button"
        assert attributes["type"] == "button"
        assert attributes["aria-pressed"] == "false"
        assert dict(link.attributes)["data-quick-label"] in attributes["aria-label"]
        assert "hidden" in attributes, "Pins must not become inactive controls without JavaScript."
        assert attributes["data-quick-create-pin"] == dict(link.attributes)["data-quick-create-action"]


@pytest.mark.django_db
@pytest.mark.parametrize("variant", _VARIANTS)
@pytest.mark.parametrize("user_fixture", ("staff_user", "second_facility_user"))
def test_navigation_exposes_the_current_facility_scope(request, rf, user_fixture, variant):
    user = request.getfixturevalue(user_fixture)
    navigation = _navigation(rf, user, user.facility, variant)
    root = _one(navigation, "data-testid", f"quick-create-{variant}")

    assert dict(root.attributes)["data-facility-id"] == str(user.facility_id)


@pytest.mark.django_db
def test_desktop_creation_links_are_in_a_native_disclosure(rf, staff_user, facility):
    navigation = _navigation(rf, staff_user, facility, "desktop")
    root = _one(navigation, "data-testid", "quick-create-desktop")
    trigger = _one(root, "data-testid", "sidebar-create-btn")
    panel = _one(root, "data-testid", "sidebar-create-dropdown")

    assert root.name == "details"
    assert "open" not in dict(root.attributes)
    assert trigger.name == "summary"
    assert next(_elements(root)) == trigger
    assert _one(panel, "data-quick-create-actions")


@pytest.mark.django_db
def test_mobile_has_a_direct_default_action_and_a_separate_accessible_disclosure(rf, staff_user, facility):
    navigation = _navigation(rf, staff_user, facility, "mobile")
    root = _one(navigation, "data-testid", "quick-create-mobile")
    primary = _one(root, "data-quick-create-primary")
    trigger = _one(root, "data-testid", "mobile-nav-create")
    panel = _one(root, "data-testid", "mobile-create-dropdown")
    trigger_attributes = dict(trigger.attributes)
    panel_attributes = dict(panel.attributes)

    assert primary.name == "a"
    assert dict(primary.attributes)["href"] == reverse("core:event_create")
    assert trigger.name == "button"
    assert trigger_attributes["type"] == "button"
    assert trigger_attributes["aria-haspopup"] == "true"
    assert trigger_attributes["aria-expanded"] == "false"
    assert trigger_attributes[":aria-expanded"] == "ariaExpanded"
    assert trigger_attributes["aria-label"]
    assert trigger_attributes["aria-controls"] == panel_attributes["id"]
    assert len(_find(navigation, "id", panel_attributes["id"])) == 1
    assert dict(root.attributes)["@keydown.escape"] == "closeWithFocus"
    assert trigger_attributes["x-ref"] == "trigger"
    assert panel_attributes["@click.away"] == "close"
    assert "x-cloak" in panel_attributes


@pytest.mark.django_db
@pytest.mark.parametrize("variant", _VARIANTS)
def test_personal_recent_and_fixed_sort_orders_are_available(rf, staff_user, facility, variant):
    navigation = _navigation(rf, staff_user, facility, variant)
    select = _one(navigation, "data-quick-create-mode")
    options = [element for element in _elements(select) if element.name == "option"]

    assert select.name == "select"
    assert dict(select.attributes)["aria-label"]
    assert [dict(option.attributes)["value"] for option in options] == ["smart", "recent", "fixed"]
