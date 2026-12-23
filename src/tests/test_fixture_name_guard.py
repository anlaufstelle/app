"""No fixture outside the browser tests takes a name of pytest-playwright (Refs #3356).

The plugin parametrises every test that requests one of its names. A fixture
of our own with such a name replaces the fixture, not the parametrisation: a
test that never opens a browser then runs as ``test_x[chromium]``.
"""

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture

TESTS = Path(__file__).resolve().parent
PLUGIN_NAMES = {"browser", "context", "page"}
# File and why it may keep the name for now.
EXCEPTIONS = {
    "test_admin_account_deletion_refusal.py": "renamed together with the other changes to this module for #3356",
}


def _fixture_keywords(node: ast.expr | None) -> list[ast.keyword] | None:
    """The keywords of ``fixture``, ``fixture(...)`` or ``fixture(...)(function)``; ``None`` for anything else."""
    keywords = []
    while isinstance(node, ast.Call):
        keywords += node.keywords
        node = node.func
    name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")
    return keywords if name == "fixture" else None


def _fixture_names(source: str) -> set[str]:
    """The names under which the fixtures of a module are requested."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            candidates, bound = node.decorator_list, [node.name]
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            candidates, bound = [node.value], [target.id for target in targets if isinstance(target, ast.Name)]
        else:
            continue
        for candidate in candidates:
            keywords = _fixture_keywords(candidate)
            if keywords is not None:
                names.update([keyword.value.value for keyword in keywords if keyword.arg == "name"] or bound)
    return names


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("@pytest.fixture\ndef browser(client): ...", {"browser"}),
        ("@pytest.fixture(params=[1])\ndef browser(client): ...", {"browser"}),
        ("@fixture\nasync def browser(client): ...", {"browser"}),
        ("class TestX:\n    @pytest.fixture\n    def browser(self): ...", {"browser"}),
        ('@pytest.fixture(name="browser")\ndef _signed_in(client): ...', {"browser"}),
        ("browser = pytest.fixture(_signed_in)", {"browser"}),
        ("browser: object = pytest.fixture(_signed_in)", {"browser"}),
        ("signed_in = browser = pytest.fixture(_signed_in)", {"signed_in", "browser"}),
        ("browser = pytest.fixture(params=[1])(_signed_in)", {"browser"}),
        ('signed_in = pytest.fixture(_signed_in, name="browser")', {"browser"}),
        ('signed_in = pytest.fixture(name="browser")(_signed_in)', {"browser"}),
        ("class TestX:\n    browser = pytest.fixture(_signed_in)", {"browser"}),
        ("def browser(client): ...", set()),
        ("browser = Client()", set()),
        ("browser = sign_in(Client())", set()),
        ("def test_x():\n    browser = Client()", set()),
    ],
)
def test_the_guard_reads_the_requested_name(source, expected):
    assert _fixture_names(source) == expected


def test_no_fixture_outside_the_browser_tests_takes_a_plugin_name():
    modules = [path for path in TESTS.rglob("*.py") if "e2e" not in path.relative_to(TESTS).parts]
    assert len(modules) > 100, "the check must see the test modules"
    found = {
        path.relative_to(TESTS).as_posix(): sorted(taken)
        for path in modules
        if (taken := PLUGIN_NAMES & _fixture_names(path.read_text(encoding="utf-8")))
    }
    unexpected = {path: names for path, names in found.items() if path not in EXCEPTIONS}
    assert not unexpected, f"rename the fixture, pytest-playwright owns these names: {unexpected}"
