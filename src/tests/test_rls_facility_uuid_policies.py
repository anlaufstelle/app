"""Facility isolation compares the uuid column, not its text form (#3340).

The facility_isolation policies compared ``facility_id::text`` with the
``app.current_facility_id`` setting. PostgreSQL keeps no statistics for that
expression and estimates it at a fixed small fraction of the rows. Only the
regular application role (NOSUPERUSER, NOBYPASSRLS) is subject to the
policies, so plans taken as the connecting owner hide the effect: under the
application role the contacts page read every contact of the facility before
it cut the page (``test_event_list``).

The policies read the setting in a subquery, which PostgreSQL evaluates once
per statement; as a plain expression it would be evaluated for every row.

Every check here runs under ``rls_test_role``. No missing, empty or invalid
setting opens a row or allows a write. A setting that is no uuid fails with
SQLSTATE 22P02 as soon as a statement checks a row; without rows to check, the
statement returns none. Every writer of the setting stores a facility primary
key or the empty string.
"""

import json
import re
import uuid
from contextlib import contextmanager
from datetime import time, timedelta
from functools import partial

import pytest
from django.apps import apps
from django.db import DatabaseError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Client, DocumentType, Event, Facility, TimeFilter
from core.services.compliance import user_can_see_document_type
from tests.test_rls import EXPECTED_TABLES, JOIN_SCOPED_TABLES
from tests.test_rls_functional import (  # noqa: F401
    facility_a_with_data,
    facility_b_with_data,
    rls_test_role,
)

pytestmark = pytest.mark.postgres

PREVIOUS = ("core", "0263_workitem_due_time")
POLICY_CHANGE = ("core", "0264_rls_facility_uuid_compare")
TEXT_COMPARE = re.compile(r"facility_id\)::text")
SETTING = "current_setting('app.current_facility_id'::text, true)"
SETTING_READ_ONCE = f"( SELECT (NULLIF({SETTING}, ''::text))::uuid"
INVALID_TEXT_REPRESENTATION = "22P02"
RLS_VIOLATION = "42501"


@contextmanager
def _under_app_role(role, facility_id, is_super_admin=""):
    """Run as ``role`` with both settings, as FacilityScopeMiddleware sets them."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT set_config('app.current_facility_id', %s, false), set_config('app.is_super_admin', %s, false)",
            [facility_id, is_super_admin],
        )
        cursor.execute(f"SET ROLE {role}")
        try:
            yield cursor
        finally:
            cursor.execute("RESET ROLE")
            cursor.execute(
                "SELECT set_config('app.current_facility_id', '', false), set_config('app.is_super_admin', '', false)"
            )


class _ProbeDone(Exception):
    """Ends a probe so that its savepoint rolls back."""

    def __init__(self, result):
        super().__init__()
        self.result = result


def _outcome(probe):
    """Result of ``probe()`` inside a savepoint that is always rolled back, or the SQLSTATE it failed with."""
    try:
        with transaction.atomic():
            raise _ProbeDone(probe())
    except _ProbeDone as done:
        return done.result
    except DatabaseError as error:
        return getattr(error.__cause__, "sqlstate", None) or type(error).__name__


def _count(cursor, table):
    cursor.execute(f"SELECT count(*) FROM {table}")
    return cursor.fetchone()[0]


def _create(model, **fields):
    model.objects.create(**fields)
    return "written"


def _time_filter_of(facility):
    return partial(_create, TimeFilter, facility=facility, label="Probe", start_time=time(8), end_time=time(12))


def _policies():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tablename, policyname, cmd, permissive, roles::text, qual, with_check FROM pg_policies "
            "WHERE schemaname = 'public' AND tablename = ANY(%s) ORDER BY tablename, policyname",
            [EXPECTED_TABLES],
        )
        return cursor.fetchall()


def _policy_shape(policies):
    """Everything of a policy but its expressions."""
    return [
        (table, name, cmd, permissive, roles, check is not None)
        for table, name, cmd, permissive, roles, _, check in policies
    ]


def _text_compares(policies):
    return sorted(
        f"{table}.{name}" for table, name, *_rest, qual, check in policies if TEXT_COMPARE.search(f"{qual} {check}")
    )


@pytest.mark.django_db
def test_policies_compare_the_facility_column_as_uuid():
    """A text cast of the facility column hides its statistics from the planner.

    Every policy keeps both settings: the facility scope and the super admin branch.
    """
    policies = _policies()
    assert {row[0] for row in policies} == set(EXPECTED_TABLES)
    without_settings = sorted(
        f"{table}.{name}"
        for table, name, *_rest, qual, _check in policies
        if "app.current_facility_id" not in qual or "app.is_super_admin" not in qual
    )
    assert without_settings == []
    text_compares = _text_compares(policies)
    assert text_compares == [], f"{len(text_compares)} policies compare facility_id::text: {', '.join(text_compares)}"


@pytest.mark.django_db
def test_policies_read_the_facility_setting_once_per_statement():
    """Outside a subquery PostgreSQL evaluates the setting and its cast for every row it checks.

    A full count of the contacts of a facility then takes longer than with the text comparison.
    """
    per_row = sorted(
        f"{table}.{name}"
        for table, name, *_rest, qual, check in _policies()
        for expression in (qual, check or "")
        if expression.count(SETTING) != expression.count(SETTING_READ_ONCE)
    )
    assert per_row == [], f"{len(per_row)} policy expressions evaluate the setting per row: {', '.join(per_row)}"


def _fill(table, facility, count, user):
    tag = facility.pk.hex[:8]
    if table == "core_client":
        Client.objects.bulk_create(
            Client(facility=facility, pseudonym=f"Estimate-{tag}-{index}", created_by=user) for index in range(count)
        )
    elif table == "core_documenttype":
        DocumentType.objects.bulk_create(
            DocumentType(facility=facility, name=f"Estimate {index}", slug=f"estimate-{tag}-{index}")
            for index in range(count)
        )
    else:
        doc_type = DocumentType.objects.create(facility=facility, name="Estimate", slug=f"estimate-{tag}")
        start = timezone.now() - timedelta(days=30)
        Event.objects.bulk_create(
            Event(
                facility=facility, document_type=doc_type, occurred_at=start + timedelta(hours=index), created_by=user
            )
            for index in range(count)
        )


@pytest.mark.django_db
@pytest.mark.parametrize("facilities", [2, 3])
@pytest.mark.parametrize("table", ["core_event", "core_client", "core_documenttype"])
def test_policy_keeps_the_row_estimate_of_the_own_facility(
    table,
    facilities,
    organization,
    facility,
    second_facility,
    staff_user,
    rls_test_role,  # noqa: F811
):
    """Contacts, persons and documentation types: the planner expects the average share of a facility.

    A text comparison of the facility column is estimated at about one percent of the rows,
    whatever the number of facilities. The expected share is counted, not fixed: another
    facility lowers the average without anything being wrong with the policy.
    """
    others = [second_facility]
    others += [Facility.objects.create(organization=organization, name=f"Estimate {n}") for n in range(2, facilities)]
    _fill(table, facility, 300, staff_user)
    for other in others:
        _fill(table, other, 30, staff_user)
    with connection.cursor() as cursor:
        cursor.execute(f"ANALYZE {table}")
        cursor.execute(f"SELECT count(*) / count(DISTINCT facility_id)::float FROM {table}")
        average = cursor.fetchone()[0]
    with _under_app_role(rls_test_role, str(facility.pk)) as cursor:
        visible = _count(cursor, table)
        cursor.execute(f"EXPLAIN (FORMAT JSON) SELECT id FROM {table}")
        raw = cursor.fetchone()[0]
    estimate = (json.loads(raw) if isinstance(raw, str) else raw)[0]["Plan"]["Plan Rows"]
    assert visible >= 300
    assert estimate >= average / 2, f"{table}: the planner expects {estimate} rows, the average share is {average:g}"


# Settings that name no facility; ``None`` stands for a connection that never set it.
NO_FACILITY = {"missing": None, "empty": "", "word": "not-a-uuid", "blank": " "}
INVALID = ("word", "blank")
OPERATIONS = ("read", "update", "delete", "insert")

# SQL value of a required column by its type.
PROBE_VALUES = {
    "bool": "false",
    "date": "current_date",
    "float8": "0.5",
    "int2": "1",
    "int4": "1",
    "int8": "1",
    "jsonb": "'{}'",
    "text": "''",
    "time": "'08:00'",
    "timestamptz": "now()",
    "uuid": "gen_random_uuid()",
    "varchar": "''",
}
# Check constraints: an attachment has one owner, a field does not depend on itself,
# the yellow warning comes before the red one.
OPTIONAL_PROBE_COLUMNS = {("core_attachment", "event_id")}
PROBE_COLUMN_VALUES = {
    ("core_fieldcondition", "depends_on_field_id"): "gen_random_uuid()",
    ("core_settings", "retention_urgency_yellow_days"): "2",
}


class _TableProbe:
    """One row of one facility in each of the scoped tables, on a connection of its own.

    The connection never set ``app.current_facility_id``, and its transaction is rolled back.
    Triggers and foreign keys of the tables are switched off in it, so that the policies
    alone decide about a statement.
    """

    def __init__(self, cursor, role):
        self.cursor, self.role = cursor, role
        self.facility_id = uuid.uuid4()
        self.row_ids = {table: uuid.uuid4() for table in EXPECTED_TABLES}
        self.models = {model._meta.db_table: model for model in apps.get_models() if not model._meta.proxy}
        for table in EXPECTED_TABLES:
            cursor.execute(f"ALTER TABLE {table} DISABLE TRIGGER ALL")
        cursor.execute(
            "SELECT table_name, column_name, udt_name, is_nullable = 'NO' AND is_identity = 'NO' "
            "FROM information_schema.columns WHERE table_schema = 'public' AND table_name = ANY(%s)",
            [EXPECTED_TABLES],
        )
        self.columns = {}
        for table, column, kind, required in cursor.fetchall():
            if required or column == "facility_id" or (table, column) in OPTIONAL_PROBE_COLUMNS:
                self.columns.setdefault(table, {})[column] = kind

    def _value(self, table, column, kind):
        """The own facility, the probe row of a scoped parent table or a constant."""
        if (table, column) in PROBE_COLUMN_VALUES:
            return PROBE_COLUMN_VALUES[table, column]
        if column == "facility_id":
            return f"'{self.facility_id}'"
        if column == "id":
            return f"'{self.row_ids[table]}'" if kind == "uuid" else "1"
        field = next(field for field in self.models[table]._meta.concrete_fields if field.column == column)
        parent = field.related_model._meta.db_table if field.is_relation else None
        return f"'{self.row_ids[parent]}'" if parent in self.row_ids else PROBE_VALUES[kind]

    def insert_statement(self, table):
        columns = self.columns[table]
        values = ", ".join(self._value(table, column, kind) for column, kind in columns.items())
        return f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({values})"

    def fill(self):
        for table in EXPECTED_TABLES:
            self.cursor.execute(self.insert_statement(table))

    def _attempt(self, value, operation, table):
        """Rows the statement touched under the application role, or the SQLSTATE it failed with."""
        key = self.models[table]._meta.pk.column
        self.cursor.execute("SAVEPOINT probe")
        try:
            if operation == "insert":
                # Frees unique keys; the row to insert is the one the owner just removed.
                self.cursor.execute(f"DELETE FROM {table}")
            if value is not None:
                self.cursor.execute("SELECT set_config('app.current_facility_id', %s, true)", [value])
            self.cursor.execute(f"SET LOCAL ROLE {self.role}")
            self.cursor.execute(
                {
                    "read": f"SELECT 1 FROM {table}",
                    "update": f"UPDATE {table} SET {key} = {key}",
                    "delete": f"DELETE FROM {table}",
                    "insert": self.insert_statement(table),
                }[operation]
            )
            return self.cursor.rowcount
        except DatabaseError as error:
            return error.__cause__.sqlstate
        finally:
            self.cursor.execute("ROLLBACK TO SAVEPOINT probe")

    def outcomes(self, value, tables=EXPECTED_TABLES):
        return {
            (table, operation): self._attempt(value, operation, table) for table in tables for operation in OPERATIONS
        }


def _opened(outcomes):
    """Tables and operations that touched a row; an error or zero rows keep the data closed."""
    return sorted(key for key, outcome in outcomes.items() if isinstance(outcome, int) and outcome)


def _by_operation(outcomes):
    """Operation -> outcome -> tables, to state one expectation for all tables."""
    grouped = {}
    for (table, operation), outcome in outcomes.items():
        grouped.setdefault(operation, {}).setdefault(outcome, set()).add(table)
    return grouped


@pytest.fixture
def table_probe(db, rls_test_role):  # noqa: F811
    fresh = connections.create_connection("default")
    try:
        with fresh.cursor() as cursor:
            cursor.execute("SELECT current_setting('app.current_facility_id', true)")
            assert cursor.fetchone() == (None,)
            cursor.execute("BEGIN")
            try:
                yield _TableProbe(cursor, rls_test_role)
            finally:
                cursor.execute("ROLLBACK")
    finally:
        fresh.close()


def test_only_the_own_facility_opens_the_rows_of_every_table(table_probe):
    """All scoped tables hold a row: no setting but the own facility reads, changes, removes or adds one."""
    table_probe.fill()
    every_table = set(EXPECTED_TABLES)
    for name, value in {**NO_FACILITY, "other facility": str(uuid.uuid4())}.items():
        outcomes = table_probe.outcomes(value)
        assert _opened(outcomes) == [], f"setting {name} opens rows"
        closed = INVALID_TEXT_REPRESENTATION if name in INVALID else 0
        rejected = INVALID_TEXT_REPRESENTATION if name in INVALID else RLS_VIOLATION
        assert _by_operation(outcomes) == {
            "read": {closed: every_table},
            "update": {closed: every_table},
            "delete": {closed: every_table},
            "insert": {rejected: every_table},
        }, f"setting {name}"
    own = table_probe.outcomes(str(table_probe.facility_id))
    assert _by_operation(own) == {operation: {1: every_table} for operation in OPERATIONS}


@pytest.mark.parametrize("name", INVALID)
def test_an_invalid_setting_finds_nothing_in_empty_tables_and_adds_nothing(table_probe, name):
    """No row to check: reading, changing and removing find nothing, adding a row is rejected."""
    outcomes = table_probe.outcomes(NO_FACILITY[name])
    assert _opened(outcomes) == []
    found = _by_operation(outcomes)
    rejected = found.pop("insert")
    assert found == {operation: {0: set(EXPECTED_TABLES)} for operation in ("read", "update", "delete")}
    # The new row is checked. Without parent rows the plan of a joined policy decides whether
    # it reads the setting (22P02) or just finds no parent (42501).
    assert set(rejected) <= {INVALID_TEXT_REPRESENTATION, RLS_VIOLATION}
    assert rejected.get(RLS_VIOLATION, set()) <= JOIN_SCOPED_TABLES


@pytest.mark.parametrize("name", NO_FACILITY)
def test_audit_entries_without_a_facility_stay_writable(table_probe, name):
    """The one write without a facility: entries from before a login. The writer cannot read them back."""
    insert = table_probe.insert_statement("core_auditlog").replace(f"'{table_probe.facility_id}'", "NULL")
    cursor = table_probe.cursor
    if NO_FACILITY[name] is not None:
        cursor.execute("SELECT set_config('app.current_facility_id', %s, true)", [NO_FACILITY[name]])
    cursor.execute(f"SET LOCAL ROLE {table_probe.role}")
    cursor.execute(insert)
    assert cursor.rowcount == 1
    cursor.execute("SAVEPOINT entry")
    try:
        cursor.execute("SELECT 1 FROM core_auditlog")
        visible = cursor.rowcount
    except DatabaseError as error:
        visible = error.__cause__.sqlstate
        cursor.execute("ROLLBACK TO SAVEPOINT entry")
    assert visible == (INVALID_TEXT_REPRESENTATION if name in INVALID else 0)


def _opened_with_policy(probe, table, value, expression):
    """Operations that touch a row of ``table`` while its policy is replaced by ``expression``."""
    probe.cursor.execute("SAVEPOINT broken")
    probe.cursor.execute(f"ALTER POLICY facility_isolation ON {table} USING ({expression}) WITH CHECK ({expression})")
    opened = {operation for _table, operation in _opened(probe.outcomes(value, [table]))}
    probe.cursor.execute("ROLLBACK TO SAVEPOINT broken")
    return opened


def test_the_table_probe_notices_a_policy_without_the_facility_comparison(table_probe):
    """Counter-check for every table: the probe tells an open policy and a missing facility branch from the real one."""
    table_probe.fill()
    unnoticed = [
        f"{table}: open policy, setting {name}"
        for name, value in NO_FACILITY.items()
        for table in EXPECTED_TABLES
        if _opened_with_policy(table_probe, table, value, "true") != set(OPERATIONS)
    ]
    own, super_admin_only = str(table_probe.facility_id), "current_setting('app.is_super_admin', true) = 'true'"
    unnoticed += [
        f"{table}: no facility branch"
        for table in EXPECTED_TABLES
        if _opened_with_policy(table_probe, table, own, super_admin_only)
    ]
    assert unnoticed == []


def _contact_pages(request, facility):
    """Contacts with differing visible shares; the page query of staff and assistant and their expected pages."""
    client = request.getfixturevalue("client")
    shown = request.getfixturevalue("doc_type_contact")
    staff = request.getfixturevalue("staff_user")
    high = DocumentType.objects.create(facility=facility, name="High", sensitivity=DocumentType.Sensitivity.HIGH)
    elevated = DocumentType.objects.create(
        facility=facility, name="Elevated", sensitivity=DocumentType.Sensitivity.ELEVATED
    )
    types = [high, *[elevated] * 3, *[shown] * 6]
    start = timezone.now() - timedelta(days=60)
    Event.objects.bulk_create(
        Event(
            facility=facility,
            document_type=types[index % 10],
            occurred_at=start + timedelta(hours=4 * index),
            created_by=staff,
        )
        for index in range(200)
    )
    # Newest first, including the contact of the facility fixture.
    events = list(Event.objects.filter(facility=facility).select_related("document_type").order_by("-occurred_at"))
    queries, expected = {}, {}
    for role in ("staff_user", "assistant_user"):
        user = request.getfixturevalue(role)
        client.force_login(user)
        with CaptureQueriesContext(connection) as captured:
            assert client.get(reverse("core:event_list")).status_code == 200
        queries[role] = next(
            query["sql"]
            for query in captured.captured_queries
            if query["sql"].startswith('SELECT "core_event"."id" FROM "core_event"') and " LIMIT " in query["sql"]
        )
        visible = [event.pk for event in events if user_can_see_document_type(user, event.document_type)]
        expected[role] = visible[:25]
    return queries, expected


def _snapshot(role, facility_a, facility_b, page_queries):
    """Rows, contact pages and write outcomes per scope under the application role."""
    scopes = {
        "facility_a": (str(facility_a.pk), ""),
        "facility_b": (str(facility_b.pk), ""),
        "empty": ("", ""),
        "super_admin": ("", "true"),
    }
    rows, pages, writes = {}, {}, {}
    for scope, settings in scopes.items():
        with _under_app_role(role, *settings) as cursor:
            for table in EXPECTED_TABLES:
                cursor.execute(
                    f"SELECT count(*), md5(coalesce(string_agg(t::text, '|' ORDER BY t::text), '')) FROM {table} t"
                )
                rows[scope, table] = cursor.fetchone()
            for name, sql in page_queries.items():
                cursor.execute(sql)
                pages[scope, name] = [row[0] for row in cursor.fetchall()]
            writes[scope] = {
                "time filter of A": _outcome(_time_filter_of(facility_a)),
                "audit entry without facility": _outcome(
                    partial(_create, AuditLog, facility=None, action=AuditLog.Action.LOGIN_FAILED)
                ),
                "audit entry of A": _outcome(
                    partial(_create, AuditLog, facility=facility_a, action=AuditLog.Action.LOGIN_FAILED)
                ),
            }
    return rows, pages, writes


@pytest.mark.django_db
def test_policy_change_keeps_rows_pages_and_writes_and_reverses(
    request,
    rls_test_role,  # noqa: F811
    facility_a_with_data,  # noqa: F811
    facility_b_with_data,  # noqa: F811
):
    """Same rows, contact pages and write decisions before and after the change, and after its reverse."""
    page_queries, expected_pages = _contact_pages(request, facility_a_with_data)
    after = _snapshot(rls_test_role, facility_a_with_data, facility_b_with_data, page_queries)

    rows, pages, writes = after
    assert rows["facility_a", "core_client"][0] >= 1
    assert rows["facility_b", "core_client"][0] >= 1
    assert rows["super_admin", "core_client"][0] == Client.objects.count()
    assert {table: rows["empty", table][0] for table in EXPECTED_TABLES if rows["empty", table][0]} == {}
    assert pages["facility_a", "staff_user"] == expected_pages["staff_user"]
    assert pages["facility_a", "assistant_user"] == expected_pages["assistant_user"]
    assert expected_pages["staff_user"] != expected_pages["assistant_user"]
    written = dict.fromkeys(("time filter of A", "audit entry without facility", "audit entry of A"), "written")
    outside = {**written, "time filter of A": RLS_VIOLATION, "audit entry of A": RLS_VIOLATION}
    assert writes == {"facility_a": written, "facility_b": outside, "empty": outside, "super_admin": written}

    executor = MigrationExecutor(connection)
    assert POLICY_CHANGE in executor.loader.graph.nodes, (
        f"migration {POLICY_CHANGE[1]} is missing: the facility_isolation policies still compare facility_id::text"
    )
    leaves = executor.loader.graph.leaf_nodes()
    policies_after = _policies()
    try:
        MigrationExecutor(connection).migrate([PREVIOUS])
        policies_before = _policies()
        before = _snapshot(rls_test_role, facility_a_with_data, facility_b_with_data, page_queries)
        MigrationExecutor(connection).migrate([POLICY_CHANGE])
        again = _snapshot(rls_test_role, facility_a_with_data, facility_b_with_data, page_queries)
    finally:
        MigrationExecutor(connection).migrate(leaves)

    assert _policy_shape(policies_before) == _policy_shape(policies_after)
    assert len(_text_compares(policies_before)) == len(policies_before), "the reverse restores the text comparison"
    assert before == after
    assert again == after
