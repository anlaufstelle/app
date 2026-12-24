"""Handover notes while the shifts, the clock or a second person move on (Refs #3355).

A note freezes the start and the end of its shift and the deadline for changes.
All three have to come from one state of the shifts, and the deadline counts at
the moment of writing, not at the moment the request came in. A text that is
not saved goes back to the person who wrote it.

The races run on a second PostgreSQL connection: another person changes the
shifts after a given read, or holds a lock until the deadline has passed.
"""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from html.parser import HTMLParser
from unittest.mock import patch

import pytest
from django.contrib import messages as message_levels
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.urls import reverse

from core.models import AuditLog, ShiftHandoverNote, TimeFilter, User
from core.packages.loader import load_package
from core.packages.schema import Package, TimeFilterDef
from core.services.audit.chain import lock_chains, verify_chain
from core.services.case.handover_note import Shift, decrypt_note, note_revision, save_note
from core.services.dynamic_protection import lock_dynamic_protection
from tests._lock_cycle_helpers import Session, run_in_another_session, run_sessions
from tests.test_account_change_lock_cycles import CHANGED, _browser, _submission
from tests.test_admin_audit_completeness import form_data
from tests.test_admin_deletion_lock_cycles import _is_row_lock_on
from tests.test_facility_deletion_late_arrivals import (  # noqa: F401 - ``closed`` is a fixture
    _assert_deleted,
    _deletion,
    _writes_its_entry,
    closed,
)

DAY = date(2026, 6, 22)
OWN = "Own words & <remarks>"
OWN_HTML = "Own words &amp; &lt;remarks&gt;"
SECOND = timedelta(seconds=1)
TICK = timedelta(microseconds=1)


def _utc(*parts):
    return datetime(*parts, tzinfo=UTC)


class _Fields(HTMLParser):
    """The hidden fields of the form that offers to replace the stored note."""

    def __init__(self):
        super().__init__()
        self.forms = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.forms.append(({}, set()))
        elif self.forms and tag == "input" and attrs.get("type") == "hidden":
            self.forms[-1][0][attrs["name"]] = attrs.get("value", "")
        elif self.forms and tag == "button":
            self.forms[-1][1].add(attrs.get("data-testid"))


def _replacement_offered(html):
    parser = _Fields()
    parser.feed(html)
    return next((fields for fields, buttons in parser.forms if "handover-note-conflict-overwrite" in buttons), None)


def _forms_of(html, shift):
    parser = _Fields()
    parser.feed(html)
    key = (shift.shift_date.isoformat(), shift.time_filter_id)
    return [fields for fields, _buttons in parser.forms if (fields["shift_date"], fields["time_filter"]) == key]


def _part(html, testid):
    """The page from the part *testid* on, or nothing without that part."""
    return html.partition(f'data-testid="{testid}"')[2]


def _post(client, shift, text, **fields):
    data = {"shift_date": shift.shift_date.isoformat(), "time_filter": shift.time_filter_id, "note": text}
    return client.post(reverse("core:handover_note"), data | fields, headers={"HX-Request": "true"})


def _reads_the_shifts(sql, _params=None):
    return f'FROM "{TimeFilter._meta.db_table}"' in sql


def _writes_a_note(sql, _params=None):
    return sql.startswith(f'INSERT INTO "{ShiftHandoverNote._meta.db_table}"')


def _lock_row(row):
    return type(row).objects.select_for_update().get(pk=row.pk)


def _takes_the_exclusive_gate(sql, _params):
    return "pg_advisory_xact_lock(2525" in sql


def _takes_the_shared_gate(sql, _params):
    return "pg_advisory_xact_lock_shared(2525" in sql


def _at(clock):
    return patch("django.utils.timezone.now", side_effect=lambda: clock["now"])


def _window(facility, label, start, end, order=0):
    return TimeFilter.objects.create(
        facility=facility, label=label, start_time=time(*start), end_time=time(*end), sort_order=order
    )


@pytest.fixture
def shifts(facility):
    """Early, late and night shift of an ordinary day."""
    return {
        "Early": _window(facility, "Early", (8,), (16,), 1),
        "Late": _window(facility, "Late", (16,), (22,), 2),
        "Night": _window(facility, "Night", (22,), (8,), 3),
    }


@pytest.fixture
def colleague(facility):
    return User.objects.create_user(
        username="colleague", password="x" * 40, facility=facility, role=User.Role.LEAD, is_staff=True
    )


# ---- the shifts change while a note is created -----------------------------


@dataclass(frozen=True)
class Example:
    """Shifts of a facility, the shift that gets its note and the one that changes meanwhile."""

    windows: dict
    noted: tuple
    changed: tuple
    now: datetime
    # start, end and deadline of the note in either state of the shifts
    bounds: dict


EXAMPLES = {
    # The only shift moves by an hour; its next occurrence sets the deadline.
    "regular": Example(
        windows={"Day": (time(8), time(20))},
        noted=("Day", DAY),
        changed=("Day", time(9), time(21)),
        now=_utc(2026, 6, 22, 10),
        bounds={
            "before": (_utc(2026, 6, 22, 6), _utc(2026, 6, 22, 18), _utc(2026, 6, 23, 18)),
            "after": (_utc(2026, 6, 22, 7), _utc(2026, 6, 22, 19), _utc(2026, 6, 23, 19)),
        },
    ),
    # 20:00-02:45 hands over at 03:15 to the early shift, and at 03:45 if that one starts at 05:00.
    "spring": Example(
        windows={"Night": (time(20), time(2, 45)), "Early": (time(3, 15), time(9))},
        noted=("Night", date(2026, 3, 28)),
        changed=("Early", time(5), time(10)),
        now=_utc(2026, 3, 28, 22),
        bounds={
            "before": (_utc(2026, 3, 28, 19), _utc(2026, 3, 29, 1, 15), _utc(2026, 3, 29, 7)),
            "after": (_utc(2026, 3, 28, 19), _utc(2026, 3, 29, 1, 45), _utc(2026, 3, 29, 8)),
        },
    ),
    # 02:30-09:00 starts at the second 02:30 only while the night shift ends there.
    "autumn": Example(
        windows={"Night": (time(20), time(2, 30)), "Early": (time(2, 30), time(9))},
        noted=("Early", date(2026, 10, 25)),
        changed=("Night", time(20), time(2)),
        now=_utc(2026, 10, 25, 1, 45),
        bounds={
            "before": (_utc(2026, 10, 25, 1, 30), _utc(2026, 10, 25, 8), _utc(2026, 10, 26, 1, 30)),
            "after": (_utc(2026, 10, 25, 0, 30), _utc(2026, 10, 25, 8), _utc(2026, 10, 26, 1)),
        },
    ),
}


def _import(window, start, end, **_users):
    package = Package(time_filters=(TimeFilterDef(window.label, start, end),))

    def load():
        load_package(window.facility, package)
        return CHANGED

    return load


def _configure(window, start, end, *, admin_user, **_users):
    path = reverse("core:config_time_filter_update", args=[window.pk])
    data = {"label": window.label, "start_time": f"{start:%H:%M}", "end_time": f"{end:%H:%M}", "is_active": "on"}
    return _submission(_browser(admin_user), path, data | {"sort_order": window.sort_order})


def _administrate(window, start, end, *, super_admin_user, **_users):
    browser = _browser(super_admin_user)
    path = reverse("admin:core_timefilter_change", args=[window.pk])
    data = form_data(browser.get(path)) | {"start_time": f"{start:%H:%M}", "end_time": f"{end:%H:%M}"}
    return _submission(browser, path, data)


WAYS = {"package import": _import, "configuration page": _configure, "administration": _administrate}


class Creation:
    """One person writes the first note of a shift while the shifts change."""

    def __init__(self, client, facility, user, example, way, users):
        self.client, self.facility, self.example = client, facility, EXAMPLES[example]
        self.way, self.users = WAYS[way], users
        client.force_login(user)

    def start_again(self):
        """No note, and the shifts as they were before the change; return the job that changes them."""
        ShiftHandoverNote.objects.all().delete()
        for order, (label, (start, end)) in enumerate(self.example.windows.items()):
            TimeFilter.objects.update_or_create(
                facility=self.facility,
                label=label,
                defaults={"start_time": start, "end_time": end, "sort_order": order},
            )
        label, day = self.example.noted
        self.noted = Shift(day, TimeFilter.objects.get(facility=self.facility, label=label))
        label, start, end = self.example.changed
        return self.way(TimeFilter.objects.get(facility=self.facility, label=label), start, end, **self.users)

    def save(self):
        return _post(self.client, self.noted, OWN)

    def reads_before_the_note(self):
        reads = []

        def observe(execute, sql, params, many, context):
            if _writes_a_note(sql):
                reads.append("note")
            elif _reads_the_shifts(sql):
                reads.append("shifts")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(observe):
            assert self.save().status_code == 200
        return reads.index("note")

    def stored(self):
        """Which state of the shifts the bounds of the note belong to."""
        note = ShiftHandoverNote.objects.get(facility=self.facility)
        bounds = (note.window_start, note.window_end, note.editable_until)
        return next((state for state, expected in self.example.bounds.items() if bounds == expected), bounds)


@pytest.fixture
def creation(client, facility, staff_user, admin_user, super_admin_user):
    users = {"admin_user": admin_user, "super_admin_user": super_admin_user}
    return lambda example, way: Creation(client, facility, staff_user, example, way, users)


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
class TestCreationWhileTheShiftsChange:
    @pytest.mark.parametrize("way", WAYS)
    @pytest.mark.parametrize("example", EXAMPLES)
    def test_start_end_and_deadline_follow_one_state(self, creation, example, way):
        subject = creation(example, way)
        mixtures = {}
        with patch("django.utils.timezone.now", return_value=subject.example.now):
            change = subject.start_again()
            count = subject.reads_before_the_note()
            assert subject.stored() == "before"
            ShiftHandoverNote.objects.all().delete()
            assert change() == CHANGED
            assert subject.save().status_code == 200
            assert subject.stored() == "after"

            for number in range(1, count + 1):
                change = subject.start_again()
                seen = []

                def is_read(sql, _params, seen=seen, number=number):
                    seen.extend([sql] if _reads_the_shifts(sql) else [])
                    return len(seen) == number

                results = run_sessions(
                    Session("save", subject.save, park_after=is_read),
                    Session("change", change),
                )
                assert (results["save"].status_code, results["change"]) == (200, CHANGED)
                if subject.stored() not in ("before", "after"):
                    mixtures[f"change after read {number} of {count}"] = [f"{at:%d %H:%M}Z" for at in subject.stored()]

        assert not mixtures, "\n".join(f"{when}: {bounds}" for when, bounds in mixtures.items())

    def test_saving_a_note_and_the_times_of_its_shift_do_not_deadlock(self, creation):
        """The page holds the row of the shift, the note holds the audit chain and needs that row to commit."""
        subject = creation("regular", "configuration page")
        with patch("django.utils.timezone.now", return_value=subject.example.now):
            change = subject.start_again()

            results = run_sessions(
                Session("change", change, park_after=_is_row_lock_on(TimeFilter._meta.db_table)),
                Session("save", lambda: subject.save().status_code),
            )

        assert results == {"change": CHANGED, "save": 200}
        assert subject.stored() in ("before", "after")


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
class TestWaitingForTheConfiguration:
    NOW = _utc(2026, 6, 22, 10)

    def test_two_first_notes_end_in_a_comparison(self, client, facility, staff_user, colleague, shifts):
        """Both found no note and waited; the second one must not replace a text nobody has seen."""
        early = Shift(DAY, shifts["Early"])
        client.force_login(staff_user)

        def configure():
            with transaction.atomic():
                lock_dynamic_protection(facility.pk, exclusive=True)

        with _at({"now": self.NOW}):
            answer = run_sessions(
                Session("configuration", configure, park_after=_takes_the_exclusive_gate),
                Session("first", lambda: save_note(facility, early, colleague, "Stored") and "saved"),
                Session("second", lambda: _post(client, early, OWN), park_after=_takes_the_shared_gate),
            )["second"]

        assert [decrypt_note(note) for note in ShiftHandoverNote.objects.all()] == ["Stored"]
        written = AuditLog.objects.filter(target_type="ShiftHandoverNote").values_list("action", flat=True)
        assert list(written) == [AuditLog.Action.HANDOVER_NOTE_CREATED]
        html = answer.content.decode()
        assert "Stored" in html
        assert OWN_HTML in html

    @pytest.mark.parametrize("text", [OWN, ""], ids=["change", "deletion"])
    def test_a_stored_note_does_not_wait(self, facility, staff_user, colleague, shifts, text):
        """Its bounds are stored with it, so a long package import need not hold it up."""
        early = Shift(DAY, shifts["Early"])
        with _at({"now": self.NOW}):
            save_note(facility, early, colleague, "Stored")
            with transaction.atomic():
                lock_dynamic_protection(facility.pk, exclusive=True)
                saved = run_in_another_session(lambda: save_note(facility, early, staff_user, text) is not None)

        assert saved is bool(text)
        assert [decrypt_note(note) for note in ShiftHandoverNote.objects.all()] == [text][: len(text)]


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
class TestAnswerWhileTheShiftsChange:
    """The page after saving or discarding names the times and deadlines of both shifts."""

    EXAMPLE = EXAMPLES["regular"]

    def _answer(self, client, shift, *, change_after=0, **fields):
        """The blocks of the answer and the order of its reads and writes."""
        order = []

        def observe(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if _writes_a_note(sql):
                order.append("note")
            elif _reads_the_shifts(sql):
                order.append("shifts")
                if order.count("shifts") == change_after:
                    _label, start, end = self.EXAMPLE.changed
                    window = TimeFilter.objects.filter(pk=shift.time_filter.pk)
                    assert run_in_another_session(lambda: window.update(start_time=start, end_time=end)) == 1
            return result

        shown = {
            "display_date": (shift.shift_date - timedelta(days=1)).isoformat(),
            "display_time_filter": shift.time_filter_id,
        }
        with _at({"now": self.EXAMPLE.now}), connection.execute_wrapper(observe):
            answer = _post(client, shift, OWN, **shown, **fields)
        assert answer.status_code == 200
        blocks = answer.context["handover_notes"]["blocks"]
        return [(block.shift, block.range_label, block.editable, block.editable_until) for block in blocks], order

    def test_every_block_follows_one_state(self, client, facility, staff_user):
        client.force_login(staff_user)
        label, day = self.EXAMPLE.noted
        shift = Shift(day, _window(facility, label, (8,), (20,)))
        before, undisturbed = self._answer(client, shift, discard="1")
        assert [block[1] for block in before] == ["08:00 – 20:00"] * 2
        mixtures = {}

        for number in range(1, len(undisturbed) + 1):
            TimeFilter.objects.filter(pk=shift.time_filter.pk).update(start_time=time(8), end_time=time(20))
            raced, _ = self._answer(client, shift, change_after=number, discard="1")
            after, _ = self._answer(client, shift, discard="1")
            assert [block[1] for block in after] == ["09:00 – 21:00"] * 2
            if raced not in (before, after):
                mixtures[f"change after read {number}"] = [block[1:] for block in raced]

        assert not mixtures, "\n".join(f"{when}: {blocks}" for when, blocks in mixtures.items())

    @pytest.mark.parametrize("example", EXAMPLES)
    def test_the_shifts_are_read_once_under_the_gate_and_once_for_the_answer(self, creation, example):
        subject = creation(example, "package import")
        order = []

        def observe(execute, sql, params, many, context):
            if _takes_the_shared_gate(sql, params):
                order.append("gate")
            elif _writes_a_note(sql):
                order.append("note")
            elif _reads_the_shifts(sql):
                order.append("shifts")
            return execute(sql, params, many, context)

        with _at({"now": subject.example.now}):
            subject.start_again()
            with connection.execute_wrapper(observe):
                assert subject.save().status_code == 200

        assert order[order.index("gate") :] == ["gate", "shifts", "note", "shifts"]


# ---- the deadline passes while a request waits ------------------------------


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
class TestDeadlineAfterWaiting:
    DEADLINE = _utc(2026, 6, 22, 20)  # end of the late shift

    @pytest.mark.parametrize("text", [OWN, ""], ids=["change", "deletion"])
    def test_a_stored_note_is_closed_when_its_row_is_free_again(
        self, client, facility, staff_user, colleague, shifts, text
    ):
        early = Shift(DAY, shifts["Early"])
        clock = {"now": self.DEADLINE - SECOND}
        client.force_login(staff_user)

        def hold():
            with transaction.atomic():
                ShiftHandoverNote.objects.select_for_update().get(facility=facility)
                clock["now"] = self.DEADLINE + SECOND

        with _at(clock):
            save_note(facility, early, colleague, "Stored")
            answer = run_sessions(
                Session("holder", hold, park_after=_is_row_lock_on(ShiftHandoverNote._meta.db_table)),
                Session("writer", lambda: _post(client, early, text)),
            )["writer"]

        assert clock["now"] > self.DEADLINE
        assert answer.status_code == 200
        assert [decrypt_note(note) for note in ShiftHandoverNote.objects.all()] == ["Stored"]
        written = AuditLog.objects.filter(target_type="ShiftHandoverNote").values_list("action", flat=True)
        assert list(written) == [AuditLog.Action.HANDOVER_NOTE_CREATED]
        blocks = answer.context["handover_notes"]["blocks"]
        assert not [block.kind for block in blocks if block.shift == early and block.editable]

    def test_no_first_note_once_the_configuration_is_free_again(self, client, facility, staff_user, shifts):
        clock = {"now": self.DEADLINE - SECOND}
        client.force_login(staff_user)

        def configure():
            with transaction.atomic():
                lock_dynamic_protection(facility.pk, exclusive=True)
                clock["now"] = self.DEADLINE + SECOND

        with _at(clock):
            answer = run_sessions(
                Session("holder", configure, park_after=_takes_the_exclusive_gate),
                Session("writer", lambda: _post(client, Shift(DAY, shifts["Early"]), OWN)),
            )["writer"]

        assert clock["now"] > self.DEADLINE
        assert not ShiftHandoverNote.objects.exists()
        assert "Bearbeitung nur bis" in answer.content.decode()
        assert OWN_HTML in answer.content.decode()

    @pytest.mark.parametrize("first_note", ["stored", "given up"])
    def test_two_first_notes_at_the_deadline(self, client, facility, staff_user, colleague, shifts, first_note):
        """The second note waits for the first one, which is stored or given up once the deadline has passed."""
        early = Shift(DAY, shifts["Early"])
        clock = {"now": self.DEADLINE - SECOND}
        client.force_login(staff_user)

        def write():
            with transaction.atomic():
                save_note(facility, early, colleague, "Stored")
                clock["now"] = self.DEADLINE + SECOND
                transaction.set_rollback(first_note == "given up")

        with _at(clock):
            html = run_sessions(
                Session("first", write, park_after=_writes_a_note),
                Session("second", lambda: _post(client, early, OWN)),
            )["second"].content.decode()

        assert clock["now"] > self.DEADLINE
        stored = [decrypt_note(note) for note in ShiftHandoverNote.objects.all()]
        assert stored == (["Stored"] if first_note == "stored" else [])
        assert _replacement_offered(html) is None
        assert "Bearbeitung nur bis" in html
        assert OWN_HTML in html

    # What a save asks for once the note is written: the audit entry waits for its chain,
    # the foreign keys of note and entry wait for the rows they name.
    LAST_LOCKS = {
        "audit chain": (lambda facility, user: lock_chains([facility.pk]), "pg_advisory_xact_lock(hashtext("),
        "facility": (lambda facility, user: _lock_row(facility), 'FROM "core_facility"'),
        "account": (lambda facility, user: _lock_row(user), 'FROM "core_user"'),
    }

    @pytest.mark.parametrize("way", ["creation", "change", "replacement", "deletion"])
    @pytest.mark.parametrize("lock", LAST_LOCKS)
    def test_nothing_is_written_when_the_last_lock_is_free_after_the_deadline(
        self, client, facility, staff_user, colleague, shifts, lock, way
    ):
        early = Shift(DAY, shifts["Early"])
        clock = {"now": self.DEADLINE - SECOND}
        client.force_login(staff_user)
        take, statement = self.LAST_LOCKS[lock]

        def hold():
            with transaction.atomic():
                take(facility, staff_user)
                clock["now"] = self.DEADLINE + SECOND

        def state():
            return (
                list(ShiftHandoverNote.objects.values_list("pk", "note", "updated_by", "updated_at")),
                list(AuditLog.objects.order_by("timestamp").values_list("pk", "entry_hash")),
            )

        def answer(**fields):
            response = _post(client, early, "" if way == "deletion" else OWN, **fields)
            assert response.status_code == 200
            return re.sub(r'(name="csrfmiddlewaretoken" value=)"[^"]*"', r'\1""', response.content.decode())

        with _at(clock):
            stored = None if way == "creation" else save_note(facility, early, colleague, "Stored")
            fields = {"base_revision": note_revision(stored)} if way == "replacement" else {}
            before = state()
            html = run_sessions(
                Session("holder", hold, park_after=lambda sql, _params: statement in sql),
                Session("writer", lambda: answer(**fields)),
            )["writer"]

            assert clock["now"] > self.DEADLINE
            assert state() == before
            assert "Bearbeitung nur bis" in html
            assert _replacement_offered(html) is None
            assert (OWN_HTML in _part(html, "handover-note-rejected")) is (way != "deletion")
            # Exactly what someone reads who only starts after the deadline.
            assert html == answer(**fields)
            # The chain goes on after the entry that was given up.
            save_note(facility, Shift(DAY, shifts["Night"]), colleague, "Next")
        result = verify_chain(facility)
        assert result.ok, result
        assert AuditLog.objects.count() == len(before[1]) + 1


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
def test_a_first_note_that_won_and_was_deleted_at_once_ends_in_a_comparison(
    client, facility, staff_user, colleague, shifts
):
    """The second person was told of a note that is gone before it could be read."""
    early = Shift(DAY, shifts["Early"])
    client.force_login(staff_user)

    def win():
        with transaction.atomic():
            save_note(facility, early, colleague, "Stored")

    def delete_before_it_is_read(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if sql.startswith("ROLLBACK TO SAVEPOINT"):
            assert run_in_another_session(lambda: save_note(facility, early, colleague, "")) is None
        return result

    def lose():
        with connection.execute_wrapper(delete_before_it_is_read):
            return _post(client, early, OWN)

    with _at({"now": _utc(2026, 6, 22, 10)}):
        answer = run_sessions(Session("winner", win, park_after=_writes_a_note), Session("second", lose))["second"]
        assert not isinstance(answer, str), answer
        html = answer.content.decode()
        assert "wurde inzwischen gelöscht" in html
        assert OWN_HTML in html
        assert not ShiftHandoverNote.objects.exists()

        _post(client, early, OWN, base_revision=_replacement_offered(html)["base_revision"])

    assert decrypt_note(ShiftHandoverNote.objects.get()) == OWN


# ---- the stored note changed while two versions were compared ----------------


@pytest.mark.django_db
class TestReplacementAfterAConflict:
    IN_TIME = _utc(2026, 6, 22, 13, 50)
    TOO_LATE = _utc(2026, 6, 22, 20, 5)

    def _compare(self, client, facility, staff_user, colleague, shift, newer, now, **fields):
        """The colleague writes *newer* (nothing: deletes the note) before the comparison is sent."""
        clock = {"now": self.IN_TIME - timedelta(minutes=5)}
        client.force_login(staff_user)
        with _at(clock):
            seen = note_revision(save_note(facility, shift, colleague, "Stored"))
            save_note(facility, shift, colleague, newer)
            clock["now"] = now
            return _post(client, shift, OWN, base_revision=seen, **fields)

    @pytest.mark.parametrize("newer", ["Newer", ""], ids=["changed", "deleted"])
    def test_in_time_the_replacement_is_offered_for_the_shown_version(
        self, client, facility, staff_user, colleague, shifts, newer
    ):
        early = Shift(DAY, shifts["Early"])

        html = self._compare(client, facility, staff_user, colleague, early, newer, self.IN_TIME).content.decode()

        assert OWN_HTML in html
        assert [decrypt_note(note) for note in ShiftHandoverNote.objects.all()] == [newer][: len(newer)]
        with _at({"now": self.IN_TIME + SECOND}):
            saved = _post(client, early, OWN, base_revision=_replacement_offered(html)["base_revision"])
        assert decrypt_note(ShiftHandoverNote.objects.get()) == OWN
        assert "data-unsaved-note" not in saved.content.decode()

    def test_discarding_shows_the_stored_note_again(self, client, facility, staff_user, colleague, shifts):
        early = Shift(DAY, shifts["Early"])
        self._compare(client, facility, staff_user, colleague, early, "Newer", self.IN_TIME)

        with _at({"now": self.IN_TIME + SECOND}):
            html = _post(client, early, OWN, discard="1").content.decode()

        assert "Newer" in html
        assert OWN_HTML not in html
        assert "data-unsaved-note" not in html
        assert decrypt_note(ShiftHandoverNote.objects.get()) == "Newer"

    @pytest.mark.parametrize("newer", ["Newer", ""], ids=["changed", "deleted"])
    def test_after_the_deadline_no_replacement_is_offered(self, client, facility, staff_user, colleague, shifts, newer):
        early = Shift(DAY, shifts["Early"])

        html = self._compare(client, facility, staff_user, colleague, early, newer, self.TOO_LATE).content.decode()

        assert _replacement_offered(html) is None
        assert OWN_HTML in html
        assert "Bearbeitung nur bis" in html

    def test_a_shift_that_ended_meanwhile_is_still_compared(self, client, facility, staff_user, colleague, shifts):
        """Opened before 16:00 next to the night shift, sent after it: the late shift runs by now."""
        early, night = Shift(DAY, shifts["Early"]), Shift(DAY - timedelta(days=1), shifts["Night"])
        shown = {"display_date": night.shift_date.isoformat(), "display_time_filter": night.time_filter_id}

        html = self._compare(
            client, facility, staff_user, colleague, early, "Newer", _utc(2026, 6, 22, 14, 5), **shown
        ).content.decode()

        assert "Newer" in html
        assert OWN_HTML in html
        assert _replacement_offered(html)["time_filter"] == early.time_filter_id

    @pytest.mark.parametrize("shown", ["current shift", "previous shift", "neither"])
    def test_the_comparison_names_its_shift_and_stands_alone(
        self, client, facility, staff_user, colleague, shifts, shown
    ):
        """The shift runs, has just ended, or belongs to neither of the two blocks on the page."""
        early = Shift(DAY, shifts["Early"])
        moment = self.IN_TIME if shown == "current shift" else _utc(2026, 6, 22, 14, 5)
        displayed = shifts["Late" if shown == "neither" else "Early"]
        fields = {"display_date": DAY.isoformat(), "display_time_filter": str(displayed.pk)}

        html = self._compare(client, facility, staff_user, colleague, early, "Newer", moment, **fields).content.decode()

        assert "Early · 22. Juni 2026" in _part(html, "handover-note-comparison")
        # The live refresh leaves the page alone while this mark is there (zeitstrom-live-watch.js).
        assert _part(html, "handover-note-comparison").startswith(" data-unsaved-note>")
        assert html.count("Newer") == 1
        assert html.count(OWN_HTML) == 1
        assert len(_forms_of(html, early)) == 1

    def test_blocks_and_comparison_carry_the_shift_they_belong_to(
        self, client, facility, staff_user, colleague, shifts
    ):
        """handover-note-drafts.js finds the place of a started text by it after the other note was saved."""
        early, night = Shift(DAY, shifts["Early"]), Shift(DAY - timedelta(days=1), shifts["Night"])
        fields = {"display_date": night.shift_date.isoformat(), "display_time_filter": night.time_filter_id}

        compared = self._compare(
            client, facility, staff_user, colleague, early, "Newer", self.IN_TIME, **fields
        ).content.decode()
        with _at({"now": self.IN_TIME + SECOND}):
            discarded = _post(client, early, OWN, discard="1", **fields).content.decode()

        def marks(html):
            found = re.findall(r'data-note-shift="([^"]*)" data-testid="handover-note-([a-z]+)"', html)
            return [(kind, shift) for shift, kind in found]

        early_mark, night_mark = (f"{shift.shift_date}/{shift.time_filter_id}" for shift in (early, night))
        assert marks(compared) == [("previous", night_mark), ("comparison", early_mark)]
        assert marks(discarded) == [("previous", night_mark), ("current", early_mark)]


# ---- a note that is not accepted ---------------------------------------------


def _after_the_deadline(facility, shifts, colleague, clock):
    save_note(facility, Shift(DAY, shifts["Early"]), colleague, "Stored")
    clock["now"] = _utc(2026, 6, 22, 20, 5)
    return Shift(DAY, shifts["Early"])


def _never_written(facility, shifts, colleague, clock):
    clock["now"] = _utc(2026, 6, 22, 20, 5)
    return Shift(DAY, shifts["Early"])


def _starts_later_now(facility, shifts, colleague, clock):
    TimeFilter.objects.filter(pk=shifts["Early"].pk).update(start_time=time(14))
    return Shift(DAY, shifts["Early"])


def _day_got_shifts(facility, shifts, colleague, clock):
    """The page was opened while the facility had no shifts."""
    return Shift(DAY, None)


def _shift_is_gone(facility, shifts, colleague, clock):
    shift = Shift(DAY, TimeFilter(pk=shifts["Early"].pk))
    shifts["Early"].delete()
    return shift


@pytest.mark.django_db
class TestRejectedNote:
    REASONS = {
        "stored note after its deadline": _after_the_deadline,
        "first note after the deadline": _never_written,
        "shift starts later by now": _starts_later_now,
        "day note, shifts exist by now": _day_got_shifts,
        "shift was deleted": _shift_is_gone,
    }

    def _reject(self, client, facility, staff_user, colleague, shifts, reason):
        clock = {"now": _utc(2026, 6, 22, 7)}
        client.force_login(staff_user)
        with _at(clock):
            shift = self.REASONS[reason](facility, shifts, colleague, clock)
            before = list(ShiftHandoverNote.objects.values_list("pk", "updated_at"))
            answer = _post(client, shift, OWN)
        assert list(ShiftHandoverNote.objects.values_list("pk", "updated_at")) == before
        assert 'role="alert"' in answer.content.decode()
        return answer.content.decode()

    @pytest.mark.parametrize("reason", REASONS)
    def test_the_text_comes_back_with_the_reason(self, client, facility, staff_user, colleague, shifts, reason):
        assert OWN_HTML in self._reject(client, facility, staff_user, colleague, shifts, reason)

    @pytest.mark.parametrize(
        ("reason", "name"),
        [
            ("stored note after its deadline", "Early · 22. Juni 2026"),
            ("shift starts later by now", "Early · 22. Juni 2026"),
            ("day note, shifts exist by now", "Ganzer Tag · 22. Juni 2026"),
            # Nobody can name a shift that is gone.
            ("shift was deleted", None),
        ],
    )
    def test_the_text_names_its_shift(self, client, facility, staff_user, colleague, shifts, reason, name):
        rejected = _part(
            self._reject(client, facility, staff_user, colleague, shifts, reason), "handover-note-rejected"
        ).partition("</textarea>")[0]

        assert OWN_HTML in rejected
        assert ("22. Juni 2026" in rejected) is bool(name)
        assert name is None or name in rejected

    def test_a_shift_that_starts_later_is_not_called_completed(self, client, facility, staff_user, colleague, shifts):
        html = self._reject(client, facility, staff_user, colleague, shifts, "shift starts later by now")

        reason = html.split('role="alert"', 1)[1].split("</ul>", 1)[0]
        assert "erst ab 22.06.2026 14:00 möglich" in reason
        assert "hat noch nicht begonnen" in reason
        assert "abgeschlossen" not in reason

    @pytest.mark.parametrize(
        ("moment", "saved", "reason"),
        [
            (_utc(2026, 6, 22, 6) - TICK, False, "hat noch nicht begonnen"),
            (_utc(2026, 6, 22, 6), True, None),
            (_utc(2026, 6, 22, 20) - TICK, True, None),
            (_utc(2026, 6, 22, 20), False, "ist abgeschlossen"),
        ],
        ids=["before the start", "at the start", "before the deadline", "at the deadline"],
    )
    def test_the_reason_names_the_right_side(self, facility, staff_user, shifts, moment, saved, reason):
        early = Shift(DAY, shifts["Early"])
        if saved:
            assert save_note(facility, early, staff_user, OWN, now=moment) is not None
            return

        with pytest.raises(ValidationError, match=reason):
            save_note(facility, early, staff_user, OWN, now=moment)

        assert not ShiftHandoverNote.objects.exists()


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("headers", [{"HX-Request": "true"}, {}], ids=["in the page", "without JavaScript"])
def test_the_text_comes_back_when_the_facility_was_deleted_meanwhile(client, super_admin_user, closed, headers):  # noqa: F811
    window = _window(closed, "Day", (8,), (20,))
    author = User.objects.create_user(username="writing", role=User.Role.STAFF)
    client.force_login(author)
    # Signed in before: an entry of the facility in the audit log would refuse the deletion.
    User.objects.filter(pk=author.pk).update(facility=closed)
    data = {"shift_date": DAY.isoformat(), "time_filter": str(window.pk), "note": OWN}

    with _at({"now": _utc(2026, 6, 22, 10)}):
        results = run_sessions(
            Session("deletion", _deletion(super_admin_user, closed, "facility"), park_after=_writes_its_entry),
            Session("note", lambda: client.post(reverse("core:handover_note"), data, headers=headers)),
        )

    assert [level for level, _text in results["deletion"][1]] == [message_levels.SUCCESS]
    _assert_deleted(closed)
    assert not isinstance(results["note"], str), results["note"]
    assert results["note"].status_code == 200
    html = results["note"].content.decode()
    assert "Die Einrichtung ist nicht mehr vorhanden." in html
    assert OWN_HTML in html
    assert "<form" not in html
