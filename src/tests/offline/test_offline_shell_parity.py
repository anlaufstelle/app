"""The precached offline shells offer the same frame as the online pages (Refs #2983, #2989).

Each section pins one difference the online/offline comparison in the browser found, at the
place where it starts: the rendered shell, the facility snapshot it reads, or the shared text
both modes take a name from.
"""

from __future__ import annotations

from html.parser import HTMLParser

import pytest
from django.conf import settings
from django.middleware.csrf import get_token
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import translation

from core import nav
from core.models import Settings, User
from core.services.system import build_facility_offline_bundle

# Containers of the navigation in the order the shells render them.
_CONTAINERS = {"offline-nav-desktop": "sidebar", "offline-nav": "bottom", "mobile-more-items": "more"}


class _ShellParser(HTMLParser):
    """Collects the start tags of a page and the navigation container each one sits in."""

    def __init__(self) -> None:
        super().__init__()
        self.container = ""
        self.tags: list[tuple[str, str, dict[str, str | None]]] = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        self.container = _CONTAINERS.get(attributes.get("data-testid") or "", self.container)
        self.tags.append((self.container, tag, attributes))


def _parse(response) -> _ShellParser:
    assert response.status_code == 200
    parser = _ShellParser()
    parser.feed(response.content.decode())
    return parser


def _shell(client, url_name="core:offline_zeitstrom_shell", language="de") -> _ShellParser:
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    return _parse(client.get(reverse(url_name), headers={"accept-language": language}))


def _nav_keys(parser: _ShellParser, container: str) -> list[str]:
    return [
        attributes["data-offline-nav-key"]
        for where, _tag, attributes in parser.tags
        if where == container and "data-offline-nav-key" in attributes
    ]


def _nav_entry(parser: _ShellParser, container: str, key: str) -> dict[str, str | None]:
    found = [
        attributes
        for where, _tag, attributes in parser.tags
        if where == container and attributes.get("data-offline-nav-key") == key
    ]
    assert len(found) == 1, (container, key, len(found))
    return found[0]


def _fresh(user):
    """The user as a new request sees it (module switches are cached on the instance)."""
    return User.objects.get(pk=user.pk)


# --- "Übergabe" in the offline navigation -----------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("url_name", ["core:offline_zeitstrom_shell", "core:offline_client_list_shell"])
def test_shell_offers_the_handover_where_the_online_navigation_has_it(client, url_name):
    parser = _shell(client, url_name)
    sidebar = [item.key for item in nav.SIDEBAR if not item.external]
    more = [item.key for item in nav.MOBILE_MORE if not item.external]

    assert _nav_keys(parser, "sidebar") == sidebar
    assert _nav_keys(parser, "more") == more
    assert sidebar.index("handover") == sidebar.index("zeitstrom") + 1
    for container in ("sidebar", "more"):
        entry = _nav_entry(parser, container, "handover")
        # A server destination: hidden until the snapshot lists it, then a link with an explanation.
        assert entry["data-offline-nav-url"] == reverse("core:handover")
        assert "hidden" in entry
        assert "href" not in entry
        assert entry["aria-describedby"] == "offline-server-navigation"
        assert entry["title"] == "Bei Verbindung zum Server verfügbar."
        assert entry["data-testid"] == (nav.HANDOVER.testid if container == "sidebar" else nav.HANDOVER.mobile_testid)


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["staff_user", "assistant_user", "lead_user"])
def test_snapshot_lists_every_sidebar_entry_the_role_sees_online(request, facility, role):
    user = request.getfixturevalue(role)
    links = build_facility_offline_bundle(user, facility)["navigation"]["links"]

    online = sorted(item.key for item in nav.visible_items(nav.SIDEBAR, user) if not item.external)
    assert links == online
    assert "handover" in links


@pytest.mark.django_db
def test_snapshot_leaves_out_the_handover_where_the_facility_switched_it_off(
    facility, staff_user, second_facility, second_facility_user
):
    Settings.objects.create(facility=facility, feature_handover=False)
    Settings.objects.create(facility=second_facility, feature_handover=True)

    switched_off = build_facility_offline_bundle(_fresh(staff_user), facility)["navigation"]["links"]
    switched_on = build_facility_offline_bundle(_fresh(second_facility_user), second_facility)["navigation"]["links"]

    assert "handover" not in switched_off
    assert "zeitstrom" in switched_off
    assert "handover" in switched_on


# --- Head of the sidebar ----------------------------------------------------------------------


@pytest.mark.django_db
def test_snapshot_carries_the_name_of_the_callers_facility(facility, staff_user, second_facility, second_facility_user):
    own = build_facility_offline_bundle(staff_user, facility)
    other = build_facility_offline_bundle(second_facility_user, second_facility)

    assert own["facility_name"] == facility.name
    assert other["facility_name"] == second_facility.name
    assert facility.name != second_facility.name


def _sidebar_head(parser: _ShellParser) -> list[tuple[str, dict[str, str | None]]]:
    """The tags of the sidebar's first link (the head with the organisation and facility lines)."""
    tags = [(tag, attributes) for where, tag, attributes in parser.tags if where == "sidebar"]
    start = next(index for index, (tag, _attributes) in enumerate(tags) if tag == "a")
    end = next(index for index, (tag, _attributes) in enumerate(tags) if index > start and tag == "a")
    return tags[start:end]


@pytest.mark.django_db
@pytest.mark.parametrize("url_name", ["core:offline_zeitstrom_shell", "core:offline_client_list_shell"])
def test_shell_keeps_the_facility_line_of_the_sidebar_head_without_a_name(client, staff_user, facility, url_name):
    client.force_login(staff_user)
    response = client.get(reverse(url_name), headers={"accept-language": "de"})
    head = _sidebar_head(_parse(response))

    lines = [attributes for tag, attributes in head if tag == "div" and "truncate" in (attributes.get("class") or "")]
    assert len(lines) == 2, head
    # The second line is the slot offline-shell.js fills from the snapshot; the shell itself names nobody.
    assert "data-offline-facility-name" in lines[1]
    assert lines[1]["class"] == "text-[12px] text-ink-muted mt-0.5 truncate"
    assert facility.name not in response.content.decode()


# --- Accessible name of the phone's create button ---------------------------------------------


def _online_mobile_navigation(rf, user, facility) -> _ShellParser:
    request = rf.get(reverse("core:zeitstrom"))
    request.user = user
    request.current_facility = facility
    parser = _ShellParser()
    parser.feed(
        render_to_string(
            "partials/_navigation_mobile.html",
            {"request": request, "user": user, "current_facility": facility, "csrf_token": get_token(request)},
        )
    )
    return parser


def _primaries(parser: _ShellParser) -> dict[str, dict[str, str | None]]:
    return {
        attributes["data-quick-create-action"]: attributes
        for _where, _tag, attributes in parser.tags
        if "data-quick-create-primary" in attributes
    }


def _row_names(parser: _ShellParser) -> dict[str, str | None]:
    """The shared accessible name each action row of the create menu carries."""
    return {
        attributes["data-quick-create-action"]: attributes.get("data-quick-create-name")
        for _where, _tag, attributes in parser.tags
        if "data-quick-label" in attributes
    }


@pytest.mark.django_db
@pytest.mark.parametrize("language", ["de", "en"])
def test_phone_create_button_has_the_same_accessible_name_online_and_offline(
    rf, client, staff_user, facility, language
):
    with translation.override(language):
        online = _online_mobile_navigation(rf, staff_user, facility)
        expected = {action.key: f"{action.label}: {description}" for action, description in nav.QUICK_CREATE}
    offline = _shell(client, language=language)

    online_rows, offline_rows = _row_names(online), _row_names(offline)
    assert online_rows == {key: expected[key] for key in ("event", "client", "workitem", "case")}
    assert offline_rows == {key: expected[key] for key in ("event", "workitem")}
    # Online the first action is the direct one; quick-create.js renames it from the same row text.
    assert _primaries(online)["event"]["aria-label"] == online_rows["event"]
    # Offline either local action can be the direct one; each carries the online name of its row.
    offline_primaries = _primaries(offline)
    assert set(offline_primaries) == {"event", "workitem"}
    for key, attributes in offline_primaries.items():
        assert attributes["aria-label"] == online_rows[key], key
    if language == "de":
        assert offline_primaries["event"]["aria-label"] == "Ereignis: Gespräch oder Kontakt dokumentieren"


# --- Return link and heading in the phone's header ---------------------------------------------


def _app_shell(client) -> str:
    body = client.get(reverse("service_worker")).content.decode()
    return body.split("const APP_SHELL = [", 1)[1].split("];", 1)[0]


@pytest.mark.django_db
@pytest.mark.parametrize("url_name", ["core:offline_client_shell", "core:offline_client_list_shell"])
def test_shell_has_the_mobile_orientation_slot_of_the_online_pages(client, url_name):
    tags = [(tag, attributes) for _where, tag, attributes in _shell(client, url_name).tags]
    ids = [attributes.get("id") for _tag, attributes in tags]

    # Same place as in base.html: right after the quick-exit row, inside the sticky header.
    bar = ids.index("quick-exit-bar")
    slot = ids.index("mobile-page-orientation")
    assert slot > bar
    assert ids.index("main-content") > slot
    assert tags[slot] == ("div", {"id": "mobile-page-orientation", "class": "hidden"})
    content = [attributes for _tag, attributes in tags if "data-page-content" in attributes]
    assert len(content) == 1
    main = ids.index("main-content")
    assert tags.index(("div", content[0])) == main + 1
    scripts = [attributes.get("src") for tag, attributes in tags if tag == "script"]
    assert "/static/js/mobile-page-header.js" in scripts
    assert "/static/js/mobile-page-header.js" in _app_shell(client)
