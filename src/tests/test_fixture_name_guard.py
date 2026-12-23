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


def _fixture_names(source: str) -> set[str]:
    """The names under which the fixtures of a module are requested."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            called = decorator.func if isinstance(decorator, ast.Call) else decorator
            if (called.attr if isinstance(called, ast.Attribute) else getattr(called, "id", "")) != "fixture":
                continue
            keywords = decorator.keywords if isinstance(decorator, ast.Call) else []
            given = [keyword.value.value for keyword in keywords if keyword.arg == "name"]
            names.update(given or [node.name])
    return names


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("@pytest.fixture\ndef browser(client): ...", {"browser"}),
        ("@pytest.fixture(params=[1])\ndef browser(client): ...", {"browser"}),
        ("@fixture\nasync def browser(client): ...", {"browser"}),
        ("class TestX:\n    @pytest.fixture\n    def browser(self): ...", {"browser"}),
        ('@pytest.fixture(name="browser")\ndef _signed_in(client): ...', {"browser"}),
        ("def browser(client): ...", set()),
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
