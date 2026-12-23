"""Nothing writes while ``rls_bypass_for_read`` shows every facility (Refs #3330).

The context manager raises ``app.is_super_admin`` for its transaction only. An
audit entry written inside may end with ``restored_session_vars``, which puts
the raised value back for the whole connection: it outlives the transaction,
and the rest of the request reads every facility.

The guard follows the calls in such a block through the functions of ``core``
by name and reports the first write it meets. A call that the source does not
tell is reported as well, and so is any use of the context manager other than
``with``. It does not follow the methods of an object, whose names mostly are
those of Django (``get``, ``filter``); it knows the ones that write.
"""

import ast
import builtins
from collections import defaultdict
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture

CORE = Path(__file__).resolve().parents[1] / "core"
BYPASS = "rls_bypass_for_read"
# One of the methods stores every audit entry. The signals and the functions of
# ``django.contrib.auth`` reach a receiver that writes one.
WRITES = {
    *("save", "create", "bulk_create", "get_or_create", "update_or_create", "bulk_update", "delete"),
    *("send", "send_robust", "authenticate", "login", "logout"),
}
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _name_of(node):
    """The last part of a dotted name; empty for any other expression."""
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""


def _writes(call):
    name = _name_of(call.func)
    # ``update`` of a queryset takes the columns by name, the one of a dictionary or a set takes a value.
    return name in WRITES or (name == "update" and not call.args and bool(call.keywords))


def _functions_behind(name, function):
    """The functions a local name stands for: ``for detect in detectors`` with ``detectors = (first, second)``."""
    values = defaultdict(list)
    for node in ast.walk(function):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                values[_name_of(target)].append(node.value)
        elif isinstance(node, (ast.For, ast.comprehension)):
            values[_name_of(node.target)].append(node.iter)

    found, open_names, seen = set(), [name], set()
    while open_names:
        current = open_names.pop()
        if current in values and current not in seen:
            seen.add(current)
            for value in values[current]:
                items = value.elts if isinstance(value, (ast.Tuple, ast.List)) else [value]
                open_names += [_name_of(item) or "?" for item in items]
        elif current not in seen:
            found.add(current)
    return found


class _Source:
    """The functions of some modules, and every other name that a call may use."""

    def __init__(self, sources):
        self.trees = {origin: ast.parse(text) for origin, text in sources.items()}
        self.functions = defaultdict(list)
        self.other_names = set(dir(builtins))
        for tree in self.trees.values():
            methods = {part for node in ast.walk(tree) if isinstance(node, ast.ClassDef) for part in node.body}
            for node in ast.walk(tree):
                if isinstance(node, FUNCTIONS) and node not in methods:
                    self.functions[node.name].append(node)
                elif isinstance(node, ast.ClassDef):
                    self.other_names.add(node.name)
                elif isinstance(node, (ast.Import, ast.ImportFrom)):
                    self.other_names.update(alias.asname or alias.name for alias in node.names)
        for tree in self.trees.values():
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        if alias.asname and alias.asname != alias.name and alias.name in self.functions:
                            self.functions[alias.asname] += self.functions[alias.name]

    def _called_names(self, call, function):
        name = _name_of(call.func)
        if isinstance(call.func, ast.Attribute):
            # ``module.function()``. The name of a method would lead anywhere.
            return {name} if _name_of(call.func.value) in self.other_names else set()
        return _functions_behind(name, function) if name else {"?"}

    def way_to_a_write(self, nodes, function, seen):
        """The names from *nodes*, a part of *function*, to the first write, or ``None``."""
        for call in [node for part in nodes for node in ast.walk(part) if isinstance(node, ast.Call)]:
            if _writes(call):
                return [_name_of(call.func)]
            for name in sorted(self._called_names(call, function)):
                if not isinstance(call.func, ast.Attribute) and not (
                    name in self.functions or name in self.other_names
                ):
                    return [f"{name} (unknown)"]
                for called in self.functions.get(name, ()):
                    if called not in seen:
                        seen.add(called)
                        if (way := self.way_to_a_write(called.body, called, seen)) is not None:
                            return [name, *way]
        return None

    def findings(self):
        """The blocks that write or may write, and the number of blocks."""
        found, checked = [], set()
        for origin, tree in self.trees.items():
            # The innermost function first: its local names count.
            functions = [node for node in ast.walk(tree) if isinstance(node, FUNCTIONS)]
            for function in reversed(functions):
                for block in ast.walk(function):
                    opened = [item.context_expr for item in block.items] if isinstance(block, ast.With) else []
                    for position, expr in enumerate(opened):
                        if not isinstance(expr, ast.Call) or _name_of(expr.func) != BYPASS or expr.func in checked:
                            continue
                        checked.add(expr.func)
                        inside = [*opened[position + 1 :], *block.body]
                        if (way := self.way_to_a_write(inside, function, set())) is not None:
                            found.append(f"{origin}:{block.lineno} {' -> '.join(way)}")
            for node in ast.walk(tree):
                if isinstance(node, (ast.Name, ast.Attribute)) and _name_of(node) == BYPASS and node not in checked:
                    found.append(f"{origin}:{node.lineno} not opened by a with statement")
        return found, len(checked)


def test_no_block_with_the_read_bypass_writes():
    files = [path for path in CORE.rglob("*.py") if "migrations" not in path.parts]
    found, checked = _Source(
        {str(path.relative_to(CORE)): path.read_text(encoding="utf-8") for path in files}
    ).findings()

    assert found == [], (
        "rls_bypass_for_read is for reading only: write the entry after the block, or read and write in the "
        "database context of the entry. " + "; ".join(found)
    )
    # Nobody opens it without this guard noticing; a renamed function would leave nothing to check.
    assert checked > 0


_OPENED = "with rls_bypass_for_read():\n        "
_ENTRY = """
def audit_event(action, **values):
    return AuditLog.objects.create(action=action, **values)

def _note(user):
    audit_event("LOGIN_FAILED", user=user)

def count_rows(user):
    return AuditLog.objects.filter(user=user).count()
"""


@pytest.mark.parametrize(
    ("body", "way"),
    [
        (f"{_OPENED}AuditLog.objects.create(action='EXPORT')", "create"),
        (f"{_OPENED}AuditLog(action='EXPORT').save()", "save"),
        (f"{_OPENED}User.objects.filter(pk=1).update(is_active=False)", "update"),
        (f"{_OPENED}audit_event('EXPORT')", "audit_event -> create"),
        (f"{_OPENED}helpers.audit_event('EXPORT')", "audit_event -> create"),
        (f"{_OPENED}return [_note(user) for user in users]", "_note -> audit_event -> create"),
        (f"{_OPENED}user_login_failed.send(sender=None)", "send"),
        (
            "with transaction.atomic(), rls_bypass_for_read(), entry(audit_event('EXPORT')):\n        pass",
            "audit_event",
        ),
        (
            f"steps = (count_rows, _note)\n    for step in steps:\n        {_OPENED}    step(users)",
            "_note -> audit_event",
        ),
        (f"{_OPENED}job()", "job (unknown)"),
        (f"{_OPENED}steps[0]()", "? (unknown)"),
        ("bypass = rls_bypass_for_read()\n    bypass.__enter__()", "not opened by a with statement"),
    ],
)
def test_the_guard_reports(body, way):
    source = f"from somewhere import helpers, transaction, entry\n{_ENTRY}\ndef read(users, job):\n    {body}\n"

    found, _checked = _Source({"example.py": source}).findings()

    assert len(found) == 1, found
    assert f" {way}" in found[0]


@pytest.mark.parametrize(
    "body",
    [
        f"{_OPENED}found = count_rows(users)\n    audit_event('EXPORT', rows=found)",
        f"found = {{}}\n    {_OPENED}found.update(dict(users))",
        f"steps = (count_rows, len)\n    for step in steps:\n        {_OPENED}    step(users)",
    ],
    ids=["entry after the block", "a dictionary", "functions that read"],
)
def test_the_guard_lets_reading_pass(body):
    source = f"{_ENTRY}\ndef read(users):\n    {body}\n"

    assert _Source({"example.py": source}).findings() == ([], 1)
