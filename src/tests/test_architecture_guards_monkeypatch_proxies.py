"""Architecture guard: tests never monkeypatch through a forwarding proxy.

``django.db.connection`` and ``django.core.cache.cache`` are
``ConnectionProxy`` objects, ``default_storage``/``staticfiles_storage`` are
``LazyObject`` instances, and pytest-django's ``settings`` fixture forwards to
``django.conf.settings``. None of them keeps the forwarded attributes in its own
instance ``__dict__``.

Since pytest 9.2, ``monkeypatch.setattr()`` records an attribute that is missing
from the target's instance ``__dict__`` as absent and calls ``delattr()`` on
undo. Through a proxy that ``delattr()`` lands on the real object behind it:

* an instance attribute of that object is gone for the rest of the worker
  (``connection.in_atomic_block``, ``settings.ROOT_URLCONF``), and every later
  test on that worker errors out;
* patching the same attribute twice through the proxy calls ``delattr()``
  twice and the second call fails in teardown (``connection.cursor``).

Up to pytest 9.1 the same calls left a shadowing instance attribute behind
instead (the ``ensure_connection`` trap fixed in #1647).

Patch the object behind the proxy (``connections[DEFAULT_DB_ALIAS]``,
``caches[DEFAULT_CACHE_ALIAS]``), stub the consumer's module reference, or
assign through the ``settings`` fixture / ``override_settings``.
"""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture

REPO_ROOT = Path(__file__).resolve().parents[2]
SCANNED_DIRS = ("src/tests", "dev-ops")

#: Fully qualified names of forwarding proxies.
PROXIES = frozenset(
    {
        "django.db.connection",
        "django.core.cache.cache",
        "django.conf.settings",
        "django.core.files.storage.default_storage",
        "django.contrib.staticfiles.storage.staticfiles_storage",
    }
)
#: Attribute names under which modules re-export one of those proxies.
PROXY_NAMES = frozenset(name.rsplit(".", 1)[1] for name in PROXIES)
#: pytest-django fixture that forwards to ``django.conf.settings``.
SETTINGS_FIXTURE = "settings"


def _imported_names(tree: ast.Module) -> dict[str, str]:
    """Map every locally bound import name to its fully qualified origin."""
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                bound[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bound[alias.asname] = alias.name
                else:
                    head = alias.name.split(".")[0]
                    bound[head] = head
    return bound


def _dotted(expr: ast.expr) -> str | None:
    """``a.b.c`` for a pure name/attribute chain, otherwise ``None``."""
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        base = _dotted(expr.value)
        return f"{base}.{expr.attr}" if base else None
    return None


def _fixture_parameters(tree: ast.Module) -> dict[ast.AST, set[str]]:
    """Parameter names visible to each call node (pytest fixtures arrive as parameters)."""
    visible: dict[ast.AST, set[str]] = {}

    def visit(node: ast.AST, params: frozenset[str]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            args = node.args
            names = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
            params = params | names
        if isinstance(node, ast.Call):
            visible[node] = set(params)
        for child in ast.iter_child_nodes(node):
            visit(child, params)

    visit(tree, frozenset())
    return visible


def _is_module(qualified: str) -> bool:
    """``True`` if ``qualified`` names an importable module such as ``django.utils.cache``."""
    try:
        return importlib.util.find_spec(qualified) is not None
    except (ImportError, ValueError):
        return False


def _proxy_target(target: ast.expr, imports: dict[str, str], params: set[str]) -> str | None:
    """Name of the forwarding proxy ``target`` denotes, otherwise ``None``."""
    if isinstance(target, ast.Constant) and isinstance(target.value, str):
        # ``monkeypatch.setattr("pkg.module.connection.cursor", ...)``
        parts = target.value.split(".")
        owner = ".".join(parts[:-1])
        if len(parts) >= 2 and parts[-2] in PROXY_NAMES and not _is_module(owner):
            return owner
        return None
    dotted = _dotted(target)
    if dotted is None:
        return None
    head, _, rest = dotted.partition(".")
    if head == SETTINGS_FIXTURE and not rest and head in params and head not in imports:
        return "pytest-django settings fixture"
    origin = imports.get(head)
    qualified = f"{origin}.{rest}" if origin and rest else origin
    if qualified in PROXIES:
        return qualified
    if rest and dotted.rsplit(".", 1)[1] in PROXY_NAMES and origin is not None and not _is_module(qualified):
        # ``some_module.connection`` re-exported by an imported module.
        return dotted
    return None


def find_proxy_monkeypatches(source: str, filename: str = "<test>") -> list[tuple[int, str]]:
    """``(line, hint)`` for every ``.setattr``/``.delattr`` call aimed at a forwarding proxy."""
    tree = ast.parse(source, filename)
    imports = _imported_names(tree)
    params_by_call = _fixture_parameters(tree)
    findings = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("setattr", "delattr")
            and node.args
        ):
            continue
        proxy = _proxy_target(node.args[0], imports, params_by_call.get(node, set()))
        if proxy is not None:
            findings.append((node.lineno, f"{node.func.attr}() through {proxy}"))
    return findings


def test_no_test_monkeypatches_through_a_forwarding_proxy() -> None:
    offenders = []
    for directory in SCANNED_DIRS:
        root = REPO_ROOT / directory
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            for lineno, hint in find_proxy_monkeypatches(source, str(path)):
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: {hint}")
    assert not offenders, (
        "monkeypatch through a forwarding proxy deletes or corrupts the attribute "
        "behind it on undo (pytest >= 9.2). Patch connections[DEFAULT_DB_ALIAS] / "
        "caches[DEFAULT_CACHE_ALIAS], stub the consumer's module reference, or "
        "assign through the settings fixture:\n" + "\n".join(offenders)
    )


class TestDetectorContract:
    @pytest.mark.parametrize(
        "source",
        [
            "from django.db import connection\n"
            "def test_x(monkeypatch):\n"
            "    monkeypatch.setattr(connection, 'in_atomic_block', False)\n",
            "from django.db import connection as db\ndef test_x(monkeypatch):\n    monkeypatch.delattr(db, 'cursor')\n",
            "import django.db\n"
            "def test_x(monkeypatch):\n"
            "    monkeypatch.setattr(django.db.connection, 'cursor', None)\n",
            "from django.core.cache import cache\n"
            "def test_x(monkeypatch):\n"
            "    with monkeypatch.context() as patcher:\n"
            "        patcher.setattr(cache, 'set', None)\n",
            "def test_x(monkeypatch):\n    monkeypatch.setattr('core.services.events.idempotency.cache.set', None)\n",
            "from core.services.file_vault import quota\n"
            "def test_x(monkeypatch):\n"
            "    monkeypatch.setattr(quota.connection, 'in_atomic_block', False)\n",
            "def test_x(monkeypatch, settings):\n    monkeypatch.setattr(settings, 'ROOT_URLCONF', 'x')\n",
            "from django.conf import settings\n"
            "def test_x(monkeypatch):\n"
            "    monkeypatch.setattr(settings, 'DEBUG', True)\n",
            "from django.core.files.storage import default_storage\n"
            "def test_x(monkeypatch):\n"
            "    monkeypatch.setattr(default_storage, 'save', None)\n",
        ],
        ids=[
            "connection",
            "aliased_connection",
            "dotted_connection",
            "cache_in_context",
            "string_path",
            "re_exported_connection",
            "settings_fixture",
            "django_conf_settings",
            "default_storage",
        ],
    )
    def test_patch_through_a_proxy_is_flagged(self, source) -> None:
        assert find_proxy_monkeypatches(source)

    @pytest.mark.parametrize(
        "source",
        [
            "from django.db import DEFAULT_DB_ALIAS, connections\n"
            "def test_x(monkeypatch):\n"
            "    monkeypatch.setattr(connections[DEFAULT_DB_ALIAS], 'in_atomic_block', False)\n",
            "from django.core.cache import DEFAULT_CACHE_ALIAS, caches\n"
            "def test_x(monkeypatch):\n"
            "    monkeypatch.setattr(caches[DEFAULT_CACHE_ALIAS], 'set', None)\n",
            "from django.db import connection\n"
            "def test_x(monkeypatch):\n"
            "    monkeypatch.setattr(connection.introspection, 'table_names', None)\n",
            "from core.services.file_vault import quota\n"
            "def test_x(monkeypatch):\n"
            "    monkeypatch.setattr(quota, 'connection', object())\n",
            "from django.conf import settings as django_settings\n"
            "def test_x(monkeypatch):\n"
            "    monkeypatch.delattr(django_settings._wrapped, 'X', raising=False)\n",
            "def test_x(settings):\n    settings.ROOT_URLCONF = 'x'\n",
            "def test_x(monkeypatch):\n    monkeypatch.setattr('core.services.events.idempotency.remember', None)\n",
            "def test_x(monkeypatch):\n    monkeypatch.setattr('django.utils.cache.time', None)\n",
            "import django.utils.cache\n"
            "def test_x(monkeypatch):\n"
            "    monkeypatch.setattr(django.utils.cache, 'time', None)\n",
            "def test_x(monkeypatch, connection):\n    monkeypatch.setattr(connection, 'cursor', None)\n",
        ],
        ids=[
            "real_connection",
            "real_cache",
            "attribute_behind_proxy",
            "module_reference_stub",
            "wrapped_settings",
            "settings_fixture_assignment",
            "string_path_to_module",
            "string_path_through_cache_module",
            "dotted_cache_module",
            "unrelated_parameter",
        ],
    )
    def test_patch_of_a_real_object_is_accepted(self, source) -> None:
        assert find_proxy_monkeypatches(source) == []
