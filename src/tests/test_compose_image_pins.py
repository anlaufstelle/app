"""Guards for the tag@sha256 image pins in compose files and Dockerfiles and their Dependabot coverage."""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.architecture

REPO_ROOT = Path(__file__).resolve().parents[2]
PINNED_IMAGE = re.compile(r"^\s*image:\s*(?P<ref>[^\s@#]+@sha256:[0-9a-f]{64})\s*$", re.MULTILINE)
FROM_LINE = re.compile(r"^FROM\s+(?:--\S+\s+)*(?P<ref>\S+@sha256:[0-9a-f]{64})(?=\s|$)", re.MULTILINE)


def pinned_refs(text: str, pattern: re.Pattern[str]) -> list[str]:
    return [match.group("ref") for match in pattern.finditer(text)]


def digests_by_image(files: dict[str, str]) -> dict[str, set[str]]:
    """Map ``name:tag`` to the set of digests used across the given compose file texts."""
    result: dict[str, set[str]] = {}
    for text in files.values():
        for ref in pinned_refs(text, PINNED_IMAGE):
            name, digest = ref.split("@", 1)
            result.setdefault(name, set()).add(digest)
    return result


def unpinned_base_images(dockerfile: str) -> list[str]:
    """Return the images of all ``FROM`` lines without a digest.

    Flags such as ``--platform`` may precede the image. An earlier stage of the same file and the
    empty image ``scratch`` have no digest to pin.
    """
    stages = {"scratch"}
    unpinned = []
    for line in dockerfile.splitlines():
        words = line.split()
        if not words or words[0].upper() != "FROM":
            continue
        image, *alias = [word for word in words[1:] if not word.startswith("--")]
        if image.lower() not in stages and not re.search(r"@sha256:[0-9a-f]{64}$", image):
            unpinned.append(image)
        if len(alias) == 2 and alias[0].upper() == "AS":
            stages.add(alias[1].lower())
    return unpinned


def _tracked_files(*patterns: str) -> dict[str, str]:
    try:
        listed = subprocess.run(
            ["git", "ls-files", *patterns],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout.split()
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        pytest.skip("not a git checkout (release snapshot)")
    return {name: (REPO_ROOT / name).read_text(encoding="utf-8") for name in listed}


def _compose_files() -> dict[str, str]:
    patterns = ["docker-compose*.yml"]
    if (REPO_ROOT / "dev-ops").exists():  # dev-ops/ is stripped from the public snapshot
        patterns.append("dev-ops/deploy/*/docker-compose*.yml")
    return _tracked_files(*patterns)


def test_digest_consistency_scanner_flags_diverging_pins() -> None:
    a = "image: node:24-alpine@sha256:" + "a" * 64
    b = "image: node:24-alpine@sha256:" + "b" * 64
    assert digests_by_image({"one.yml": a, "two.yml": a}) == {"node:24-alpine": {"sha256:" + "a" * 64}}
    assert len(digests_by_image({"one.yml": a, "two.yml": b})["node:24-alpine"]) == 2


def test_same_image_has_one_digest_in_every_compose_file() -> None:
    files = _compose_files()
    assert files, "no compose files found"
    diverging = {name: sorted(digests) for name, digests in digests_by_image(files).items() if len(digests) > 1}
    assert diverging == {}


DIGEST = "@sha256:" + "a" * 64


@pytest.mark.parametrize("flag", ["", "--platform=linux/amd64 ", "--platform=${BUILDPLATFORM:-linux} "])
def test_base_image_scanner_requires_a_digest_with_and_without_a_platform(flag: str) -> None:
    pinned = f"FROM {flag}golang:1.27-alpine{DIGEST} AS build\n"
    assert pinned_refs(pinned, FROM_LINE) == [f"golang:1.27-alpine{DIGEST}"]
    assert unpinned_base_images(pinned) == []
    assert unpinned_base_images(f"FROM {flag}golang:1.27-alpine AS build\n") == ["golang:1.27-alpine"]


def test_base_image_scanner_accepts_only_earlier_stages_without_a_digest() -> None:
    stages = f"FROM --platform=linux/amd64 golang:1.27{DIGEST} AS Build\nFROM --platform=linux/arm64 build AS final\n"
    assert unpinned_base_images(stages + "FROM final\nFROM scratch\n") == []
    assert unpinned_base_images("FROM later\n" + stages.replace("final", "later")) == ["later"]


def test_every_dockerfile_base_image_has_a_digest() -> None:
    dockerfiles = _tracked_files("Dockerfile", "*/Dockerfile")
    assert "Dockerfile" in dockerfiles
    assert {name: found for name, text in dockerfiles.items() if (found := unpinned_base_images(text))} == {}
    for name, text in dockerfiles.items():
        lines = [line for line in text.splitlines() if line.startswith("FROM ") and "@sha256:" in line]
        assert len(pinned_refs(text, FROM_LINE)) == len(lines), name


def test_local_compose_node_image_matches_dockerfile_node_stage() -> None:
    dockerfile = pinned_refs((REPO_ROOT / "Dockerfile").read_text(encoding="utf-8"), FROM_LINE)
    node_refs = [ref for ref in dockerfile if ref.startswith("node:")]
    assert node_refs, "Dockerfile has no pinned node stage"
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert node_refs[0] in pinned_refs(compose, PINNED_IMAGE)


def _dependabot_ecosystems() -> dict[str, set[str]]:
    config = yaml.safe_load((REPO_ROOT / ".github/dependabot.yml").read_text(encoding="utf-8"))
    ecosystems: dict[str, set[str]] = {}
    for entry in config["updates"]:
        directories = entry.get("directories") or [entry["directory"]]
        ecosystems.setdefault(entry["package-ecosystem"], set()).update(directories)
    return ecosystems


def test_dependabot_watches_the_directories_of_all_pinned_compose_files() -> None:
    if not (REPO_ROOT / ".github/dependabot.yml").exists():
        pytest.skip("dependabot.yml is not part of the release snapshot")
    directories = {"/" + str(Path(name).parent) if Path(name).parent != Path(".") else "/" for name in _compose_files()}
    watched = _dependabot_ecosystems().get("docker-compose", set())
    assert directories <= watched, f"unwatched compose directories: {sorted(directories - watched)}"


DIGEST_ECOSYSTEMS = {"docker", "docker-compose"}


def digest_update_groups(config: dict) -> dict[str, set[str]]:
    """Map each digest-bearing ecosystem entry (``ecosystem@directory``) to its multi-ecosystem group.

    An entry without a declared group (or whose group is missing from the top-level
    ``multi-ecosystem-groups``, or which lacks the required ``patterns``) maps to the empty string:
    Dependabot would then open a separate pull request for it.
    """
    declared = set(config.get("multi-ecosystem-groups") or {})
    result: dict[str, set[str]] = {}
    for entry in config["updates"]:
        if entry["package-ecosystem"] not in DIGEST_ECOSYSTEMS:
            continue
        group = entry.get("multi-ecosystem-group")
        grouped = group in declared and bool(entry.get("patterns"))
        for directory in entry.get("directories") or [entry["directory"]]:
            result.setdefault(group if grouped else "", set()).add(f"{entry['package-ecosystem']}@{directory}")
    return result


def test_digest_update_groups_flags_separate_ecosystem_updates() -> None:
    # Review case: a node digest bump in the Dockerfile PR and one in the compose PR arrive separately,
    # so the equality guards above would fail on each of them.
    separate = {
        "updates": [
            {"package-ecosystem": "docker", "directory": "/"},
            {"package-ecosystem": "docker-compose", "directories": ["/", "/dev-ops/deploy/example"]},
        ]
    }
    assert set(digest_update_groups(separate)) == {""}
    undeclared = {
        "updates": [
            {"package-ecosystem": "docker", "directory": "/", "multi-ecosystem-group": "x", "patterns": ["*"]},
        ]
    }
    assert set(digest_update_groups(undeclared)) == {""}
    no_patterns = {
        "multi-ecosystem-groups": {"x": {"schedule": {"interval": "weekly"}}},
        "updates": [{"package-ecosystem": "docker", "directory": "/", "multi-ecosystem-group": "x"}],
    }
    assert set(digest_update_groups(no_patterns)) == {""}


def test_digest_update_groups_accepts_one_shared_group() -> None:
    grouped = {
        "multi-ecosystem-groups": {"base-images": {"schedule": {"interval": "weekly"}}},
        "updates": [
            {
                "package-ecosystem": "docker",
                "directory": "/",
                "multi-ecosystem-group": "base-images",
                "patterns": ["*"],
            },
            {
                "package-ecosystem": "docker-compose",
                "directories": ["/", "/dev-ops/deploy/example"],
                "multi-ecosystem-group": "base-images",
                "patterns": ["*"],
            },
        ],
    }
    assert digest_update_groups(grouped) == {
        "base-images": {"docker@/", "docker-compose@/", "docker-compose@/dev-ops/deploy/example"}
    }


def test_dependabot_updates_all_digest_pins_in_one_pull_request() -> None:
    if not (REPO_ROOT / ".github/dependabot.yml").exists():
        pytest.skip("dependabot.yml is not part of the release snapshot")
    config = yaml.safe_load((REPO_ROOT / ".github/dependabot.yml").read_text(encoding="utf-8"))
    groups = digest_update_groups(config)
    assert len(groups) == 1 and "" not in groups, f"digest updates arrive in separate pull requests: {groups}"
