"""Randomized attacker worlds for the two breakdowns of the contact time report (Refs #2806).

Builds raw datasets without a database, runs the real ``prepare_export`` and
then tries what a recipient can do: solve the published event margin for the
hidden cells of each breakdown and look for a hidden cell pinned below k, a
published category with fewer than k persons, or minutes next to a hidden count.
Adapted from the review probe of PR #3192.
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


@pytest.mark.parametrize("threshold", [3, 5])
def test_random_worlds_pin_no_small_cell_and_publish_no_small_person_bucket(monkeypatch, threshold):
    monkeypatch.setattr(contact_time, "_get_threshold", lambda facility: threshold)
    rng = random.Random(3192 + threshold)
    backend = contact_time.ContactTimeBackend()
    checked = 0
    for _ in range(3000):
        events = _world(rng, rng.choice([1, 2, 3]))
        result = backend.prepare_export(None, _raw(events))
        by_type = [r for r in result.records if r["table"] == contact_time._BY_TYPE and r["document_type"] != "Gesamt"]
        total = next((r for r in result.records if r["document_type"] == "Gesamt"), None)
        by_link = [r for r in result.records if r["table"] == contact_time._BY_CASE_LINK]
        for row in result.records:
            if row["events"] is None:
                assert row["minutes"] is None and row["billable_minutes"] is None, (events, row)
        labels = dict(contact_time._CASE_LINKS)
        for row in by_link:
            if row["events"] is not None:
                code = next(code for code, label in labels.items() if label == row["document_type"])
                people = {e[4] if e[4] is not None else f"anon-{i}" for i, e in enumerate(events) if e[1] == code}
                assert len(people) >= threshold, (events, row)
        margin = total["events"] if total and total["events"] is not None else None
        for table in (by_type, by_link):
            if margin is None and table and all(r["events"] is not None for r in table):
                margin = sum(r["events"] for r in table)
        if margin is None:
            continue
        for table in (by_type, by_link):
            hidden = [r for r in table if r["events"] is None]
            if not hidden:
                continue
            checked += 1
            solutions = _solutions([r["events"] for r in table if r["events"] is not None], len(hidden), margin)
            for index in range(len(hidden)):
                values = {solution[index] for solution in solutions}
                assert not (len(values) == 1 and next(iter(values)) < threshold), (events, table)
    assert checked > 100
