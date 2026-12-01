"""Every service write path for held records reaches a legal hold check (Refs #3123).

The hold is enforced in the services, under the row lock; the views only
explain it. A new public service function that writes person, case, event,
episode, goal, task or attachment rows without reaching one of the hold checks
would reopen the gap the ticket closed. This guard finds such functions
statically and fails closed: a function either reaches a check or stands in
``_ALLOWED`` with the reason why the hold does not apply.

How it reads the code (and its limits):

* Units are the public top-level functions of the service packages in
  ``_SCOPE``. A unit counts as writing when its body, or a top-level function
  it calls (transitively, anywhere in ``src/core``), calls ``save``,
  ``delete``, ``bulk_update``, ``bulk_create``, ``update_or_create``,
  ``get_or_create``, or ``update``/``create`` on a queryset or manager.
* A unit counts as checked when it reaches one of ``_HOLD_CHECKS`` through the
  same call graph. Calls are resolved by bare name, so methods and
  ``self.``-dispatch are not followed; a write that only happens behind a
  method call is not seen.

The guard is a tripwire for the common shape of a new write path, not a proof.
"""

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture

_CORE = Path("src/core")
_SCOPE = (
    "services/attachments/",
    "services/case/",
    "services/client/",
    "services/events/",
    "services/file_vault/cleanup.py",
    "services/file_vault/storage.py",
)
_HOLD_CHECKS = frozenset(
    {
        "assert_attachment_owner_unheld",
        "assert_linked_clients_unheld",
        "assert_record_unheld",
        "case_has_active_hold",
        "client_has_active_hold",
        "event_has_active_hold",
        "exclude_cases_with_active_holds",
        "exclude_clients_with_active_holds",
        "has_active_hold",
        "owner_has_active_hold",
        "_locked_case",
    }
)
_ALWAYS_WRITES = frozenset({"save", "delete", "bulk_update", "bulk_create", "update_or_create", "get_or_create"})
_QUERYSET_WRITES = frozenset({"update", "create"})

_REQUEST_ONLY = "Writes only the request row; the approval that changes the record checks the hold."
_STAGING = "Stages an upload before the owner write; the owner write checks the hold."
_ALLOWED = {
    "services/attachments/crud.py::stage_uploads": _STAGING,
    "services/attachments/crud.py::stage_attachment_uploads": _STAGING,
    "services/file_vault/storage.py::prepare_encrypted_upload": _STAGING,
    "services/case/deletion.py::create_or_get_case_deletion_request": _REQUEST_ONLY,
    "services/case/deletion.py::reject_case_deletion": _REQUEST_ONLY,
    "services/client/main.py::create_or_get_client_deletion_request": _REQUEST_ONLY,
    "services/client/main.py::reject_client_deletion": _REQUEST_ONLY,
    "services/client/merge.py::reject_client_merge": _REQUEST_ONLY,
    "services/client/rectification.py::request_rectification": _REQUEST_ONLY,
    "services/client/rectification.py::reject_rectification": _REQUEST_ONLY,
    "services/events/deletion.py::create_or_get_event_deletion_request": _REQUEST_ONLY,
    "services/events/deletion.py::reject_deletion": _REQUEST_ONLY,
    "services/case/deletion.py::redact_case_content": (
        "Called only by anonymize_case after its hold check (case deletion and the case trash expiry)."
    ),
    "services/case/deletion.py::redact_case_goals": (
        "Called only by anonymize_case after its hold check (case deletion and the case trash expiry)."
    ),
    "services/case/handover_note.py::save_note": "The shift handover note is no held record.",
    "services/client/main.py::create_client": "A new person has no hold yet.",
    "services/client/main.py::update_client_stage": "Writes only the audit row of a stage change already checked.",
    "services/client/main.py::track_client_visit": "Writes the user's recent-visit list, not the record.",
    "services/client/restriction.py::restrict_processing": (
        "The Art. 18 restriction protects the record and stays possible during a hold."
    ),
    "services/client/restriction.py::lift_processing_restriction": (
        "The Art. 18 restriction protects the record and stays possible during a hold."
    ),
    "services/events/fields.py::rebuild_event_search_text": (
        "Rebuilds the derived search index; the content of the record stays unchanged."
    ),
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


def _write_paths(sources):
    """Map ``path::function`` of each writing unit to whether it reaches a hold check."""
    calls, writes, units = {}, {}, []
    for path, source in sources.items():
        for node in ast.parse(source).body:
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            found = [child for child in ast.walk(node) if isinstance(child, ast.Call)]
            calls.setdefault(node.name, set()).update(name for name in map(_call_name, found) if name)
            writes[node.name] = writes.get(node.name, False) or any(map(_is_write, found))
            if path.startswith(_SCOPE) and not node.name.startswith("_"):
                units.append((path, node.name))

    def reaches(name, target, seen):
        if target(name):
            return True
        for callee in calls.get(name, ()):
            if callee not in seen:
                seen.add(callee)
                if reaches(callee, target, seen):
                    return True
        return False

    return {
        f"{path}::{name}": reaches(name, _HOLD_CHECKS.__contains__, set())
        for path, name in units
        if reaches(name, lambda callee: writes.get(callee, False), set())
    }


def _core_sources():
    return {
        str(path.relative_to(_CORE)): path.read_text(encoding="utf-8")
        for path in sorted(_CORE.rglob("*.py"))
        if "migrations" not in path.parts
    }


def test_every_service_write_path_reaches_a_hold_check():
    paths = _write_paths(_core_sources())
    unchecked = sorted(key for key, checked in paths.items() if not checked and key not in _ALLOWED)
    assert not unchecked, (
        "Service functions write held records without reaching a legal hold check "
        "(add the check, or allow the function with a reason):\n" + "\n".join(unchecked)
    )


def test_allowed_entries_are_still_unchecked_write_paths():
    paths = _write_paths(_core_sources())
    stale = sorted(key for key in _ALLOWED if paths.get(key) is not False)
    assert not stale, "Remove these entries from _ALLOWED; they no longer write or now reach a check:\n" + "\n".join(
        stale
    )


def test_the_guard_tells_checked_from_unchecked_writes():
    """Positive control: direct and delegated writes, with and without a check."""
    sources = {
        "services/case/example.py": (
            "def _write(case):\n"
            "    Case.objects.filter(pk=case.pk).update(title='x')\n"
            "def checked(case):\n"
            "    assert_record_unheld(case)\n"
            "    case.save()\n"
            "def delegated_checked(case):\n"
            "    _guard(case)\n"
            "    _write(case)\n"
            "def _guard(case):\n"
            "    assert_record_unheld(case)\n"
            "def unchecked(case):\n"
            "    case.save()\n"
            "def delegated_unchecked(case):\n"
            "    _write(case)\n"
            "def reads_only(case):\n"
            "    return {}.update(case=case)\n"
        ),
        "services/reports/example.py": "def outside_scope(case):\n    case.save()\n",
    }
    assert _write_paths(sources) == {
        "services/case/example.py::checked": True,
        "services/case/example.py::delegated_checked": True,
        "services/case/example.py::unchecked": False,
        "services/case/example.py::delegated_unchecked": False,
    }
