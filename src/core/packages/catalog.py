"""Katalog der mitgelieferten Dokumentationspakete (Refs #2134).

Die ``*.yaml``-Ressourcen in ``core.packages`` enthalten den Paketkopf,
Feldvorlagen, Dokumentationstypen, Zeitfenster und Schnellvorlagen nach
Schema v2. Die Paketbeschreibung liefert die Anzeige im Katalog.
"""

from __future__ import annotations

import copy
import importlib.resources
from dataclasses import dataclass
from importlib.resources.abc import Traversable
from typing import Any, cast

from django.utils import translation
from django.utils.functional import SimpleLazyObject
from django.utils.translation import gettext_noop

from core.packages.schema import Package, parse_package
from core.packages.yaml_io import safe_load_unique

# Keep catalog field labels available to gettext extraction without translating stored configuration.
STANDARD_FIELD_LABELS = (
    gettext_noop("Notizen"),
    gettext_noop("Beschreibung"),
    gettext_noop("Details"),
    gettext_noop("Artikeltitel"),
    gettext_noop("Artikelkategorie"),
    gettext_noop("Artikelinhalt"),
)


def translate_standard_field_label(label: str) -> str:
    """Translate registered standard labels while preserving custom labels."""
    return translation.gettext(label) if label in STANDARD_FIELD_LABELS else label


_PACKAGE_ANCHOR = "core.packages"
_package_data_cache: dict[str, dict[str, Any]] = {}


@dataclass(frozen=True)
class PackageInfo:
    """Anzeige-Metadaten eines kuratierten Pakets."""

    display_name: str
    domain: str


def _catalog_package_info() -> dict[str, PackageInfo]:
    entries = {}
    for name in list_packages():
        header = load_package_data(name).get("package")
        if (
            isinstance(header, dict)
            and isinstance(header.get("name"), str)
            and isinstance(header.get("description"), str)
        ):
            entries[name] = PackageInfo(header["name"], header["description"])
    return entries


PACKAGE_INFO: dict[str, PackageInfo] = cast("dict[str, PackageInfo]", SimpleLazyObject(_catalog_package_info))


class UnknownPackageError(LookupError):
    """Ein Paketname gehoert zu keiner mitgelieferten YAML-Ressource."""

    def __init__(self, name: str, available: list[str]) -> None:
        self.name = name
        self.available = list(available)
        rendered = ", ".join(self.available) if self.available else "–"
        # Meldung vorab bauen: der Guard gegen f-Strings in gettext-Aufrufen (#662)
        # trifft auch einen f-String direkt im Konstruktor-Aufruf; die Meldung ist
        # bewusst unuebersetzt (CLI-Fehlertext).
        message = f"Unbekanntes Paket {name!r}. Verfügbare Pakete: {rendered}."
        super().__init__(message)


def _package_root() -> Traversable:
    """Ressourcen-Anker als schmale, in Tests ersetzbare Naht."""
    return importlib.resources.files(_PACKAGE_ANCHOR)


def list_packages() -> list[str]:
    """Mitgelieferte ``*.yaml``-Pakete, ``default`` immer zuerst."""
    names = [
        item.name.removesuffix(".yaml")
        for item in _package_root().iterdir()
        if item.is_file() and item.name.endswith(".yaml")
    ]
    return sorted(names, key=lambda name: (name != "default", name))


def _catalog_resource(name: str) -> Traversable:
    available = list_packages()
    if name not in available:
        raise UnknownPackageError(name, available)
    return _package_root().joinpath(f"{name}.yaml")


def read_catalog_package(name: str) -> bytes:
    """Read the exact file for preview and confirmation, including after a deployment."""
    return _catalog_resource(name).read_bytes()


def load_package_data(name: str) -> dict[str, Any]:
    """Rohdaten eines Katalogpakets als tiefe Kopie des Name-Caches."""
    resource = _catalog_resource(name)
    if name not in _package_data_cache:
        data = safe_load_unique(resource.read_bytes())
        if not isinstance(data, dict):
            raise ValueError(f"{_PACKAGE_ANCHOR}/{name}.yaml enthaelt kein Mapping auf oberster Ebene.")
        _package_data_cache[name] = data
    return copy.deepcopy(_package_data_cache[name])


def parse_catalog_package(name: str) -> Package:
    """Mitgeliefertes Paket einschließlich Kopf und Komfortobjekten strikt validieren."""
    return parse_package(load_package_data(name))
