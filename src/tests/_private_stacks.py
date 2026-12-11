"""Operator stacks kept under ``dev-ops/deploy/``, discovered from the tree.

The release build strips ``dev-ops/``, and the names of such stacks must not
appear in released files. Tests therefore derive them here; a published tree
simply has none (Refs #3232).
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def private_stack_files(pattern: str, root: Path = REPO_ROOT) -> tuple[str, ...]:
    """Repo-relative paths of the files matching ``dev-ops/deploy/*/<pattern>``."""
    if not (root / "dev-ops").exists():  # dev-ops/ is stripped from the public snapshot
        return ()
    return tuple(sorted(path.relative_to(root).as_posix() for path in root.glob(f"dev-ops/deploy/*/{pattern}")))


def private_stack_names(root: Path = REPO_ROOT) -> tuple[str, ...]:
    """Names of the stacks that ship a compose file of their own."""
    return tuple(path.split("/")[2] for path in private_stack_files("docker-compose.*.yml", root))


def private_stack_discovery_is_complete(root: Path = REPO_ROOT) -> bool:
    """A published tree has no such stack; a tree that has ``dev-ops/`` must discover one."""
    return bool(private_stack_names(root)) == (root / "dev-ops").is_dir()
