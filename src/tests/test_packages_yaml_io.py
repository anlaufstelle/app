"""Tests für den Duplikat-Key-strikten YAML-Loader (Härtung Refs #1727).

``yaml.SafeLoader`` akzeptiert Duplikat-Keys still (Last-Write-Wins). Für ein
Konfigurationspaket ist das ein Fehler-Vektor — ``core.packages.yaml_io``
lehnt sie mit Key-Name und Zeile ab. Rein in-memory (kein ``django_db``).
"""

from __future__ import annotations

from importlib.resources import files

import pytest
import yaml

from core.packages.catalog import list_packages, load_package_data
from core.packages.yaml_io import DuplicateKeyError, safe_load_unique


def test_unique_keys_load_normally() -> None:
    assert safe_load_unique("a: 1\nb: 2\n") == {"a": 1, "b": 2}


def test_nested_unique_keys_load_normally() -> None:
    data = safe_load_unique("outer:\n  k1: 1\n  k2: 2\nliste:\n  - {slug: x, name: X}\n")
    assert data == {"outer": {"k1": 1, "k2": 2}, "liste": [{"slug": "x", "name": "X"}]}


def test_duplicate_key_raises_naming_the_key() -> None:
    with pytest.raises(DuplicateKeyError) as excinfo:
        safe_load_unique("a: 1\na: 2\n")
    assert "'a'" in str(excinfo.value)


def test_duplicate_key_is_a_yaml_error() -> None:
    # Subklasse von ``yaml.YAMLError`` — bestehende ``except yaml.YAMLError``-
    # Klauseln (load_package-Command) fangen sie ohne Anpassung.
    with pytest.raises(yaml.YAMLError):
        safe_load_unique("x: 1\nx: 2\n")


def test_duplicate_key_in_nested_mapping_raises() -> None:
    with pytest.raises(DuplicateKeyError):
        safe_load_unique("outer:\n  k: 1\n  k: 2\n")


def test_error_reports_line_number() -> None:
    with pytest.raises(DuplicateKeyError) as excinfo:
        safe_load_unique("a: 1\nb: 2\na: 3\n")
    assert "Zeile 3" in str(excinfo.value)


@pytest.mark.parametrize("text", ["a: &base [1, 2]\nb: *base\n", "a: &base [*base]\n"])
def test_anchors_cannot_be_expanded(text):
    with pytest.raises(yaml.YAMLError, match=r"Alias.*Zeile [12], Spalte \d+"):
        safe_load_unique(text)


def test_size_limit_is_in_utf8_bytes_and_precedes_parsing(monkeypatch):
    from core.packages.yaml_io import MAX_PACKAGE_BYTES

    package = "# " + "ä" * ((MAX_PACKAGE_BYTES - 2) // 2)
    assert safe_load_unique(package) is None
    assert safe_load_unique(package.encode()) is None

    def unexpected_parser(*args, **kwargs):
        pytest.fail("Oversize input reached the parser")

    monkeypatch.setattr(yaml, "load", unexpected_parser)
    for oversize in (package + "a", (package + "a").encode()):
        with pytest.raises(yaml.YAMLError, match="512 KiB"):
            safe_load_unique(oversize)


def test_bytes_must_be_utf8():
    with pytest.raises(yaml.YAMLError, match="UTF-8"):
        safe_load_unique(b"key: \xff")


def test_collection_depth_is_limited():
    with pytest.raises(yaml.YAMLError, match="Tiefe"):
        safe_load_unique("[" * 20 + "0" + "]" * 20)


def test_node_count_is_limited():
    with pytest.raises(yaml.YAMLError, match="Knoten"):
        safe_load_unique("[" + "0," * 50_000 + "]")


def test_sexagesimal_scalars_remain_text_and_other_types_still_resolve():
    data = safe_load_unique("start_time: 16:00\nduration: 16:00.5\nis_active: no\nretention_days: 90\n")
    assert data == {"start_time": "16:00", "duration": "16:00.5", "is_active": False, "retention_days": 90}


def test_non_scalar_mapping_key_is_a_yaml_error():
    with pytest.raises(yaml.YAMLError, match="Schlüssel"):
        safe_load_unique("[a, b]: c")


@pytest.mark.parametrize("text", ["key: 2026-02-30", "key: !!int invalid", "key: !!timestamp invalid", "key: !!bool x"])
def test_invalid_scalar_is_a_yaml_error(text):
    with pytest.raises(yaml.YAMLError, match="YAML-Wert"):
        safe_load_unique(text)


def test_all_catalog_packages_parse_the_same_values():
    for name in list_packages():
        resource = files("core.packages").joinpath(f"{name}.yaml")
        assert load_package_data(name) == yaml.safe_load(resource.read_bytes())
