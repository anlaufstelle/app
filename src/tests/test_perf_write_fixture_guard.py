"""The write-fixture helper only runs against the isolated performance database."""

import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture
SCRIPT = Path(__file__).resolve().parents[2] / "scripts/dev/prepare_perf_write_fixture.py"

if not SCRIPT.exists():
    pytest.skip("Public snapshot excludes scripts/dev/prepare_perf_write_fixture.py", allow_module_level=True)


@pytest.fixture
def helper():
    spec = importlib.util.spec_from_file_location("prepare_perf_write_fixture", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("seed_allowed", "database"),
    [
        (False, "anlaufstelle_perf"),
        (True, "anlaufstelle"),
        (True, "anlaufstelle_perf_other"),
        (False, "anlaufstelle"),
    ],
)
def test_helper_refuses_other_settings_and_databases(
    helper, settings, monkeypatch, django_assert_num_queries, capsys, seed_allowed, database
):
    settings.SEED_ALLOWED = seed_allowed
    monkeypatch.setitem(settings.DATABASES, "default", {**settings.DATABASES["default"], "NAME": database})

    with django_assert_num_queries(0), pytest.raises(SystemExit, match="isolated anlaufstelle_perf"):
        helper.main()
    assert capsys.readouterr().out == ""
