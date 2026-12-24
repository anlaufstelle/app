"""Child processes started by the browser-test helpers must not be able to hang a run.

No browser and no server: the helpers are driven with a stand-in interpreter that
never ends, so the tests finish in a second or two.
"""

import ast
import re
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from tests.e2e import _helpers

HANGING_INTERPRETER = textwrap.dedent(
    """\
    #!/bin/sh
    echo "child stderr marker: waiting on a lock" >&2
    exec sleep 600
    """
)

E2E_DIR = Path(__file__).resolve().parent / "e2e"


@pytest.fixture
def hanging_interpreter(tmp_path, monkeypatch):
    """Stand-in for the interpreter that prints one line to stderr and then never ends."""
    script = tmp_path / "python-that-hangs"
    script.write_text(HANGING_INTERPRETER)
    script.chmod(0o755)
    monkeypatch.setattr(_helpers, "python_bin", lambda: str(script))
    return script


def test_django_shell_fails_with_child_stderr_instead_of_hanging(hanging_interpreter):
    started = time.monotonic()

    with pytest.raises(_helpers.ChildProcessTimeout) as excinfo:
        _helpers.django_shell({}, "print('never reached')", timeout=1)

    assert time.monotonic() - started < 20
    assert "child stderr marker: waiting on a lock" in str(excinfo.value)
    assert "within 1 s" in str(excinfo.value)  # the limit that was exceeded is named


def test_timed_out_child_is_killed(tmp_path):
    pid_file = tmp_path / "pid"

    with pytest.raises(_helpers.ChildProcessTimeout):
        _helpers.run_child(
            ["sh", "-c", f"echo $$ > {pid_file}; exec sleep 600"],
            timeout=1,
            label="sleeper",
        )

    pid = int(pid_file.read_text())
    assert not Path(f"/proc/{pid}").exists()


def test_run_child_returns_the_completed_process():
    result = _helpers.run_child(["sh", "-c", "echo out; echo err >&2"], timeout=30, label="echoer")

    assert (result.returncode, result.stdout.strip(), result.stderr.strip()) == (0, "out", "err")


def test_run_child_keeps_raising_for_a_failing_child_when_checked():
    with pytest.raises(subprocess.CalledProcessError):
        _helpers.run_child(["sh", "-c", "exit 3"], timeout=30, label="failer")


def test_run_child_without_check_hands_back_the_exit_code():
    assert _helpers.run_child(["sh", "-c", "exit 3"], timeout=30, label="failer", check=False).returncode == 3


def test_django_shell_still_returns_the_output_lines(tmp_path, monkeypatch):
    script = tmp_path / "python-that-answers"
    script.write_text('#!/bin/sh\nprintf "first\\n\\nsecond\\n"\n')
    script.chmod(0o755)
    monkeypatch.setattr(_helpers, "python_bin", lambda: str(script))

    assert _helpers.django_shell({}, "ignored") == ["first", "second"]


BLOCKING_CALLS = {"run", "check_output", "check_call", "call"}

LONG_RUNNING_PROCESS_FILES = {
    "conftest.py": "the gunicorn servers of the session fixtures",
    "test_encryption_key_ring_start.py": "a gunicorn started per test with its own key ring",
    "test_handover_note.py": "a second person whose transaction stays open until the page waits for it",
    "test_upload_virus_feedback.py": "a gunicorn with the virus scanner enabled",
}
"""Files that may start a process which outlives the call (``subprocess.Popen``).

Such a process ends in a fixture teardown, so every file listed here must stop it
through ``stop_child`` or ``stop_children`` (terminate, wait with a limit, kill) instead of an unbounded wait.
"""


BOUNDED_HELPERS = {"run_child", "django_shell"}

SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def _may_be_none(value):
    """True if the expression is ``None`` or can evaluate to it (``a if c else None``, ``a or None``)."""
    if isinstance(value, ast.Constant):
        return value.value is None
    if isinstance(value, ast.IfExp):
        return _may_be_none(value.body) or _may_be_none(value.orelse)
    if isinstance(value, ast.BoolOp):
        return any(_may_be_none(operand) for operand in value.values)
    return False


def _walk_scope(scope):
    """Nodes of ``scope`` without the insides of nested scopes (the nested scope node itself is yielded)."""
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, SCOPES):
            pending.extend(ast.iter_child_nodes(node))


def _none_names(scope):
    """Names bound to ``None`` (or maybe) directly in ``scope``, parameters with a ``None`` default included."""
    names = set()
    if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        arguments = scope.args
        positional = arguments.posonlyargs + arguments.args
        names.update(
            argument.arg
            for argument, default in zip(
                positional[len(positional) - len(arguments.defaults) :], arguments.defaults, strict=True
            )
            if _may_be_none(default)
        )
        names.update(
            argument.arg
            for argument, default in zip(arguments.kwonlyargs, arguments.kw_defaults, strict=True)
            if default is not None and _may_be_none(default)
        )
    for node in _walk_scope(scope):
        if isinstance(node, ast.Assign) and _may_be_none(node.value):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif (
            isinstance(node, ast.AnnAssign)
            and node.value is not None
            and isinstance(node.target, ast.Name)
            and _may_be_none(node.value)
        ):
            names.add(node.target.id)
    return names


def _calls_with_none_names(scope, inherited=frozenset()):
    """``{id(call): names bound to None in the scope chain of the call}`` for every call below ``scope``."""
    names = inherited | _none_names(scope)
    found = {}
    for node in _walk_scope(scope):
        if isinstance(node, ast.Call):
            found[id(node)] = names
        if isinstance(node, SCOPES):
            found.update(_calls_with_none_names(node, names))
    return found


def _timeout_problem(call, none_names):
    """How the ``timeout=`` of ``call`` can be ``None``, or ``""``. Doubt counts: a literal limit is required."""
    for keyword in call.keywords:
        if keyword.arg != "timeout":
            continue
        if isinstance(keyword.value, ast.Constant) and keyword.value.value is None:
            return "timeout=None"
        if isinstance(keyword.value, ast.Name) and keyword.value.id in none_names:
            return f"timeout={keyword.value.id} (bound to None in this scope; use a literal timeout)"
        if _may_be_none(keyword.value):
            return "timeout that may be None (use a literal timeout)"
    return ""


def _blocking_call_findings(call, filename, name, none_names):
    """Findings for one blocking ``subprocess`` call: no limit, a limit that is ``None``, or options that could hide it.

    ``**options`` next to an explicit ``timeout=`` is harmless (a second ``timeout`` raises ``TypeError``).
    """
    where = f"{filename}:{call.lineno}: {name}"
    if problem := _timeout_problem(call, none_names):
        return [f"{where} with {problem}"]
    if "timeout" in {keyword.arg for keyword in call.keywords}:
        return []
    splat = next((keyword.value for keyword in call.keywords if keyword.arg is None), None)
    if splat is not None:
        shown = f"**{splat.id}" if isinstance(splat, ast.Name) else "**options"
        return [f"{where} with {shown} (a timeout cannot be verified)"]
    return [f"{where} without timeout"]


def _bounded_helper_name(func):
    """``run_child``/``django_shell`` called by name or as an attribute (``_helpers.run_child``)."""
    name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
    return name if name in BOUNDED_HELPERS else ""


def _child_process_findings(source, filename):
    """Calls in ``source`` that can block a run without a limit, as ``file:line: reason``."""
    findings = []
    tree = ast.parse(source)
    none_names = _calls_with_none_names(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            findings.append(f"{filename}:{node.lineno}: import names from subprocess (use the module attribute)")
        elif isinstance(node, ast.Import) and any(a.name == "subprocess" and a.asname for a in node.names):
            findings.append(f"{filename}:{node.lineno}: subprocess imported under an alias")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "subprocess"
        ):
            name = node.func.attr
            if name in BLOCKING_CALLS:
                findings += _blocking_call_findings(node, filename, f"subprocess.{name}", none_names[id(node)])
            elif name == "Popen" and filename not in LONG_RUNNING_PROCESS_FILES:
                findings.append(f"{filename}:{node.lineno}: subprocess.Popen outside the long-running allowlist")
        elif isinstance(node, ast.Call) and _bounded_helper_name(node.func):
            # The helpers have a default limit; only a timeout that is None removes it.
            if problem := _timeout_problem(node, none_names[id(node)]):
                findings.append(f"{filename}:{node.lineno}: {_bounded_helper_name(node.func)} with {problem}")
    if filename in LONG_RUNNING_PROCESS_FILES and not re.search(r"\bstop_child(?:ren)?\(", source):
        findings.append(f"{filename}: starts a long-running process but never calls stop_child or stop_children")
    return findings


def test_every_child_process_call_of_the_e2e_files_is_bounded():
    findings = []
    for path in sorted(E2E_DIR.glob("*.py")):
        findings += _child_process_findings(path.read_text(), path.name)
    assert findings == []


def test_long_running_allowlist_has_no_stale_entries():
    for name in LONG_RUNNING_PROCESS_FILES:
        assert "subprocess.Popen(" in (E2E_DIR / name).read_text(), name


def test_guard_flags_an_unbounded_call_and_accepts_a_bounded_one():
    unbounded = "import subprocess\nsubprocess.run(['x'], capture_output=True)\n"
    bounded = "import subprocess\nsubprocess.run(['x'], capture_output=True, timeout=5)\n"

    assert _child_process_findings(unbounded, "test_x.py") == ["test_x.py:2: subprocess.run without timeout"]
    assert _child_process_findings(bounded, "test_x.py") == []


def test_guard_flags_a_timeout_that_is_none_and_options_that_could_hide_it():
    none = "import subprocess\nsubprocess.run(['x'], timeout=None)\n"
    splat = "import subprocess\nsubprocess.check_output(['x'], **options)\n"
    helper_none = "run_child(['x'], timeout=None, label='x')\n"
    shell_none = "django_shell(env, 'script', timeout=None)\n"
    splat_with_timeout = "import subprocess\nsubprocess.run(['x'], timeout=5, **options)\n"
    helper_bounded = "run_child(['x'], timeout=30, label='x')\ndjango_shell(env, 'script')\n"

    assert _child_process_findings(none, "test_x.py") == ["test_x.py:2: subprocess.run with timeout=None"]
    assert _child_process_findings(splat, "test_x.py") == [
        "test_x.py:2: subprocess.check_output with **options (a timeout cannot be verified)"
    ]
    assert _child_process_findings(helper_none, "test_x.py") == ["test_x.py:1: run_child with timeout=None"]
    assert _child_process_findings(shell_none, "test_x.py") == ["test_x.py:1: django_shell with timeout=None"]
    assert _child_process_findings(splat_with_timeout, "test_x.py") == []
    assert _child_process_findings(helper_bounded, "test_x.py") == []


def test_guard_flags_the_attribute_form_of_the_bounded_helpers():
    source = (
        "from . import _helpers\n"
        "_helpers.run_child(['x'], timeout=None, label='x')\n"
        "helpers.django_shell(env, 'script', timeout=None)\n"
        "_helpers.run_child(['x'], timeout=30, label='x')\n"
        "_helpers.django_shell(env, 'script')\n"
    )

    assert _child_process_findings(source, "test_x.py") == [
        "test_x.py:2: run_child with timeout=None",
        "test_x.py:3: django_shell with timeout=None",
    ]


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "def f():\n    limit = None\n    run_child(['x'], timeout=limit, label='x')\n", id="assigned-none"
        ),
        pytest.param(
            "def f():\n    limit: int | None = None\n    run_child(['x'], timeout=limit, label='x')\n",
            id="annotated-none",
        ),
        pytest.param(
            "def f(limit=None):\n    run_child(['x'], timeout=limit, label='x')\n", id="parameter-default-none"
        ),
        pytest.param(
            "def f(*, limit=None):\n    run_child(['x'], timeout=limit, label='x')\n", id="keyword-only-default-none"
        ),
        pytest.param(
            "def f(flag):\n    limit = 5 if flag else None\n    run_child(['x'], timeout=limit, label='x')\n",
            id="conditional-none",
        ),
        pytest.param(
            "def f(env):\n    limit = env.get('A') or None\n    run_child(['x'], timeout=limit, label='x')\n",
            id="or-none",
        ),
        pytest.param(
            "LIMIT = None\n\n\ndef f():\n    run_child(['x'], timeout=LIMIT, label='x')\n", id="module-constant-none"
        ),
        pytest.param(
            "def f():\n    limit = None\n\n    def g():\n        run_child(['x'], timeout=limit, label='x')\n",
            id="enclosing-scope-none",
        ),
        pytest.param(
            "import subprocess\n\n\ndef f():\n    limit = None\n    subprocess.run(['x'], timeout=limit)\n",
            id="subprocess-call",
        ),
        pytest.param(
            "def f(flag):\n    run_child(['x'], timeout=5 if flag else None, label='x')\n", id="inline-conditional-none"
        ),
        pytest.param(
            "def f():\n    limit = None\n    limit = 30\n    run_child(['x'], timeout=limit, label='x')\n",
            id="rebound-after-none-is-doubt",
        ),
    ],
)
def test_guard_flags_a_timeout_name_that_is_bound_to_none(source):
    findings = _child_process_findings(source, "test_x.py")

    assert len(findings) == 1
    assert "timeout" in findings[0]
    assert "literal" in findings[0] or "timeout=None" in findings[0]


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "def f():\n    limit = 30\n    run_child(['x'], timeout=limit, label='x')\n", id="assigned-number"
        ),
        pytest.param(
            "def f(limit=30):\n    run_child(['x'], timeout=limit, label='x')\n", id="parameter-default-number"
        ),
        pytest.param("def f(limit):\n    run_child(['x'], timeout=limit, label='x')\n", id="parameter-without-default"),
        pytest.param(
            "from ._helpers import SETUP_TIMEOUT_SECONDS\n\nrun_child(['x'], timeout=SETUP_TIMEOUT_SECONDS)\n",
            id="imported-constant",
        ),
        pytest.param(
            "def f(limit=None):\n    pass\n\n\ndef g():\n    limit = 30\n    run_child(['x'], timeout=limit)\n",
            id="none-in-a-sibling-scope-does-not-leak",
        ),
    ],
)
def test_guard_accepts_a_timeout_name_that_is_not_bound_to_none(source):
    assert _child_process_findings(source, "test_x.py") == []


def test_guard_flags_popen_outside_the_allowlist_and_import_forms():
    popen = "import subprocess\nsubprocess.Popen(['x'])\n"
    from_import = "from subprocess import run\n"
    aliased = "import subprocess as sp\n"

    assert len(_child_process_findings(popen, "test_x.py")) == 1
    assert len(_child_process_findings(from_import, "test_x.py")) == 1
    assert len(_child_process_findings(aliased, "test_x.py")) == 1


def test_guard_requires_stop_child_where_popen_is_allowed():
    name = next(iter(LONG_RUNNING_PROCESS_FILES))
    popen = "import subprocess\nsubprocess.Popen(['x'])\n"

    assert _child_process_findings(popen, name) == [
        f"{name}: starts a long-running process but never calls stop_child or stop_children"
    ]
    assert _child_process_findings(popen + "stop_child(p)\n", name) == []
    assert _child_process_findings(popen + "stop_children([p])\n", name) == []


def test_stop_child_ends_a_process_that_ignores_sigterm():
    ready = (
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('up', flush=True); time.sleep(600)"
    )
    with subprocess.Popen([sys.executable, "-c", ready], stdout=subprocess.PIPE, text=True) as process:
        assert process.stdout.readline().strip() == "up"
        started = time.monotonic()

        _helpers.stop_child(process, timeout=1)

        assert process.returncode == -signal.SIGKILL
        assert time.monotonic() - started < 15


class _StuckChild:
    """A child that survives SIGTERM and SIGKILL, for example in uninterruptible sleep."""

    def poll(self):
        return None

    def send_signal(self, _signal):
        pass

    def kill(self):
        pass

    def wait(self, timeout=None):
        raise subprocess.TimeoutExpired("stuck-child", timeout)


def _sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])


def test_stop_children_stops_every_child_although_one_cannot_be_stopped():
    before, after = _sleeper(), _sleeper()
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            _helpers.stop_children([before, _StuckChild(), after], timeout=1)

        assert before.returncode is not None
        assert after.returncode is not None
    finally:
        for process in (before, after):
            if process.poll() is None:
                process.kill()
            process.wait()


class _BrokenChild(_StuckChild):
    """A child whose signal cannot be delivered, a failure other than a timeout."""

    def send_signal(self, _signal):
        raise PermissionError("cannot signal this child")


def test_stop_children_reports_every_failure_and_still_stops_all_children():
    before, between, after = _sleeper(), _sleeper(), _sleeper()
    try:
        with pytest.raises(subprocess.TimeoutExpired) as caught:
            _helpers.stop_children([before, _StuckChild(), between, _BrokenChild(), _StuckChild(), after], timeout=1)

        assert all(process.returncode is not None for process in (before, between, after))
        notes = "\n".join(caught.value.__notes__)
        assert notes.count("TimeoutExpired") == 1  # the second stuck child; the first one is the error itself
        assert "PermissionError" in notes
        assert "cannot signal this child" in notes
    finally:
        for process in (before, between, after):
            if process.poll() is None:
                process.kill()
            process.wait()


def test_stop_children_without_trouble_stops_all_and_raises_nothing():
    first, second = _sleeper(), _sleeper()

    _helpers.stop_children([first, second], timeout=5)

    assert (first.returncode, second.returncode) == (-signal.SIGTERM, -signal.SIGTERM)


def test_stop_child_accepts_a_process_that_already_ended():
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()

    _helpers.stop_child(process, timeout=1)

    assert process.returncode == 0
