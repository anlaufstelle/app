"""Architecture guard: tests never write Django's database settings without undo.

``django.conf.settings.DATABASES`` is the very dict that
``django.db.connections`` reads (``connections.settings`` and
``connections.databases`` return it). Every connection opened later, for
example in a new thread, is built from it. pytest-django's ``settings``
fixture only undoes attribute assignments (``settings.X = ...``); an item
assignment such as ``settings.DATABASES["default"] = ...`` changes the real
dict for the rest of the process. The main thread keeps its old
``settings_dict`` and stays on the test database, while every new thread
connects to the database named in the replaced entry (#3121).

The same holds for a connection's ``settings_dict`` and for
``connections.databases`` / ``connections.settings``.

Use ``monkeypatch.setitem()`` / ``monkeypatch.delitem()`` or
``mock.patch.dict()``, which restore the entry on undo.
"""

from __future__ import annotations

import ast

import pytest

from tests.test_architecture_guards_monkeypatch_proxies import REPO_ROOT, SCANNED_DIRS, _dotted

pytestmark = pytest.mark.architecture

#: Attribute names that hold a database settings mapping on their own.
SETTINGS_ATTRIBUTES = frozenset({"DATABASES", "settings_dict"})
#: Attributes of ``django.db.connections`` that return ``settings.DATABASES``.
CONNECTIONS_ATTRIBUTES = frozenset({"databases", "settings"})
#: Dict methods that change the mapping in place.
MUTATING_METHODS = frozenset({"update", "setdefault", "pop", "popitem", "clear", "__setitem__", "__delitem__"})


def _db_settings_root(expr: ast.expr) -> str | None:
    """Dotted name of the database settings mapping ``expr`` reaches into, otherwise ``None``."""
    while isinstance(expr, ast.Subscript):
        expr = expr.value
    dotted = _dotted(expr)
    if dotted is None:
        return None
    parts = dotted.split(".")
    if parts[-1] in SETTINGS_ATTRIBUTES:
        return dotted
    if len(parts) >= 2 and parts[-2] == "connections" and parts[-1] in CONNECTIONS_ATTRIBUTES:
        return dotted
    return None


def _assignment_targets(node: ast.AST) -> list[ast.expr]:
    """Item targets written by an assignment, augmented assignment or ``del`` statement."""
    if isinstance(node, ast.Assign):
        pending = list(node.targets)
    elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
        pending = [node.target]
    elif isinstance(node, ast.Delete):
        pending = list(node.targets)
    else:
        return []
    targets = []
    while pending:
        target = pending.pop()
        if isinstance(target, (ast.Tuple, ast.List)):
            pending.extend(target.elts)
        elif isinstance(target, ast.Starred):
            pending.append(target.value)
        elif isinstance(target, ast.Subscript):
            targets.append(target)
    return targets


def find_db_settings_writes(source: str, filename: str = "<test>") -> list[tuple[int, str]]:
    """``(line, hint)`` for every statement that changes database settings without undo."""
    findings = []
    for node in ast.walk(ast.parse(source, filename)):
        for target in _assignment_targets(node):
            root = _db_settings_root(target)
            if root is not None:
                verb = "del" if isinstance(node, ast.Delete) else "item assignment"
                findings.append((node.lineno, f"{verb} into {root}"))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in MUTATING_METHODS:
            root = _db_settings_root(node.func.value)
            if root is not None:
                findings.append((node.lineno, f"{node.func.attr}() on {root}"))
    return sorted(findings)


def test_no_test_writes_database_settings_without_undo() -> None:
    offenders = []
    for directory in SCANNED_DIRS:
        root = REPO_ROOT / directory
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            for lineno, hint in find_db_settings_writes(source, str(path)):
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: {hint}")
    assert not offenders, (
        "Writing into settings.DATABASES, settings_dict or connections.databases "
        "outlives the test: new threads connect with the changed entry for the rest "
        "of the process. Use monkeypatch.setitem()/delitem() or mock.patch.dict():\n" + "\n".join(offenders)
    )


class TestDetectorContract:
    @pytest.mark.parametrize(
        "source",
        [
            "def test_x(settings):\n    settings.DATABASES['default'] = {}\n",
            "from django.conf import settings\ndef test_x():\n    settings.DATABASES['default']['NAME'] = 'x'\n",
            "def test_x(settings):\n    settings.DATABASES['default']['NAME'] += '_x'\n",
            "def test_x(settings):\n    del settings.DATABASES['default']['TEST']\n",
            "def test_x(settings):\n    first, settings.DATABASES['default'] = 1, {}\n",
            "from django.db import connection\ndef test_x():\n    connection.settings_dict['NAME'] = 'x'\n",
            "from django.db import connections\ndef test_x():\n    connections.databases['default']['NAME'] = 'x'\n",
            "from django.db import connections\ndef test_x():\n    connections.settings['other'] = {}\n",
            "def test_x(settings):\n    settings.DATABASES['default'].update(NAME='x')\n",
            "def test_x(settings):\n    settings.DATABASES.pop('other')\n",
            "from django.db import connection\ndef test_x():\n    connection.settings_dict.setdefault('TEST', {})\n",
            "def test_x(settings):\n    settings.DATABASES['default'].__setitem__('NAME', 'x')\n",
        ],
        ids=[
            "fixture_entry",
            "nested_entry",
            "augmented",
            "delete",
            "tuple_target",
            "settings_dict",
            "connections_databases",
            "connections_settings",
            "update",
            "pop",
            "setdefault",
            "dunder_setitem",
        ],
    )
    def test_write_without_undo_is_flagged(self, source) -> None:
        assert find_db_settings_writes(source)

    @pytest.mark.parametrize(
        "source",
        [
            "def test_x(monkeypatch, settings):\n"
            "    monkeypatch.setitem(settings.DATABASES, 'default', {**settings.DATABASES['default']})\n",
            "def test_x(monkeypatch, settings):\n    monkeypatch.setitem(settings.DATABASES['default'], 'USER', 'x')\n",
            "def test_x(monkeypatch, settings):\n"
            "    monkeypatch.delitem(settings.DATABASES['default'], 'USER', raising=False)\n",
            "from unittest import mock\n"
            "def test_x(settings):\n"
            "    with mock.patch.dict(settings.DATABASES['default'], NAME='x'):\n"
            "        pass\n",
            "from django.db import connection\n"
            "def test_x(monkeypatch):\n"
            "    with monkeypatch.context() as patch:\n"
            "        patch.setitem(connection.settings_dict, 'NAME', 'x')\n",
            "def test_x(settings):\n    settings.DATABASES = {}\n",
            "def test_x():\n    script = \"settings.DATABASES['default']['NAME'] = sys.argv[2]\"\n",
            "def test_x(settings):\n    name = settings.DATABASES['default']['NAME']\n",
            "def test_x(settings):\n    config = {**settings.DATABASES['default']}\n    config['NAME'] = 'x'\n",
            "def test_x(self):\n    self.settings['NAME'] = 'x'\n",
        ],
        ids=[
            "monkeypatch_setitem_entry",
            "monkeypatch_setitem_key",
            "monkeypatch_delitem",
            "patch_dict",
            "monkeypatch_context",
            "settings_fixture_attribute",
            "subprocess_script",
            "read",
            "copy",
            "unrelated_settings_attribute",
        ],
    )
    def test_write_with_undo_or_read_is_accepted(self, source) -> None:
        assert find_db_settings_writes(source) == []
