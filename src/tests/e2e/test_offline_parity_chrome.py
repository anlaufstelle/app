"""E2E: frame and navigation online against a cold offline start (Refs #2989, #2983).

The same pages are opened in one browser context, first online and then after a cold offline start
(HTTP cache off, so the shells come from the service worker's precache): Zeitstrom, Personenliste,
the dossier of a person taken offline and Aufgaben. Every offline page must be an offline shell.
Compared are the navigation entries (label, icon, address, active marking both as ``aria-current``
and as rendered colour, background and weight, box, vertical gap to the neighbouring entry), the
header (quick exit, search slot), "Neu erstellen", the mobile "Mehr" menu and the full tab order of
header and navigation, at 1280 px and 390 px, as Fachkraft and Assistenz, in German and English.

Differences that are part of the design and are therefore left out of the comparison:

* The offline shell is account-neutral (Refs #1966): no profile, language or sign-out controls, and
  the sidebar head reads "Anlaufstelle" instead of the organisation and leads to the Zeitstrom. Its
  second line names the facility from the local snapshot and keeps its height without one.
* "Hilfe" leads online to the help page of the current page, offline to the help start page.
* The search slot holds a placeholder offline, except on the person list, where it searches the
  local pseudonyms; the box of the slot is compared, not its content.
* "Neu erstellen" offers offline only what can be recorded locally (contact, task), in the same order.
* The connection status bar differs by purpose; its links are not part of the compared tab order.

Dedicated browser checks cover the handover entry, sidebar height, mobile create label
and active sidebar colour.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from ._axe import AXE_SCRIPT_PATH, run_axe
from ._helpers import wait_until
from ._offline_parity import (
    BOX_TOLERANCE_PX,
    create_person,
    delete_person,
    describe_chrome,
    describe_create_menu,
    describe_more_menu,
    expect_offline_shell,
    frame_stops,
    go_cold_offline,
    parity_context,
    record_evidence,
    tab_sequence,
    take_person_offline,
)
from .test_quick_exit import _READ_PERSISTED_KEY, EXIT_TARGET, _set_facility_settings

pytestmark = pytest.mark.e2e

OFFLINE_CREATE = ("/events/new/", "/workitems/new/")
WIDTHS = [pytest.param(1280, id="1280"), pytest.param(390, id="390")]
ROLES = [pytest.param("staff", id="staff"), pytest.param("assistant", id="assistant")]
LANGUAGES = [pytest.param("de", id="de"), pytest.param("en", id="en")]


@pytest.fixture(scope="module")
def person(e2e_env):
    created = create_person(e2e_env)
    yield created
    delete_person(e2e_env, created)


def _pages(person):
    return {
        "timeline": "/timeline/",
        "clients": "/clients/",
        "dossier": f"/clients/{person['pk']}/",
        "workitems": "/workitems/",
    }


def _path(href):
    if not href or href.startswith("#"):
        return href
    path = urlsplit(href).path
    return "/help/" if path.startswith("/help/") else path


def _snapshot(page, width):
    chrome = describe_chrome(page)
    snapshot = {"chrome": chrome, "create": describe_create_menu(page)}
    if width < 768:
        snapshot["more"] = describe_more_menu(page)
    return snapshot


def _visit_online_then_cold_offline(page, base_url, pages, width, evidence_prefix):
    online, offline = {}, {}
    for path in pages.values():
        page.goto(f"{base_url}{path}", wait_until="domcontentloaded")
        online[path] = _snapshot(page, width)
    for index, (name, path) in enumerate(pages.items()):
        if index == 0:
            go_cold_offline(page, base_url, path)
        else:
            page.goto(f"{base_url}{path}", wait_until="domcontentloaded")
            expect_offline_shell(page)
        offline[path] = _snapshot(page, width)
        actual_path = urlsplit(page.url).path
        assert actual_path == path
        record_evidence(
            page,
            f"{evidence_prefix}-{name}",
            {"path": actual_path, "online": online[path], "offline": offline[path]},
        )
    return online, offline


def _entries(chrome, *, area="entry"):
    return [entry for entry in chrome["nav"]["entries"] if entry["area"] == area]


def _box_problems(label, online, offline, keys=("x", "y", "w", "h")):
    if online is None or offline is None:
        return [] if online is offline else [f"{label}: present online {online!r}, offline {offline!r}"]
    drift = {key: (online[key], offline[key]) for key in keys if abs(online[key] - offline[key]) > BOX_TOLERANCE_PX}
    return [f"{label}: box differs (online, offline) {drift}"] if drift else []


def _compare_chrome(online, offline, *, width, language):
    """Return every difference between the two snapshots that is not part of the design."""
    problems = []
    on, off = online["chrome"], offline["chrome"]
    if on["offline"] is not False or off["offline"] is not True:
        problems.append(f"offline shell online {on['offline']!r}, offline {off['offline']!r}")
    if off["lang"] != language or on["lang"] != language:
        problems.append(f"page language online {on['lang']!r}, offline {off['lang']!r}, expected {language!r}")
    if on["nav"]["label"] != off["nav"]["label"]:
        problems.append(f"navigation label {on['nav']['label']!r} != {off['nav']['label']!r}")
    problems += _box_problems("navigation", on["nav"]["box"], off["nav"]["box"])
    problems += _box_problems("header bar", on["header"]["bar"], off["header"]["bar"])
    problems += _box_problems("quick exit", on["header"]["exit"]["box"], off["header"]["exit"]["box"])
    if on["header"]["exit"]["name"] != off["header"]["exit"]["name"]:
        problems.append(f"quick exit name {on['header']['exit']['name']!r} != {off['header']['exit']['name']!r}")
    problems += _box_problems(
        "search slot", on["header"]["search"] and on["header"]["search"]["box"], off["header"]["search"]["box"]
    )

    if width >= 768:
        problems += _box_problems(
            "sidebar head", _entries(on, area="brand")[0]["box"], _entries(off, area="brand")[0]["box"]
        )
    expected = _entries(on)
    actual = _entries(off)
    if [entry["label"] for entry in expected] != [entry["label"] for entry in actual]:
        problems.append(
            f"navigation entries online {[e['label'] for e in expected]} != offline {[e['label'] for e in actual]}"
        )
    else:
        for want, got in zip(expected, actual, strict=True):
            for key in ("icon", "current", "tag"):
                if want[key] != got[key]:
                    problems.append(f"navigation entry {want['label']!r}: {key} {want[key]!r} != {got[key]!r}")
            want_look, got_look = want["look"], got["look"]
            if want_look != got_look:
                problems.append(f"navigation entry {want['label']!r}: look {want_look!r} != {got_look!r}")
            if _path(want["href"]) != _path(got["href"]):
                problems.append(f"navigation entry {want['label']!r}: address {want['href']!r} != {got['href']!r}")
            problems += _box_problems(f"navigation entry {want['label']!r}", want["box"], got["box"])
        if width >= 768:
            pairs = zip(expected, expected[1:], actual, actual[1:], strict=False)
            for above, below, got_above, got_below in pairs:
                gap_online = below["box"]["y"] - above["box"]["y"]
                gap_offline = got_below["box"]["y"] - got_above["box"]["y"]
                if abs(gap_online - gap_offline) > BOX_TOLERANCE_PX:
                    problems.append(
                        f"navigation entry {below['label']!r}: gap to {above['label']!r} "
                        f"online {gap_online} != offline {gap_offline}"
                    )

    wanted_create = [
        {key: (_path(item["href"]) if key == "href" else item[key]) for key in ("href", "label", "icon")}
        for item in online["create"]
        if _path(item["href"]) in OFFLINE_CREATE
    ]
    got_create = [
        {key: (_path(item["href"]) if key == "href" else item[key]) for key in ("href", "label", "icon")}
        for item in offline["create"]
    ]
    if not any(item["href"] == "/events/new/" for item in wanted_create):
        problems.append(f"'Neu erstellen' online offers no contact entry: {online['create']}")
    if wanted_create != got_create:
        problems.append(f"'Neu erstellen' online {wanted_create} != offline {got_create}")

    if "more" in online:
        wanted_more = [(_path(e["href"]), e["label"]) for e in online["more"] if not e["account"]]
        got_more = [(_path(e["href"]), e["label"]) for e in offline["more"] if not e["account"]]
        if wanted_more != got_more:
            problems.append(f"'Mehr' online {wanted_more} != offline {got_more}")
    return problems


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("width", WIDTHS)
def test_chrome_matches_online_and_cold_offline(browser, base_url, e2e_env, person, width, role, language):
    """K1.1-K1.4: navigation, marking, search slot and "Neu erstellen" match on four pages.

    K4.8, K4.10 only as a Chromium desktop pre-run; installed PWAs on iOS and Android are not covered.
    """
    with parity_context(browser, base_url, e2e_env, width=width, role=role, language=language) as page:
        take_person_offline(page, person["pk"])
        pages = _pages(person)
        online, offline = _visit_online_then_cold_offline(
            page, base_url, pages, width, f"chrome-{width}-{role}-{language}"
        )

        problems = {}
        for path in pages.values():
            found = _compare_chrome(online[path], offline[path], width=width, language=language)
            if found:
                problems[path] = found
        assert not problems, problems
        # The marking follows the page, not a fixed entry: each page marks its own section offline.
        current = {
            path: [e["label"] for e in _entries(offline[path]["chrome"]) if e["current"] == "page"]
            for path in pages.values()
        }
        assert len({tuple(labels) for labels in current.values()}) == 3, current
        assert all(len(labels) == 1 for labels in current.values()), current


def _frame(stops, *, drop_search):
    """Header and navigation stops in a form that online and offline share (see module docstring)."""
    frame = []
    for stop in frame_stops(stops):
        if stop["region"] == "account":
            continue
        if stop["region"] == "brand":
            frame.append(("brand",))
        elif stop["region"] == "header" and stop["tag"] == "input":
            if not drop_search:
                frame.append(("header", "search field"))
        elif stop["testid"] == "mobile-create-primary":
            frame.append(("nav", "create", _path(stop["href"])))
        else:
            frame.append((stop["region"], stop["tag"], _path(stop["href"]), stop["label"]))
    return frame


@pytest.mark.usefixtures("steady_shift")
@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("width", WIDTHS)
def test_full_tab_order_matches_online_and_offline(browser, base_url, e2e_env, width, role):
    """K1.5, K1.6: the whole tab order of header and navigation is the same; every stop is visible."""
    pages = ("/timeline/", "/clients/")
    with parity_context(browser, base_url, e2e_env, width=width, role=role) as page:
        online = {}
        for path in pages:
            page.goto(f"{base_url}{path}", wait_until="domcontentloaded")
            online[path] = tab_sequence(page)
        offline = {}
        for index, path in enumerate(pages):
            if index == 0:
                go_cold_offline(page, base_url, path)
            else:
                page.goto(f"{base_url}{path}", wait_until="domcontentloaded")
                expect_offline_shell(page)
            offline[path] = tab_sequence(page)
            actual_path = urlsplit(page.url).path
            assert actual_path == path
            record_evidence(
                page,
                f"tabs-{width}-{role}-{path.strip('/')}",
                {"path": actual_path, "online": online[path], "offline": offline[path]},
            )

        for path in pages:
            for mode, stops in (("online", online[path]), ("offline", offline[path])):
                assert [stop["label"] for stop in stops[:2]] == ["Zum Inhalt springen", "Schnell verlassen"], (
                    mode,
                    path,
                    stops[:2],
                )
                hidden = [stop for stop in stops if not stop["visible"]]
                assert not hidden, (mode, path, hidden)
            offline_has_search = any(s["region"] == "header" and s["tag"] == "input" for s in offline[path])
            assert _frame(online[path], drop_search=not offline_has_search) == _frame(
                offline[path], drop_search=False
            ), path
            # The search is a tab stop wherever it works offline: on the person list.
            assert offline_has_search is (path == "/clients/"), path


@pytest.fixture
def leave_to_offline_page(e2e_env, base_url):
    _set_facility_settings(e2e_env, quick_exit_url=f"{base_url}/offline/", privacy_screen=False)
    yield f"{base_url}/offline/"
    _set_facility_settings(e2e_env, quick_exit_url=EXIT_TARGET, privacy_screen=False)


@pytest.mark.parametrize(
    ("target", "ready"),
    [
        pytest.param("dossier", "offline-client-header", id="dossier"),
        pytest.param("/events/new/", "offline-event-create-form", id="form"),
    ],
)
def test_quick_exit_leaves_from_cold_offline_on_a_phone(
    browser, base_url, e2e_env, person, leave_to_offline_page, target, ready
):
    """K1.7, K1.8: at 390 px with touch, a tap on "Schnell verlassen" leaves the offline dossier and form.

    The target is same-origin (``/offline/``, precached): an external address is not reachable without
    a network. After the document has changed, the stored offline key must be gone, which is the only
    lock there is offline.
    """
    path = f"/clients/{person['pk']}/" if target == "dossier" else target
    with parity_context(browser, base_url, e2e_env, width=390) as page:
        take_person_offline(page, person["pk"])
        page.goto(f"{base_url}/clients/", wait_until="domcontentloaded")
        assert (
            page.evaluate("() => JSON.parse(localStorage.getItem('anlaufstelle.quickExit')).url")
            == leave_to_offline_page
        )
        assert page.evaluate(_READ_PERSISTED_KEY) == "present"

        go_cold_offline(page, base_url, path)
        expect(page.get_by_test_id(ready)).to_be_visible(timeout=15000)
        button = page.get_by_test_id("quick-exit-button")
        box = button.bounding_box()
        assert box["width"] >= 44 and box["height"] >= 44, box
        center = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        assert page.evaluate(
            "([x, y]) => document.elementFromPoint(x, y)?.closest('#quick-exit-button') !== null", center
        )
        with page.expect_navigation(url=re.compile(r"/offline/$"), timeout=15000):
            button.tap()
        assert page.evaluate(_READ_PERSISTED_KEY) is None


# --- The comparison itself (synthetic snapshots, no browser) ------------------------------------------

INK = "oklch(0.18 0.01 75)"
ACCENT = "oklch(0.44 0.11 168)"
THIRD = "oklch(0.30 0.05 30)"
ACTIVE_BACKGROUND = "oklch(0.94 0.04 168)"
NO_BACKGROUND = "rgba(0, 0, 0, 0)"
SYNTHETIC_ENTRIES = (("Zeitstrom", "/timeline/"), ("Personen", "/clients/"), ("Aufgaben", "/workitems/"))


def _box(x, y, w, h):
    return {"x": x, "y": y, "w": w, "h": h}


def _synthetic_entry(
    label, href, *, area="entry", y=0, current=None, color=INK, background=NO_BACKGROUND, weight="500"
):
    return {
        "area": area,
        "tag": "a",
        "href": href,
        "label": label,
        "name": label,
        "icon": f"<path d='{label}'/>",
        "current": current,
        "testid": None,
        "box": _box(8, y, 224, 44),
        "look": {"color": color, "background": background, "weight": weight},
    }


def _synthetic_snapshot(*, offline, active="Zeitstrom", colour=INK, background=ACTIVE_BACKGROUND, weight="600"):
    """A minimal snapshot in the shape of ``describe_chrome`` / ``_snapshot`` (desktop, no 'Mehr' menu).

    The active entry carries ``colour``, ``background`` and ``weight``; the others are ink on no background.
    """
    entries = [_synthetic_entry("Anlaufstelle", "/timeline/", area="brand")]
    for index, (label, href) in enumerate(SYNTHETIC_ENTRIES):
        marked = {"current": "page", "color": colour, "background": background, "weight": weight}
        entries.append(_synthetic_entry(label, href, y=80 + 45 * index, **(marked if label == active else {})))
    chrome = {
        "path": "/timeline/",
        "offline": offline,
        "lang": "de",
        "nav": {"label": "Hauptnavigation", "box": _box(0, 0, 240, 800), "entries": entries},
        "header": {
            "bar": _box(240, 0, 1040, 56),
            "exit": {"name": "Schnell verlassen", "box": _box(1100, 8, 160, 40)},
            "search": {"box": _box(260, 8, 400, 40)},
        },
    }
    create = [{"href": "/events/new/", "label": "Kontakt", "icon": "<path d='c'/>"}]
    return {"chrome": chrome, "create": create}


def _synthetic_problems(*, width=1280, **offline_look):
    return _compare_chrome(
        _synthetic_snapshot(offline=False),
        _synthetic_snapshot(offline=True, **offline_look),
        width=width,
        language="de",
    )


def _look_problems(problems, label="Zeitstrom"):
    return [problem for problem in problems if f"navigation entry '{label}': look" in problem]


def test_comparison_accepts_identical_snapshots():
    """Baseline: equal snapshots give no difference, so the cases below fail only for their own change."""
    assert _synthetic_problems(colour=INK) == []


def test_comparison_reports_ink_and_accent_on_the_active_desktop_entry():
    assert _look_problems(_synthetic_problems(colour=ACCENT))


@pytest.mark.parametrize(
    ("online_colour", "offline_colour"),
    [
        pytest.param(INK, THIRD, id="third-colour-offline"),
        pytest.param(THIRD, ACCENT, id="third-colour-online"),
        pytest.param(ACCENT, INK, id="reversed-pair"),
        pytest.param(ACCENT, ACCENT, id="equal-accent"),
    ],
)
def test_comparison_reports_other_colours_of_the_active_desktop_entry(online_colour, offline_colour):
    online = _synthetic_snapshot(offline=False, colour=online_colour)
    offline = _synthetic_snapshot(offline=True, colour=offline_colour)
    problems = _compare_chrome(online, offline, width=1280, language="de")
    equal = online_colour == offline_colour
    assert bool(_look_problems(problems)) is not equal, problems


def test_comparison_reports_an_inactive_entry_colour_difference():
    online = _synthetic_snapshot(offline=False)
    offline = _synthetic_snapshot(offline=True)
    next(e for e in offline["chrome"]["nav"]["entries"] if e["label"] == "Personen")["look"]["color"] = ACCENT
    problems = _compare_chrome(online, offline, width=1280, language="de")
    assert _look_problems(problems, "Personen"), problems
    assert not _look_problems(problems, "Zeitstrom"), problems


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"background": NO_BACKGROUND}, id="background"),
        pytest.param({"weight": "500"}, id="weight"),
    ],
)
def test_comparison_reports_background_and_weight_differences(changes):
    assert _look_problems(_synthetic_problems(**changes))


def test_comparison_reports_a_lost_active_marking():
    problems = _synthetic_problems(active="Personen")
    assert any("current" in problem for problem in problems), problems


def test_comparison_reports_an_active_entry_colour_difference_at_phone_width():
    assert _look_problems(_synthetic_problems(width=390, colour=ACCENT))


def _body_colours(page):
    return page.locator("body").evaluate("""element => {
        const style = getComputedStyle(element);
        return [style.backgroundColor, style.color];
    }""")


def _shell_colours_and_contrast(page, base_url, colour_scheme):
    page.emulate_media(color_scheme=colour_scheme)
    violations = run_axe(page, base_url).violations
    contrast_targets = sorted(
        ", ".join(map(str, node["target"]))
        for violation in violations
        if violation["rule"] == "color-contrast"
        for node in violation["nodes"]
    )
    light_background = page.locator("body").evaluate("""element => {
        const canvas = document.createElement("canvas");
        canvas.width = canvas.height = 1;
        const sample = canvas.getContext("2d");
        sample.fillStyle = getComputedStyle(element).backgroundColor;
        sample.fillRect(0, 0, 1, 1);
        const [red, green, blue, alpha] = sample.getImageData(0, 0, 1, 1).data;
        return alpha === 255 && Math.min(red, green, blue) >= 200;
    }""")
    return {"colours": _body_colours(page), "contrast": contrast_targets, "light_background": light_background}


@pytest.mark.usefixtures("steady_shift")
@pytest.mark.parametrize("width", WIDTHS)
def test_dark_system_setting_keeps_shell_readable(browser, base_url, e2e_env, width):
    """K4.11: the online and offline application keep their light palette and contrast."""
    with parity_context(browser, base_url, e2e_env, width=width) as page:
        page.goto(f"{base_url}/timeline/", wait_until="domcontentloaded")
        expect_offline_shell(page, False)
        online_light = _shell_colours_and_contrast(page, base_url, "light")
        online_dark = _shell_colours_and_contrast(page, base_url, "dark")
        assert wait_until(
            page,
            lambda: page.evaluate("async url => Boolean(await caches.match(url))", f"{base_url}{AXE_SCRIPT_PATH}"),
        ), "The same-origin axe asset must be cached before switching offline."

        go_cold_offline(page, base_url, "/timeline/")
        expect_offline_shell(page)
        offline_light = _shell_colours_and_contrast(page, base_url, "light")
        offline_dark = _shell_colours_and_contrast(page, base_url, "dark")
        record_evidence(page, f"system-dark-shell-{width}", {"online": online_dark, "offline": offline_dark})

        for light, dark in ((online_light, online_dark), (offline_light, offline_dark)):
            assert light["light_background"], light["colours"]
            assert dark["light_background"], dark["colours"]
            assert dark["colours"] == light["colours"]
            assert set(dark["contrast"]) <= set(light["contrast"])

        page.goto(f"{base_url}/offline/", wait_until="domcontentloaded")
        offline_notice_dark = _body_colours(page)
        page.emulate_media(color_scheme="light")
        offline_notice_light = _body_colours(page)
        assert offline_notice_dark[0] != offline_notice_light[0]
        assert offline_notice_dark[1] != offline_notice_light[1]


# --- Dedicated browser checks for navigation ---------------------------------------------------------


def _offline_and_online_chrome(browser, base_url, e2e_env, width, *, more=False):
    with parity_context(browser, base_url, e2e_env, width=width) as page:
        page.goto(f"{base_url}/timeline/", wait_until="domcontentloaded")
        online = describe_chrome(page)
        online_more = describe_more_menu(page) if more else None
        go_cold_offline(page, base_url, "/timeline/")
        offline = describe_chrome(page)
        offline_more = describe_more_menu(page) if more else None
    return online, offline, online_more, offline_more


@pytest.mark.parametrize("width", WIDTHS)
def test_handover_entry_is_offered_offline_like_online(browser, base_url, e2e_env, width):
    """K1.1: the offline navigation lists the same entries as online, "Übergabe" included."""
    online, offline, online_more, offline_more = _offline_and_online_chrome(
        browser, base_url, e2e_env, width, more=width < 768
    )
    if width >= 768:
        assert [e["label"] for e in _entries(offline)] == [e["label"] for e in _entries(online)]
    else:
        assert [e["label"] for e in offline_more if not e["account"]] == [
            e["label"] for e in online_more if not e["account"]
        ]


def test_sidebar_entries_start_at_the_same_height_offline(browser, base_url, e2e_env):
    """K1.1 (position): the first sidebar entry sits at the same height online and offline."""
    online, offline, _, _ = _offline_and_online_chrome(browser, base_url, e2e_env, 1280)
    assert _entries(offline)[0]["label"] == _entries(online)[0]["label"]
    assert abs(_entries(offline)[0]["box"]["y"] - _entries(online)[0]["box"]["y"]) <= BOX_TOLERANCE_PX


def test_phone_create_button_has_the_same_accessible_name_offline(browser, base_url, e2e_env):
    """K1.4, K1.5: the mobile create button reads the same to a screen reader online and offline."""
    online, offline, _, _ = _offline_and_online_chrome(browser, base_url, e2e_env, 390)

    def name(chrome):
        return next(e["name"] for e in _entries(chrome) if e["testid"] == "mobile-create-primary")

    assert name(offline) == name(online)


def test_active_sidebar_entry_has_the_same_text_colour_offline(browser, base_url, e2e_env):
    """K1.2 (1280 px): the active sidebar entry has the same text colour online and offline."""
    online, offline, _, _ = _offline_and_online_chrome(browser, base_url, e2e_env, 1280)

    def active(chrome):
        return next(e for e in _entries(chrome) if e["current"] == "page")

    assert active(offline)["label"] == active(online)["label"]
    assert active(offline)["look"]["color"] == active(online)["look"]["color"]


@pytest.mark.usefixtures("steady_shift")
@pytest.mark.offline_smoke
def test_online_phone_navigation_and_create_menu(browser, base_url, e2e_env):
    """Cover the online half on engines without Chromium's cache isolation."""
    with parity_context(browser, base_url, e2e_env, width=390, timezone_id="Europe/Berlin") as page:
        url = f"{base_url}/timeline/"
        response = page.goto(url, wait_until="domcontentloaded")
        assert response and response.ok and page.url == url
        chrome = describe_chrome(page)
        assert chrome["offline"] is False
        entries = _entries(chrome)
        assert {"/timeline/", "/clients/", "/workitems/"} <= {_path(item["href"]) for item in entries}
        assert [_path(item["href"]) for item in entries if item["current"] == "page"] == ["/timeline/"]
        menu = describe_create_menu(page)
        assert "/events/new/" in {_path(item["href"]) for item in menu}
        record_evidence(
            page,
            f"online-nav-{browser.browser_type.name}",
            {
                "version": browser.version,
                "chrome": chrome,
                "create": menu,
            },
        )
