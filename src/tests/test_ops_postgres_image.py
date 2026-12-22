"""The recipe in deploy/postgres/Dockerfile verifies its download in every builder (Refs #3379).

The build step runs here with stub tools: no network, no Docker.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture

RECIPE = Path(__file__).resolve().parents[2] / "deploy/postgres/Dockerfile"
PAYLOAD = b"source archive"


def _instructions() -> str:
    lines = RECIPE.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.startswith("#"))


def _build_step(tmp_path: Path, checksum: str, **target: str) -> tuple[int, list[str]]:
    """Run the shell step of the compile stage; returns its exit code and the calls of tar and go."""
    steps = re.findall(r"^RUN (.*?)(?<!\\)$", _instructions(), re.MULTILINE | re.DOTALL)
    assert len(steps) == 1, "download, check and build belong into one instruction"
    archive, log, tools = tmp_path / "gosu.tar.gz", tmp_path / "calls.log", tmp_path / "bin"
    script = steps[0].replace("\\\n", " ").replace("/tmp/gosu.tar.gz", str(archive))  # noqa: S108
    tools.mkdir()
    log.touch()
    (tmp_path / "payload").write_bytes(PAYLOAD)
    stubs = {
        "wget": f'cp "{tmp_path}/payload" "{archive}"',
        "tar": f'echo tar >> "{log}"',
        "go": f'echo "go GOOS=$GOOS GOARCH=$GOARCH" >> "{log}"',
    }
    for name, body in stubs.items():
        (tools / name).write_text(f"#!/bin/sh\n{body}\n")
        (tools / name).chmod(0o755)
    env = {"PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "GOSU_VERSION": "1", "GOSU_SHA256": checksum, **target}
    result = subprocess.run(  # noqa: S603
        ["/bin/sh", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, check=False, timeout=30
    )
    return result.returncode, log.read_text().splitlines()


def test_the_classic_builder_can_read_the_recipe_and_skips_no_check():
    """It sets no BUILDPLATFORM and ignores ``ADD --checksum`` without a message."""
    recipe = _instructions()
    assert recipe.startswith("FROM --platform=${BUILDPLATFORM:-linux} golang:")
    assert not re.search(r"^ADD ", recipe, re.MULTILINE)
    assert re.search(r"^ENV GOSU_SHA256=[0-9a-f]{64}$", recipe, re.MULTILINE)
    assert re.search(r"^ARG TARGETOS$", recipe, re.MULTILINE) and re.search(r"^ARG TARGETARCH$", recipe, re.MULTILINE)


def test_a_tampered_archive_stops_the_build_before_unpacking(tmp_path):
    code, calls = _build_step(tmp_path, "0" * 64)
    assert code != 0
    assert calls == []


@pytest.mark.parametrize("arch", ["arm64", ""])
def test_the_expected_archive_is_compiled_for_the_target(tmp_path, arch):
    """An empty value (classic builder) lets Go compile for the host."""
    system = "linux" if arch else ""
    checksum = hashlib.sha256(PAYLOAD).hexdigest()
    code, calls = _build_step(tmp_path, checksum, TARGETOS=system, TARGETARCH=arch)
    assert code == 0
    assert calls == ["tar", f"go GOOS={system} GOARCH={arch}"]
