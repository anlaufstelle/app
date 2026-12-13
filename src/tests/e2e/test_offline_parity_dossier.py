"""E2E: one person taken offline, dossier and person list online against a cold offline start (Refs #2989, #2985).

A person with two profile fields, an open case, an open task and two contacts of two different
document types is taken offline with the dossier's own "Offline mitnehmen" action. Its dossier is
then described online and after a cold offline start (HTTP cache off, shells from the precache) and
compared: heading, contact stage and age, the order of the profile fields and of the chronicle
(newest first, told apart by the document type), the main actions and where they sit, the case and
the task. Assistenz sees no case details in either mode.

The second part walks the person list with search, filters and sort order to a dossier and back,
once with the browser's Back and once with the page's return link, with the keyboard, online and
offline with the same address; offline also from a dossier that was not prepared. Every offline
step is checked to be an offline shell.

Differences that are part of the design: offline offers only the actions that work without the
server (record a contact, create a task), shows "Lokaler Datenstand" instead of "Lokal verfügbar",
and names the profile section without the profile type. Deviations the comparison found once
(the time text of the chronicle, the return link in the phone header) are pinned by their own tests
at the end of this file.
"""

from __future__ import annotations

import re
import uuid
from urllib.parse import quote

import pytest
from playwright.sync_api import expect

from ._offline_parity import (
    BOX_TOLERANCE_PX,
    create_person,
    delete_person,
    describe_dossier,
    expect_offline_shell,
    go_cold_offline,
    parity_context,
    record_evidence,
    take_offline_from_dossier,
    take_person_offline,
)

pytestmark = pytest.mark.e2e

CONTACT_HOURS = (27, 3)
"""The older contact is created first, so neither creation order nor the order of the list matches
the expected chronicle order (newest first)."""
BADGES = {"de": ["Mit Zusatzangaben", "18–26"], "en": ["With additional details", "18–26"]}
"""Contact stage "qualified" and age "18_26" of :func:`create_person`, as the dossier header shows them."""


@pytest.fixture
def person(e2e_env):
    created = create_person(e2e_env, contact_hours=CONTACT_HOURS, distinct_kinds=True)
    yield created
    delete_person(e2e_env, created)


def _newest_first(person):
    return [kind for _, kind in sorted(zip(CONTACT_HOURS, person["kinds"], strict=True))]


def _section(heading):
    """The section name without the profile type the online page adds in brackets."""
    return re.sub(r"\s*\(.*\)$", "", heading)


def _online_and_offline_dossier(page, base_url, person):
    path = f"/clients/{person['pk']}/"
    page.goto(f"{base_url}{path}", wait_until="domcontentloaded")
    take_offline_from_dossier(page)
    online = describe_dossier(page)
    go_cold_offline(page, base_url, path)
    expect(page.get_by_test_id("offline-client-header")).to_be_visible(timeout=15000)
    expect(page.get_by_test_id("offline-event")).to_have_count(len(person["contacts"]))
    offline = describe_dossier(page)
    return online, offline


def _right(box):
    return box["x"] + box["w"]


@pytest.mark.parametrize(
    ("width", "role", "language"),
    [
        pytest.param(1280, "staff", "de", id="1280-staff-de"),
        pytest.param(1280, "assistant", "de", id="1280-assistant-de"),
        pytest.param(390, "staff", "de", id="390-staff-de"),
        pytest.param(390, "assistant", "de", id="390-assistant-de"),
        pytest.param(390, "assistant", "en", id="390-assistant-en"),
    ],
)
def test_same_person_online_and_offline_dossier(browser, base_url, e2e_env, person, width, role, language):
    """K1.9, K4.8, #2985: the same dossier online and offline; Assistenz without case details in both."""
    with parity_context(browser, base_url, e2e_env, width=width, role=role, language=language) as page:
        online, offline = _online_and_offline_dossier(page, base_url, person)
        record_evidence(page, f"dossier-{width}-{role}-{language}", {"online": online, "offline": offline})

    assert online["offline"] is False and offline["offline"] is True
    assert online["title"] == offline["title"] == person["pseudonym"]
    assert offline["badges"] == online["badges"] == BADGES[language]
    assert online["sections"], online
    assert [_section(h) for h in offline["sections"]] == [_section(h) for h in online["sections"]]
    assert (
        offline["fields"]
        == online["fields"]
        == [list(pair) for pair in zip(person["fields"], person["values"], strict=True)]
    )
    assert len(online["chronicle"]) == len(offline["chronicle"]) == len(person["contacts"])
    assert len(set(person["kinds"])) == len(person["kinds"]), person["kinds"]
    assert [row["type"] for row in online["chronicle"]] == _newest_first(person), online["chronicle"]
    assert [row["type"] for row in offline["chronicle"]] == _newest_first(person), offline["chronicle"]

    # Offline keeps the actions that work without the server, in the online order, at the right
    # end of the dossier header; none of them sits above the heading.
    local_actions = 2 if role == "staff" else 1
    assert offline["actions"] == online["actions"][:local_actions], (online["actions"], offline["actions"])
    assert abs(_right(offline["boxes"]["actions"]) - _right(online["boxes"]["actions"])) <= BOX_TOLERANCE_PX
    for mode in (online, offline):
        assert mode["boxes"]["actions"]["y"] >= mode["boxes"]["title"]["y"] - BOX_TOLERANCE_PX, mode["boxes"]
    for key in ("title", "fields", "chronicle"):
        assert abs(offline["boxes"][key]["x"] - online["boxes"][key]["x"]) <= BOX_TOLERANCE_PX, key
    assert abs(offline["boxes"]["fields"]["w"] - online["boxes"]["fields"]["w"]) <= BOX_TOLERANCE_PX

    assert online["back"]["href"] == offline["back"]["href"] == "/clients/"
    assert person["task"] in online["text"] and person["task"] in offline["text"]
    if role == "staff":
        assert person["case"] in online["text"] and person["case"] in offline["text"]
    else:
        assert person["case"] not in online["text"] and person["case"] not in offline["text"]


@pytest.fixture
def listed_people(e2e_env):
    """Three people with one shared search term: two qualified (contacts 27 h and 3 h ago), one identified."""
    tag = f"E2E-Return-{uuid.uuid4().hex[:6]}"
    people = {
        "older": create_person(e2e_env, pseudonym=f"{tag}-a", contact_hours=(27,)),
        "newer": create_person(e2e_env, pseudonym=f"{tag}-b", contact_hours=(3,)),
        "other_stage": create_person(e2e_env, pseudonym=f"{tag}-c", stage="identified", contact_hours=(1,)),
    }
    yield tag, people
    for created in people.values():
        delete_person(e2e_env, created)


def _rows(page):
    rows = page.get_by_test_id("client-row")
    expect(rows.first).to_be_visible()
    return rows.evaluate_all("rows => rows.filter(row => row.checkVisibility()).map(row => row.dataset.pk)")


def _walk_list_dossier_return(page, base_url, list_path, first_pk, expected_rows, *, offline):
    """Open the first row's dossier by keyboard, come back with Back, open again, come back with the link.

    After every step the page must be an offline shell when ``offline`` is set, and none otherwise.
    """
    list_url = f"{base_url}{list_path}"
    search = page.locator("#application-header-search input:visible")
    expect_offline_shell(page, offline)
    assert _rows(page) == expected_rows
    tag = re.search(r"q=([^&]+)", list_path).group(1)
    expect(search).to_have_value(tag)

    link = page.locator(f"[data-testid=client-row][data-pk='{first_pk}'] [data-testid=client-detail-link]:visible")
    link.press("Enter")
    expect(page).to_have_url(re.compile(rf"/clients/{first_pk}/$"))
    expect_offline_shell(page, offline)
    page.go_back(wait_until="domcontentloaded")
    expect(page).to_have_url(list_url)
    expect_offline_shell(page, offline)
    assert _rows(page) == expected_rows
    expect(search).to_have_value(tag)

    link.press("Enter")
    expect(page).to_have_url(re.compile(rf"/clients/{first_pk}/$"))
    expect_offline_shell(page, offline)
    page.locator("[data-testid=back-link]:visible").press("Enter")
    expect(page).to_have_url(list_url)
    expect_offline_shell(page, offline)
    assert _rows(page) == expected_rows


@pytest.mark.parametrize("width", [pytest.param(1280, id="1280"), pytest.param(390, id="390")])
def test_list_dossier_return_keeps_filters_online_and_offline(browser, base_url, e2e_env, listed_people, width):
    """K1.10, K1.11, #2985: search, filters and sort survive Back and the return link in both modes."""
    tag, people = listed_people
    filters = f"/clients/?q={quote(tag)}&stage=qualified&age=18_26"
    by_contact = filters + "&sort=" + quote("-own:base:last_contact")
    newest_first = [people["newer"]["pk"], people["older"]["pk"]]
    by_name = [people["older"]["pk"], people["newer"]["pk"]]
    with parity_context(browser, base_url, e2e_env, width=width) as page:
        for created in people.values():
            take_person_offline(page, created["pk"])

        page.goto(f"{base_url}{filters}", wait_until="domcontentloaded")
        assert _rows(page) == by_name
        page.goto(f"{base_url}{by_contact}", wait_until="domcontentloaded")
        _walk_list_dossier_return(page, base_url, by_contact, newest_first[0], newest_first, offline=False)

        go_cold_offline(page, base_url, filters)
        expect(page.get_by_test_id("offline-client-list")).to_be_visible()
        assert _rows(page) == by_name
        page.goto(f"{base_url}{by_contact}", wait_until="domcontentloaded")
        _walk_list_dossier_return(page, base_url, by_contact, newest_first[0], newest_first, offline=True)

        # A dossier that was not prepared offers the way back to the same filtered list.
        page.goto(f"{base_url}/clients/{uuid.uuid4()}/", wait_until="domcontentloaded")
        expect_offline_shell(page)
        expect(page.get_by_test_id("offline-not-available")).to_be_visible(timeout=15000)
        back = page.get_by_test_id("back-link")
        expect(back).to_have_attribute("href", by_contact)
        back.press("Enter")
        expect(page).to_have_url(f"{base_url}{by_contact}")
        expect_offline_shell(page)
        assert _rows(page) == newest_first
        record_evidence(page, f"list-return-{width}", {"filters": by_contact, "rows": newest_first})


# --- Deviations found by the comparison, each pinned by its own test -------------------------------


def test_dossier_chronicle_reads_the_same_time_online_and_offline(browser, base_url, e2e_env, person):
    """K1.9, #2985: each chronicle row shows the same date and time text online and offline."""
    with parity_context(browser, base_url, e2e_env, width=1280) as page:
        online, offline = _online_and_offline_dossier(page, base_url, person)
    assert [row["time"] for row in offline["chronicle"]] == [row["time"] for row in online["chronicle"]]


def test_phone_dossier_puts_the_return_link_in_the_header_offline_too(browser, base_url, e2e_env, person):
    """K1.1, K1.5 (390 px): the return link sits in the sticky header in both modes."""
    with parity_context(browser, base_url, e2e_env, width=390) as page:
        online, offline = _online_and_offline_dossier(page, base_url, person)
    assert online["back"]["inHeader"] is True
    assert offline["back"]["inHeader"] is True


@pytest.mark.offline_smoke
def test_online_phone_dossier_for_assistant(browser, base_url, e2e_env, person):
    """Check the assistant's online dossier independently of the offline transport."""
    with parity_context(browser, base_url, e2e_env, width=390, role="assistant", timezone_id="Europe/Berlin") as page:
        url = f"{base_url}/clients/{person['pk']}/"
        response = page.goto(url, wait_until="domcontentloaded")
        assert response and response.ok and page.url == url
        dossier = describe_dossier(page)
        assert dossier["offline"] is False
        assert dossier["title"] == person["pseudonym"]
        assert dossier["badges"] == BADGES["de"]
        assert dossier["fields"] == [list(pair) for pair in zip(person["fields"], person["values"], strict=True)]
        assert [row["type"] for row in dossier["chronicle"]] == _newest_first(person)
        assert person["task"] in dossier["text"]
        assert person["case"] not in dossier["text"]
        record_evidence(
            page,
            f"online-dossier-{browser.browser_type.name}",
            {
                "version": browser.version,
                "online": dossier,
            },
        )
