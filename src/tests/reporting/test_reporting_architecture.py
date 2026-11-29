"""Architectural boundaries of the protected reporting pipeline."""

import ast
from pathlib import Path

REPORTING = Path("src/core/reporting")
DASHBOARD = "core.services.dashboard"
DASHBOARD_DATA_SOURCES = {
    f"{DASHBOARD}.statistics.get_statistics",
    f"{DASHBOARD}.get_sample_report_1_statistics_hybrid",
}


def _dashboard_imports(source):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module:
            imports = [f"{node.module}.{alias.name}" for alias in node.names]
        elif isinstance(node, ast.Import):
            imports = [alias.name for alias in node.names]
        else:
            continue
        for path in imports:
            if (path == DASHBOARD or path.startswith(f"{DASHBOARD}.")) and path not in DASHBOARD_DATA_SOURCES:
                yield node.lineno, path


def test_reporting_only_imports_dashboard_data_sources():
    sources = list(REPORTING.rglob("*.py"))
    assert sources
    violations = [
        f"{source}:{line} {imported}" for source in sources for line, imported in _dashboard_imports(source.read_text())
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
