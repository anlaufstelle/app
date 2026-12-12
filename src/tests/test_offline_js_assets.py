"""Template and precache contracts for minified offline scripts."""

import re
from pathlib import Path

import pytest

from tests.test_offline_js_build import SOURCES

pytestmark = pytest.mark.architecture
ROOT = Path(__file__).resolve().parents[2]


def test_templates_and_precache_use_same_minified_core_in_order():
    expected = [f"js/{name}.min.js" for name in SOURCES]
    template_root = ROOT / "src/templates"
    expected_by_template = {
        "base.html": expected,
        "offline_base.html": expected,
        "admin/base.html": ["js/crypto.min.js", "js/sync-orchestrator.min.js"],
    }
    sw = (ROOT / "src/static/js/sw.js").read_text()
    shell = sw.split("const APP_SHELL = [", 1)[1].split("];", 1)[0]
    precached = set(re.findall(r'"/static/(js/[^" ]+\.js)"', shell))
    referenced = set()
    checked_templates = set()
    for template in template_root.rglob("*.html"):
        scripts = re.findall(r"<script[^>]+src=\"{% static '([^']+)' %}\"", template.read_text())
        for name in SOURCES:
            assert f"js/{name}.js" not in scripts, str(template)
        referenced.update(set(scripts) & set(expected))
        template_path = template.relative_to(template_root).as_posix()
        if template_path in expected_by_template:
            minified_core = [script for script in scripts if script in expected]
            assert minified_core == expected_by_template[template_path], str(template)
            checked_templates.add(template_path)
    assert checked_templates == set(expected_by_template)
    assert referenced == set(expected)
    assert precached & set(expected) == referenced
    assert not precached & {f"js/{name}.js" for name in SOURCES}
