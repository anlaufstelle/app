"""Architectural boundaries of the protected reporting pipeline."""

import ast
from importlib.util import resolve_name
from pathlib import Path

REPORTING = Path("src/core/reporting")
DASHBOARD = "core.services.dashboard"
DASHBOARD_DATA_SOURCES = {
    f"{DASHBOARD}.statistics.get_statistics",
    f"{DASHBOARD}.get_sample_report_1_statistics_hybrid",
}


def _module_imports(source, package=None):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level and package:
                module = resolve_name("." * node.level + module, package)
            if module:
                yield from ((node.lineno, f"{module}.{alias.name}") for alias in node.names)
        elif isinstance(node, ast.Import):
            yield from ((node.lineno, alias.name) for alias in node.names)


def _package_of(path):
    return ".".join(path.relative_to("src").parent.parts)


def _dashboard_imports(source, package=None):
    for line, path in _module_imports(source, package):
        if (path == DASHBOARD or path.startswith(f"{DASHBOARD}.")) and path not in DASHBOARD_DATA_SOURCES:
            yield line, path


def test_reporting_only_imports_dashboard_data_sources():
    sources = list(REPORTING.rglob("*.py"))
    assert sources
    violations = [
        f"{source}:{line} {imported}"
        for source in sources
        for line, imported in _dashboard_imports(source.read_text(), _package_of(source))
    ]
    assert not violations, "\n".join(violations)


def test_dashboard_import_guard_checks_module_and_function_imports():
    violations = list(
        _dashboard_imports(
            "from core.services import dashboard\n"
            "def query():\n"
            "    from core.services.dashboard.statistics import get_statistics, PERSONS_KEY\n"
            "    import core.services.dashboard.disclosure\n"
        )
    )
    assert violations == [
        (1, "core.services.dashboard"),
        (3, "core.services.dashboard.statistics.PERSONS_KEY"),
        (4, "core.services.dashboard.disclosure"),
    ]


def test_dashboard_import_guard_resolves_relative_imports():
    assert _package_of(REPORTING / "backends" / "example.py") == "core.reporting.backends"
    source = "from ...services.dashboard import disclosure\nfrom ..export import render_dataset_export\n"
    violations = list(_dashboard_imports(source, _package_of(REPORTING / "backends" / "example.py")))
    assert violations == [(1, "core.services.dashboard.disclosure")]


# The report configuration page lists column names to choose from; it renders no report data.
COLUMN_NAME_PAGES = {Path("src/core/views/config/reports.py")}


def test_preview_and_renderers_use_projected_columns():
    views = sorted(Path("src/core/views").rglob("*.py"))
    assert Path("src/core/views/statistics.py") in views
    paths = [REPORTING / "export.py", REPORTING / "pdf.py", *(path for path in views if path not in COLUMN_NAME_PAGES)]
    assert COLUMN_NAME_PAGES <= set(views)
    trees = {path: ast.parse(path.read_text()) for path in paths}
    assert all(tree.body for tree in trees.values())
    violations = [
        f"{path}:{node.lineno}"
        for path, tree in trees.items()
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get_field_specs"
    ]
    assert not violations, "\n".join(violations)


def _definition_coupling(directory):
    modules = sorted(directory.glob("definition*.py"))
    assert {"definition.py", "definition_engine.py"} <= {path.name for path in modules}
    downstream = tuple(
        f"core.reporting.{name}"
        for name in ("backends", "disclosure", "export", "external_report", "pdf", "presentation", "registry")
    ) + ("core.views",)
    for module in modules:
        source = module.read_text(encoding="utf-8")
        for line, path in _module_imports(source, "core.reporting"):
            if any(path == prefix or path.startswith(f"{prefix}.") for prefix in downstream):
                yield f"{module.name}:{line} imports {path}"
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Constant) and node.value == "example":
                yield f"{module.name}:{node.lineno} knows the example slug"


def test_report_definition_is_independent_of_report_backends_and_publishing():
    violations = list(_definition_coupling(REPORTING))
    assert not violations, "\n".join(violations)


def test_definition_guard_checks_reader_and_engine(tmp_path):
    (tmp_path / "definition.py").write_text("from . import external_report\n", encoding="utf-8")
    (tmp_path / "definition_engine.py").write_text(
        "import core.reporting.backends\nslug = 'example'\n", encoding="utf-8"
    )
    assert list(_definition_coupling(tmp_path)) == [
        "definition.py:1 imports core.reporting.external_report",
        "definition_engine.py:1 imports core.reporting.backends",
        "definition_engine.py:2 knows the example slug",
    ]
