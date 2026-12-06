"""Begrenzte YAML-Deserialisierung für Katalog und importierte Pakete."""

from __future__ import annotations

from collections.abc import Hashable
from typing import Any, cast

import yaml
from django.utils.translation import gettext as _

MAX_PACKAGE_BYTES = 512 * 1024
MAX_PACKAGE_DEPTH = 20
MAX_PACKAGE_NODES = 50_000


class DuplicateKeyError(yaml.YAMLError):
    """Ein YAML-Mapping enthält denselben Schlüssel mehrfach.

    Subklasse von :class:`yaml.YAMLError`, damit bestehende
    ``except yaml.YAMLError``-Klauseln (Command) sie ohne Anpassung fangen.
    """


class AliasNotAllowedError(yaml.YAMLError):
    """Pakete unterstützen keine Verweise auf Anker."""


class PackageYamlLimitError(yaml.YAMLError):
    """Die Datei überschreitet eine Grenze des Paketformats."""


class PackageYamlEncodingError(yaml.YAMLError):
    """Pakete müssen UTF-8 verwenden."""


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """Validate the YAML graph before constructing its Python objects."""

    def __init__(self, stream):
        super().__init__(stream)
        self._depth = 0
        self._nodes = 0

    def compose_node(self, parent, index):
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent):
            mark = event.start_mark
            if mark is None:
                raise AliasNotAllowedError(_("YAML-Aliase werden in Paketen nicht unterstützt."))
            raise AliasNotAllowedError(
                _("YAML-Alias in Zeile %(line)s, Spalte %(column)s.")
                % {"line": mark.line + 1, "column": mark.column + 1}
            )
        if self._depth >= MAX_PACKAGE_DEPTH:
            raise PackageYamlLimitError(
                _("Das Paket überschreitet die maximale YAML-Tiefe von %(limit)s.") % {"limit": MAX_PACKAGE_DEPTH}
            )
        if self._nodes >= MAX_PACKAGE_NODES:
            raise PackageYamlLimitError(
                _("Das Paket überschreitet die Grenze von %(limit)s YAML-Knoten.") % {"limit": MAX_PACKAGE_NODES}
            )
        self._nodes += 1
        self._depth += 1
        try:
            return super().compose_node(parent, index)
        finally:
            self._depth -= 1

    def resolve(self, kind, value, implicit):
        tag = super().resolve(kind, value, implicit)
        if kind is yaml.ScalarNode and tag in {"tag:yaml.org,2002:int", "tag:yaml.org,2002:float"} and ":" in value:
            return self.DEFAULT_SCALAR_TAG
        return tag

    def construct_object(self, node, deep=False):
        try:
            return super().construct_object(node, deep=deep)
        except (ValueError, OverflowError, AttributeError, KeyError) as exc:
            if not isinstance(node, yaml.ScalarNode):
                raise
            mark = node.start_mark
            raise yaml.YAMLError(
                _("Ungültiger YAML-Wert in Zeile %(line)s, Spalte %(column)s.")
                % {"line": mark.line + 1, "column": mark.column + 1}
            ) from exc


def _construct_mapping(loader: _UniqueKeySafeLoader, node: yaml.MappingNode, deep: bool = False) -> dict[str, Any]:
    # Reihenfolge wie im Standard-Constructor, nur mit vorgeschalteter
    # Duplikat-Erkennung: Paket-Keys sind ausnahmslos Skalare (Strings), daher
    # ist ``construct_object`` auf dem Key-Node hier immer hashbar.
    seen: set[Any] = set()
    for key_node, _value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        mark = key_node.start_mark
        if not isinstance(key, Hashable):
            raise yaml.YAMLError(
                _("Ungültiger Schlüssel in Zeile %(line)s, Spalte %(column)s.")
                % {"line": mark.line + 1, "column": mark.column + 1}
            )
        if key in seen:
            raise DuplicateKeyError(
                _("Doppelter Schlüssel %(key)s in Zeile %(line)s, Spalte %(column)s.")
                % {"key": repr(key), "line": mark.line + 1, "column": mark.column + 1}
            )
        seen.add(key)
    # Paket-Keys sind ausnahmslos Skalare (Strings, s. Docstring) — der
    # Stub von ``construct_mapping`` liefert das generischere
    # ``dict[Hashable, Any]``, das die Signatur hier nicht widerspiegelt.
    return cast("dict[str, Any]", yaml.SafeLoader.construct_mapping(loader, node, deep=deep))


_UniqueKeySafeLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def safe_load_unique(source: bytes | str) -> Any:
    """Load a bounded UTF-8 package with unique keys and no YAML aliases."""
    try:
        if len(source) > MAX_PACKAGE_BYTES or (
            isinstance(source, str) and len(source.encode("utf-8")) > MAX_PACKAGE_BYTES
        ):
            raise PackageYamlLimitError(_("Paket-YAML darf höchstens 512 KiB groß sein."))
        text = source.decode("utf-8") if isinstance(source, bytes) else source
    except UnicodeError as exc:
        raise PackageYamlEncodingError(_("Paket-YAML muss als UTF-8 kodiert sein.")) from exc
    return yaml.load(text, Loader=_UniqueKeySafeLoader)  # noqa: S506 — SafeLoader-Subklasse, keine python/object-Tags
