"""Verdict logic and database-less behaviour of the nightly guards, without seeding or browsers."""

import argparse
import ast
import contextlib
import os
import re
import subprocess
import sys
import types
from datetime import UTC, datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture
ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "nightly_guards.py"


@pytest.fixture(scope="module")
def nightly():
    spec = spec_from_file_location("nightly_guards", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    # Dataclasses resolve postponed annotations through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def result(nightly, name, status):
    return nightly.Result(name, status, 1.0, "detail")


def test_one_red_guard_turns_the_run_red(nightly):
    results = [result(nightly, "perf-medium", nightly.PASS), result(nightly, "demo", nightly.FAIL)]

    assert nightly.exit_code(results) == 1


def test_skipped_guards_stay_green_unless_requested(nightly):
    results = [result(nightly, "perf-medium", nightly.SKIP), result(nightly, "demo", nightly.PASS)]

    assert nightly.exit_code(results) == 0
    assert nightly.exit_code(results, fail_on_skip=True) == 1


def test_summary_names_every_guard_with_its_verdict(nightly):
    results = [result(nightly, "perf-large", nightly.FAIL), result(nightly, "docs-screens", nightly.PASS)]

    lines = nightly.summary_lines(results)

    assert lines[0] == "== nightly guards =="
    assert lines[1].startswith("perf-large    FAIL")
    assert lines[2].startswith("docs-screens  PASS")


def test_seed_stamp_round_trips_through_the_database_comment(nightly):
    stamp = nightly.SeedStamp("large", datetime(2026, 11, 1, 2, 0, tzinfo=UTC), "ff45ee7")

    parsed = nightly.parse_seed_stamp(stamp.render())

    assert parsed == stamp


def test_seed_stamp_with_code_hash_round_trips(nightly):
    stamp = nightly.SeedStamp("medium", datetime(2026, 11, 1, 2, 0, tzinfo=UTC), "ff45ee7", "0123456789ab")

    assert "code=0123456789ab" in stamp.render()
    assert nightly.parse_seed_stamp(stamp.render()) == stamp


def test_seed_with_other_or_missing_code_hash_is_not_reused(nightly):
    now = datetime(2026, 11, 8, tzinfo=UTC)
    seeded = now - timedelta(days=1)
    same = nightly.SeedStamp("medium", seeded, "", "aaaaaaaaaaaa")
    other = nightly.SeedStamp("medium", seeded, "", "bbbbbbbbbbbb")
    legacy = nightly.SeedStamp("medium", seeded)

    assert nightly.seed_is_fresh(same, "medium", 7, now, code="aaaaaaaaaaaa")
    assert not nightly.seed_is_fresh(other, "medium", 7, now, code="aaaaaaaaaaaa")
    assert not nightly.seed_is_fresh(legacy, "medium", 7, now, code="aaaaaaaaaaaa")


def test_seed_code_hash_follows_the_seed_modules(nightly, tmp_path, monkeypatch):
    package = tmp_path / "src" / "core" / "seed"
    package.mkdir(parents=True)
    command = tmp_path / "src" / "core" / "management" / "commands"
    command.mkdir(parents=True)
    (package / "events.py").write_text("A = 1\n")
    (command / "seed.py").write_text("B = 1\n")
    (tmp_path / "src" / "core" / "other.py").write_text("C = 1\n")
    monkeypatch.setattr(nightly, "ROOT", tmp_path)

    first = nightly.seed_code_hash()
    (tmp_path / "src" / "core" / "other.py").write_text("C = 2\n")
    assert nightly.seed_code_hash() == first  # unrelated modules do not matter
    (package / "events.py").write_text("A = 2\n")
    second = nightly.seed_code_hash()
    assert second != first
    (command / "seed.py").write_text("B = 2\n")
    assert nightly.seed_code_hash() not in {first, second}
    assert len(first) == 12


SEED_DETERMINING_FILES = [
    "src/core/seed/events.py",
    "src/core/seed/knowledge_markdown.md",
    "src/core/management/commands/seed.py",
    "src/core/packages/default.yaml",
    "src/core/packages/loader.py",
    "src/core/services/facility_bootstrap.py",
    "src/core/services/dynamic_protection.py",
    "src/core/services/file_vault/vault.py",
    "src/core/services/events/fields.py",
    "src/core/services/events/feed.py",
    "src/core/services/case/state_contract.py",
    "src/core/forms/knowledge.py",
    "src/core/signals/settings_seed.py",
    "src/core/demo.py",
    "src/core/constants.py",
]


@pytest.mark.parametrize("relative", SEED_DETERMINING_FILES)
def test_seed_code_hash_covers_everything_that_shapes_the_seed_data(nightly, tmp_path, monkeypatch, relative):
    for name in SEED_DETERMINING_FILES:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("VALUE = 1\n")
    monkeypatch.setattr(nightly, "ROOT", tmp_path)
    before = nightly.seed_code_hash()

    (tmp_path / relative).write_text("VALUE = 2\n")

    assert nightly.seed_code_hash() != before


def test_every_seed_code_glob_matches_a_real_file(nightly):
    """A rename must not shrink the coverage of the hash unnoticed."""
    for pattern in nightly.SEED_CODE_GLOBS:
        assert list(ROOT.glob(pattern)), f"{pattern} matches nothing"


class MaintenanceConnectionStub:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def reuse_runner(nightly, tmp_path, monkeypatch, *, migrate_exit, db_prefix="anlaufstelle_nightly"):
    args = argparse.Namespace(
        python=sys.executable,
        state_dir=str(tmp_path),
        seed_max_age_days=7,
        perf_limit=2,
        perf_runs=1,
        db_prefix=db_prefix,
    )
    runner = nightly.Runner(args)
    fresh = nightly.SeedStamp("medium", datetime.now(UTC) - timedelta(days=1), "", nightly.seed_code_hash())
    commands = []

    def fake_run(command, log, **kwargs):
        commands.append(command)
        return migrate_exit if "migrate" in command else 0

    monkeypatch.setattr(nightly, "maintenance_connection", MaintenanceConnectionStub)
    monkeypatch.setattr(runner, "seed_stamp", lambda connection, database: fresh)
    monkeypatch.setattr(runner, "run", fake_run)
    monkeypatch.setattr(runner, "lock", contextlib.nullcontext)
    return runner, commands


def test_a_reused_seed_is_migrated_before_the_measurement(nightly, tmp_path, monkeypatch):
    runner, commands = reuse_runner(nightly, tmp_path, monkeypatch, migrate_exit=0)

    result = runner.perf("medium")

    assert "seed reused" in result.detail
    kinds = ["migrate" if "migrate" in command else "perf" for command in commands]
    assert kinds == ["migrate", "perf"]


def test_a_failing_migration_of_the_reused_seed_fails_the_guard_without_measuring(nightly, tmp_path, monkeypatch):
    runner, commands = reuse_runner(nightly, tmp_path, monkeypatch, migrate_exit=1)

    result = runner.perf("medium")

    assert result.status == nightly.FAIL and "migrate" in result.detail
    assert len(commands) == 1


@pytest.mark.parametrize("comment", [None, "", "manual database", "nightly-seed scale=large seeded=yesterday"])
def test_foreign_or_broken_comments_are_no_stamp(nightly, comment):
    assert nightly.parse_seed_stamp(comment) is None


def test_seed_is_reused_only_for_the_same_scale_within_the_age_limit(nightly):
    now = datetime(2026, 11, 4, 2, 0, tzinfo=UTC)
    fresh = nightly.SeedStamp("large", now - timedelta(days=6, hours=23))
    stale = nightly.SeedStamp("large", now - timedelta(days=7, minutes=1))

    assert nightly.seed_is_fresh(fresh, "large", 7, now)
    assert not nightly.seed_is_fresh(stale, "large", 7, now)
    assert not nightly.seed_is_fresh(fresh, "medium", 7, now)
    assert not nightly.seed_is_fresh(None, "large", 7, now)


def test_pytest_detail_reads_the_last_result_line(nightly, tmp_path):
    log = tmp_path / "demo.log"
    log.write_text("collected 6 items\n...\n=========== 6 passed, 2 skipped in 61.52s (0:01:01) ===========\n")

    assert nightly.Runner.pytest_detail(log) == "6 passed, 2 skipped"


def test_perf_detail_names_slow_and_empty_cards(nightly, tmp_path):
    output = tmp_path / "perf-large.json"
    output.write_text(
        '{"limit": 2, "reports": ['
        '{"report": "general-key-figures", "median": 0.4, "passed": true, "record_numeric_visible": 5},'
        '{"report": "ban-overview", "median": 2.6, "passed": false, "record_numeric_visible": 0},'
        '{"report": "hybrid-pdf", "median": 1.1, "passed": true, "record_numeric_visible": 2}]}'
    )

    detail = nightly.Runner.perf_detail(output)

    assert detail.startswith("3 reports, slowest median 2.60 s (ban-overview)")
    assert "over 2 s: ban-overview" in detail
    assert "no published number: ban-overview" in detail


def run_script(tmp_path, *args):
    env = {**os.environ, "POSTGRES_HOST": "127.0.0.1", "POSTGRES_PORT": "1", "HOME": str(tmp_path)}
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--state-dir", str(tmp_path / "state"), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_guards_report_a_missing_database_as_skipped_and_still_summarise(tmp_path):
    completed = run_script(tmp_path, "perf-medium", "demo", "docs-screens")

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert completed.stdout.count("skipped: no database") >= 3
    assert "== nightly guards ==" in completed.stdout
    for name in ("perf-medium", "demo", "docs-screens"):
        assert f"{name}" in completed.stdout.split("== nightly guards ==")[1]


def test_fail_on_skip_makes_a_database_less_run_red(tmp_path):
    completed = run_script(tmp_path, "--fail-on-skip", "perf-medium")

    assert completed.returncode == 1, completed.stdout + completed.stderr


def test_unknown_guard_is_rejected_before_anything_runs(tmp_path):
    completed = run_script(tmp_path, "perf-huge")

    assert completed.returncode == 2
    assert "unknown guard" in completed.stderr


def test_make_target_passes_the_parameters_through():
    # Without the outer make variables a nested make would print directory lines.
    env = {key: value for key, value in os.environ.items() if not key.startswith("MAKE")}
    completed = subprocess.run(
        ["make", "-n", "nightly-guards", "NIGHTLY_GUARDS=perf-medium docs-screens", "NIGHTLY_SEED_MAX_AGE_DAYS=3"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "scripts/nightly_guards.py" in completed.stdout
    assert "--seed-max-age-days 3" in completed.stdout
    assert completed.stdout.rstrip().endswith("perf-medium docs-screens")


def test_relative_interpreter_paths_become_absolute(nightly):
    """A relative PYTHON= value must survive the snapshot's other working directory."""
    assert nightly.resolve_python("bin/python") == str(ROOT / "bin/python")
    assert nightly.resolve_python("/usr/bin/python3") == "/usr/bin/python3"
    assert nightly.resolve_python(sys.executable) == sys.executable
    assert nightly.resolve_python("python3").startswith("/")


class FakeCursor:
    def __init__(self, existing):
        self.existing = existing
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, statement, params=None):
        self.statements.append(str(statement))

    def fetchone(self):
        return (1,) if self.existing else None


class FakeConnection:
    def __init__(self, existing):
        self.cursor_object = FakeCursor(existing)

    def cursor(self):
        return self.cursor_object


def test_missing_e2e_database_is_created_once(nightly):
    missing = FakeConnection(existing=False)
    present = FakeConnection(existing=True)

    assert nightly.ensure_database(missing, "anlaufstelle_e2e") is True
    assert any("CREATE DATABASE" in statement for statement in missing.cursor_object.statements)
    assert nightly.ensure_database(present, "anlaufstelle_e2e") is False
    assert not any("CREATE DATABASE" in statement for statement in present.cursor_object.statements)


def fake_strip_list(monkeypatch, paths=()):
    module = types.ModuleType("verify_release_test_guard")
    module.parse_stripped_paths_from_build_release = lambda path: list(paths)
    monkeypatch.setitem(sys.modules, "verify_release_test_guard", module)


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True)


def test_public_snapshot_holds_tracked_files_only_and_no_env_file(nightly, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / ".gitignore").write_text(".env\n")
    (repo / "tracked.py").write_text("X = 1\n")
    (repo / "stripped.py").write_text("Y = 1\n")
    git(repo, "add", ".gitignore", "tracked.py", "stripped.py")
    git(repo, "commit", "-q", "-m", "init")
    (repo / "untracked.py").write_text("Z = 1\n")  # not part of what a release would contain
    (repo / ".env").write_text("SECRET_KEY=do-not-copy\n")
    monkeypatch.setattr(nightly, "ROOT", repo)
    monkeypatch.setattr(nightly, "SANITIZER", tmp_path / "absent-sanitizer.py")  # As in the public tree.
    fake_strip_list(monkeypatch, ["stripped.py"])
    snapshot = tmp_path / "state" / "public-tree"

    stripped = nightly.Runner.build_public_snapshot(snapshot)

    assert stripped == 1
    assert (snapshot / "tracked.py").is_file()
    assert not (snapshot / "untracked.py").exists() and not (snapshot / "stripped.py").exists()
    assert not (snapshot / ".env").exists()
    assert "do-not-copy" not in "".join(p.read_text() for p in snapshot.rglob("*") if p.is_file())


def test_the_snapshot_can_take_the_head_commit_instead_of_the_working_tree(nightly, tmp_path, monkeypatch):
    """The export checks export exactly the committed candidate (Refs #3121)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "tracked.py").write_text("X = 1\n")
    (repo / "hidden.py").write_text("H = 1\n")
    git(repo, "add", "tracked.py", "hidden.py")
    git(repo, "commit", "-q", "-m", "init")
    (repo / "tracked.py").write_text("X = 2\n")  # uncommitted change
    (repo / "hidden.py").write_text("H = 2\n")
    git(repo, "update-index", "--skip-worktree", "hidden.py")  # invisible to git status
    monkeypatch.setattr(nightly, "ROOT", repo)
    fake_strip_list(monkeypatch, [])
    head = tmp_path / "head"
    nightly.Runner.build_public_snapshot(head, from_head=True)
    assert (head / "tracked.py").read_text() == "X = 1\n"
    assert (head / "hidden.py").read_text() == "H = 1\n"
    worktree = tmp_path / "worktree"
    nightly.Runner.build_public_snapshot(worktree)
    assert (worktree / "tracked.py").read_text() == "X = 2\n"  # the nightly guards keep the working tree


@pytest.mark.parametrize("link", [True, False])
def test_build_artefacts_are_linked_into_the_snapshot_only_on_request(nightly, tmp_path, monkeypatch, link):
    """The nightly snapshot reuses the dev tree's build; the export checks install their own (Refs #3121)."""
    repo = tmp_path / "repo"
    (repo / "node_modules").mkdir(parents=True)
    (repo / "src/static/css").mkdir(parents=True)
    (repo / "src/static/css/styles.css").write_text("body{}\n")
    git(repo, "init", "-q")
    (repo / "src/static/css/input.css").write_text("@import 'tailwindcss';\n")
    git(repo, "add", "src/static/css/input.css")
    git(repo, "commit", "-q", "-m", "init")
    monkeypatch.setattr(nightly, "ROOT", repo)
    fake_strip_list(monkeypatch, [])
    snapshot = tmp_path / "state" / "public-tree"

    nightly.Runner.build_public_snapshot(snapshot, link_build_artifacts=link)

    for relative in ("node_modules", "src/static/css/styles.css"):
        assert (snapshot / relative).is_symlink() is link, relative
        assert (snapshot / relative).exists() is link, relative


def test_public_run_takes_its_environment_at_run_time_with_the_test_settings(nightly, tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("DJANGO_SETTINGS_MODULE=anlaufstelle.settings.prod\nFROM_DOTENV=yes\n")
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\nDJANGO_SETTINGS_MODULE = "anlaufstelle.settings.test"\n'
    )
    monkeypatch.setattr(nightly, "ROOT", tmp_path)
    monkeypatch.delenv("FROM_DOTENV", raising=False)
    monkeypatch.setenv("FROM_PROCESS", "yes")

    env = nightly.public_run_env(snapshot)

    assert env["DJANGO_SETTINGS_MODULE"] == "anlaufstelle.settings.test"  # not the prod value of .env
    assert env["FROM_DOTENV"] == "yes" and env["FROM_PROCESS"] == "yes"
    assert not (snapshot / ".env").exists()


def public_skips_command(nightly, tmp_path, monkeypatch):
    """The pytest command the ``public-skips`` guard runs, captured without starting a suite."""
    args = argparse.Namespace(
        python=sys.executable, state_dir=str(tmp_path), seed_max_age_days=7, perf_limit=2, perf_runs=1
    )
    runner = nightly.Runner(args)
    commands = []

    def fake_run(command, log, **kwargs):
        commands.append(command)
        log.write_text("")
        return 0

    strip_list = tmp_path / "build-release.sh"
    strip_list.write_text("")
    monkeypatch.setattr(nightly, "BUILD_RELEASE", strip_list)
    monkeypatch.setattr(nightly, "maintenance_connection", MaintenanceConnectionStub)
    monkeypatch.setattr(nightly, "public_run_env", lambda snapshot: {})
    monkeypatch.setattr(runner, "build_public_snapshot", staticmethod(lambda snapshot: 0))
    monkeypatch.setattr(runner, "commit_snapshot", staticmethod(lambda snapshot: None))
    monkeypatch.setattr(runner, "run", fake_run)
    monkeypatch.setattr(runner, "lock", contextlib.nullcontext)
    runner.public_skips()
    return next(command for command in commands if "pytest" in command)


def test_the_public_skip_guard_does_not_stop_at_the_first_failure(nightly, tmp_path, monkeypatch):
    """A run with two broken tests must name both, so one night shows every failure of the public profile."""
    command = public_skips_command(nightly, tmp_path, monkeypatch)

    assert "-x" not in command and "--exitfirst" not in command
    assert not any(part.startswith("--maxfail") for part in command)
    project = tmp_path / "project"
    project.mkdir()
    (project / "test_two_failures.py").write_text("def test_a():\n    assert 0\n\ndef test_b():\n    assert 0\n")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:django",
            "--rootdir",
            str(project),
            str(project),
        ]
        + [part for part in command if part == "-rs"],
        capture_output=True,
        text=True,
        cwd=project,
    )
    assert "2 failed" in result.stdout


PACKAGE_FILES = [
    "Makefile",
    "scripts/nightly_guards.py",
    "scripts/check_statistics_performance.py",
    "docs/dev/contributor-tools.md",
]


@pytest.mark.parametrize("relative", PACKAGE_FILES)
def test_shipped_files_name_no_internal_release_wave(relative):
    """Public files describe the failures they guard against, not the internal wave they happened in."""
    path = ROOT / relative
    if not path.exists():  # docs/dev/ is not part of the public tree
        return
    assert not re.search(r"[Ww]ave [A-Z]\b|Welle [A-Z]\b", path.read_text())


def test_the_database_prefix_keeps_worktrees_from_reseeding_each_other(nightly, tmp_path, monkeypatch):
    runner, commands = reuse_runner(nightly, tmp_path, monkeypatch, migrate_exit=0, db_prefix="branch_x")
    seen = []
    monkeypatch.setattr(nightly, "database_exists", lambda connection, database: False)
    monkeypatch.setattr(runner, "seed_stamp", lambda connection, database: seen.append(database) or None)
    monkeypatch.setattr(runner, "rebuild_seed", lambda connection, database, scale, log: seen.append(database) or 0)
    envs = []
    monkeypatch.setattr(runner, "run", lambda command, log, env=None, **kw: envs.append(env) or 0)

    runner.perf("medium")

    assert seen == ["branch_x_medium", "branch_x_medium"]
    assert envs[-1]["POSTGRES_DB"] == "branch_x_medium"


def test_the_database_prefix_defaults_to_the_shared_name_and_rejects_unsafe_values(nightly):
    parser_args = nightly.parse_args([])
    assert parser_args.db_prefix == "anlaufstelle_nightly"
    with pytest.raises(SystemExit):
        nightly.parse_args(["--db-prefix", "x; DROP DATABASE postgres"])


class RecordingCursor:
    def __init__(self, statements):
        self.statements = statements

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, params=None):
        self.statements.append(repr(query))


class RecordingConnection(MaintenanceConnectionStub):
    def __init__(self):
        self.statements = []

    def cursor(self):
        return RecordingCursor(self.statements)


def build_runner(nightly, tmp_path, monkeypatch, *, stamp, exists):
    runner, _ = reuse_runner(nightly, tmp_path, monkeypatch, migrate_exit=0)
    monkeypatch.setattr(runner, "seed_stamp", lambda connection, database: stamp)
    monkeypatch.setattr(nightly, "database_exists", lambda connection, database: exists)
    rebuilt = []
    monkeypatch.setattr(runner, "rebuild_seed", lambda connection, database, scale, log: rebuilt.append(database) or 0)
    return runner, rebuilt


def test_a_foreign_database_of_the_same_name_is_never_dropped(nightly, tmp_path, monkeypatch):
    runner, rebuilt = build_runner(nightly, tmp_path, monkeypatch, stamp=None, exists=True)

    result = runner.perf("medium")

    assert result.status == nightly.FAIL
    assert "anlaufstelle_nightly_medium" in result.detail and "NIGHTLY_DB_PREFIX" in result.detail
    assert "not created by the nightly guards" in result.detail
    assert rebuilt == []  # nothing was dropped or rebuilt


def test_a_stale_database_with_a_nightly_stamp_is_rebuilt_as_before(nightly, tmp_path, monkeypatch):
    stale = nightly.SeedStamp("medium", datetime.now(UTC) - timedelta(days=30), "", "000000000000")
    runner, rebuilt = build_runner(nightly, tmp_path, monkeypatch, stamp=stale, exists=True)

    result = runner.perf("medium")

    assert rebuilt == ["anlaufstelle_nightly_medium"] and result.status == nightly.PASS


def test_a_missing_database_is_built(nightly, tmp_path, monkeypatch):
    runner, rebuilt = build_runner(nightly, tmp_path, monkeypatch, stamp=None, exists=False)

    assert runner.perf("medium").status == nightly.PASS
    assert rebuilt == ["anlaufstelle_nightly_medium"]


def test_a_rebuild_stamps_the_database_before_the_long_seed_so_an_aborted_run_stays_recognisable(
    nightly, tmp_path, monkeypatch
):
    runner, _ = reuse_runner(nightly, tmp_path, monkeypatch, migrate_exit=0)
    connection = RecordingConnection()
    order = []
    monkeypatch.setattr(runner, "run", lambda command, log, **kw: order.append("run " + command[-1]) or 0)
    monkeypatch.setattr(runner, "write_stamp", lambda conn, database, stamp: order.append(f"stamp {stamp.seeded.year}"))

    assert runner.rebuild_seed(connection, "anlaufstelle_nightly_medium", "medium", tmp_path / "seed.log") == 0

    assert "DROP DATABASE" in connection.statements[0] and "CREATE DATABASE" in connection.statements[1]
    # first an epoch stamp (never fresh, but ours), then migrate and seed, then the real stamp
    assert order[0] == "stamp 1970" and order[1].startswith("run") and order[-1].startswith("stamp 20")
    assert order[-1] != "stamp 1970"


def test_the_epoch_stamp_of_an_aborted_rebuild_is_recognised_but_never_fresh(nightly):
    epoch = nightly.SeedStamp("large", datetime(1970, 1, 1, tzinfo=UTC))

    parsed = nightly.parse_seed_stamp(epoch.render())

    assert parsed == epoch
    assert not nightly.seed_is_fresh(parsed, "large", 7)


#: Reached by the seed's imports but without influence on its data, with the reason.
#: What these modules import themselves is not followed.
WITHOUT_SEED_INFLUENCE = {
    "src/core/views/": "request handling: a redirect check of the sudo mode, a permission check of the offline bundle",
    "src/core/nav.py": "menu entries, read by the offline bundle",
    "src/core/checks.py": "system checks of the settings, registered by the app",
}


def imported_core_modules(path):
    """Dotted names of every ``core.*`` module a file imports (also relative and function-level imports)."""
    package = path.relative_to(ROOT / "src").parent.parts
    names = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            parent = package[: len(package) - node.level + 1] if node.level else ()
            module = ".".join([*parent, *filter(None, [node.module])])
            names.add(module)
            names.update(f"{module}.{alias.name}" for alias in node.names)
    return {name for name in names if name.split(".")[0] == "core"}


def module_files(dotted):
    """The file of a module and those of the packages around it, which Python imports first."""
    parts = dotted.split(".")
    for end in range(1, len(parts) + 1):
        base = ROOT.joinpath("src", *parts[:end])
        yield from (path for path in (base.with_suffix(".py"), base / "__init__.py") if path.is_file())


def seed_import_closure():
    """Every module the seed reaches, directly or through others, mapped to the module that imports it."""
    # The app registers the signal receivers, which run on every save of the seed.
    queue = [ROOT / "src/core/management/commands/seed.py", ROOT / "src/core/apps.py"]
    queue += sorted((ROOT / "src/core/seed").glob("*.py"))
    importers = dict.fromkeys(queue, "")
    while queue:
        source = queue.pop()
        relative = source.relative_to(ROOT).as_posix()
        if relative.startswith(tuple(WITHOUT_SEED_INFLUENCE)):
            continue
        for dotted in imported_core_modules(source):
            for path in module_files(dotted):
                if path not in importers:
                    importers[path] = relative
                    queue.append(path)
    return {path.relative_to(ROOT).as_posix(): importer for path, importer in importers.items()}


def test_the_seed_code_hash_covers_every_core_module_the_seed_imports(nightly):
    """Keeps SEED_CODE_GLOBS honest: a module the seed reaches, also through others, must be hashed too."""
    reached = seed_import_closure()
    # Known indirect ones; without them the walk would prove nothing.
    assert {"src/core/services/case/state_contract.py", "src/core/forms/knowledge.py"} <= reached.keys()
    covered = {path.relative_to(ROOT).as_posix() for glob in nightly.SEED_CODE_GLOBS for path in ROOT.glob(glob)}
    missing = {
        path: importer
        for path, importer in reached.items()
        if path not in covered and not path.startswith(tuple(WITHOUT_SEED_INFLUENCE))
    }
    assert not missing, f"imported by the seed but not in SEED_CODE_GLOBS: {missing}"


@pytest.mark.parametrize("prefix", WITHOUT_SEED_INFLUENCE)
def test_every_exception_of_the_seed_code_hash_is_still_needed(nightly, prefix):
    assert any(path.startswith(prefix) for path in seed_import_closure())
    assert not any(glob.startswith(prefix) for glob in nightly.SEED_CODE_GLOBS)
