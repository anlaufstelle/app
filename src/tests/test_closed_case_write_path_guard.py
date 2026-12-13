"""Every service write path of the case file reaches the closed-case check (Refs #3202).

A closed case is read-only: the state contract (``_locked_case``) refuses it
for every write to the case file, and only the status change of the case
itself and ``create_event`` may let it pass (``allow_closed``). This guard
finds both kinds of drift statically and fails closed:

* a new call that lets a closed case pass, outside the two known callers;
* a new public function in ``services/case/`` that writes without reaching a
  closed-case check, unless it stands in ``_ALLOWED`` with its reason.

It reads the code like ``test_legal_hold_write_path_guard.py``: calls are
resolved by bare name across ``src/core``; methods and ``self.``-dispatch are
not followed. ``lock_case_for_status_change`` is not followed either, because
it is the exception that lets a closed case pass. The guard is a tripwire for
the common shape of a new write path, not a proof.
"""

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture

_CORE = Path("src/core")
_SCOPE = ("services/case/",)
_CLOSED_CHECKS = frozenset({"_locked_case", "assert_case_open"})
# The exception itself: following it would count the status change as a check.
_PASSES_CLOSED = frozenset({"lock_case_for_status_change"})
_LETS_CLOSED_PASS = {
    "services/case/state_contract.py::lock_case_for_status_change",
    "services/events/crud.py::create_event",
}
_ALWAYS_WRITES = frozenset({"save", "delete", "bulk_update", "bulk_create", "update_or_create", "get_or_create"})
_QUERYSET_WRITES = frozenset({"update", "create"})

_LIFECYCLE = "Record lifecycle; it stays possible on a closed case (trash, restore, redaction)."
_TASKS = "A task belongs to the person, not to the case file; it stays possible on a closed case."
_ALLOWED = {
    "services/case/cases.py::close_case": "The status change itself.",
    "services/case/cases.py::reopen_case": "The status change itself; reopening is the way back.",
    "services/case/cases.py::create_case": "A new case is open.",
    "services/case/deletion.py::create_or_get_case_deletion_request": _LIFECYCLE,
    "services/case/deletion.py::approve_case_deletion": _LIFECYCLE,
    "services/case/deletion.py::reject_case_deletion": _LIFECYCLE,
    "services/case/deletion.py::soft_delete_case": _LIFECYCLE,
    "services/case/deletion.py::restore_case": _LIFECYCLE,
    "services/case/deletion.py::anonymize_case": _LIFECYCLE,
    "services/case/deletion.py::anonymize_case_now": _LIFECYCLE,
    "services/case/deletion.py::redact_case_content": _LIFECYCLE,
    "services/case/deletion.py::redact_case_goals": _LIFECYCLE,
    "services/case/deletion.py::anonymize_eligible_soft_deleted_cases": _LIFECYCLE,
    "services/case/handover_note.py::save_note": "The shift handover note is no case file.",
    "services/case/workitems.py::bulk_assign_workitems": _TASKS,
    "services/case/workitems.py::bulk_update_workitem_priority": _TASKS,
    "services/case/workitems.py::bulk_update_workitem_status": _TASKS,
    "services/case/workitems.py::create_workitem": _TASKS,
    "services/case/workitems.py::duplicate_recurring_workitem": _TASKS,
    "services/case/workitems.py::update_workitem": _TASKS,
    "services/case/workitems.py::update_workitem_status": _TASKS,
}


def _call_name(call):
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _is_write(call):
    func = call.func
    if not isinstance(func, ast.Attribute):
        return False
    if func.attr in _ALWAYS_WRITES:
        return True
    if func.attr in _QUERYSET_WRITES:
        receiver = ast.unparse(func.value)
        return "objects" in receiver or "filter(" in receiver or "exclude(" in receiver
    return False


def _top_level_functions(sources):
    for path, source in sources.items():
        for node in ast.parse(source).body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                yield path, node


def _write_paths(sources):
    """Map ``path::function`` of each writing unit in scope to whether it reaches a closed-case check."""
    calls, writes, units = {}, {}, []
    for path, node in _top_level_functions(sources):
        found = [child for child in ast.walk(node) if isinstance(child, ast.Call)]
        calls.setdefault(node.name, set()).update(name for name in map(_call_name, found) if name)
        writes[node.name] = writes.get(node.name, False) or any(map(_is_write, found))
        if path.startswith(_SCOPE) and not node.name.startswith("_"):
            units.append((path, node.name))

    def reaches(name, target, seen):
        if target(name):
            return True
        for callee in calls.get(name, ()):
            if callee not in seen and callee not in _PASSES_CLOSED:
                seen.add(callee)
                if reaches(callee, target, seen):
                    return True
        return False

    return {
        f"{path}::{name}": reaches(name, _CLOSED_CHECKS.__contains__, set())
        for path, name in units
        if reaches(name, lambda callee: writes.get(callee, False), set())
    }


def _closed_case_passes(sources):
    """``path::function`` of every call to ``_locked_case`` that does not refuse a closed case."""
    found = set()
    for path, node in _top_level_functions(sources):
        for call in (child for child in ast.walk(node) if isinstance(child, ast.Call)):
            if _call_name(call) != "_locked_case":
                continue
            for keyword in call.keywords:
                if keyword.arg is None or (
                    keyword.arg == "allow_closed"
                    and not (isinstance(keyword.value, ast.Constant) and keyword.value.value is False)
                ):
                    found.add(f"{path}::{node.name}")
    return found


def _core_sources():
    return {
        str(path.relative_to(_CORE)): path.read_text(encoding="utf-8")
        for path in sorted(_CORE.rglob("*.py"))
        if "migrations" not in path.parts
    }


def test_only_the_status_change_and_create_event_let_a_closed_case_pass():
    assert _closed_case_passes(_core_sources()) == _LETS_CLOSED_PASS


def test_every_case_file_write_path_reaches_the_closed_case_check():
    paths = _write_paths(_core_sources())
    unchecked = sorted(key for key, checked in paths.items() if not checked and key not in _ALLOWED)
    assert not unchecked, (
        "Service functions write to the case file without reaching the closed-case check "
        "(lock through the state contract, or allow the function with a reason):\n" + "\n".join(unchecked)
    )


def test_allowed_entries_are_still_unchecked_write_paths():
    paths = _write_paths(_core_sources())
    stale = sorted(key for key in _ALLOWED if paths.get(key) is not False)
    assert not stale, "Remove these entries from _ALLOWED; they no longer write or now reach a check:\n" + "\n".join(
        stale
    )


def test_the_guard_tells_checked_from_unchecked_writes():
    """Positive control: the status-change lock does not count as a check, the write lock does."""
    sources = {
        "services/case/state_contract.py": (
            "def _locked_case(pk, *, allow_closed=False):\n"
            "    return pk\n"
            "def lock_case_for_status_change(case):\n"
            "    return _locked_case(case.pk, allow_closed=True)\n"
            "def lock_case_for_write(case):\n"
            "    return _locked_case(case.pk)\n"
            "def lock_strict(case):\n"
            "    return _locked_case(case.pk, allow_closed=False)\n"
            "def lock_forwarded(case, **options):\n"
            "    return _locked_case(case.pk, **options)\n"
        ),
        "services/case/example.py": (
            "def checked(case):\n"
            "    lock_case_for_write(case).save()\n"
            "def status_only(case):\n"
            "    lock_case_for_status_change(case).save()\n"
            "def linked(case, event):\n"
            "    assert_case_open(case)\n"
            "    event.save()\n"
            "def unchecked(case):\n"
            "    case.save()\n"
            "def reads_only(case):\n"
            "    return lock_case_for_write(case)\n"
        ),
        "services/reports/example.py": "def outside_scope(case):\n    case.save()\n",
    }
    assert _write_paths(sources) == {
        "services/case/example.py::checked": True,
        "services/case/example.py::status_only": False,
        "services/case/example.py::linked": True,
        "services/case/example.py::unchecked": False,
    }
    assert _closed_case_passes(sources) == {
        "services/case/state_contract.py::lock_case_for_status_change",
        "services/case/state_contract.py::lock_forwarded",
    }
