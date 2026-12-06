"""Third-party works inside shipped files have their own inventory row.

``chart.min.js`` compiles ``@kurkle/color`` into its build, and the templates
embed Heroicons outline paths inline. ``scripts/verify_vendor_js_sync.py`` must
require both in ``THIRDPARTY-LICENSES.md``; these tests run it on a mirrored
tree like ``test_vendor_js_sync_guard.py``.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

from tests.test_vendor_js_sync_guard import REPO_ROOT, VENDOR_REL, _edit_table, _mirror_repo, _run

pytestmark = pytest.mark.architecture

COLOR_LICENSE = "src/static/js/licenses/LICENSE-kurkle-color.txt"
COLOR_LOCK_ENTRY = '"node_modules/@kurkle/color": {\n      "version": "{version}"'
TEMPLATES_TOKEN = ", inline SVG paths in `src/templates/**/*.html`"


def _bundled_version() -> str:
    text = (REPO_ROOT / VENDOR_REL / "chart.min.js").read_text(encoding="utf-8")
    versions = re.findall(r"@kurkle/color v(\d+\.\d+\.\d+)", text)
    assert len(versions) == 1, versions
    return versions[0]


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(f"_bundled_test_{name}", REPO_ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(REPO_ROOT / "scripts"))
        sys.modules.pop(spec.name, None)
    return module


def test_real_inventory_lists_the_color_library_with_banner_and_lock_version() -> None:
    version = _bundled_version()
    lock = json.loads((REPO_ROOT / "package-lock.json").read_text(encoding="utf-8"))
    assert lock["packages"]["node_modules/@kurkle/color"]["version"] == version
    table = (REPO_ROOT / "THIRDPARTY-LICENSES.md").read_text(encoding="utf-8")
    assert (
        f"| @kurkle/color | {version} | MIT | <https://github.com/kurkle/color> | "
        f"bundled in `src/static/js/chart.min.js` | `{COLOR_LICENSE}` |"
    ) in table.splitlines()
    assert "Jukka Kurkela" in (REPO_ROOT / COLOR_LICENSE).read_text(encoding="utf-8")


def test_missing_color_library_row_is_detected(tmp_path: Path) -> None:
    mirror = _mirror_repo(tmp_path / "repo")
    table = mirror / "THIRDPARTY-LICENSES.md"
    lines = table.read_text(encoding="utf-8").splitlines()
    table.write_text("\n".join(line for line in lines if not line.startswith("| @kurkle/color")), encoding="utf-8")
    result = _run(mirror)
    assert result.returncode == 1
    assert "row for @kurkle/color missing" in result.stderr


def test_missing_color_library_license_text_is_detected(tmp_path: Path) -> None:
    mirror = _mirror_repo(tmp_path / "repo")
    (mirror / COLOR_LICENSE).unlink()
    result = _run(mirror)
    assert result.returncode == 1
    assert f"license text missing or empty: {COLOR_LICENSE}" in result.stderr


def test_color_library_license_clause_removed_is_detected(tmp_path: Path) -> None:
    clause = "The above copyright notice and this permission notice shall be included"
    mirror = _mirror_repo(tmp_path / "repo", mutate={COLOR_LICENSE: f"{clause}\x00Removed"})
    result = _run(mirror)
    assert result.returncode == 1
    assert f"{COLOR_LICENSE}: license text differs from the verified upstream text" in result.stderr


def test_lock_version_other_than_the_bundled_banner_is_detected(tmp_path: Path) -> None:
    version = _bundled_version()
    entry = COLOR_LOCK_ENTRY.replace("{version}", version)
    mirror = _mirror_repo(
        tmp_path / "repo", mutate={"package-lock.json": f"{entry}\x00{entry.replace(version, '0.0.1')}"}
    )
    result = _run(mirror)
    assert result.returncode == 1
    assert f"@kurkle/color: chart.min.js bundles v{version}, package-lock.json locks v0.0.1" in result.stderr


def test_bundled_banner_other_than_the_inventory_row_is_detected(tmp_path: Path) -> None:
    version = _bundled_version()
    mirror = _mirror_repo(
        tmp_path / "repo",
        mutate={str(VENDOR_REL / "chart.min.js"): f"@kurkle/color v{version}\x00@kurkle/color v9.9.9"},
    )
    result = _run(mirror)
    assert result.returncode == 1
    assert f"@kurkle/color version is '{version}', expected '9.9.9'" in result.stderr


def test_missing_bundled_banner_is_detected(tmp_path: Path) -> None:
    version = _bundled_version()
    mirror = _mirror_repo(
        tmp_path / "repo",
        mutate={str(VENDOR_REL / "chart.min.js"): f"@kurkle/color v{version}\x00color"},
    )
    result = _run(mirror)
    assert result.returncode == 1
    assert "@kurkle/color: no version banner in chart.min.js" in result.stderr


def test_heroicons_row_without_the_templates_is_detected(tmp_path: Path) -> None:
    mirror = _mirror_repo(tmp_path / "repo")
    _edit_table(mirror, TEMPLATES_TOKEN, ", `src/templates/auth/login.html`")
    result = _run(mirror)
    assert result.returncode == 1
    assert "Heroicons path 'src/templates/**/*.html' missing" in result.stderr
    assert "Heroicons path 'src/templates/auth/login.html' unexpected" in result.stderr


def test_guard_and_sync_map_name_the_same_bundled_libraries() -> None:
    """The SBOM reads ``bundled`` from the sync map; the license guard keeps its own banner patterns."""
    guard = _load_script("verify_vendor_js_sync")
    sync = _load_script("sync_vendor_js")
    in_guard = {(lib.vendored_filename, b.package) for lib in guard.VENDOR_LIBS for b in lib.bundled}
    in_sync = {(entry.vendored_filename, name) for entry in sync.SYNC_MAP for name in entry.bundled}
    assert in_guard == in_sync == {("chart.min.js", "@kurkle/color")}
