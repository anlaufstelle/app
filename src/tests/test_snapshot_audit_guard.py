"""No answer writes an audit entry from inside its database snapshot (Refs #3351).

A snapshot hides what other sessions commit meanwhile. An audit entry written
in there links to an outdated predecessor and forks the hash chain of the
facility. ``audits_after_read`` holds the entries back until the snapshot has
ended.

:data:`SNAPSHOTS` lists every view that opens a snapshot, with one request per
snapshot, and :data:`COMMANDS` every command that opens one with a statement of
its own. The source check finds both ways under ``src/core`` and fails for a
function that is missing in the lists; the checks at run time fail for an entry
written too early.
"""

import ast
import json
import re
from collections import Counter
from datetime import UTC, datetime, time
from pathlib import Path

import pytest
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import (
    AuditLog,
    Client,
    DocumentTypeField,
    Event,
    FieldTemplate,
    PersonalListColumns,
    TimeFilter,
    User,
)
from core.services.audit import audit_event
from core.services.saved_list_filters import make_definition, mutate_saved_filter
from core.services.zeitstrom_watch import build_zeitstrom_page_scope
from core.views.utils import consistent_read

CORE = Path(__file__).resolve().parents[1] / "core"
# The names that open a snapshot: the block itself and the decorator that wraps a whole view in it.
OPENERS = {"consistent_read", "saved_list_snapshot"}
# The statement itself; SERIALIZABLE hides the commits of other sessions as well.
SNAPSHOT_SQL = re.compile(r"\bISOLATION\s+LEVEL\s+(REPEATABLE\s+READ|SERIALIZABLE)\b", re.IGNORECASE)
AUDIT_INSERT = f'INSERT INTO "{AuditLog._meta.db_table}"'
# A choice made for an earlier list of bans; reading the list removes it from the account.
OUTDATED_CHOICE = "a" * 64


class Reader:
    """A signed-in person who sends the requests that are answered from a snapshot."""

    def __init__(self, client, facility, user, shift, saved):
        self.client, self.user, self.shift, self.saved = client, user, shift, saved
        self.scope = build_zeitstrom_page_scope(user, facility)
        client.force_login(user)

    def get(self, route, params=None, headers=None):
        return self.client.get(
            reverse(route), params or {}, headers={"X-Zeitstrom-Page-Scope": self.scope} | (headers or {})
        )

    def follow_up(self, route, params):
        """The request that brings a part of the open page up to date after the check for changes."""
        return self.get(route, params, {"X-Zeitstrom-Watch": "1", "HX-Request": "true", "If-Match": "*"})

    def shift_change(self, route, params):
        page = self.get("core:zeitstrom", {"time_filter": "all"})
        previous = page.context["zeitstrom_filter_state"]
        self.forget_choice()
        return self.get(
            route,
            previous | {"time_filter": str(self.shift.pk)},
            {
                "HX-Request": "true",
                "X-Zeitstrom-Filter-Transition": "time_filter",
                "X-Zeitstrom-Previous-State": json.dumps(previous),
                "X-Zeitstrom-Validators": json.dumps({"tally_topology": page.context["zeitstrom_tally_topology"]}),
            },
        )

    def saved_list(self, route, params):
        saved = self.saved["events" if route == "core:event_list" else "activities"]
        return self.get(route, {"time_filter": str(self.shift.pk), "saved": str(saved.pk)})

    def save_note(self, route, params):
        """Without shifts the note belongs to the day, which is open whatever the clock says."""
        TimeFilter.objects.filter(pk=self.shift.pk).update(is_active=False)
        data = {"shift_date": timezone.localdate().isoformat(), "time_filter": "", "note": "Own words"}
        return self.client.post(reverse(route), data, headers={"HX-Request": "true"})

    def forget_choice(self):
        User.objects.filter(pk=self.user.pk).update(ban_details_fingerprint=OUTDATED_CHOICE)


# function -> one request per snapshot: how it is sent, route, parameters and what the request writes
NOTHING, CHOICE, ENTRY = "nothing", "the outdated choice", "an audit entry"
SNAPSHOTS = {
    "views/zeitstrom.py:HandoverNoteUpdateView.get": [
        (Reader.follow_up, "core:handover_note", {"view": "uebergabe"}, NOTHING),
    ],
    "views/zeitstrom.py:HandoverNoteUpdateView._render": [
        (Reader.save_note, "core:handover_note", {}, ENTRY),
    ],
    "views/zeitstrom.py:ZeitstromFeedPartialView.get": [
        (Reader.follow_up, "core:zeitstrom_feed_partial", {"feed_only": "1"}, NOTHING),
        (Reader.shift_change, "core:zeitstrom_feed_partial", {}, CHOICE),
    ],
    "views/zeitstrom.py:ZeitstromTallyCountsPartialView.get": [
        (Reader.follow_up, "core:zeitstrom_tally_counts_partial", {}, NOTHING),
    ],
    "views/zeitstrom.py:ZeitstromKpiPartialView.get": [
        (Reader.follow_up, "core:zeitstrom_kpi_partial", {}, CHOICE),
    ],
    "views/zeitstrom.py:ZeitstromFocusBoxPartialView.get": [
        (Reader.follow_up, "core:zeitstrom_focus_box_partial", {}, NOTHING),
    ],
    "views/zeitstrom.py:ZeitstromBansPartialView.get": [
        (Reader.follow_up, "core:zeitstrom_bans_partial", {}, CHOICE),
    ],
    "views/event_list.py:EventListView.get": [
        (Reader.saved_list, "core:event_list", {}, ENTRY),
    ],
    "views/activity_list.py:ActivityListView.get": [
        (Reader.saved_list, "core:activity_list", {}, NOTHING),
    ],
}
# The openers themselves; the views above run through them.
HELPERS = {"views/utils.py:saved_list_snapshot.wrapped": 1, "views/utils.py:consistent_read": 1}
COMMANDS = {"management/commands/generate_dsgvo_package.py:Command.handle": 1}
REQUESTS = [
    pytest.param(name, *request, id=f"{name.rpartition(':')[2]}-{request[0].__name__}")
    for name, requests in SNAPSHOTS.items()
    for request in requests
]


def _openings(tree):
    """Every opener and every statement for a snapshot with the qualified name of the function around it."""
    found = Counter()

    def visit(node, path):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            path = (*path, node.name)
        name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None
        statement = isinstance(node, ast.Constant) and isinstance(node.value, str) and SNAPSHOT_SQL.search(node.value)
        if name in OPENERS or statement:
            found[".".join(path)] += 1
        for child in ast.iter_child_nodes(node):
            visit(child, path)

    visit(tree, ())
    return found


def test_every_function_with_a_snapshot_is_listed():
    found = {
        f"{path.relative_to(CORE).as_posix()}:{function}": count
        for path in sorted(CORE.rglob("*.py"))
        for function, count in _openings(ast.parse(path.read_text(encoding="utf-8"))).items()
    }
    assert found == {name: len(requests) for name, requests in SNAPSHOTS.items()} | HELPERS | COMMANDS


def test_the_source_check_sees_blocks_and_decorators():
    source = """
class View:
    @utils.saved_list_snapshot
    def get(self):
        pass

    def post(self):
        with audits_after_read(request), consistent_read():
            pass
        with utils.consistent_read():
            pass
"""
    assert _openings(ast.parse(source)) == {"View.get": 1, "View.post": 2}


@pytest.mark.parametrize(
    ("statement", "opens"),
    [
        ('"SET LOCAL TRANSACTION ISOLATION LEVEL REPEATABLE READ"', True),
        ('"set transaction isolation  level\\n repeatable read"', True),
        ('"SET SESSION CHARACTERISTICS AS TRANSACTION ISOLATION LEVEL SERIALIZABLE"', True),
        ('"BEGIN ISOLATION LEVEL REPEATABLE READ"', True),
        ('f"SET LOCAL TRANSACTION ISOLATION LEVEL REPEATABLE READ, {mode}"', True),
        ('"SET LOCAL TRANSACTION ISOLATION LEVEL READ COMMITTED"', False),
        ('"REPEATABLE READ binds body and ETag"', False),
    ],
)
def test_the_source_check_sees_a_statement_for_a_snapshot(statement, opens):
    source = f"class Command:\n    def handle(self, cursor):\n        cursor.execute({statement})\n"
    assert _openings(ast.parse(source)) == ({"Command.handle": 1} if opens else {})


@pytest.fixture
def reader(client, facility, staff_user, client_identified, doc_type_contact, doc_type_client_profile):
    """A person whose contacts list shows a person field, which is written to the audit log."""
    shift = TimeFilter.objects.create(facility=facility, label="Early", start_time=time(8), end_time=time(16))
    field = FieldTemplate.objects.create(facility=facility, name="Score", field_type="number")
    DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    Client.objects.filter(pk=client_identified.pk).update(
        document_type=doc_type_client_profile, data_json={field.slug: 5}
    )
    Event.objects.create(
        facility=facility,
        client=client_identified,
        document_type=doc_type_contact,
        occurred_at=datetime(2026, 6, 22, 10, tzinfo=UTC),
    )
    PersonalListColumns.objects.create(
        facility=facility, owner=staff_user, list_kind="events", columns=[f"client:field:{field.pk}"]
    )
    saved = {
        kind: mutate_saved_filter(
            facility,
            staff_user,
            kind,
            "create",
            name="Early",
            definition=make_definition(kind, {"time_filter": str(shift.pk)}, facility, staff_user),
        )
        for kind in ("events", "activities")
    }
    return Reader(client, facility, staff_user, shift, saved)


def _snapshots(queries):
    """The statements of each snapshot, from the isolation level to the end of its transaction."""
    snapshots, inside = [], False
    for query in queries:
        sql = query["sql"]
        if "REPEATABLE READ" in sql:
            snapshots.append([])
            inside = True
        elif sql in ("COMMIT", "ROLLBACK"):
            inside = False
        elif inside:
            snapshots[-1].append(sql)
    return snapshots


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("name", "send", "route", "params", "written"), REQUESTS)
def test_no_audit_entry_is_written_inside_a_snapshot(reader, name, send, route, params, written):
    entries = AuditLog.objects.count()
    reader.forget_choice()

    with CaptureQueriesContext(connection) as queries:
        response = send(reader, route, params)

    assert response.status_code in (200, 412)
    handler = response.resolver_match.func.view_class
    assert (handler.__module__, handler.__name__) == (
        "core." + name.partition(".py:")[0].replace("/", "."),
        name.partition(":")[2].partition(".")[0],
    )
    snapshots = _snapshots(queries)
    assert len(snapshots) == 1
    assert any(sql.startswith("SELECT") for sql in snapshots[0])
    assert [sql for sql in snapshots[0] if AUDIT_INSERT in sql] == []
    # The request took the way on which it writes; without that the check above would prove nothing.
    reader.user.refresh_from_db()
    assert (reader.user.ban_details_fingerprint != OUTDATED_CHOICE) is (written == CHOICE)
    assert AuditLog.objects.count() - entries == (written == ENTRY)


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
def test_the_document_package_writes_no_audit_entry_inside_its_snapshot(facility, settings_obj, tmp_path):
    entries = AuditLog.objects.count()

    with CaptureQueriesContext(connection) as queries:
        call_command("generate_dsgvo_package", facility=facility.name, output_dir=str(tmp_path))

    (snapshot,) = _snapshots(queries)
    assert any(sql.startswith("SELECT") and "core_settings" in sql for sql in snapshot)
    assert [sql for sql in snapshot if AUDIT_INSERT in sql] == []
    assert AuditLog.objects.count() == entries


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
def test_an_entry_inside_a_snapshot_is_found(facility, staff_user):
    with CaptureQueriesContext(connection) as queries:
        with consistent_read():
            audit_event(AuditLog.Action.EXPORT, user=staff_user, facility=facility)
        audit_event(AuditLog.Action.EXPORT, user=staff_user, facility=facility)

    (snapshot,) = _snapshots(queries)
    assert sum(AUDIT_INSERT in sql for sql in snapshot) == 1
    assert sum(AUDIT_INSERT in query["sql"] for query in queries) == 2
