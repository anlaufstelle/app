"""The Gunicorn timeout default and the separate protection rewrite budget (Refs #3034).

The worker timeout defaults to 120 seconds. The cumulative budget of a
protection rewrite is its own setting: it used to be derived from
``GUNICORN_TIMEOUT``, so every stack keeps the budget it had before.
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml
from django.db import connection
from dotenv import dotenv_values

from anlaufstelle.settings import base
from core.services.dynamic_protection import interactive_configuration_rewrite
from tests._private_stacks import private_stack_discovery_is_complete, private_stack_files, private_stack_names

REPO_ROOT = Path(__file__).resolve().parents[2]
BUDGET = "DYNAMIC_PROTECTION_TIME_BUDGET_SECONDS"
# Compose file -> (env example of the stack, rewrite budget in seconds before #3034:
# a third of the worker timeout the stack shipped with).
STACKS = {
    "docker-compose.prod.yml": (".env.example", 10),
    "docker-compose.staging.yml": (".env.staging.example", 10),
    "docker-compose.demo.yml": (".env.demo.example", 15),
    "docker-compose.dev.yml": (".env.dev.example", 10),
    # Operator stacks under dev-ops/ kept 15 seconds; a published tree has none (Refs #3232).
    **{
        compose: (Path(compose).with_name(f".env.{name}.example").as_posix(), 15)
        for name, compose in zip(private_stack_names(), private_stack_files("docker-compose.*.yml"), strict=True)
    },
}


def _skip_stripped_stack(name: str) -> None:
    """Skip the stacks the release build strips from the public snapshot; production ships and stays checked."""
    if (REPO_ROOT / name).exists():
        return
    if name == "docker-compose.staging.yml":
        pytest.skip("docker-compose.staging.yml, .env.staging.example: stripped from the public snapshot")
    if name == "docker-compose.demo.yml":
        pytest.skip("docker-compose.demo.yml, .env.demo.example: stripped from the public snapshot")
    if name == "docker-compose.dev.yml":
        pytest.skip("docker-compose.dev.yml, .env.dev.example: stripped from the public snapshot")


def _web_environment(name: str) -> dict:
    _skip_stripped_stack(name)
    return yaml.safe_load((REPO_ROOT / name).read_text(encoding="utf-8"))["services"]["web"]["environment"]


def _compose_default(name: str, variable: str) -> str:
    match = re.fullmatch(rf"\$\{{{variable}:-(\d+)\}}", _web_environment(name)[variable])
    assert match, f"{name}: {variable} needs the form ${{{variable}:-<seconds>}}"
    return match.group(1)


def _budget_setting(monkeypatch, value: str | None) -> int:
    """Evaluate base.py with ``value`` in the environment; the configured settings stay untouched."""
    if value is None:
        monkeypatch.delenv(BUDGET, raising=False)
    else:
        monkeypatch.setenv(BUDGET, value)
    spec = importlib.util.spec_from_file_location("anlaufstelle.settings._budget_probe", base.__file__)
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    return probe.DYNAMIC_PROTECTION_TIME_BUDGET_SECONDS


def _statement_timeout_in_rewrite() -> str:
    with interactive_configuration_rewrite(), connection.cursor() as cursor:
        cursor.execute("SHOW statement_timeout")
        return cursor.fetchone()[0]


def _run_entrypoint(tmp_path: Path, value: str | None) -> list[str]:
    """Run the real entrypoint with stubbed ``python``/``gunicorn``; return the Gunicorn arguments."""
    (tmp_path / "python").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (tmp_path / "gunicorn").write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n', encoding="utf-8")
    for name in ("python", "gunicorn"):
        (tmp_path / name).chmod(0o755)
    env = {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}
    if value is not None:
        env["GUNICORN_TIMEOUT"] = value
    return subprocess.run(
        ["sh", str(REPO_ROOT / "docker-entrypoint.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout.splitlines()


@pytest.mark.architecture
@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, "120"), ("", "120"), ("45", "45")],
    ids=["unset", "empty", "operator-value"],
)
def test_entrypoint_hands_the_timeout_to_gunicorn(tmp_path, value, expected):
    arguments = _run_entrypoint(tmp_path, value)

    assert arguments[arguments.index("--timeout") + 1] == expected


@pytest.mark.architecture
def test_operator_stacks_are_discovered():
    assert private_stack_discovery_is_complete()


@pytest.mark.architecture
@pytest.mark.parametrize("name", STACKS)
def test_compose_web_service_defaults_the_timeout_to_120(name):
    assert _compose_default(name, "GUNICORN_TIMEOUT") == "120"


@pytest.mark.architecture
@pytest.mark.parametrize("name", STACKS)
def test_stack_keeps_its_rewrite_budget(monkeypatch, name):
    example, expected = STACKS[name]
    default = _compose_default(name, BUDGET)
    assert _budget_setting(monkeypatch, default) == expected

    # Copying the env example of the stack must not change the budget either.
    path = REPO_ROOT / example
    if path.exists():
        assert _budget_setting(monkeypatch, dotenv_values(path).get(BUDGET) or default) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, 10), ("", 10), ("0", 10), ("-1", 10), ("1", 1), ("45", 45)],
    ids=["unset", "empty", "zero", "negative", "smallest", "operator-value"],
)
def test_rewrite_budget_setting(monkeypatch, value, expected):
    assert _budget_setting(monkeypatch, value) == expected


@pytest.mark.django_db
@pytest.mark.postgres
@pytest.mark.parametrize("worker_timeout", ["60", "300"])
def test_rewrite_budget_ignores_the_worker_timeout(monkeypatch, worker_timeout):
    monkeypatch.setenv("GUNICORN_TIMEOUT", worker_timeout)

    assert _statement_timeout_in_rewrite() == "10s"


@pytest.mark.django_db
@pytest.mark.postgres
def test_rewrite_budget_follows_its_setting(settings):
    settings.DYNAMIC_PROTECTION_TIME_BUDGET_SECONDS = 15

    assert _statement_timeout_in_rewrite() == "15s"
