"""Tests fuer ``core.reporting.export`` — formatunabhaengige Export-Pipeline (M5 P4, Refs #1061).

Deckt den Format-Dispatch (``export_dataset``) sowie die CSV-/JSON-/XML-
Renderer ab. Ausschliesslich selbstgebaute Dummy-Backends — die Registry
und echte Backends (z. B. SampleReport1Backend aus P2) sind nicht Teil dieses
Moduls und werden hier bewusst nicht beruehrt.
"""

import csv
import dataclasses
import json
import xml.etree.ElementTree as ET
from datetime import date

import pytest
from django.http import HttpResponse, StreamingHttpResponse
from django.utils.translation import gettext_lazy as _
from django.utils.translation import override

from core.reporting.base import (
    CompletenessIssue,
    DatasetBackend,
    DatasetResult,
    FieldSpec,
    stamp_threshold,
)
from core.reporting.export import SuppressionContractError, export_dataset


class _Facility:
    """Minimales Facility-Double mit ``__str__`` — kein Django-Model noetig."""

    def __init__(self, name: str = "Beispiel-Einrichtung") -> None:
        self.name = name

    def __str__(self) -> str:
        return self.name


class _StempeltSchwelle:
    """Mixin: weist die k-Anon-Schwelle aus, wie es alle neun Produktions-Backends tun.

    Refs #2069: seit
    ``export_dataset`` die Suppressionsinvariante fail-closed erzwingt, ist ein
    Datensatz ohne ausgewiesene Schwelle kein exportierbarer Datensatz mehr —
    auch nicht in einem Renderer-Test. Die Dummys stempeln deshalb ueber den
    **echten** Produktionshelfer ``stamp_threshold`` (statt eines
    handgeschriebenen Dicts) und ueben damit denselben Vertragspfad wie die
    ausgelieferten Backends.

    Gestempelt wird ausschliesslich in ``prepare_export``, **nie** in
    ``build_dataset``: ``test_hook_wird_mit_facility_und_ergebnis_aufgerufen``
    assertiert den **rohen** ``build_dataset``-Payload.
    """

    def prepare_export(self, facility, result: DatasetResult) -> DatasetResult:
        return dataclasses.replace(result, summary=stamp_threshold(result.summary, 5))


class _RowsBackend(_StempeltSchwelle, DatasetBackend):
    """Dummy-Backend im Modus ``rows`` — Records inkl. CSV-Injection-Payload.

    ``name`` ist bewusst ``gettext_lazy`` (wie echte Backends es taeten), um
    den ``str()``-Cast im JSON-Renderer tatsaechlich zu pruefen.
    """

    slug = "dummy_rows"
    name = _("Dummy Zeilenbericht")

    def get_field_specs(self) -> list[FieldSpec]:
        return [
            FieldSpec(key="datum", label="Datum"),
            FieldSpec(key="formel", label="Formel-Feld"),
        ]

    def build_dataset(self, facility, date_from, date_to) -> DatasetResult:
        return DatasetResult(
            mode="rows",
            records=[
                # Dict-Reihenfolge bewusst umgekehrt zu get_field_specs() —
                # der Renderer muss trotzdem in FieldSpec-Reihenfolge ausgeben.
                {"formel": "=SUM(A1:A9)", "datum": "2026-01-05"},
                {"formel": "normal", "datum": "2026-01-06"},
            ],
            summary={"total": 2},
            completeness=[CompletenessIssue(code="unmapped", message="Nicht zugeordnet.", severity="info")],
        )


class _UnicodeSlugBackend(_RowsBackend):
    """Slug bewusst mit Unicode — erzwingt den RFC-5987-Zweig in
    ``safe_download_response`` (die Encoding-Logik selbst ist dort bereits
    getestet; hier pruefen wir nur, dass der Header ueberhaupt gesetzt wird).
    """

    slug = "café"


class _AggregateBackend(_StempeltSchwelle, DatasetBackend):
    """Dummy-Backend im Modus ``aggregate`` — verschachteltes summary (dict + Liste)."""

    slug = "dummy_aggregate"
    name = "Dummy Aggregatbericht"

    def get_field_specs(self) -> list[FieldSpec]:
        return [FieldSpec(key="monat", label="Monat"), FieldSpec(key="anzahl", label="Anzahl")]

    def build_dataset(self, facility, date_from, date_to) -> DatasetResult:
        return DatasetResult(
            mode="aggregate",
            records=[{"monat": "2026-01", "anzahl": 3}],
            summary={
                "total": 3,
                # "2026-01" ist kein gueltiger XML-Elementname → muss als
                # <entry key="2026-01"> gerendert werden.
                "by_month": {"2026-01": 3, "2026-02": 5},
                "top_types": ["kontakt", "beratung"],
            },
            completeness=[],
        )


class _PreparingBackend(_RowsBackend):
    """Dummy-Backend mit ``prepare_export``-Override — protokolliert den Aufruf.

    Steht stellvertretend fuer die K-Anon-Suppression des SampleReport1Backends:
    ``export_dataset`` muss den Hook anwenden und **das transformierte**
    Ergebnis rendern (Refs #1278).
    """

    slug = "dummy_prepared"

    def __init__(self) -> None:
        self.calls: list[tuple[object, DatasetResult]] = []

    def prepare_export(self, facility, result: DatasetResult) -> DatasetResult:
        self.calls.append((facility, result))
        return dataclasses.replace(
            result,
            records=[{"datum": "unterdrückt", "formel": None}],
            # Refs #2069: die Schwelle gehoert in JEDES suppressierte Ergebnis —
            # ``stamp_threshold`` ist derselbe Helfer, den die neun
            # Produktions-Backends benutzen.
            summary=stamp_threshold({"total": None}, 5),
            completeness=[CompletenessIssue(code="unmapped", message="Anzahl unterdrückt.", severity="info")],
        )


class _OhneSuppressionBackend(DatasetBackend):
    """Backend am Framework-Default: **kein** ``prepare_export``, kein Stempel.

    Bewusst NICHT von ``_RowsBackend`` abgeleitet — das traegt seit
    #2069 den
    stempelnden Mixin. Dieses Backend ist genau das Fehlerbild, gegen das die
    Laufzeitinvariante schuetzt: ein Autor, der den Override vergisst.
    """

    slug = "dummy_ohne_suppression"
    name = "Dummy ohne Suppression"

    def get_field_specs(self) -> list[FieldSpec]:
        return [FieldSpec(key="datum", label="Datum")]

    def build_dataset(self, facility, date_from, date_to) -> DatasetResult:
        return DatasetResult(mode="rows", records=[{"datum": "2026-01-05"}], summary={"total": 2}, completeness=[])


class _ThresholdBackend(_RowsBackend):
    """Backend, dessen ``prepare_export`` die K-Anon-Schwelle im summary ausweist."""

    slug = "dummy_threshold"

    def prepare_export(self, facility, result: DatasetResult) -> DatasetResult:
        return dataclasses.replace(result, summary={**result.summary, "k_anonymity_threshold": 7})


class _LeereRecordsBackend(_RowsBackend):
    """Dummy-Backend ohne Records — Randfall leerer Datensatz."""

    slug = "dummy_leer"

    def build_dataset(self, facility, date_from, date_to) -> DatasetResult:
        return DatasetResult(mode="rows", records=[], summary={"total": 0}, completeness=[])


class _RandfallZellenBackend(_RowsBackend):
    """Dummy-Backend fuer zwei Zellen-Randfaelle: fehlender FieldSpec-Key im
    Record (``record.get``-Pfad) und ein expliziter ``None``-Zellwert.
    """

    slug = "dummy_randfall"

    def build_dataset(self, facility, date_from, date_to) -> DatasetResult:
        return DatasetResult(
            mode="rows",
            records=[
                {"datum": "2026-01-10"},  # "formel" fehlt komplett
                {"datum": "2026-01-11", "formel": None},  # "formel" ist explizit None
            ],
            summary={"total": 2},
            completeness=[],
        )


class _NichtIdentifierKeyBackend(_StempeltSchwelle, DatasetBackend):
    """Dummy-Backend mit einem FieldSpec-Key, der kein gueltiger XML-Elementname
    ist (Ziffern-initial) — muss im XML als ``<entry key="…">`` erscheinen statt
    als still unparsbares ``<1monat>``.
    """

    slug = "dummy_ziffernkey"
    name = "Dummy Ziffernkey"

    def get_field_specs(self) -> list[FieldSpec]:
        return [FieldSpec(key="1monat", label="1. Monat")]

    def build_dataset(self, facility, date_from, date_to) -> DatasetResult:
        return DatasetResult(mode="rows", records=[{"1monat": 5}], summary={}, completeness=[])


class _ZeilenumbruchKeyBackend(_StempeltSchwelle, DatasetBackend):
    """Key mit abschliessendem ``\\n`` — ``$`` matcht in Python VOR einem finalen
    Zeilenumbruch, ein ``.match()``-Guard laesst ihn also durch und der Renderer
    baute daraus ein Element ``<total\\n>``, das der Parser still zu ``<total>``
    zurueckliest (deklarierter Key != Elementname).
    """

    slug = "dummy_zeilenumbruch"
    name = "Dummy Zeilenumbruch"

    def get_field_specs(self) -> list[FieldSpec]:
        return [FieldSpec(key="total\n", label="Total")]

    def build_dataset(self, facility, date_from, date_to) -> DatasetResult:
        return DatasetResult(
            mode="rows",
            records=[{"total\n": 7}],
            summary={"total\n": 7},
            completeness=[],
        )


class _SteuerzeichenBackend(_StempeltSchwelle, DatasetBackend):
    """Freitexte mit XML-1.0-verbotenen Steuerzeichen an jeder Textsenke.

    Erreichbar in Produktion ueber jedes Backend, das Benutzertexte in Records
    projiziert (``ExampleBackend`` reicht ``DocumentType.name`` durch — ein
    ``CharField`` ohne Zeichenvalidierung).
    """

    slug = "dummy_steuerzeichen"
    name = "Dummy Steuerzeichen"

    def get_field_specs(self) -> list[FieldSpec]:
        return [FieldSpec(key="document_type", label="Dokumenttyp")]

    def build_dataset(self, facility, date_from, date_to) -> DatasetResult:
        return DatasetResult(
            mode="rows",
            records=[{"document_type": "Kontakt\x0bTyp"}],
            summary={"hinweis": "vor\x0cnach", "2026\x0b01": 3},
            completeness=[CompletenessIssue(code="unmapped", message="Nicht\x1bzugeordnet.", severity="info")],
        )


@pytest.fixture
def facility():
    return _Facility()


@pytest.fixture
def date_range():
    return date(2026, 1, 1), date(2026, 1, 31)


class TestFormatDispatch:
    def test_unbekanntes_format_wirft_value_error(self, facility, date_range):
        date_from, date_to = date_range
        with pytest.raises(ValueError):
            export_dataset(_RowsBackend(), facility, date_from, date_to, format="xlsx")


class TestCsvExport:
    def test_ist_streaming_response(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_RowsBackend(), facility, date_from, date_to, format="csv")
        assert isinstance(response, StreamingHttpResponse)

    def test_struktur_reihenfolge_und_injection_schutz(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_RowsBackend(), facility, date_from, date_to, format="csv")
        content = b"".join(response.streaming_content).decode("utf-8")
        lines = content.splitlines()

        assert lines[0].startswith("# Bericht: dummy_rows | Beispiel-Einrichtung | 2026-01-01–2026-01-31 | ")

        rows = list(csv.reader(lines[1:]))
        # Header aus FieldSpec-Labels, in FieldSpec-Reihenfolge (datum, formel).
        assert rows[0] == ["Datum", "Formel-Feld"]
        # Zeilen ebenfalls in FieldSpec-Reihenfolge trotz umgekehrter Dict-Keys;
        # die Formel-Zelle traegt den OWASP-Praefix.
        assert rows[1] == ["2026-01-05", "'=SUM(A1:A9)"]
        assert rows[2] == ["2026-01-06", "normal"]

    def test_completeness_erscheint_nicht_im_csv(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_RowsBackend(), facility, date_from, date_to, format="csv")
        content = b"".join(response.streaming_content).decode("utf-8")
        assert "unmapped" not in content
        assert "Nicht zugeordnet" not in content

    def test_content_type(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_RowsBackend(), facility, date_from, date_to, format="csv")
        assert response["Content-Type"] == "text/csv; charset=utf-8"

    def test_export_ohne_schwelle_wird_fail_closed_abgewiesen(self, facility, date_range):
        """Ersetzt ``test_metadatenzeile_ohne_schwelle_ohne_hinweis`` (Refs #2069).

        Der Vorgaengertest prueft exakt den Zustand, den die Invariante seit
        #2069 verbietet:
        ein Export ohne ausgewiesene Schwelle. Er ist damit nicht „anpassbar",
        sondern durch die staerkere Aussage ersetzt — statt „dann fehlt der
        Hinweistext" gilt jetzt „dann gibt es kein Artefakt".
        """
        date_from, date_to = date_range
        with pytest.raises(SuppressionContractError):
            export_dataset(_OhneSuppressionBackend(), facility, date_from, date_to, format="csv")

    def test_metadatenzeile_traegt_den_hinweis_unbedingt(self, facility, date_range):
        """Gegenstueck: die Schwelle ist garantiert da, der Hinweis also immer."""
        date_from, date_to = date_range
        response = export_dataset(_RowsBackend(), facility, date_from, date_to, format="csv")
        erste_zeile = b"".join(response.streaming_content).decode("utf-8").splitlines()[0]

        assert erste_zeile.endswith(" | k-Anonymität: Zellen < 5 unterdrückt")

    def test_metadatenzeile_mit_schwelle_weist_suppression_aus(self, facility, date_range):
        """Sonst sieht der Empfaenger nur leere Zellen ohne Erklaerung."""
        date_from, date_to = date_range
        response = export_dataset(_ThresholdBackend(), facility, date_from, date_to, format="csv")
        erste_zeile = b"".join(response.streaming_content).decode("utf-8").splitlines()[0]

        assert erste_zeile.endswith(" | k-Anonymität: Zellen < 7 unterdrückt")


class TestJsonExport:
    def test_roundtrip_pflichtfelder(self, facility, date_range):
        date_from, date_to = date_range
        backend = _RowsBackend()
        response = export_dataset(backend, facility, date_from, date_to, format="json")
        assert isinstance(response, HttpResponse)
        assert not isinstance(response, StreamingHttpResponse)

        # VOR dem Roundtrip pruefen: der rohe JSON-Text traegt den gerenderten
        # gettext_lazy-Namen als String-Literal, nicht als Proxy-Repr. Nach
        # ``json.loads`` waere ein ``isinstance(..., str)``-Check tautologisch
        # — jeder JSON-String wird zu ``str``, unabhaengig davon, ob der Cast
        # im Renderer noetig war.
        raw = response.content.decode("utf-8")
        assert '"name": "Dummy Zeilenbericht"' in raw

        payload = json.loads(response.content)
        assert payload["backend"] == "dummy_rows"
        assert payload["name"] == "Dummy Zeilenbericht"
        assert payload["date_from"] == "2026-01-01"
        assert payload["date_to"] == "2026-01-31"
        assert "generated_at" in payload
        assert payload["mode"] == "rows"
        assert payload["field_specs"] == [
            {"key": "datum", "label": "Datum"},
            {"key": "formel", "label": "Formel-Feld"},
        ]
        # Refs #2069: erweitert um den Stempel, den ``_RowsBackend`` seit der
        # Laufzeitinvariante ausweist (ohne ihn gaebe es kein Artefakt).
        assert payload["summary"] == {"total": 2, "k_anonymity_threshold": 5}
        # Kein CSV-Sanitizing im JSON — Rohwert bleibt erhalten.
        assert payload["records"] == [
            {"formel": "=SUM(A1:A9)", "datum": "2026-01-05"},
            {"formel": "normal", "datum": "2026-01-06"},
        ]
        assert payload["completeness"] == [{"code": "unmapped", "message": "Nicht zugeordnet.", "severity": "info"}]

    def test_content_type(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_RowsBackend(), facility, date_from, date_to, format="json")
        assert response["Content-Type"] == "application/json"


class TestXmlExport:
    def test_wohlgeformt_und_wurzel_attribute(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_AggregateBackend(), facility, date_from, date_to, format="xml")
        # Begruendung fuers folgende noqa: eigener, gerade erst generierter
        # Output (kein Fremddaten-Parsing) — wirft ParseError bei Missbildung.
        root = ET.fromstring(response.content)  # noqa: S314
        assert root.tag == "dataset"
        assert root.attrib["backend"] == "dummy_aggregate"
        assert root.attrib["date_from"] == "2026-01-01"
        assert root.attrib["date_to"] == "2026-01-31"
        assert root.attrib["mode"] == "aggregate"
        assert "generated_at" in root.attrib

    def test_summary_verschachteltes_dict_und_liste(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_AggregateBackend(), facility, date_from, date_to, format="xml")
        # Begruendung fuers folgende noqa: eigener, gerade erst generierter
        # Output (kein Fremddaten-Parsing).
        root = ET.fromstring(response.content)  # noqa: S314
        summary = root.find("summary")
        assert summary.find("total").text == "3"

        by_month = summary.find("by_month")
        entries = {entry.get("key"): entry.text for entry in by_month.findall("entry")}
        assert entries == {"2026-01": "3", "2026-02": "5"}

        top_types = summary.find("top_types")
        items = [item.text for item in top_types.findall("item")]
        assert items == ["kontakt", "beratung"]

    def test_records_und_completeness(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_RowsBackend(), facility, date_from, date_to, format="xml")
        # Begruendung fuers folgende noqa: eigener, gerade erst generierter
        # Output (kein Fremddaten-Parsing).
        root = ET.fromstring(response.content)  # noqa: S314

        records = root.find("records").findall("record")
        assert len(records) == 2
        assert records[0].find("datum").text == "2026-01-05"
        assert records[0].find("formel").text == "=SUM(A1:A9)"

        issues = root.find("completeness").findall("issue")
        assert len(issues) == 1
        assert issues[0].get("code") == "unmapped"
        assert issues[0].get("severity") == "info"
        assert issues[0].text == "Nicht zugeordnet."

    def test_content_type(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_AggregateBackend(), facility, date_from, date_to, format="xml")
        assert response["Content-Type"] == "application/xml; charset=utf-8"


class TestAlleBackendsAlleFormate:
    """Pflichtfall 6: beide Dummy-Backends × alle drei Formate → 200-fähige Response."""

    @pytest.mark.parametrize("backend_cls", [_RowsBackend, _AggregateBackend])
    @pytest.mark.parametrize(
        ("format_", "content_type", "ext"),
        [
            ("csv", "text/csv; charset=utf-8", "csv"),
            ("json", "application/json", "json"),
            ("xml", "application/xml; charset=utf-8", "xml"),
        ],
    )
    def test_response_ist_downloadfaehig(self, facility, date_range, backend_cls, format_, content_type, ext):
        date_from, date_to = date_range
        backend = backend_cls()
        response = export_dataset(backend, facility, date_from, date_to, format=format_)

        assert response.status_code == 200
        assert response["Content-Type"] == content_type
        expected_filename = f"{backend.slug}_{date_from}_{date_to}.{ext}"
        assert expected_filename in response["Content-Disposition"]


class TestPrepareExportHook:
    """Refs #1278: ``export_dataset`` reicht den Datensatz durch
    ``backend.prepare_export`` — sonst umginge ein Formatwechsel (CSV/JSON/XML)
    die K-Anon-Suppression, die fuer PDF/On-Screen laengst gilt.
    """

    def test_hook_wird_mit_facility_und_ergebnis_aufgerufen(self, facility, date_range):
        date_from, date_to = date_range
        backend = _PreparingBackend()

        export_dataset(backend, facility, date_from, date_to, format="json")

        assert len(backend.calls) == 1
        called_facility, called_result = backend.calls[0]
        assert called_facility is facility
        # Der Hook bekommt den *rohen* Datensatz aus build_dataset.
        assert called_result.summary == {"total": 2}

    def test_json_rendert_das_transformierte_ergebnis(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_PreparingBackend(), facility, date_from, date_to, format="json")

        payload = json.loads(response.content)
        # Refs #2069: erweitert um den Stempel, den ``_PreparingBackend.prepare_export``
        # jetzt selbst setzt — keine Abschwaechung, die Aussage bleibt „das
        # TRANSFORMIERTE Ergebnis wird gerendert".
        assert payload["summary"] == {"total": None, "k_anonymity_threshold": 5}
        assert payload["records"] == [{"datum": "unterdrückt", "formel": None}]
        assert payload["completeness"] == [{"code": "unmapped", "message": "Anzahl unterdrückt.", "severity": "info"}]

    def test_csv_rendert_das_transformierte_ergebnis(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_PreparingBackend(), facility, date_from, date_to, format="csv")
        content = b"".join(response.streaming_content).decode("utf-8")
        rows = list(csv.reader(content.splitlines()[1:]))

        assert rows[0] == ["Datum", "Formel-Feld"]
        # ``None`` wird zur leeren Zelle — nie zum String "None".
        assert rows[1] == ["unterdrückt", ""]
        assert len(rows) == 2

    def test_xml_rendert_das_transformierte_ergebnis(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_PreparingBackend(), facility, date_from, date_to, format="xml")
        # Begruendung fuers folgende noqa: eigener, gerade erst generierter
        # Output (kein Fremddaten-Parsing).
        root = ET.fromstring(response.content)  # noqa: S314

        records = root.find("records").findall("record")
        assert len(records) == 1
        assert records[0].find("datum").text == "unterdrückt"
        # ``None`` wird zum leeren Element (beim Zurueckparsen ``text is None``)
        # — nie zum String "None".
        assert not records[0].find("formel").text
        assert not root.find("summary").find("total").text
        assert b"None" not in response.content

    def test_backend_ohne_override_wird_abgewiesen(self, facility, date_range):
        """Ersetzt ``test_backend_ohne_override_bleibt_unveraendert`` (Refs #2069).

        Die alte Aussage („Default-Hook = Identitaet, der Roh-Datensatz kommt
        unveraendert im Export an") ist **an der Exportgrenze** falsch geworden:
        dort steht seit #2069
        das Fail-Closed-Gate.

        Die Identitaets-Semantik des Defaults **selbst** ist damit nicht
        verloren — sie bleibt unveraendert gepinnt von
        ``test_reporting_base.py::test_prepare_export_default_gibt_dasselbe_objekt_zurueck``.
        Hier geht es ausschliesslich um die Grenze, nicht um den Vertrag.
        """
        date_from, date_to = date_range
        with pytest.raises(SuppressionContractError):
            export_dataset(_OhneSuppressionBackend(), facility, date_from, date_to, format="json")


class TestRandfaelle:
    """Punkt 5 (Prüfrunde-Polish): leere ``records``, fehlender FieldSpec-Key im
    Record (``record.get``-Pfad) und expliziter ``None``-Zellwert.
    """

    def test_csv_leere_records_nur_metadaten_und_header(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_LeereRecordsBackend(), facility, date_from, date_to, format="csv")
        lines = b"".join(response.streaming_content).decode("utf-8").splitlines()

        assert len(lines) == 2  # Metadatenzeile + Header, keine Datenzeile
        assert lines[1] == "Datum,Formel-Feld"

    def test_xml_leere_records_selbstschliessendes_element(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_LeereRecordsBackend(), facility, date_from, date_to, format="xml")

        assert b"<records />" in response.content
        # Begruendung fuers folgende noqa: eigener, gerade erst generierter
        # Output (kein Fremddaten-Parsing).
        root = ET.fromstring(response.content)  # noqa: S314
        assert root.find("records").findall("record") == []

    def test_csv_fehlender_key_und_none_werden_leere_zelle(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_RandfallZellenBackend(), facility, date_from, date_to, format="csv")
        content = b"".join(response.streaming_content).decode("utf-8")
        rows = list(csv.reader(content.splitlines()[1:]))

        assert rows[1] == ["2026-01-10", ""]  # "formel" fehlt im Record
        assert rows[2] == ["2026-01-11", ""]  # "formel" ist explizit None
        assert "None" not in content

    def test_xml_fehlender_key_und_none_werden_leeres_element(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_RandfallZellenBackend(), facility, date_from, date_to, format="xml")
        # Begruendung fuers folgende noqa: eigener, gerade erst generierter
        # Output (kein Fremddaten-Parsing).
        root = ET.fromstring(response.content)  # noqa: S314

        records = root.find("records").findall("record")
        assert not records[0].find("formel").text  # fehlender Key -> record.get() -> None
        assert not records[1].find("formel").text  # expliziter None-Wert
        assert b"None" not in response.content

    def test_xml_ziffern_initial_key_wird_als_entry_gerendert(self, facility, date_range):
        """Punkt 4: ein FieldSpec-Key wie ``1monat`` ist kein gueltiger XML-
        Elementname — der Renderer muss auf ``<entry key="…">`` ausweichen
        (derselbe Fallback wie im summary-Renderer), sonst entstuende still
        unparsbares XML.
        """
        date_from, date_to = date_range
        response = export_dataset(_NichtIdentifierKeyBackend(), facility, date_from, date_to, format="xml")
        # Begruendung fuers folgende noqa: eigener, gerade erst generierter
        # Output (kein Fremddaten-Parsing).
        root = ET.fromstring(response.content)  # noqa: S314

        record = root.find("records").find("record")
        assert record.find("1monat") is None  # kein gueltiger Elementname
        entry = record.find("entry")
        assert entry is not None
        assert entry.get("key") == "1monat"
        assert entry.text == "5"

    def test_xml_key_mit_zeilenumbruch_wird_als_entry_gerendert(self, facility, date_range):
        """Der Elementnamen-Guard muss ``fullmatch`` sein: mit ``match`` passiert
        ``"total\\n"`` die Pruefung (``$`` matcht vor einem finalen Newline) und
        landet als Elementname ``<total\\n>`` im Baum — der Parser liest daraus
        still ``<total>`` zurueck, der deklarierte Key ist verloren.
        """
        date_from, date_to = date_range
        response = export_dataset(_ZeilenumbruchKeyBackend(), facility, date_from, date_to, format="xml")
        # Begruendung fuers folgende noqa: eigener, gerade erst generierter
        # Output (kein Fremddaten-Parsing).
        root = ET.fromstring(response.content)  # noqa: S314

        record = root.find("records").find("record")
        assert record.find("total") is None  # kein still umbenanntes Element
        assert record.find("entry").get("key") == "total\n"
        # Derselbe Guard im summary-Renderer (``_fill_xml_value``).
        summary = root.find("summary")
        assert summary.find("total") is None
        assert summary.find("entry").get("key") == "total\n"

    def test_xml_steuerzeichen_bleiben_wohlgeformt(self, facility, date_range):
        """XML 1.0 verbietet die meisten C0-Steuerzeichen; ElementTree escaped nur
        ``&``/``<``/``>`` und schriebe sie roh heraus — ein einziger Dokumenttyp-
        Name mit ``\\x0b`` machte damit den GESAMTEN Export unparsbar (CSV/JSON
        desselben Berichts blieben unauffaellig).
        """
        date_from, date_to = date_range
        response = export_dataset(_SteuerzeichenBackend(), facility, date_from, date_to, format="xml")
        # Begruendung fuers folgende noqa: eigener, gerade erst generierter
        # Output (kein Fremddaten-Parsing).
        root = ET.fromstring(response.content)  # noqa: S314

        assert root.find("records").find("record").find("document_type").text == "KontaktTyp"
        assert root.find("completeness").find("issue").text == "Nichtzugeordnet."
        summary = root.find("summary")
        assert summary.find("hinweis").text == "vornach"
        assert summary.find("entry").get("key") == "202601"


class TestRfc5987Dateiname:
    def test_unicode_dateiname_setzt_rfc5987_header(self, date_range):
        date_from, date_to = date_range
        # Der Facility-Name fliesst NICHT in den Dateinamen ein (nur Slug/Datum/Format,
        # siehe ``export_dataset``) — der Unicode-Anteil hier kommt ausschliesslich aus
        # ``_UnicodeSlugBackend.slug``, nicht aus diesem Namen.
        facility = _Facility(name="Fördeinrichtung Süd")
        response = export_dataset(_UnicodeSlugBackend(), facility, date_from, date_to, format="csv")
        assert "filename*=" in response["Content-Disposition"]


class TestQuellenausweis:
    """Refs #1743 (Produktentscheid Option c): jedes Berichts-Artefakt weist
    seine Datenquelle aus. Die generische Pipeline liest **immer** live
    (``build_dataset``), also traegt sie in allen drei Formaten den
    Live-Ausweis — den stabilen Code ``live`` fuer Maschinen und die
    uebersetzbare Kurzform fuer Menschen.

    Refs #1765: die CSV-Metadatenzeile trug bisher NUR das uebersetzte Label
    mit hart deutschem Praefix ("Datenquelle: <uebersetzter Wert>" — unter
    EN-Locale ein DE/EN-Mischtext) und anders als JSON/XML keinen stabilen,
    sprachunabhaengigen Code zum Parsen. Sie traegt jetzt **beides**: das
    Codepaar ``data_source: live`` (identisch zu JSON/XML) UND das
    mituebersetzte Label.
    """

    def test_csv_metadatenzeile_nennt_die_datenquelle(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_RowsBackend(), facility, date_from, date_to, format="csv")
        erste_zeile = b"".join(response.streaming_content).decode("utf-8").splitlines()[0]

        assert "| Datenquelle: Live-Abfrage zum Erstellungszeitpunkt" in erste_zeile

    def test_csv_metadatenzeile_traegt_stabilen_code(self, facility, date_range):
        """Refs #1765: Codepaar analog JSON/XML — ein CSV-Parser kann stabil auf
        ``data_source: live`` matchen, unabhaengig von der Oberflaechensprache."""
        date_from, date_to = date_range
        response = export_dataset(_RowsBackend(), facility, date_from, date_to, format="csv")
        erste_zeile = b"".join(response.streaming_content).decode("utf-8").splitlines()[0]

        assert "| data_source: live |" in erste_zeile

    def test_csv_code_steht_vor_dem_uebersetzten_label(self, facility, date_range):
        """Reihenfolge fixiert: der stabile Code steht vor dem uebersetzten Label."""
        date_from, date_to = date_range
        response = export_dataset(_RowsBackend(), facility, date_from, date_to, format="csv")
        erste_zeile = b"".join(response.streaming_content).decode("utf-8").splitlines()[0]

        assert erste_zeile.index("data_source: live") < erste_zeile.index("Datenquelle:")

    def test_csv_datenquelle_label_wird_unter_en_locale_uebersetzt(self, facility, date_range):
        """Refs #1765: das Label war hart deutsch — unter EN-Locale muss es wie
        Panel/PDF „Data source" heissen (derselbe ``msgid`` „Datenquelle"), der
        stabile Code bleibt unveraendert ``live``."""
        date_from, date_to = date_range
        with override("en"):
            response = export_dataset(_RowsBackend(), facility, date_from, date_to, format="csv")
            erste_zeile = b"".join(response.streaming_content).decode("utf-8").splitlines()[0]

        assert "| data_source: live | Data source: Live query at the time of creation" in erste_zeile
        assert "Datenquelle" not in erste_zeile

    def test_csv_datenquelle_steht_vor_dem_k_anon_hinweis(self, facility, date_range):
        """Reihenfolge fixiert: der k-Anon-Hinweis bleibt das Ende der Zeile."""
        date_from, date_to = date_range
        response = export_dataset(_ThresholdBackend(), facility, date_from, date_to, format="csv")
        erste_zeile = b"".join(response.streaming_content).decode("utf-8").splitlines()[0]

        assert erste_zeile.index("Datenquelle:") < erste_zeile.index("k-Anonymität:")
        assert erste_zeile.endswith(" | k-Anonymität: Zellen < 7 unterdrückt")

    def test_json_traegt_code_und_lesbare_kurzform(self, facility, date_range):
        date_from, date_to = date_range
        payload = json.loads(export_dataset(_RowsBackend(), facility, date_from, date_to, format="json").content)

        # Stabiler Code — darf sich mit der Oberflaechensprache NICHT aendern.
        assert payload["data_source"] == "live"
        assert payload["data_source_note"] == "Live-Abfrage zum Erstellungszeitpunkt"

    def test_xml_wurzel_traegt_code_und_kurzform(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_AggregateBackend(), facility, date_from, date_to, format="xml")
        # Begruendung fuers folgende noqa: eigener, gerade erst generierter
        # Output (kein Fremddaten-Parsing).
        root = ET.fromstring(response.content)  # noqa: S314

        assert root.attrib["data_source"] == "live"
        assert root.attrib["data_source_note"] == "Live-Abfrage zum Erstellungszeitpunkt"


class _LazyBackend(_StempeltSchwelle, DatasetBackend):
    """Backend, dessen FieldSpec-Labels UND Completeness-Meldung lazy sind.

    Genau die Bauform, die #1744
    fuer die ausgelieferten Backends vorschreibt — hier als Dummy, damit die
    Renderer unabhaengig von den echten Backends gegen Lazy-Strings laufen.
    """

    slug = "dummy_lazy"
    name = _("Dummy Lazybericht")

    def get_field_specs(self) -> list[FieldSpec]:
        return [FieldSpec(key="kategorie", label=_("Kategorie")), FieldSpec(key="anzahl", label=_("Anzahl"))]

    def build_dataset(self, facility, date_from, date_to) -> DatasetResult:
        return DatasetResult(
            mode="aggregate",
            records=[{"kategorie": "Kontakte", "anzahl": 7}],
            summary={"total": 7},
            completeness=[CompletenessIssue(code="lazy", message=_("Lücke im Zeitraum"), severity="warning")],
        )


class TestLazyStringsInDenRenderern:
    """Refs #1744: Backend-Strings werden ``gettext_lazy``. Die Renderer muessen
    das aushalten — der XML-Pfad ist der scharfe Fall: ``_xml_safe`` arbeitet
    mit einem kompilierten ``re``-Muster, und ``re.sub`` weist einen
    Lazy-Proxy mit ``TypeError: expected string or bytes-like object`` ab.
    Ein Bericht waere damit in CSV und JSON unauffaellig und in XML ein 500er.
    """

    def test_xml_safe_akzeptiert_lazy_strings(self):
        from core.reporting.export import _xml_safe

        assert _xml_safe(_("Kategorie")) == "Kategorie"

    def test_xml_export_mit_lazy_labels_und_meldung(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_LazyBackend(), facility, date_from, date_to, format="xml")
        # Begruendung fuers folgende noqa: eigener, gerade erst generierter
        # Output (kein Fremddaten-Parsing).
        root = ET.fromstring(response.content)  # noqa: S314

        assert root.find("completeness").find("issue").text == "Lücke im Zeitraum"
        assert root.find("records").find("record").find("kategorie").text == "Kontakte"

    def test_json_field_spec_labels_sind_gerenderte_strings(self, facility, date_range):
        """Kein Proxy-Repr im Payload: der Cast muss VOR dem Encoder greifen."""
        date_from, date_to = date_range
        response = export_dataset(_LazyBackend(), facility, date_from, date_to, format="json")

        raw = response.content.decode("utf-8")
        assert '"label": "Kategorie"' in raw
        payload = json.loads(raw)
        assert payload["field_specs"] == [
            {"key": "kategorie", "label": "Kategorie"},
            {"key": "anzahl", "label": "Anzahl"},
        ]
        assert payload["completeness"][0]["message"] == "Lücke im Zeitraum"

    def test_csv_header_rendert_lazy_labels(self, facility, date_range):
        date_from, date_to = date_range
        response = export_dataset(_LazyBackend(), facility, date_from, date_to, format="csv")
        lines = b"".join(response.streaming_content).decode("utf-8").splitlines()

        assert list(csv.reader(lines[1:]))[0] == ["Kategorie", "Anzahl"]
