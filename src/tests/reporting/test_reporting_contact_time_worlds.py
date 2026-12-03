"""Randomized attacker worlds for the two breakdowns of the contact time report (Refs #2806).

Builds raw datasets without a database, runs the real ``prepare_export`` and
then tries what a recipient can do with the published cells. Adapted from the
two review probes of PR #3192.
"""

import itertools
import random
from collections import Counter, defaultdict
from fractions import Fraction

import pytest

from core.reporting.backends import contact_time
from core.reporting.base import DatasetResult

LINKS = [code for code, _label in contact_time._CASE_LINKS]


def _world(rng, n_types):
    events = []
    for _ in range(rng.randint(1, 26)):
        link = rng.choice(LINKS)
        # Contacts without a case are often anonymous; case contacts come from a small pool of people.
        person = None if link == "no_case" and rng.random() < 0.5 else f"P{rng.randrange(6)}"
        events.append(
            (f"T{rng.randrange(n_types)}", link, rng.random() < 0.4, None if rng.random() < 0.1 else 10, person)
        )
    return events


def _raw(events):
    rows, links = {}, {}
    for kind, link, billable, minutes, person in sorted(
        events, key=lambda e: (e[0], e[1], e[2], e[3] or -1, e[4] or "")
    ):
        row = rows.setdefault(
            kind,
            {
                "document_type": kind,
                "events": 0,
                "minutes": Fraction(),
                "billable_minutes": Fraction(),
                "case_minutes": Fraction(),
                "contributors_by_part": Counter(),
                "people_by_part": defaultdict(contact_time._People),
            },
        )
        entry = links.setdefault(
            link,
            {
                "case_link": link,
                "events": 0,
                "minutes": Fraction(),
                "billable_minutes": Fraction(),
                "contributors_by_part": Counter(),
                "people_by_part": defaultdict(contact_time._People),
                "people": contact_time._People(),
            },
        )
        row["events"] += 1
        entry["events"] += 1
        entry["people"].add(person)
        if minutes is None:
            continue
        with_case = link != "no_case"
        row["contributors_by_part"][billable, with_case] += 1
        row["people_by_part"][billable, with_case].add(person)
        entry["contributors_by_part"][billable] += 1
        entry["people_by_part"][billable].add(person)
        row["minutes"] += minutes
        entry["minutes"] += minutes
        if billable:
            row["billable_minutes"] += minutes
            entry["billable_minutes"] += minutes
        if with_case:
            row["case_minutes"] += minutes
    return DatasetResult(
        mode="rows",
        records=[rows[name] for name in sorted(rows)],
        summary={
            "published_counts": {name: rows[name]["events"] for name in rows},
            "case_link_records": [links[code] for code in LINKS if code in links],
        },
        completeness=[],
    )


def _solutions(visible, hidden_count, margin):
    rest = margin - sum(visible)
    if hidden_count == 0:
        return [()] if rest == 0 else []
    return [combo for combo in itertools.product(range(1, rest + 1), repeat=hidden_count) if sum(combo) == rest]


def _people(events):
    """Distinct persons of some contacts; a contact without a person is one person of its own."""
    return {event[4] if event[4] is not None else f"anon-{index}" for index, event in enumerate(events)}


def _subtotal_parts(events, kind):
    parts = defaultdict(list)
    for event in events:
        if event[0] == kind and event[3] is not None:
            parts[event[2], event[1] != "no_case"].append(event)
    return parts


@pytest.mark.parametrize("threshold", [3, 5])
def test_random_worlds_reveal_nothing_below_the_threshold(monkeypatch, threshold):
    """Fixed seed, so every run checks the same worlds.

    Findings: minutes next to a hidden count; a published subtotal next to an
    intersection with fewer than k contacts or persons; a hidden count pinned
    below k; in the person-gated case-link table any pinned count, because
    a cell hidden at k or more contacts tells that fewer than k persons stand
    behind it.
    """
    monkeypatch.setattr(contact_time, "_get_threshold", lambda facility: threshold)
    rng = random.Random(3192 + threshold)
    backend = contact_time.ContactTimeBackend()
    labels = dict(contact_time._CASE_LINKS)
    checked = 0
    for _ in range(2500):
        events = _world(rng, rng.choice([1, 2, 3]))
        result = backend.prepare_export(None, _raw(events))
        by_type = [r for r in result.records if r["table"] == contact_time._BY_TYPE and r["document_type"] != "Gesamt"]
        total = next((r for r in result.records if r["document_type"] == "Gesamt"), None)
        by_link = [r for r in result.records if r["table"] == contact_time._BY_CASE_LINK]
        for row in result.records:
            if row["events"] is None:
                assert (row["minutes"], row["billable_minutes"], row["case_minutes"]) == (None, None, None), (
                    events,
                    row,
                )
        for row in by_type:
            if row["billable_minutes"] is None and row["case_minutes"] is None:
                continue
            for part, members in _subtotal_parts(events, row["document_type"]).items():
                assert len(members) >= threshold and len(_people(members)) >= threshold, (events, row, part)
        for row in by_link:
            if row["events"] is not None:
                code = next(code for code, label in labels.items() if label == row["document_type"])
                assert len(_people([e for e in events if e[1] == code])) >= threshold, (events, row)
        margin = total["events"] if total and total["events"] is not None else None
        for table in (by_type, by_link):
            if margin is None and table and all(r["events"] is not None for r in table):
                margin = sum(r["events"] for r in table)
        if margin is None:
            continue
        for table, person_gated in ((by_type, False), (by_link, True)):
            hidden = [r for r in table if r["events"] is None]
            if not hidden:
                continue
            checked += 1
            solutions = _solutions([r["events"] for r in table if r["events"] is not None], len(hidden), margin)
            for index in range(len(hidden)):
                values = {solution[index] for solution in solutions}
                pinned = len(values) == 1
                assert not (pinned and (person_gated or next(iter(values)) < threshold)), (events, table)
    assert checked > 100
