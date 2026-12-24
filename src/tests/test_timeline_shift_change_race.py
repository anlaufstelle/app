"""The shifts change on another connection while the timeline is answered (Refs #3351).

An answer chooses a shift, loads its contacts and counters and names its times.
A change committed in between must not mix two states: the whole answer follows
the state before the change or the one after it, and the next answer shows the
new state completely. Every race commits the change on a second PostgreSQL
connection right after a given read of the shifts, once for each such read.
"""

import json
import re
from datetime import UTC, date, datetime, time
from html import unescape
from unittest.mock import patch
from urllib.parse import parse_qsl
from uuid import UUID

import pytest
from django.db import connection
from django.urls import reverse

from core.models import Event, PersonalDashboardLayout, TimeFilter
from core.services.events import get_time_range
from core.services.zeitstrom_display import format_shift_window
from core.services.zeitstrom_watch import build_zeitstrom_page_scope
from tests._lock_cycle_helpers import run_in_another_session

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

SPRING = date(2026, 3, 29)  # Berlin skips 02:00-02:59
AUTUMN = date(2026, 10, 25)  # Berlin repeats 02:00-02:59
REGULAR = date(2026, 6, 22)
NIGHT, EARLY, BRIDGE, LATE = (UUID(int=number) for number in range(1, 5))
LABELS = {NIGHT: "Night", EARLY: "Early", BRIDGE: "Bridge", LATE: "Late"}


def _utc(*parts):
    return datetime(*parts, tzinfo=UTC)


# windows: every shift, the *changing* one included. While it is off, on or moved, *chosen* names the contacts
# of the shift that the link asks for and *running* those of the shift that runs at the contested instant.
EXAMPLES = {
    # 20:00-02:45 lasts until 03:45 summer time (01:45 UTC) unless 03:15-09:00 takes over at 03:15.
    "spring": {
        "windows": {NIGHT: (time(20), time(2, 45)), EARLY: (time(3, 15), time(9))},
        "changing": EARLY,
        "moved": {"start_time": time(5)},
        "link": (NIGHT, date(2026, 3, 28)),
        "instants": {"running": _utc(2026, 3, 29, 1, 35), "chosen": _utc(2026, 3, 29, 12)},
        "contacts": {"evening": _utc(2026, 3, 28, 22), "contested": _utc(2026, 3, 29, 1, 30)},
        "chosen": {"off": ["contested", "evening"], "on": ["evening"], "moved": ["contested", "evening"]},
        "running": {"off": ["contested", "evening"], "on": ["contested"], "moved": ["contested", "evening"]},
        "bounds": {
            "off": (_utc(2026, 3, 28, 19), _utc(2026, 3, 29, 1, 45)),
            "on": (_utc(2026, 3, 28, 19), _utc(2026, 3, 29, 1, 15)),
            "moved": (_utc(2026, 3, 28, 19), _utc(2026, 3, 29, 1, 45)),
        },
    },
    # 02:30-09:00 starts at the first 02:30 (00:30 UTC) unless 20:00-02:30 hands over at the second one.
    "autumn": {
        "windows": {NIGHT: (time(20), time(2, 30)), EARLY: (time(2, 30), time(9))},
        "changing": NIGHT,
        "moved": {"end_time": time(2)},
        "link": (EARLY, AUTUMN),
        "instants": {"running": _utc(2026, 10, 25, 0, 50), "chosen": _utc(2026, 10, 25, 12)},
        "contacts": {
            "evening": _utc(2026, 10, 24, 22),
            "contested": _utc(2026, 10, 25, 0, 45),
            "repeated": _utc(2026, 10, 25, 1, 45),
        },
        "chosen": {"off": ["contested", "repeated"], "on": ["repeated"], "moved": ["contested", "repeated"]},
        "running": {
            "off": ["contested", "repeated"],
            "on": ["contested", "evening"],
            "moved": ["contested", "repeated"],
        },
        "bounds": {
            "off": (_utc(2026, 10, 25, 0, 30), _utc(2026, 10, 25, 8)),
            "on": (_utc(2026, 10, 25, 1, 30), _utc(2026, 10, 25, 8)),
            "moved": (_utc(2026, 10, 25, 0, 30), _utc(2026, 10, 25, 8)),
        },
    },
    # An ordinary day: the shift itself changes. Without it the whole day is shown.
    "regular": {
        "windows": {EARLY: (time(8), time(16))},
        "changing": EARLY,
        "moved": {"start_time": time(11)},
        "link": (EARLY, REGULAR),
        "instants": {"running": _utc(2026, 6, 22, 10, 5), "chosen": _utc(2026, 6, 23, 10)},
        "contacts": {
            "morning": _utc(2026, 6, 22, 7),
            "noon": _utc(2026, 6, 22, 10),
            "evening": _utc(2026, 6, 22, 18),
        },
        "chosen": {"off": ["evening", "morning", "noon"], "on": ["morning", "noon"], "moved": ["noon"]},
        "running": {"off": ["evening", "morning", "noon"], "on": ["morning", "noon"], "moved": ["noon"]},
        "bounds": {
            "off": (_utc(2026, 6, 22, 6), _utc(2026, 6, 22, 14)),
            "on": (_utc(2026, 6, 22, 6), _utc(2026, 6, 22, 14)),
            "moved": (_utc(2026, 6, 22, 9), _utc(2026, 6, 22, 14)),
        },
    },
}
# state before, state after and the statement of the other connection
CHANGES = {
    "activated": ("off", "on", lambda window, moved: window.update(is_active=True)),
    "deactivated": ("on", "off", lambda window, moved: window.update(is_active=False)),
    "deleted": ("on", "off", lambda window, moved: window.delete()[0]),
    "moved": ("on", "moved", lambda window, moved: window.update(**moved)),
}


def _header(html):
    """Shift, times and choices as the header shows them on a narrow and on a wide screen."""
    chosen = re.search(r"data-sheet-shift>([^<]*)<", html)
    if chosen is None:
        return None
    return {
        "chosen shift": chosen[1],
        "times on a narrow screen": re.search(r"data-sheet-range>([^<]*)<", html)[1],
        "choices": re.findall(r'<option value="[^"]*" data-label[^>]*>([^<]*)<', html),
    }


def _tally(context):
    summary = context["tally_summary"]
    return summary and (summary["window_text"], [row["count"] for row in summary["rows"]])


def _counters(context):
    kpis = context["kpis"]
    return {"number of contacts": (kpis["contacts_count"], kpis["contacts_params"]), "tally": _tally(context)}


def _page_facts(response, names):
    topology = response.context["zeitstrom_tally_topology"]
    return _header(response.content.decode()) | _list_facts(response, names) | {"proof of the tally": topology}


def _list_facts(response, names):
    context = response.context
    rows = sorted(names[item["object"].pk] for item in context["feed_items"] if item["type"] == "event")
    return {"contacts": rows, "address": context["zeitstrom_filter_state"], **_counters(context)}


def _home_facts(response, names):
    context = response.context
    return {
        "contacts": sorted(names[item["object"].pk] for item in context["feed_items"]),
        "chosen shift": context["selected_filter"] and context["selected_filter"].label,
        "choices": [choice["label"] for choice in context["day_window"]["choices"]],
        "handover": (context["handover_shift"] and context["handover_shift"].label, context["handover_date"]),
        **_counters(context),
    }


def _handover_facts(response, names):
    summary, notes = response.context["uebergabe_summary"], response.context["handover_notes"]
    return _header(response.content.decode()) | {
        "summary": (summary["shift_label"], summary["shift_range"], summary["date"]),
        "number of contacts": summary["stats"]["events_total"],
        "notes": [
            (block.kind, block.label, block.shift.shift_date, block.range_label, block.editable, block.editable_until)
            for block in notes["blocks"]
        ],
    }


def _check_facts(response, names):
    return response.json()["validators"]


ANSWERS = {
    "page": ("core:zeitstrom", {}, _page_facts),
    "list": ("core:zeitstrom_feed_partial", {"feed_only": "1"}, _list_facts),
    "check": ("core:zeitstrom_watch", {}, _check_facts),
    "handover": ("core:handover", {}, _handover_facts),
    "handover check": ("core:zeitstrom_watch", {"view": "uebergabe"}, _check_facts),
    "home": ("core:home", {}, _home_facts),
}
ASKED = [
    (answer, asked) for answer in ANSWERS for asked in ("chosen", "running") if (answer, asked) != ("home", "chosen")
]


class Timeline:
    """One person at one instant, the shifts of an example and its contacts."""

    def __init__(self, client, facility, user, document_type, example, asked):
        self.client, self.facility, self.example, self.asked = client, facility, EXAMPLES[example], asked
        self.names = {
            Event.objects.create(
                facility=facility, document_type=document_type, occurred_at=moment, is_anonymous=True
            ).pk: name
            for name, moment in self.example["contacts"].items()
        }
        self.scope = build_zeitstrom_page_scope(user, facility)
        PersonalDashboardLayout.objects.create(
            owner=user, facility=facility, widgets=["metrics", "tally", "feed", "handover", "day_window"]
        )
        client.force_login(user)

    def configure(self, state, **extra):
        TimeFilter.objects.filter(facility=self.facility).delete()
        for order, (pk, (start, end)) in enumerate(self.example["windows"].items()):
            window = TimeFilter(pk=pk, facility=self.facility, label=LABELS[pk], sort_order=order)
            window.start_time, window.end_time = start, end
            if pk == self.example["changing"]:
                window.is_active = state != "off"
                if state == "moved":
                    vars(window).update(self.example["moved"])
            window.save()

    def change(self, change):
        window = TimeFilter.objects.filter(pk=self.example["changing"])
        assert run_in_another_session(lambda: CHANGES[change][2](window, self.example["moved"])) == 1

    def params(self):
        if self.asked == "running":
            return {}
        shift, day = self.example["link"]
        return {"date": day.isoformat(), "time_filter": str(shift)}

    def get(self, route, params=None, *, headers=None, change=None, after_read=0):
        """Return the response and the order of its reads and of the commit of the other connection."""
        order = []

        def observe(execute, sql, sql_params, many, context):
            result = execute(sql, sql_params, many, context)
            if f'FROM "{TimeFilter._meta.db_table}"' in sql:
                order.append("shifts")
                if change and order.count("shifts") == after_read:
                    self.change(change)
                    order.append("change")
            elif f'FROM "{Event._meta.db_table}"' in sql:
                order.append("contacts")
            return result

        headers = {"X-Zeitstrom-Page-Scope": self.scope} | (headers or {})
        with (
            patch("django.utils.timezone.now", return_value=self.example["instants"][self.asked]),
            connection.execute_wrapper(observe),
        ):
            response = self.client.get(reverse(route), self.params() | (params or {}), headers=headers)
        assert ("change" in order) is bool(change)
        return response, order

    def answer(self, name, **race):
        route, params, facts = ANSWERS[name]
        response, order = self.get(route, params, **race)
        assert response.status_code == 200
        return facts(response, self.names), order


@pytest.fixture
def timeline(client, facility, staff_user, doc_type_contact):
    return lambda example, asked="chosen": Timeline(client, facility, staff_user, doc_type_contact, example, asked)


def _mixture(raced, before, after):
    """Which state each changed fact belongs to, or nothing if all of them belong to one state."""
    changed = [fact for fact in after if before.get(fact) != after[fact]]
    assert changed, "the change has no effect on this answer"
    states = {
        fact: "before" if raced[fact] == before.get(fact) else "after" if raced[fact] == after[fact] else "neither"
        for fact in changed
    }
    return states if len(set(states.values())) > 1 or "neither" in states.values() else None


@pytest.mark.parametrize("state", ["off", "on", "moved"])
@pytest.mark.parametrize("example", EXAMPLES)
def test_bounds_of_the_examples(facility, timeline, example, state):
    """The instants at which the asked shift changes over, on the UTC axis."""
    subject = timeline(example)
    subject.configure(state)
    shift, day = subject.example["link"]

    bounds = get_time_range(day, TimeFilter.objects.for_facility(facility).get(pk=shift))

    assert tuple(moment.astimezone(UTC) for moment in bounds) == subject.example["bounds"][state]


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("example", EXAMPLES)
@pytest.mark.parametrize(("answer", "asked"), ASKED)
def test_an_answer_follows_one_state_of_the_shifts(timeline, answer, asked, example, change):
    subject = timeline(example, asked)
    first, second, _ = CHANGES[change]
    subject.configure(first)
    before, undisturbed = subject.answer(answer)
    assert undisturbed[0] == "shifts"
    mixtures = {}

    for after_read in range(1, undisturbed.count("shifts") + 1):
        subject.configure(first)
        raced, order = subject.answer(answer, change=change, after_read=after_read)
        after, _ = subject.answer(answer)

        if after_read == 1:
            assert order[:2] == ["shifts", "change"]
            assert ("contacts" in order[2:]) is ("contacts" in undisturbed)
        if "contacts" in after:
            expected = subject.example[asked]
            assert (before["contacts"], after["contacts"]) == (expected[first], expected[second])
        if mixture := _mixture(raced, before, after):
            mixtures[f"change after read {after_read}"] = mixture

    assert not mixtures, "\n".join(f"{read}: {states}" for read, states in mixtures.items())


def test_a_bridge_shift_without_time_that_day_moves_no_contact(facility, timeline):
    """The example of the report: 02:45-03:15 drops out in spring, so 20:00-02:45 keeps its time until 03:45."""
    subject = timeline("spring")
    subject.example = subject.example | {
        "windows": {NIGHT: (time(20), time(2, 45)), BRIDGE: (time(2, 45), time(3, 15))},
        "changing": BRIDGE,
    }
    subject.configure("off")
    before, undisturbed = subject.answer("page")

    for after_read in range(1, undisturbed.count("shifts") + 1):
        subject.configure("off")
        raced, order = subject.answer("page", change="activated", after_read=after_read)
        after, _ = subject.answer("page")

        assert after["choices"] != before["choices"]
        for shown in (before, raced, after):
            assert shown["contacts"] == ["contested", "evening"]
            assert shown["number of contacts"] == before["number of contacts"]
    night = TimeFilter.objects.for_facility(facility).get(pk=NIGHT)
    assert get_time_range(date(2026, 3, 28), night)[1].astimezone(UTC) == _utc(2026, 3, 29, 1, 45)


@pytest.mark.parametrize("example", EXAMPLES)
@pytest.mark.parametrize("answer", ANSWERS)
def test_an_answer_reads_the_shifts_once(timeline, answer, example):
    """The bounds of a clock change day depend on the other shifts; the loaded ones are enough for that."""
    subject = timeline(example, "running")
    subject.configure("on")

    _, order = subject.answer(answer)

    assert order.count("shifts") == 1


# component of the check, route of its follow-up
FOLLOW_UPS = {
    "feed": ("core:zeitstrom_feed_partial", {"feed_only": "1"}),
    "kpi": ("core:zeitstrom_kpi_partial", {}),
    "tally_counts": ("core:zeitstrom_tally_counts_partial", {}),
    "handover_note": ("core:handover_note", {"view": "uebergabe"}),
}


@pytest.mark.parametrize("example", EXAMPLES)
@pytest.mark.parametrize("component", FOLLOW_UPS)
def test_a_follow_up_of_the_check_delivers_the_announced_state_only(timeline, component, example):
    subject = timeline(example, "running")
    subject.configure("off")
    check = "handover check" if component == "handover_note" else "check"
    announced = subject.answer(check)[0][component]
    route, params = FOLLOW_UPS[component]
    headers = {"X-Zeitstrom-Watch": "1", "HX-Request": "true", "If-Match": announced}
    _, undisturbed = subject.get(route, params, headers=headers)

    for after_read in range(1, undisturbed.count("shifts") + 1):
        subject.configure("off")
        raced, _ = subject.get(route, params, headers=headers, change="activated", after_read=after_read)
        late, _ = subject.get(route, params, headers=headers)

        assert (raced.status_code, raced["ETag"]) == (200, announced)
        assert late.status_code == 412
        assert late["ETag"] == subject.answer(check)[0][component] != announced


def _expected_header(example, *states):
    """What the header has to show after these states of the shifts, taken from the example and not from a page.

    A page that once had to show the whole day instead of the missing shift keeps the whole day.
    """
    link, _ = example["link"]
    offered = [[pk for pk in example["windows"] if state != "off" or pk != example["changing"]] for state in states]
    chosen = all(link in shifts for shifts in offered)
    return {
        "chosen shift": LABELS[link] if chosen else "Ganzer Tag",
        "times on a narrow screen": format_shift_window(*example["bounds"][states[-1]]) if chosen else "",
        # Without any active shift there is nothing to choose.
        "choices": ["Ganzer Tag", *(LABELS[pk] for pk in offered[-1])] if offered[-1] else [],
    }


def _shown_header(response):
    """The header with the times of the chosen shift only once; its entry in the selection names them as well."""
    header = _header(response.content.decode())
    if times := header["times on a narrow screen"]:
        assert f"{header['chosen shift']} · {times}" in header["choices"]
    return header | {"choices": [choice.split(" · ")[0] for choice in header["choices"]]}


@pytest.mark.parametrize(("route", "check"), [("core:zeitstrom", "check"), ("core:handover", "handover check")])
@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("example", EXAMPLES)
def test_the_automatic_refresh_brings_the_header_along(timeline, example, change, route, check):
    """The check announces one reload, and the page that it opens names the shifts as they are now."""
    subject = timeline(example)
    first, second, _ = CHANGES[change]
    subject.configure(first)
    page, _ = subject.get(route)
    known = subject.answer(check)[0]
    assert known["tally_topology"] == page.context["zeitstrom_tally_topology"]
    assert _shown_header(page) == _expected_header(subject.example, first)

    subject.change(change)
    # The open page keeps asking with the address it was rendered with.
    address = page.context["zeitstrom_filter_state"]
    checked, _ = subject.get("core:zeitstrom_watch", address, headers={"X-Zeitstrom-Validators": json.dumps(known)})
    # This component makes the open page load the same address again; no other one renews the header.
    announced = checked.json()["validators"]["tally_topology"]
    reloaded, _ = subject.get(route, address)

    assert _shown_header(reloaded) == _expected_header(subject.example, first, second)
    # The next check of the reloaded page finds nothing left to reload.
    assert reloaded.context["zeitstrom_tally_topology"] == announced


def test_the_page_of_the_running_shift_learns_the_new_times_of_another_shift(timeline):
    """The tally of the early shift stays as it is, but the header offers the late shift with its old start."""
    subject = timeline("regular", "running")
    subject.example = subject.example | {
        "windows": {EARLY: (time(8), time(16)), LATE: (time(16), time(22))},
        "changing": LATE,
        "moved": {"start_time": time(21)},
    }
    subject.configure("on")
    page, _ = subject.get("core:zeitstrom")
    known = subject.answer("check")[0]
    tally = _tally(page.context)
    assert tally

    subject.change("moved")
    address = page.context["zeitstrom_filter_state"]
    checked, _ = subject.get("core:zeitstrom_watch", address, headers={"X-Zeitstrom-Validators": json.dumps(known)})
    fresh, _ = subject.get("core:zeitstrom", address)

    assert _tally(fresh.context) == tally
    assert list(checked.json()["validators"]) == ["tally_topology"]


@pytest.mark.parametrize("changed", [False, True], ids=["unchanged", "changed"])
def test_choosing_a_shift_shows_its_current_times(timeline, changed):
    """The page was opened in the early shift; the late shift starts later by the time it is chosen."""
    subject = timeline("regular", "running")
    subject.example = subject.example | {
        "windows": {EARLY: (time(8), time(16)), LATE: (time(16), time(22))},
        "changing": LATE,
        "moved": {"start_time": time(21)},
    }
    subject.configure("on")
    page, _ = subject.get("core:zeitstrom")
    if changed:
        subject.change("moved")
    previous = page.context["zeitstrom_filter_state"]
    # The browser sends what the select carries, merged with the address of the page.
    select = re.search(r'<select id="zeitstrom-shift-select".*?hx-get="[^"?]*\?([^"]*)"', page.content.decode(), re.S)
    address = dict(parse_qsl(unescape(select[1]))) | previous | {"time_filter": str(LATE)}

    switched, _ = subject.get(
        "core:zeitstrom_feed_partial",
        address,
        headers={
            "HX-Request": "true",
            "X-Zeitstrom-Filter-Transition": "time_filter",
            "X-Zeitstrom-Previous-State": json.dumps(previous),
            "X-Zeitstrom-Validators": json.dumps({"tally_topology": page.context["zeitstrom_tally_topology"]}),
        },
    )
    fresh, _ = subject.get("core:zeitstrom", address)

    if changed and switched.status_code == 409:  # the page loads itself again
        return
    assert switched.status_code == 200
    assert _list_facts(switched, subject.names)["contacts"] == ([] if changed else ["evening"])
    shown = _header(switched.content.decode()) or _header(page.content.decode())
    assert shown["choices"] == _header(fresh.content.decode())["choices"]


@pytest.mark.parametrize("answer", ["page", "handover"])
@pytest.mark.parametrize(
    ("example", "asked", "times", "choices"),
    [
        ("spring", "chosen", "20:00–03:15 (+1)", ["Ganzer Tag", "Night · 20:00–03:15 (+1)", "Early · 03:15–09:00"]),
        ("autumn", "chosen", "02:30–09:00", ["Ganzer Tag", "Night · 20:00–02:30 (+1)", "Early · 02:30–09:00"]),
        ("regular", "chosen", "08:00–16:00", ["Ganzer Tag", "Early · 08:00–16:00"]),
    ],
    ids=EXAMPLES,
)
def test_the_header_names_the_times_of_the_chosen_day(timeline, answer, example, asked, times, choices):
    """The same times as in the lists, on the start page and in the summary of the handover."""
    subject = timeline(example, asked)
    subject.configure("on")

    shown, _ = subject.answer(answer)

    assert shown["times on a narrow screen"] == times
    assert shown["choices"] == choices
