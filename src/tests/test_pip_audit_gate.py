"""The ``pip-audit`` gate with time-limited exceptions (Refs #3379).

``pip-audit --ignore-vuln`` knows neither a package nor a deadline. ``scripts/pip_audit_gate.py`` adds
both: an exception covers one identifier in one package until its expiry date, and everything else
stays red. ``pip-audit`` is a stand-in here that filters like the real one; nothing is queried.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import io
import json
import re
import sys
import tokenize
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.architecture

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "pip_audit_gate.py"
TODAY = dt.date(2026, 12, 25)
CVE = "CVE-2026-0001"
ABSENT = object()

# Filters by identifier and alias over all packages, prints nothing on stdout without a finding, and
# ends with 1 on findings as well as on its own errors, as pip-audit 2.10 does.
STAND_IN = """#!{python}
import json, sys
args = sys.argv[1:]
with open({log!r}, "a") as log:
    log.write(json.dumps(args) + "\\n")
{failure}
ignored = {{args[i + 1] for i, arg in enumerate(args) if arg == "--ignore-vuln"}}
found = [
    {{"name": name, "version": "1", "vulns": [{{"id": ids[0], "aliases": ids[1:], "fix_versions": []}}]}}
    for name, ids in {found!r}
    if not ignored & set(ids)
]
if found:
    print(json.dumps({{"dependencies": found, "fixes": []}}) if "json" in args else found)
    sys.exit(1)
"""


def _load():
    spec = importlib.util.spec_from_file_location("pip_audit_gate_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _entry(**overrides) -> dict:
    entry = {"vulnerability": CVE, "package": "pillow", "reason": "Not reachable.", "expires": "2027-01-15"}
    return {key: value for key, value in (entry | overrides).items() if value is not ABSENT}


@pytest.fixture
def gate(tmp_path, monkeypatch, capfd):
    """Run the gate on the findings and exceptions given; returns exit code, output and the pip-audit calls."""

    def run(found=(), exceptions=(), failure="", installed=True):
        module = _load()
        log = tmp_path / "calls.log"
        log.write_text("")
        stub = tmp_path / "pip-audit"
        if installed:
            stub.write_text(
                STAND_IN.format(python=sys.executable, log=str(log), failure=failure, found=[list(f) for f in found])
            )
            stub.chmod(0o755)
        path = tmp_path / "exceptions.json"
        path.write_text(exceptions if isinstance(exceptions, str) else json.dumps({"exceptions": list(exceptions)}))
        monkeypatch.setattr(module, "PIP_AUDIT", stub)
        monkeypatch.setattr(module, "EXCEPTIONS_FILE", path)
        monkeypatch.setattr(module, "_today", lambda: TODAY)
        code = module.main()
        captured = capfd.readouterr()
        return code, captured.out + captured.err, [json.loads(line) for line in log.read_text().splitlines()]

    return run


PILLOW = ("pillow", [CVE])


class TestFindings:
    def test_clean_audit_is_green(self, gate):
        code, _, calls = gate()
        assert code == 0
        assert calls[-1] == ["-r", "requirements.txt"]

    def test_finding_without_exception_is_red(self, gate):
        assert gate([PILLOW])[0] == 1

    def test_exception_lets_its_finding_pass_and_is_named(self, gate):
        code, out, calls = gate([PILLOW], [_entry()])
        assert code == 0
        assert calls[-1] == ["-r", "requirements.txt", "--ignore-vuln", CVE]
        assert f"excepted until 2027-01-15: pillow {CVE} — Not reachable." in out

    def test_exception_applies_to_an_alias_and_another_spelling_of_the_name(self, gate):
        found = ("typing-extensions", ["PYSEC-2026-1", CVE])
        code, _, calls = gate([found], [_entry(package="Typing_Extensions")])
        assert code == 0
        assert calls[-1][-2:] == ["--ignore-vuln", CVE]

    @pytest.mark.parametrize("second", [("django", ["CVE-2026-0002"]), ("pillow", ["CVE-2026-0002"])])
    def test_second_finding_stays_red(self, gate, second):
        code, out, _ = gate([PILLOW, second], [_entry()])
        assert code == 1
        assert "CVE-2026-0002" in out

    def test_same_identifier_in_another_package_only_stays_red(self, gate):
        code, _, calls = gate([("django", [CVE])], [_entry()])
        assert code == 1
        assert "--ignore-vuln" not in calls[-1]

    @pytest.mark.parametrize("ids", [[CVE], ["PYSEC-2026-1", CVE]], ids=["identifier", "alias"])
    def test_same_identifier_in_a_further_package_stays_red(self, gate, ids):
        code, out, calls = gate([PILLOW, ("django", ids)], [_entry()])
        assert code == 1
        assert "--ignore-vuln" not in calls[-1]
        assert f"not applied: pillow {CVE} — also found in django" in out

    def test_one_exception_per_package_covers_a_shared_identifier(self, gate):
        code, _, _ = gate([PILLOW, ("django", [CVE])], [_entry(), _entry(package="django")])
        assert code == 0

    def test_exception_without_a_finding_is_reported_as_superfluous(self, gate):
        code, out, _ = gate([], [_entry()])
        assert code == 0
        assert f"superfluous: pillow {CVE}" in out
        assert "excepted until" not in out


class TestExceptionsFile:
    def test_expired_exception_is_red_and_no_longer_applied(self, gate):
        code, out, calls = gate([PILLOW], [_entry(expires="2026-12-24")])
        assert code == 1
        assert "--ignore-vuln" not in calls[-1]
        assert f"expired: pillow {CVE} on 2026-12-24" in out

    def test_expired_exception_is_red_even_without_its_finding(self, gate):
        assert gate([], [_entry(expires="2026-12-24")])[0] == 1

    @pytest.mark.parametrize(("expires", "expected"), [("2026-12-25", 0), ("2027-01-22", 0), ("2027-01-23", 2)])
    def test_exception_lasts_through_its_day_and_at_most_28_days(self, gate, expires, expected):
        code, out, calls = gate([PILLOW], [_entry(expires=expires)])
        assert code == expected
        assert ("more than 28 days" in out) is (expected == 2)
        assert bool(calls) is (expected == 0)

    @pytest.mark.parametrize("field", ["vulnerability", "package", "reason", "expires"])
    @pytest.mark.parametrize("value", [ABSENT, "", "  ", None, 0], ids=["absent", "empty", "blank", "null", "number"])
    def test_entry_without_a_required_field_is_rejected(self, gate, field, value):
        code, out, calls = gate([PILLOW], [_entry(), _entry(**{field: value})])
        assert code == 2
        assert "entry 1 needs non-empty" in out
        assert calls == []

    @pytest.mark.parametrize("content", ["{", "[]", "{}", '{"exceptions": ["x"]}', None], ids=repr)
    def test_unusable_file_is_rejected(self, gate, content):
        exceptions = [_entry(expires="soon")] if content is None else content
        code, _, calls = gate([PILLOW], exceptions)
        assert code == 2
        assert calls == []

    def test_versioned_exceptions_are_valid(self):
        module = _load()
        module.load_exceptions(module.EXCEPTIONS_FILE, dt.datetime.now(dt.UTC).date())


class TestAuditFailure:
    def test_missing_pip_audit_is_red(self, gate):
        code, out, _ = gate([PILLOW], [_entry()], installed=False)
        assert code == 2
        assert "pip-audit" in out

    @pytest.mark.parametrize("exceptions", [[], [_entry()]], ids=["without-exceptions", "with-exception"])
    @pytest.mark.parametrize("status", [1, 3])
    def test_failed_audit_keeps_its_exit_code(self, gate, exceptions, status):
        code, out, _ = gate([PILLOW], exceptions, failure=f"sys.exit(print('no network', file=sys.stderr) or {status})")
        assert code == status
        assert "no network" in out

    @pytest.mark.parametrize("answer", ["[]", "{}", '{"dependencies": []}', '{"dependencies": [{}]}'])
    def test_unusable_answer_is_red(self, gate, answer):
        failure = f"if 'json' in args: print({answer!r}); sys.exit(1)"
        assert gate([PILLOW], [_entry()], failure=failure)[0] == 1

    def test_failure_of_the_second_call_is_red(self, gate):
        assert gate([PILLOW], [_entry()], failure="if '--ignore-vuln' in args: sys.exit(4)")[0] == 4


class TestCallSites:
    """The release gates, ``make supply-chain`` and the ``audit`` job decide with the same script."""

    def test_workflow(self):
        workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/test.yml").read_text(encoding="utf-8"))
        runs = [step["run"].strip() for step in workflow["jobs"]["audit"]["steps"] if "run" in step]
        assert "python scripts/pip_audit_gate.py" in runs
        # The SBOM lists every finding, the excepted ones too; it decides nothing, but must have been written.
        direct = [run for run in runs if re.search(r"^pip-audit\b", run, re.MULTILINE)]
        assert direct == ["pip-audit -r requirements.txt --format cyclonedx-json -o sbom.json || test -s sbom.json"]
        assert runs.index("python scripts/pip_audit_gate.py") < runs.index(direct[0])

    def test_supply_chain(self, tmp_path):
        spec = importlib.util.spec_from_file_location("supply_chain_call_site", REPO_ROOT / "scripts/supply_chain.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        parts = dict(module.parts(["--build-app-image"], tmp_path, "high", ""))
        assert parts["pip-audit"] == [sys.executable, str(SCRIPT)]

    def test_release_gates(self):
        gates = REPO_ROOT / "dev-ops" / "release" / "release-gates.sh"
        if not gates.exists():
            pytest.skip("dev-ops/ is not part of the public snapshot")
        lines = [line.strip() for line in gates.read_text(encoding="utf-8").splitlines()]
        assert [line for line in lines if line.startswith('gate "pip-audit"')] == [
            'gate "pip-audit" "$PYTHON" scripts/pip_audit_gate.py'
        ]
        assert not [line for line in lines if re.search(r'^[^#]*(PIP_AUDIT"?|pip-audit) -r', line)]


IMAGE_MATH = re.compile(r"ImageMath|_imagingmath")
# The finding and its alias; an exception may name either one.
IMAGE_MATH_FINDING = {"CVE-2026-137940", "GHSA-rr9w-vmjp-9cg9"}


def _image_math_uses(root: Path) -> list[str]:
    """Places below ``root`` whose code names Pillow's ``ImageMath`` or its C part; comments and tests do not count."""
    uses = []
    for path in sorted(root.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if path.is_relative_to(root / "tests") or not IMAGE_MATH.search(source):
            continue
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type != tokenize.COMMENT and IMAGE_MATH.search(token.string):
                uses.append(f"{path.relative_to(root)}:{token.start[0]}")
    return uses


def _forbidden_image_math_uses(exceptions: list[dict], root: Path) -> list[str]:
    """Uses of ``ImageMath`` below ``root`` while its finding is excepted; without the exception none is forbidden."""
    excepted = any(entry["vulnerability"] in IMAGE_MATH_FINDING for entry in exceptions)
    return _image_math_uses(root) if excepted else []


class TestPillowExceptionStaysUnreachable:
    """CVE-2026-137940 is excepted because the application never reaches the division in ``ImageMath`` (Refs #3461)."""

    def test_application_does_not_use_image_math_while_the_finding_is_excepted(self):
        exceptions = json.loads(_load().EXCEPTIONS_FILE.read_text(encoding="utf-8"))["exceptions"]
        uses = _forbidden_image_math_uses(exceptions, REPO_ROOT / "src")
        assert not uses, f"ImageMath is used although CVE-2026-137940 is excepted: {uses}"

    @pytest.mark.parametrize(
        ("vulnerability", "forbidden"),
        [("CVE-2026-137940", True), ("GHSA-rr9w-vmjp-9cg9", True), (CVE, False)],
        ids=["identifier", "alias", "other-finding"],
    )
    def test_exception_under_identifier_or_alias_forbids_image_math(self, tmp_path, vulnerability, forbidden):
        (tmp_path / "images.py").write_text("from PIL import ImageMath\n", encoding="utf-8")
        uses = _forbidden_image_math_uses([_entry(vulnerability=vulnerability)], tmp_path)
        assert uses == (["images.py:1"] if forbidden else [])

    @pytest.mark.parametrize(
        ("code", "found"),
        [
            ("from PIL import Image, ImageMath", True),
            ("import PIL.ImageMath as calc", True),
            ("from PIL.ImageMath import lambda_eval", True),
            ('importlib.import_module("PIL.ImageMath")', True),
            ("from PIL import _imagingmath", True),
            ("from PIL import Image, ImageOps  # never ImageMath", False),
        ],
    )
    def test_every_way_to_reach_image_math_is_found(self, tmp_path, code, found):
        for name in ("core/services/images.py", "tests/test_images.py"):
            path = tmp_path / name
            path.parent.mkdir(parents=True)
            path.write_text(f"import os\n{code}\n", encoding="utf-8")
        assert _image_math_uses(tmp_path) == (["core/services/images.py:2"] if found else [])
