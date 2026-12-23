"""Die MFA-Pflicht-Sammelaktion im Admin laeuft ueber einen auditierten Pfad (Refs #2019).

``enforce_mfa_for_selected_users`` setzte ``mfa_required`` per rohem
``QuerySet.update()``. Das feuert keine Signale, laeuft an ``save()`` vorbei und
hinterlaesst deshalb keine Zeile im append-only AuditLog — waehrend
Rollenwechsel, Deaktivierung und Loeschbestaetigungsrecht laengst
actor-attribuierte Eintraege schreiben (Refs #1369) und die Fach-UI dieselbe
MFA-Pflicht als ``USER_ACCESS_UPDATED`` protokolliert (Refs #1871).

Geprueft wird:

* je tatsaechlich umgestelltem Konto genau EINE ``USER_ACCESS_UPDATED``-Zeile
  mit Ziel (``user``) und handelndem Admin (``actor``);
* bereits MFA-pflichtige Konten erzeugen keine Zeile (die Re-Filter-Logik
  bleibt erhalten — sonst produzierte jeder Sammelklick Audit-Rauschen);
* das A2.1-Facility-Scoping der Aktion bleibt unveraendert: ein facility_admin
  trifft ueber einen manipulierten Changelist-Request keine fremden Konten,
  und es entsteht auch keine Audit-Zeile dafuer.
"""

from __future__ import annotations

import threading
import uuid

import pytest
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.messages import constants as message_levels
from django.contrib.messages import get_messages
from django.contrib.messages.storage.fallback import FallbackStorage
from django.db import connection, connections, transaction
from django.db.models import Q
from django.test.utils import CaptureQueriesContext
from django.utils.translation import override

from core.admin import users as users_admin
from core.admin.users import UserAdmin, enforce_mfa_for_selected_users
from core.admin_site import anlaufstelle_admin_site
from core.models import AuditLog, Facility, User, WorkItem
from core.services.audit.chain import advisory_lock_id, advisory_lock_name, verify_chain
from core.services.case import workitems
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_audit_prune_lock_order_writers import (
    _DELETION,
    _JOIN_TIMEOUT,
    _MFA,
    _WAIT_DEADLINE,
    _describe,
    _is_waiting_for_lock,
    _session_pid,
    _wait_until,
)

pytestmark = pytest.mark.django_db

ACCESS_UPDATED = AuditLog.Action.USER_ACCESS_UPDATED


def _request(rf, user):
    request = rf.post("/")
    request.user = user
    request.current_facility = getattr(user, "facility", None)
    request.META["REMOTE_ADDR"] = "198.51.100.7"
    request.session = {}
    request._messages = FallbackStorage(request)
    return request


def _run(request, queryset):
    enforce_mfa_for_selected_users(UserAdmin(User, anlaufstelle_admin_site), request, queryset)


def _entries(target):
    return AuditLog.objects.filter(action=ACCESS_UPDATED, user=target)


class TestEnforceMfaBulkActionAudit:
    def test_writes_one_audit_entry_per_flipped_user(self, rf, admin_user, staff_user, lead_user):
        assert staff_user.mfa_required is False
        assert lead_user.mfa_required is False

        _run(_request(rf, admin_user), User.objects.filter(pk__in=[staff_user.pk, lead_user.pk]))

        for target in (staff_user, lead_user):
            target.refresh_from_db()
            assert target.mfa_required is True, "Die Sammelaktion muss die MFA-Pflicht weiterhin setzen"
            entry = _entries(target).get()
            assert entry.actor_id == admin_user.pk, "Der handelnde Admin muss als actor stehen"
            assert entry.target_type == "User"
            assert entry.target_id == str(target.pk)
            assert entry.detail["changed_fields"] == ["mfa_required"]
            assert entry.detail["username"] == target.username
            assert entry.detail["actor_username"] == admin_user.username
            assert entry.facility_id == target.facility_id
            assert entry.ip_address == "198.51.100.7"

    def test_already_required_users_produce_no_entry(self, rf, admin_user, staff_user):
        """Re-Filter-Logik bleibt: kein Flip, keine Zeile, kein Audit-Rauschen."""
        staff_user.mfa_required = True
        staff_user.save(update_fields=["mfa_required"])

        _run(_request(rf, admin_user), User.objects.filter(pk=staff_user.pk))

        assert _entries(staff_user).count() == 0

    def test_facility_scoping_is_preserved(self, rf, admin_user, second_facility_user):
        """A2.1: ein facility_admin trifft keine fremden Konten — auch nicht im Audit."""
        _run(_request(rf, admin_user), User.objects.filter(pk=second_facility_user.pk))

        second_facility_user.refresh_from_db()
        assert second_facility_user.mfa_required is False
        assert _entries(second_facility_user).count() == 0

    def test_super_admin_flips_across_facilities(self, rf, super_admin_user, staff_user, second_facility_user):
        """super_admin bleibt ungescopt — je Konto eine Zeile."""
        _run(
            _request(rf, super_admin_user),
            User.objects.filter(pk__in=[staff_user.pk, second_facility_user.pk]),
        )

        for target in (staff_user, second_facility_user):
            target.refresh_from_db()
            assert target.mfa_required is True
            assert _entries(target).get().actor_id == super_admin_user.pk


class TestEnforceMfaBulkActionAtomicity:
    """Cross-Review: der Bulk-Lauf ist alles-oder-nichts.

    Django umschliesst Admin-Actions NICHT automatisch mit
    ``transaction.atomic``. Ohne eigene Klammer blieb ein MFA-Flip bestehen,
    dessen Audit-Zeile scheiterte, und bei mehreren Konten entstand ein
    partiell angewandter Lauf. Ohne Zeilensperre konnten zwei parallele
    Aktionen denselben ``mfa_required=False``-Stand materialisieren und beide
    eine Zeile schreiben — zwei Belege fuer EINE tatsaechliche Aenderung.
    """

    def test_audit_failure_rolls_back_the_whole_bulk(self, rf, admin_user, staff_user, lead_user, monkeypatch):
        """Fail-closed: keine Audit-Zeile ⇒ auch kein Flip, und zwar fuer alle."""

        def _boom(*args, **kwargs):
            raise RuntimeError("Audit-Kette nicht schreibbar")

        # Modul-Referenz stubben (NICHT den connection-Proxy patchen).
        monkeypatch.setattr("core.admin.users.audit_event", _boom)

        with pytest.raises(RuntimeError):
            _run(_request(rf, admin_user), User.objects.filter(pk__in=[staff_user.pk, lead_user.pk]))

        for target in (staff_user, lead_user):
            target.refresh_from_db()
            assert target.mfa_required is False, (
                "Ein MFA-Flip ohne Audit-Zeile ist genau die Luecke aus #2019 — der Lauf muss zurueckgerollt werden"
            )
            assert _entries(target).count() == 0

    def test_selected_rows_are_locked_before_the_flip(self, rf, admin_user, staff_user):
        """Der Re-Filter sperrt die Zeilen — sonst schreiben zwei parallele
        Aktionen zwei Zeilen fuer eine Aenderung."""
        with CaptureQueriesContext(connection) as ctx:
            _run(_request(rf, admin_user), User.objects.filter(pk=staff_user.pk))

        # Refs #3258: without the key lock. FOR NO KEY UPDATE still conflicts
        # with a parallel action, but not with the foreign key check of an
        # audit writer that holds a chain lock.
        sperren = [
            query["sql"]
            for query in ctx.captured_queries
            if "FOR NO KEY UPDATE" in query["sql"].upper() and "core_user" in query["sql"].lower()
        ]
        assert sperren, "Der Re-Filter muss die betroffenen Konten per select_for_update sperren"


# --- Kanonische Lock-Reihenfolge ueber Facilities hinweg -------
#
# Jeder Audit-Insert nimmt in ``services/audit/chain.py`` einen
# transaktionsweiten Advisory-Lock PRO FACILITY
# (``pg_advisory_xact_lock(hashtext("audit_chain_<facility_id>"))``). Innerhalb
# der Bulk-Transaktion akkumulieren diese Locks also ueber alle auditierten
# Zeilen. Ein super_admin sieht einrichtungsuebergreifend alle Konten, sein
# Bulk-Lauf kann somit mehrere Facility-Locks halten. Werden sie in
# unterschiedlicher Reihenfolge erworben (A->B hier, B->A dort), deadlocken
# zwei parallele Laeufe — auch bei voellig disjunkten Zeilenmengen, denn die
# Zeilensperren serialisieren dann nichts.
#
# ``order_by("pk")`` orders only the row locks, like the admin deletion of
# accounts (Refs #3258, ``TestEnforceMfaBulkAgainstAnAccountDeletion``); the
# facility order that follows from it is arbitrary. The chain locks and the
# processing are therefore sorted by ``(advisory_lock_id, facility_id)``: the
# actual lock key, with the facility id as tie-break for colliding keys.

_KLEINE_FACILITY_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
_GROSSE_FACILITY_ID = uuid.UUID("ffffffff-ffff-4fff-8fff-ffffffffffff")


@pytest.fixture
def gemischte_facilities(organization):
    """Zwei Facilities, deren UUID-Ordnung der User-PK-Ordnung WIDERSPRICHT.

    ``User`` traegt ein Integer-PK (aufsteigend nach Anlage), ``Facility`` ein
    UUID-PK. Das Konto in der Facility mit der GROSSEN UUID wird zuerst
    angelegt, bekommt also die KLEINERE User-PK. Unter ``order_by("pk")``
    liefe es damit zuerst — die Facility-Locks fielen absteigend an. Genau
    diesen Konflikt braucht der Test, sonst waere er zufaellig gruen.
    """
    gross = Facility.objects.create(id=_GROSSE_FACILITY_ID, organization=organization, name="Zweitstelle")
    user_gross = User.objects.create_user(username="u_in_gross", role=User.Role.STAFF, facility=gross)
    klein = Facility.objects.create(id=_KLEINE_FACILITY_ID, organization=organization, name="Erststelle")
    user_klein = User.objects.create_user(username="u_in_klein", role=User.Role.STAFF, facility=klein)
    assert user_gross.pk < user_klein.pk, "Testaufbau: die PK-Ordnung muss der Facility-Ordnung widersprechen"
    return klein, gross, user_klein, user_gross


class TestEnforceMfaBulkFacilityLockOrder:
    """Der Ordnungsvertrag gilt fuer die TATSAECHLICHEN Advisory-Lock-Keys.

    Gesperrt wird ``hashtext("audit_chain_<facility_id>")``. ``hashtext``
    liefert 32 Bit und bildet UUIDs damit NICHT injektiv ab — nach
    ``facility_id`` zu ordnen sagt ueber die Key-Reihenfolge nichts aus. Bei
    ``h(A) = h(C) = X``, ``h(B) = Y`` und ``A < B < C`` naehme ein Lauf ueber
    ``{A, B}`` die Keys ``X -> Y``, ein Lauf ueber ``{B, C}`` dagegen
    ``Y -> X``: der Deadlock-Zyklus bliebe offen. Geordnet wird deshalb nach
    ``advisory_lock_id``.
    """

    @staticmethod
    def _lock_reihenfolge(monkeypatch, rf, actor, konten):
        """Facility-Reihenfolge der Audit-Writes aufzeichnen (Spy auf der Modul-Referenz)."""
        reihenfolge = []
        original = users_admin.audit_event

        def _spy(*args, **kwargs):
            reihenfolge.append(kwargs["facility"].pk)
            return original(*args, **kwargs)

        monkeypatch.setattr("core.admin.users.audit_event", _spy)
        _run(_request(rf, actor), User.objects.filter(pk__in=[k.pk for k in konten]))
        return reihenfolge

    def test_processing_follows_the_actual_lock_key_order(
        self, rf, super_admin_user, gemischte_facilities, monkeypatch
    ):
        """Die Verarbeitung folgt dem Lock-Key, NICHT der facility_id.

        Die Key-Funktion wird so gestubbt, dass sie die facility_id-Ordnung
        umkehrt. Wuerde weiterhin nach ``facility_id`` sortiert, liefe die
        kleine Facility zuerst und die Lock-Keys fielen absteigend an.
        """
        klein, gross, user_klein, user_gross = gemischte_facilities
        # Bewusst gegenlaeufig zur UUID-Ordnung: kleine Facility -> grosser Key.
        schluessel = {klein.pk: 4711, gross.pk: 42}
        monkeypatch.setattr("core.services.audit.chain.advisory_lock_id", lambda fid: schluessel[fid])

        reihenfolge = self._lock_reihenfolge(monkeypatch, rf, super_admin_user, [user_gross, user_klein])

        assert reihenfolge == [gross.pk, klein.pk], (
            "Verarbeitet werden muss nach dem tatsaechlichen Advisory-Lock-Key, nicht nach facility_id"
        )
        assert [schluessel[fid] for fid in reihenfolge] == sorted(schluessel.values()), (
            "Die Advisory-Lock-Keys muessen aufsteigend erworben werden"
        )

    def test_key_collision_falls_back_to_a_deterministic_tie_break(
        self, rf, super_admin_user, gemischte_facilities, monkeypatch
    ):
        """Kollidierende Keys (der Kern des Befunds) ordnen stabil nach facility_id.

        Bei identischem Lock-Key ist die Erwerbsreihenfolge fuer den Deadlock
        egal — der zweite Erwerb desselben xact-Locks ist ein No-op. Wichtig
        ist, dass die Ordnung trotzdem deterministisch bleibt, damit sie sich
        nicht zwischen zwei Laeufen dreht.
        """
        klein, gross, user_klein, user_gross = gemischte_facilities
        monkeypatch.setattr("core.services.audit.chain.advisory_lock_id", lambda fid: 99)

        reihenfolge = self._lock_reihenfolge(monkeypatch, rf, super_admin_user, [user_gross, user_klein])

        assert reihenfolge == sorted(reihenfolge, key=str), (
            "Bei Key-Kollision muss die facility_id als deterministischer Tie-Break greifen"
        )

    def test_real_lock_keys_are_acquired_in_ascending_order(
        self, rf, super_admin_user, gemischte_facilities, monkeypatch
    ):
        """Gegenprobe ohne Stub: mit den ECHTEN hashtext-Werten aus Postgres."""
        klein, gross, user_klein, user_gross = gemischte_facilities

        reihenfolge = self._lock_reihenfolge(monkeypatch, rf, super_admin_user, [user_gross, user_klein])

        keys = [advisory_lock_id(fid) for fid in reihenfolge]
        assert keys == sorted(keys), f"Advisory-Lock-Keys nicht aufsteigend erworben: {keys}"


_USER_CHANGELIST = "/admin-mgmt/core/user/"


def _post_action(client, accounts):
    """Post the bulk action through the changelist URL, as a browser does."""
    data = {"action": "enforce_mfa_for_selected_users", ACTION_CHECKBOX_NAME: [str(a.pk) for a in accounts]}
    return client.post(_USER_CHANGELIST, data, HTTP_ACCEPT_LANGUAGE="de")


def _notices(response):
    return [(message.level, str(message.message)) for message in get_messages(response.wsgi_request)]


def _row_locks(statements):
    """Index and SQL of every statement that locks account rows."""
    return [
        (index, sql)
        for index, sql in enumerate(statements)
        if sql.startswith("SELECT") and 'FROM "core_user"' in sql and "FOR NO KEY UPDATE" in sql
    ]


def _assert_locks_only_account_rows(lock):
    assert " JOIN " not in lock
    assert lock.endswith('ORDER BY "core_user"."id" ASC FOR NO KEY UPDATE OF "core_user"')


@pytest.fixture
def account_without_facility(db):
    return User.objects.create_user(username="u_without_facility", role=User.Role.STAFF, facility=None)


@pytest.mark.postgres
class TestEnforceMfaBulkOverHttp:
    """Refs #3346: the action through the user admin's URL.

    The changelist shows the facility and therefore loads it along. For a
    super admin that is a LEFT JOIN, and PostgreSQL refuses a row lock on its
    nullable side. A plain ``User.objects`` queryset has no join and hides
    the error, so these tests take the queryset the changelist builds. They
    assert the join there and its absence in the statement that locks.
    """

    def test_super_admin_reaches_accounts_of_every_facility_and_of_none(
        self, client, super_admin_user, gemischte_facilities, account_without_facility
    ):
        small, large, small_user, large_user = gemischte_facilities
        accounts = [small_user, account_without_facility, large_user]
        client.force_login(super_admin_user)
        changelist = client.get(_USER_CHANGELIST).context["cl"]
        assert 'LEFT OUTER JOIN "core_facility"' in str(changelist.queryset.query), (
            "Precondition: the action receives a queryset that loads the nullable facility"
        )

        with CaptureQueriesContext(connection) as ctx:
            response = _post_action(client, accounts)

        assert response.status_code == 302
        assert response["Location"] == _USER_CHANGELIST
        assert _notices(response) == [(message_levels.SUCCESS, "MFA für 3 Nutzende verpflichtend gesetzt.")]
        for account in accounts:
            account.refresh_from_db()
            assert account.mfa_required is True
            entry = _entries(account).get()
            # ``None`` is the system chain.
            assert entry.facility_id == account.facility_id
            assert entry.actor_id == super_admin_user.pk
            assert entry.target_id == str(account.pk)
            assert entry.detail["changed_fields"] == ["mfa_required"]
        for facility in (small, large, None):
            chain = verify_chain(facility)
            assert chain.ok, chain.breaks

        statements = [query["sql"] for query in ctx.captured_queries]
        (locked_at, lock), *compared = _row_locks(statements)
        _assert_locks_only_account_rows(lock)
        # Refs #3356: each ``save()`` compares its row under the lock the action already holds.
        assert len(compared) == len(accounts)
        assert all('WHERE "core_user"."id" = ' in sql for _index, sql in compared)
        # Accounts, then every chain lock in key order, then the first audit row.
        after = statements[locked_at + 1 :]
        first_entry = next(i for i, sql in enumerate(after) if sql.startswith('INSERT INTO "core_auditlog"'))
        chain_locks = [sql for sql in after[:first_entry] if "pg_advisory_xact_lock" in sql]
        expected = sorted((small.pk, large.pk, None), key=lambda fid: (advisory_lock_id(fid), str(fid)))
        # The audit writer takes the lock of its own chain once more.
        assert len(chain_locks) >= len(expected)
        for sql, facility_id in zip(chain_locks, expected, strict=False):
            # Quoted: the name of the system chain is a prefix of the small facility's.
            assert f"'{advisory_lock_name(facility_id)}'" in sql

    def test_facility_admin_reaches_only_accounts_of_the_own_facility(
        self, client, admin_user, staff_user, lead_user, second_facility_user, account_without_facility
    ):
        """Ids of foreign accounts slipped into the POST change and log nothing."""
        own = [staff_user, lead_user]
        out_of_reach = [second_facility_user, account_without_facility]
        client.force_login(admin_user)
        changelist = client.get(_USER_CHANGELIST).context["cl"]
        assert ' JOIN "core_facility"' in str(changelist.queryset.query), (
            "Precondition: the action receives a queryset that loads the facility"
        )

        with CaptureQueriesContext(connection) as ctx:
            response = _post_action(client, own + out_of_reach)

        assert response.status_code == 302
        assert _notices(response) == [(message_levels.SUCCESS, "MFA für 2 Nutzende verpflichtend gesetzt.")]
        for account in own:
            account.refresh_from_db()
            assert account.mfa_required is True
            entry = _entries(account).get()
            assert (entry.facility_id, entry.actor_id) == (admin_user.facility_id, admin_user.pk)
        for account in out_of_reach:
            account.refresh_from_db()
            assert account.mfa_required is False
            assert not _entries(account).exists()
        (_index, lock), *_compared = _row_locks([query["sql"] for query in ctx.captured_queries])
        _assert_locks_only_account_rows(lock)

    def test_facility_admin_posting_only_a_foreign_account_changes_nothing(
        self, client, admin_user, second_facility_user
    ):
        client.force_login(admin_user)

        with CaptureQueriesContext(connection) as ctx:
            response = _post_action(client, [second_facility_user])

        assert response.status_code == 302
        [(_index, lock)] = _row_locks([query["sql"] for query in ctx.captured_queries])
        _assert_locks_only_account_rows(lock)
        assert message_levels.SUCCESS not in [level for level, _text in _notices(response)]
        second_facility_user.refresh_from_db()
        assert second_facility_user.mfa_required is False
        assert not AuditLog.objects.filter(action=ACCESS_UPDATED).exists()


def test_the_action_speaks_the_language_of_the_administrator(client, admin_user, staff_user):
    admin_user.preferred_language = "en"
    admin_user.save(update_fields=["preferred_language"])
    client.force_login(admin_user)
    data = {"action": "enforce_mfa_for_selected_users", ACTION_CHECKBOX_NAME: [str(staff_user.pk)]}

    page = client.get(_USER_CHANGELIST)
    first = client.post(_USER_CHANGELIST, data)
    second = client.post(_USER_CHANGELIST, data)

    actions = dict(page.context["action_form"].fields["action"].choices)
    assert actions["enforce_mfa_for_selected_users"] == "Require MFA for the selected users"
    assert _notices(first) == [(message_levels.SUCCESS, "MFA is now required. Users changed: 1.")]
    assert _notices(second)[-1] == (
        message_levels.INFO,
        "No change — MFA was already required for all selected users.",
    )


def test_the_refusal_without_a_facility_is_translated(rf, admin_user, staff_user):
    request = _request(rf, admin_user)
    request.current_facility = None

    with override("en"):
        _run(request, User.objects.filter(pk=staff_user.pk))

    assert [str(message) for message in request._messages] == ["No facility in this context — action cancelled."]


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
def test_an_account_moved_while_the_action_waits_is_recorded_in_its_new_facility(
    client, super_admin_user, gemischte_facilities
):
    """Refs #3346: after the wait PostgreSQL reads the locked row again, but no row that was joined to it."""
    small, large, small_user, _large_user = gemischte_facilities
    client.force_login(super_admin_user)

    def move():
        with transaction.atomic():
            User.objects.filter(pk=small_user.pk).update(facility=large)
        return "moved"

    results = run_sessions(
        Session("move", move, park_after=lambda sql, params: sql.startswith('UPDATE "core_user"')),
        Session("action", lambda: _notices(_post_action(client, [small_user]))),
    )

    assert results == {
        "move": "moved",
        "action": [(message_levels.SUCCESS, "MFA für 1 Nutzende verpflichtend gesetzt.")],
    }
    assert _entries(small_user).get().facility == large
    for facility in (small, large, None):
        chain = verify_chain(facility)
        assert chain.ok, chain.breaks


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("bulk", [False, True], ids=["one task", "several tasks"])
@pytest.mark.parametrize("first", ["completion", "action"])
def test_the_action_next_to_the_completion_of_recurring_tasks(
    rf, facility, client_identified, lead_user, staff_user, assistant_user, super_admin_user, bulk, first
):
    """Refs #3331: completing a recurring task locks its assignee before the chain, as the action does.

    The follow-up task takes over the assignee. Locked only then, behind the
    first audit row of the completion, the account and the chain lock close a
    cycle with the action.
    """
    assignees = [staff_user, assistant_user] if bulk else [staff_user]
    items = [
        WorkItem.objects.create(
            facility=facility,
            client=client_identified,
            created_by=lead_user,
            assigned_to=assignee,
            title="Recurring task",
            recurrence=WorkItem.Recurrence.WEEKLY,
        )
        for assignee in assignees
    ]
    accounts = User.objects.filter(pk__in=[assignee.pk for assignee in assignees])

    def complete():
        if bulk:
            workitems.bulk_update_workitem_status(items, lead_user, WorkItem.Status.DONE)
        else:
            workitems.update_workitem_status(items[0], WorkItem.Status.DONE, lead_user)
        return "completed"

    def enforce():
        _run(_request(rf, super_admin_user), accounts)
        return "enforced"

    sessions = {
        # Parked while it holds the chain lock of the facility.
        "completion": Session(
            "completion", complete, park_after=lambda sql, params: sql.startswith('INSERT INTO "core_auditlog"')
        ),
        # Parked while it holds the accounts.
        "action": Session("action", enforce, park_after=lambda sql, params: bool(_row_locks([sql]))),
    }
    second = "action" if first == "completion" else "completion"

    assert run_sessions(sessions[first], sessions[second]) == {"completion": "completed", "action": "enforced"}

    assert accounts.filter(mfa_required=True).count() == len(assignees)
    follow_ups = WorkItem.objects.filter(status=WorkItem.Status.OPEN)
    assert sorted(follow_ups.values_list("assigned_to_id", flat=True)) == sorted(user.pk for user in assignees)
    chain = verify_chain(facility)
    assert chain.ok, chain.breaks


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
class TestEnforceMfaBulkAgainstAnAccountDeletion:
    """Refs #3258: the bulk action and the admin deletion lock the same
    accounts in the same order.

    The fixture's account order contradicts its facility order. The action
    once locked by ``(facility_id, pk)`` and the deletion by ``pk``, so each
    side held the account the other one asked for next. Now both lock by
    ``pk``. Both sides run on their own PostgreSQL connection; a third one
    holds the first account until both are observed waiting (``pg_locks``),
    so the meeting does not depend on timing.
    """

    def test_both_end_without_a_deadlock_and_both_chains_stay_intact(self, rf, super_admin_user, gemischte_facilities):
        small, large, small_user, large_user = gemischte_facilities
        accounts = [large_user, small_user]
        # Precondition: the append-only trigger rejects the deletion of an
        # account that an audit row still names.
        assert not AuditLog.objects.filter(Q(user__in=accounts) | Q(actor__in=accounts)).exists()
        for facility in (small, large):
            assert verify_chain(facility).ok

        held = threading.Event()
        release = threading.Event()
        pids: dict[str, int] = {}
        outcome: dict[str, object] = {}

        def hold_the_first_account():
            try:
                with transaction.atomic():
                    list(
                        User.objects.filter(pk=large_user.pk)
                        .select_for_update(no_key=True)
                        .values_list("pk", flat=True)
                    )
                    held.set()
                    release.wait(timeout=_JOIN_TIMEOUT)
            finally:
                connections.close_all()

        def side(name, action):
            def run():
                try:
                    pids[name] = _session_pid()
                    action(_request(rf, super_admin_user), User.objects.filter(pk__in=[a.pk for a in accounts]))
                    outcome[name] = "done"
                except Exception as exc:  # noqa: BLE001 - the outcome is asserted below
                    outcome[name] = _describe(exc)
                finally:
                    connections.close_all()

            return threading.Thread(target=run, name=name)

        holder = threading.Thread(target=hold_the_first_account, name="holder")
        deletion = side(_DELETION, UserAdmin(User, anlaufstelle_admin_site).delete_queryset)
        action = side(_MFA, _run)
        holder.start()
        try:
            assert held.wait(timeout=_WAIT_DEADLINE)
            # The deletion comes first and queues for the held account; the
            # bulk action follows once the deletion waits.
            deletion.start()
            deletion_waits = _wait_until(lambda: _is_waiting_for_lock(pids.get(_DELETION, -1)))
            action.start()
            action_waits = _wait_until(lambda: _is_waiting_for_lock(pids.get(_MFA, -1)))
        finally:
            release.set()
            for thread in (holder, deletion, action):
                if thread.ident is not None:
                    thread.join(timeout=_JOIN_TIMEOUT)

        assert deletion_waits and action_waits
        assert not any(thread.is_alive() for thread in (holder, deletion, action)), f"hung: {outcome}"
        assert outcome == {_DELETION: "done", _MFA: "done"}, outcome
        # The deletion was first in line: both accounts are gone, each with
        # one entry in the chain of its facility; the action found nothing
        # left to change.
        assert not User.objects.filter(pk__in=[account.pk for account in accounts]).exists()
        for account in accounts:
            assert list(
                AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE, target_id=str(account.pk)).values_list(
                    "facility_id", "target_type"
                )
            ) == [(account.facility_id, "User")]
        assert not AuditLog.objects.filter(action=ACCESS_UPDATED).exists()
        for facility in (small, large):
            chain = verify_chain(facility)
            assert chain.ok, chain.breaks
