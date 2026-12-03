"""Architecture-Guards — Service-Layer-Direction- und Encryption-Bypass-Guards (Refs #929)."""

import ast
import re
from collections import Counter
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture


# Modelle mit ``document_type``-gesteuertem, feldverschluesseltem ``data_json``
# (:class:`core.models.mixins.DynamicDataEncryptionMixin`). Die Bypass-Patterns
# werden pro Eintrag generiert — ein neues Modell traegt sich hier mit EINER
# Zeile ein und ist damit vollstaendig abgedeckt.
#
#   Event  — Refs #736 / #713
#   Client — M2 P4b (Refs #1058)
#   Case   — M2 P5 (Refs #1058)
ENCRYPTED_DATA_JSON_MODELS = ("Event", "Client", "Case")


class TestActivityWriteSchema:
    """Every production Activity writer uses the PII-free action schema (#1972)."""

    _CORE_DIR = Path("src/core")

    @staticmethod
    def _call_name(node):
        if not isinstance(node, ast.Call):
            return None
        if isinstance(node.func, ast.Name):
            return node.func.id
        return getattr(node.func, "attr", None)

    def test_every_log_activity_call_uses_action_and_never_summary(self):
        violations = []
        for module in sorted(self._CORE_DIR.rglob("*.py")):
            if "migrations" in module.parts:
                continue
            tree = ast.parse(module.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if self._call_name(node) != "log_activity":
                    continue
                keywords = {kw.arg for kw in node.keywords}
                if "action" not in keywords or "summary" in keywords:
                    violations.append(f"{module}:{node.lineno} keywords={sorted(keywords)}")
        assert not violations, (
            "Activity-Schreibstellen muessen einen strukturierten `action`-Code "
            "uebergeben und duerfen keinen fertigen `summary`-Text speichern:\n" + "\n".join(violations)
        )

    def test_direct_activity_construction_uses_context_and_never_summary(self):
        violations = []
        for module in sorted(self._CORE_DIR.rglob("*.py")):
            if "migrations" in module.parts:
                continue
            tree = ast.parse(module.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if self._call_name(node) != "Activity":
                    continue
                keywords = {kw.arg for kw in node.keywords}
                if "context" not in keywords or "summary" in keywords:
                    violations.append(f"{module}:{node.lineno} keywords={sorted(keywords)}")
        assert not violations, (
            "Direkte Activity-Konstruktion (z. B. Seed-Bulk-Insert) muss `context` "
            "setzen und darf keinen Anzeigetext speichern:\n" + "\n".join(violations)
        )

    def test_activity_model_has_no_summary_field(self):
        model = ast.parse(Path("src/core/models/activity.py").read_text(encoding="utf-8"))
        assignments = {
            target.id
            for node in ast.walk(model)
            if isinstance(node, (ast.Assign, ast.AnnAssign))
            for target in ([node.target] if isinstance(node, ast.AnnAssign) else node.targets)
            if isinstance(target, ast.Name)
        }
        assert "summary" not in assignments


def _bypass_patterns(model: str) -> tuple[tuple[str, re.Pattern], ...]:
    """Die vier verbotenen Schreibpfade fuer ein verschluesseltes ``data_json``.

    Alle umgehen ``Model.save()`` — und damit
    ``_encrypt_sensitive_fields()`` — und schreiben Klartext direkt ins JSONB:

    1. ``<M>.objects.bulk_create(...)`` — kein ``save()``-Hook, daher
       **unbedingt** verboten (unabhaengig von den gesetzten Feldern).
    2. ``<M>.objects[.filter(...)…].update(data_json=...)`` — Raw-Update.
    3. ``<M>.objects.update_or_create(..., data_json=...)`` — ebenfalls
       ohne ``save()``-Hook auf dem Update-Zweig.
    4. ``<M>.objects[.filter(...)…].bulk_update(..., ["data_json"])`` — der
       Bulk-Schreibpfad, der ``save()`` genauso umgeht wie ``bulk_create``,
       hier aber nur bei ``data_json``-Beteiligung anschlaegt (ein
       ``bulk_update`` auf Statusfelder ist legitim).

    Die ``\\.update\\(``-Klausel matcht ``update`` exakt (nicht
    ``update_or_create``, weil dort ``_or_create`` zwischen ``update`` und
    ``(`` steht). ``(?:\\.[a-zA-Z_]+\\([^)]*\\))*`` erlaubt gechainte
    QuerySet-Methoden zwischen ``objects`` und dem Schreib-Aufruf und
    limitiert das Matching zugleich auf eine sinnvolle Distanz.
    """
    chain = r"(?:\.[a-zA-Z_]+\([^)]*\))*"
    return (
        (f"{model}.objects.bulk_create", re.compile(rf"{model}\.objects\.bulk_create\b")),
        (f"{model}.objects.update(data_json=...)", re.compile(rf"{model}\.objects{chain}\.update\([^)]*\bdata_json\b")),
        (
            f"{model}.objects.update_or_create(data_json=...)",
            re.compile(rf"{model}\.objects\.update_or_create\([^)]*\bdata_json\b"),
        ),
        (
            f"{model}.objects.bulk_update(data_json)",
            re.compile(rf"{model}\.objects{chain}\.bulk_update\([^)]*\bdata_json\b"),
        ),
    )


BYPASS_PATTERNS = tuple(pattern for model in ENCRYPTED_DATA_JSON_MODELS for pattern in _bypass_patterns(model))


def find_bypasses(source: str, origin: str = "<inline>") -> list[str]:
    """Alle Encryption-Bypaesse in einem Quelltext (Datei-unabhaengig).

    Als eigenstaendige Funktion, damit die Selbsttests des Guards synthetische
    Verstoesse einspeisen koennen, ohne eine Datei im Baum anzulegen — ein
    Guard, der seinen eigenen Trefferfall nie beweist, kann still verrotten.
    """
    hits = []
    for label, pattern in BYPASS_PATTERNS:
        for match in pattern.finditer(source):
            line = source[: match.start()].count("\n") + 1
            hits.append(f"{origin}:{line} [{label}] — {match.group(0)[:120]}")
    return hits


class TestDynamicDataEncryptionBypassGuard:
    """Refs #736 / #713 (Event), M2 P4b Refs #1058 (Client), M2 P5 (Case):
    Verhindert, dass irgendein Code-Pfad die Feldverschluesselungs-Pipeline
    umgeht.

    Die Verschluesselung haengt an ``Model.save()``
    (``DynamicDataEncryptionMixin._encrypt_sensitive_fields``) — jeder
    Schreibpfad, der ``save()`` umgeht, schreibt Klartext direkt ins JSONB.
    Die Modellliste (:data:`ENCRYPTED_DATA_JSON_MODELS`) ist der einzige Ort,
    an dem ein weiteres Modell eingetragen werden muss.

    Allowlist (legitime Bypaesse):
    - ``src/core/seed/`` — Seed-Daten sind deterministische Test-Fixtures
      ohne reale Art-9-Inhalte (nutzen ``encrypt_dynamic_data`` vor dem Bulk)
    - ``src/core/migrations/`` — Schema-Migrationen
    - ``src/tests/`` — Testfixtures duerfen direkt schreiben

    Erweiterung der Allowlist erfordert separaten Commit + Begruendung.
    """

    _CORE_DIR = Path("src/core")
    _ALLOWLIST = (
        Path("src/core/seed"),
        Path("src/core/migrations"),
    )

    def _is_allowlisted(self, path: Path) -> bool:
        return any(path == allow or allow in path.parents for allow in self._ALLOWLIST)

    def test_no_dynamic_data_encryption_bypass(self):
        if not self._CORE_DIR.exists():
            pytest.skip(f"{self._CORE_DIR} nicht vorhanden")
        violations = []
        for py_file in self._CORE_DIR.rglob("*.py"):
            if self._is_allowlisted(py_file):
                continue
            violations.extend(find_bypasses(py_file.read_text(errors="ignore"), origin=str(py_file)))
        assert not violations, (
            "Folgende Stellen umgehen die Feldverschluesselungs-Pipeline. Die "
            "Verschluesselung lebt in services/file_vault/encryption.py und wird "
            "per <Model>.save() angewendet — bulk_create / .update(data_json=...) / "
            ".update_or_create(data_json=...) / .bulk_update(..., data_json) "
            "schreiben Klartext direkt in JSONB.\n"
            "Refs #736 / #713 (Event), Refs #1058 (Client).\n"
            f"Verstoesse: {violations}"
        )

    @pytest.mark.parametrize("model", ENCRYPTED_DATA_JSON_MODELS)
    @pytest.mark.parametrize(
        "snippet",
        [
            "{model}.objects.bulk_create([obj])",
            '{model}.objects.filter(facility=f).update(data_json={{"a": 1}})',
            '{model}.objects.update_or_create(pk=p, defaults={{"data_json": {{}}}})',
            '{model}.objects.bulk_update(objs, ["data_json"])',
        ],
    )
    def test_synthetic_violation_is_detected(self, model, snippet):
        """Trefferbeweis: jeder Bypass-Pfad schlaegt fuer JEDES gelistete Modell an.

        Ohne diesen Selbsttest waere ein neu eingetragenes Modell (oder ein
        kaputtes Regex) nicht von „Baum ist sauber" zu unterscheiden.
        """
        assert find_bypasses(snippet.format(model=model)), f"Guard uebersieht Bypass: {snippet.format(model=model)}"

    @pytest.mark.parametrize("model", ENCRYPTED_DATA_JSON_MODELS)
    def test_legitimate_writes_are_not_flagged(self, model):
        """Gegenprobe: Schreibpfade ohne ``data_json`` bleiben erlaubt.

        Sonst wuerde der Guard legitime Massen-Updates (Soft-Delete,
        Status-Flags) blockieren und zur Rauschquelle werden.
        """
        legit = "\n".join(
            [
                f"{model}.objects.filter(facility=f).update(is_deleted=True)",
                f'{model}.objects.bulk_update(objs, ["is_deleted"])',
                f"{model}.objects.update_or_create(pk=p, defaults={{'is_deleted': True}})",
                "obj.data_json = {}\nobj.save(update_fields=['data_json'])",
            ]
        )
        assert not find_bypasses(legit)


class TestRetentionSubmoduleDirectionGuard:
    """``core/retention/`` darf nicht aus ``core/views/`` importieren.

    Refs #744 — Submodul-Schnitt fuer Retention-Logik. Das Submodul ist
    Service-Layer; Views duerfen es benutzen, aber nicht andersrum.
    """

    _RETENTION_DIR = Path("src/core/retention")
    _VIEW_IMPORT = re.compile(r"^\s*(from core\.views|import core\.views)", re.MULTILINE)

    def test_no_view_imports_in_retention_submodule(self):
        if not self._RETENTION_DIR.exists():
            pytest.skip(f"{self._RETENTION_DIR} nicht vorhanden")
        violations = []
        for py_file in self._RETENTION_DIR.glob("*.py"):
            if py_file.name == "__init__.py":
                continue
            source = py_file.read_text()
            if self._VIEW_IMPORT.search(source):
                violations.append(py_file.name)
        assert not violations, (
            "Diese core/retention/-Module importieren aus core/views/. "
            "Service-Layer darf keine View-Abhaengigkeiten haben.\n"
            f"Betroffen: {violations}"
        )


class TestServiceLayerDirectionGuard:
    """Models dürfen nicht modul-weit aus ``core.services`` importieren.

    Schichtregel aus der Projekt-Architektur (siehe CONTRIBUTING.md):
    Business-Logik gehört in ``services/``, nicht in Models. Modul-Level-
    Imports von Services in Models drehen die Schicht-Richtung um und
    schaffen zirkuläre Import-Risiken.

    Function-local Imports (innerhalb von Methoden) sind erlaubt und
    notwendig, um Zirkular-Imports zu vermeiden — z. B.
    ``Client.anonymize()`` (``src/core/models/client.py``)
    delegiert an ``services/clients.py:anonymize_client``.

    Refs #743 (``Client.anonymize`` durchbrach Aggregat-Grenzen).
    """

    _MODELS_DIR = Path("src/core/models")
    # Top-of-file region: alles bis zur ersten ``class ``/``def `` Zeile.
    _SERVICE_IMPORT = re.compile(r"^\s*(from core\.services|import core\.services)", re.MULTILINE)

    def test_no_module_level_service_imports_in_models(self):
        violations = []
        for py_file in self._MODELS_DIR.glob("*.py"):
            if py_file.name == "__init__.py":
                continue
            source = py_file.read_text()
            # Truncate at first top-level class/def to ignore function-local imports.
            top_match = re.search(r"^(class|def) ", source, re.MULTILINE)
            top_region = source[: top_match.start()] if top_match else source
            if self._SERVICE_IMPORT.search(top_region):
                violations.append(py_file.name)
        assert not violations, (
            "Diese Model-Dateien importieren ``core.services`` auf Modul-Ebene. "
            "Das verstößt gegen die Schichtregel (Models ⟵ Services, nicht "
            "umgekehrt). Imports in Methoden verschieben oder Logik in den "
            "Service-Layer ziehen.\n"
            f"Betroffen: {violations}"
        )


class TestComplianceServiceLayerDirectionGuard:
    """``core/services/compliance/`` darf nicht aus ``core.management.commands`` importieren.

    Refs #1835: ``core/services/compliance/db_roles.py`` importierte vorher per
    Lazy-Import (innerhalb ``_db_role_checks()``) aus
    ``core.management.commands.check_db_roles`` — der einzige Command-Import
    im Nicht-Test-Code und eine invertierte Abhaengigkeit (Commands sind duenne
    CLI-Wrapper UM den Service-Layer, nicht umgekehrt, Muster
    ``enforce_retention.py``/``reencrypt_fields.py``). Die Rollen-Pruef-Logik
    (``RoleCheck``, ``check_db_roles``, ``check_db_ownership``,
    ``current_connection_bypasses_rls``) lebt seither im Service selbst; der
    Command re-exportiert sie fuer den CLI-Aufruf.

    Geprueft wird die GANZE Datei, nicht nur der Modul-Kopf (anders als
    :class:`TestServiceLayerDirectionGuard`): der urspruengliche Verstoss war
    bewusst ein Lazy-Import INNERHALB einer Funktion, um den damaligen Zirkel
    zu vermeiden — ein reiner Kopf-Scan haette ihn nie gefunden.
    """

    _COMPLIANCE_DIR = Path("src/core/services/compliance")
    _COMMAND_IMPORT = re.compile(
        r"^\s*(from core\.management\.commands|import core\.management\.commands)", re.MULTILINE
    )

    def test_no_management_command_imports_in_compliance_service(self):
        if not self._COMPLIANCE_DIR.exists():
            pytest.skip(f"{self._COMPLIANCE_DIR} nicht vorhanden")
        violations = []
        for py_file in self._COMPLIANCE_DIR.glob("*.py"):
            source = py_file.read_text()
            if self._COMMAND_IMPORT.search(source):
                violations.append(py_file.name)
        assert not violations, (
            "Diese core/services/compliance/-Module importieren aus "
            "core.management.commands — invertierte Abhaengigkeit (Commands "
            "sind duenne CLI-Wrapper UM den Service-Layer, nicht umgekehrt).\n"
            f"Betroffen: {violations}"
        )


class TestPackageCommandEntryGuard:
    """Die rechtefreien Einstiege des Paketdienstes bleiben dort, wo sie hingehoeren.

    Refs #2835: ``apply_package_from_command`` nimmt jede Einrichtung und prueft
    keine Rechte — der Kommandozeilen-Weg mit BYPASSRLS-Rolle, erlaubt nur in
    Verwaltungsbefehlen. Der gemeinsame Kern ``_apply_and_audit`` hat dieselben
    Befugnisse und bleibt in ``services/packages/apply.py``. Request-Code nimmt
    ``apply_package``, das Einrichtung und Rolle aus dem Request liest.

    Geprueft wird jede Verwendung der Namen im App-Code (Import, Attribut, Name,
    auch Lazy-Imports). Das faengt Versehen ab, keine absichtliche Umgehung
    ueber ``getattr`` mit berechnetem Namen oder ``importlib`` — dagegen
    schuetzen Review und die Rechtepruefung in ``apply_package``.
    """

    _APP_DIR = Path("src/core")
    _ALLOWED = {"core/services/packages/apply.py"}
    _ALLOWED_DIR = "core/management/commands/"
    # Name -> may management commands use it?
    _GUARDED = {"apply_package_from_command": True, "_apply_and_audit": False}

    @classmethod
    def _violations(cls, sources):
        """``sources``: pairs of path relative to ``src`` and module text."""
        found = []
        for rel, text in sources:
            if rel in cls._ALLOWED:
                continue
            in_command = rel.startswith(cls._ALLOWED_DIR)
            guarded = {name for name, commands_ok in cls._GUARDED.items() if not (in_command and commands_ok)}
            tree = ast.parse(text)
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.ImportFrom):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.Attribute):
                    names = [node.attr]
                elif isinstance(node, ast.Name):
                    names = [node.id]
                if guarded.intersection(names):
                    found.append(f"{rel}:{node.lineno}")
        return found

    def test_command_entry_is_used_only_by_management_commands(self):
        violations = self._violations(
            (str(path.relative_to("src")), path.read_text(encoding="utf-8"))
            for path in sorted(self._APP_DIR.rglob("*.py"))
        )
        assert not violations, (
            "apply_package_from_command und _apply_and_audit pruefen keine Rechte und nehmen jede "
            "Einrichtung — bitte apply_package(request, ...) nutzen (Befehle: apply_package_from_command):\n"
            + "\n".join(violations)
        )

    def test_synthetic_violations_are_detected(self):
        imported = "from core.services.packages.apply import apply_package_from_command\n"
        attribute = "from core.services.packages import apply\napply.apply_package_from_command(None, None)\n"
        found = self._violations(
            [
                ("core/views/probe.py", imported),
                ("core/services/probe.py", attribute),
                ("core/management/commands/probe.py", imported),
                (
                    "core/management/commands/core_probe.py",
                    "from core.services.packages.apply import _apply_and_audit\n",
                ),
            ]
        )
        assert found == [
            "core/views/probe.py:1",
            "core/services/probe.py:2",
            "core/management/commands/core_probe.py:1",
        ]


class TestKAnonBridgeRedactionParity:
    """Der K-Anon-Retention-Pfad muss dieselbe Redaktionskaskade fahren wie der Hard-Pfad.

    Root Cause von #1750 war **Parity-Drift**: [#1094] holte die Case-/Episoden-/
    WorkItem-Kaskade in die Bridge (``core/retention/anonymization.py``), die
    danach in ``anonymize_client`` aufgenommenen Helfer ([#1067], [#1089],
    [#1090], [#1091]) wurden dort aber nie nachgezogen. Ein per K-Anonymisierung
    „anonymisierter" Klient (``k_anonymized=True``) trug deshalb weiter Klartext
    in ``EventHistory``/``DeletionRequest``/``Activity`` — Art.-17-relevant, weil
    die Anwendung die Tilgung selbst zusichert.

    Dieser Guard ist bewusst **ableitungsbasiert** statt einer gepflegten Liste:
    er liest die Helfer-Menge direkt aus ``anonymize_client`` (Single Source of
    Truth) und verlangt, dass die Bridge jeden davon aufruft. Ein NEUER Helfer im
    Hard-Pfad reisst den Test, bis er entweder in der Bridge landet oder hier mit
    einer am Code verifizierbaren Begruendung ausgenommen wird — genau die
    Drift, die #1750 verursacht hat, kann so nicht unbemerkt wiederkehren.
    """

    _HARD_PATH_MODULE = Path("src/core/services/client/main.py")
    _HARD_PATH_FUNC = "anonymize_client"
    _BRIDGE_MODULE = Path("src/core/retention/anonymization.py")

    # Helfer des Hard-Pfads, die in der Bridge BEWUSST fehlen. Jeder Eintrag
    # traegt eine Begruendung, die an der Eintrittsbedingung der Bridge haengt
    # (``total_events > 0`` UND ``active_events == 0``) — aendert sich die,
    # muessen diese Ausnahmen neu bewertet werden.
    _BRIDGE_EXEMPT = {
        "_redact_client_identity": (
            "``k_anonymize_client`` redigiert die Client-Zeile selbst "
            "(pseudonym/notes/data_json/document_type/is_active). "
            "``_redact_client_identity`` wuerde zusaetzlich ``age_cluster`` auf "
            "UNKNOWN setzen und damit den Quasi-Identifikator zerstoeren, auf dem "
            "die k-Anonymitaets-Zusicherung beruht."
        ),
        "_redact_live_events": (
            "Die Bridge verarbeitet nur Klienten mit ``active_events == 0`` — es "
            "gibt per Eintrittsbedingung keine Live-Events; der Event-Soft-Delete "
            "hat ``data_json``/``search_text`` bereits geleert."
        ),
        "_delete_event_attachments_for_client": (
            "Nur der EREIGNIS-Zweig ist entbehrlich: Ereignis-Anhaenge sind zum "
            "Bridge-Zeitpunkt bereits geloescht, weil beide Soft-Delete-Pfade "
            "(``soft_delete_event`` und ``retention.enforcement``) "
            "``delete_attachments_for`` rufen und die Eintrittsbedingung "
            "``active_events == 0`` genau das erzwingt. Seit M24 (Refs #1738, "
            "ADR-039) traegt die Bridge die personen-/falleigenen Anhaenge "
            "dagegen selbst ab — ueber ``_delete_owned_attachments_for_client``, "
            "denselben Helfer wie der Hard-Pfad (fuer sie gibt es keinen "
            "vorgelagerten Loeschpfad). Beide Haelften sind in "
            "``test_pii_residue_sweep.py`` "
            "(``test_attachments_gone_after_retention_k_anonymization``) gepinnt, "
            "damit eine geaenderte Eintrittsbedingung nicht still zur Luecke wird."
        ),
    }

    @staticmethod
    def _private_calls(node: ast.AST) -> set[str]:
        """Namen aller aufgerufenen Modul-privaten Helfer (``_foo(...)``) unter *node*."""
        return {
            child.func.id
            for child in ast.walk(node)
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Name) and child.func.id.startswith("_")
        }

    @classmethod
    def _hard_path_helpers(cls) -> set[str]:
        tree = ast.parse(cls._HARD_PATH_MODULE.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == cls._HARD_PATH_FUNC:
                return cls._private_calls(node)
        raise AssertionError(f"{cls._HARD_PATH_FUNC} nicht in {cls._HARD_PATH_MODULE} gefunden")

    @classmethod
    def _bridge_helpers(cls) -> set[str]:
        # Ganzes Modul statt nur ``anonymize_clients``: ein spaeterer Refactor
        # darf die Kaskade in einen eigenen Bridge-Helfer ziehen, ohne dass der
        # Guard falsch rot wird.
        return cls._private_calls(ast.parse(cls._BRIDGE_MODULE.read_text(encoding="utf-8")))

    def test_extraction_finds_the_hard_path_cascade(self):
        """Positiv-Kontrolle: die AST-Ableitung liefert die bekannten Helfer.

        Ohne diesen Anker waere der Paritaets-Test still gruen, sobald die
        Extraktion (z.B. nach einem Refactor der Aufrufform) leer zurueckkaeme.
        """
        helpers = self._hard_path_helpers()
        assert {
            "_redact_client_identity",
            "_redact_cases_and_episodes",
            "_redact_workitems",
            "_redact_event_history",
            "_redact_deletion_requests",
            "_redact_client_deletion_request",
            "_redact_activities",
        } <= helpers, f"AST-Ableitung unvollstaendig: {sorted(helpers)}"

    def test_bridge_calls_every_hard_path_redactor(self):
        missing = self._hard_path_helpers() - self._bridge_helpers() - set(self._BRIDGE_EXEMPT)
        assert not missing, (
            "Der K-Anon-Retention-Pfad (core/retention/anonymization.py) ruft diese "
            "Redaktions-Helfer des Hard-Pfads NICHT auf — ein als anonymisiert "
            "markierter Klient behaelt damit Klartext-PII (Art. 17, Refs #1750):\n"
            f"{sorted(missing)}\n"
            "Entweder in der Bridge ergaenzen oder in _BRIDGE_EXEMPT mit "
            "nachpruefbarer Begruendung eintragen."
        )

    def test_no_stale_exemptions(self):
        stale = set(self._BRIDGE_EXEMPT) - self._hard_path_helpers()
        assert not stale, (
            f"_BRIDGE_EXEMPT nennt Helfer, die ``{self._HARD_PATH_FUNC}`` gar nicht (mehr) aufruft: {sorted(stale)}"
        )


class TestClientTargetQueryParity:
    """Zielmengen ausserhalb von ``targets.py`` duerfen nicht inline driften.

    Refs #1751/#1833: Eine neue Target-Sorte musste bislang an Auskunft und
    Anonymisierung einzeln nachgezogen werden. Der Guard leitet seine
    Verbraucher deshalb aus allen Python-Funktionen unter
    ``core/services/client`` ab: jedes neue ``Q(target_type=...)`` ausserhalb
    des zentralen Builder-Moduls wird ohne Pflege einer Verbraucher-Allowlist
    sichtbar.

    Die Ausnahmeliste ist zaehlergenau — sie ist seit #1990 leer: jeder
    inline gebaute Zielquery unter ``core/services/client`` reisst den Guard.
    """

    _CLIENT_SERVICE_DIR = Path("src/core/services/client")
    _TARGET_BUILDERS_MODULE = Path("targets.py")

    # Refs #1818/#1990: Der lokale Case-Zweig in ``_redact_legal_holds`` war die
    # letzte Ausnahme — Art. 17 redigierte Fall-Holds, Art. 15 exportierte sie
    # nicht. #1990 hat die Fachluecke entschieden (beide Seiten ziehen jetzt
    # ueber ``client_legal_hold_targets_q``), die Ausnahme ist damit erledigt.
    # Counter statt set: eine neue Ausnahme muesste auch ihre Anzahl belegen.
    _INLINE_TARGET_Q_EXEMPTIONS: Counter[tuple[str, str, str]] = Counter()

    # Diese Liste entdeckt bewusst keine neuen Verbraucher; dafuer ist der
    # ableitungsbasierte Inline-Scan zustaendig. Sie haelt lediglich fest, dass
    # die heute bekannten Auskunfts-/Redaktionspfade ihre Builder-Aufrufe nicht
    # ersatzlos verlieren.
    _KNOWN_BUILDER_CONSUMERS = {
        Path("export.py"): {
            # Refs #2071: Loeschantraege ziehen ueber den Fall-Builder — die
            # Art.-17-Kaskade redigiert ``TargetType.CASE`` seit ADR-044.
            "_gather_deletion_requests": "client_and_case_targets_q",
            # Refs #1990: Legal Holds ziehen ueber den erweiterten Builder —
            # Client/Event PLUS Case- und Activity-Ziele.
            "_gather_legal_holds": "client_legal_hold_targets_q",
            "_gather_retention_proposals": "client_and_event_targets_q",
            "_gather_activities": "client_activity_targets_q",
        },
        Path("main.py"): {
            "_redact_legal_holds": "client_legal_hold_targets_q",
            "_redact_activities": "client_activity_targets_q",
        },
    }

    @staticmethod
    def _called_names(function: ast.FunctionDef) -> set[str]:
        return {
            child.func.id if isinstance(child.func, ast.Name) else child.func.attr
            for child in ast.walk(function)
            if isinstance(child, ast.Call) and isinstance(child.func, (ast.Name, ast.Attribute))
        }

    @staticmethod
    def _target_type_keyword(call: ast.Call) -> ast.keyword | None:
        return next(
            (
                keyword
                for keyword in call.keywords
                if keyword.arg is not None and (keyword.arg == "target_type" or keyword.arg.startswith("target_type__"))
            ),
            None,
        )

    @classmethod
    def _inline_target_q_calls(cls) -> Counter[tuple[str, str, str]]:
        findings: Counter[tuple[str, str, str]] = Counter()

        for module in sorted(cls._CLIENT_SERVICE_DIR.rglob("*.py")):
            relative_module = module.relative_to(cls._CLIENT_SERVICE_DIR)
            if relative_module == cls._TARGET_BUILDERS_MODULE:
                continue

            module_name = relative_module.as_posix()

            class InlineTargetQVisitor(ast.NodeVisitor):
                def __init__(self, source_module: str) -> None:
                    self.source_module = source_module
                    self.scope: list[str] = []

                def visit_ClassDef(self, node: ast.ClassDef) -> None:
                    self.scope.append(node.name)
                    self.generic_visit(node)
                    self.scope.pop()

                def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
                    self.scope.append(node.name)
                    self.generic_visit(node)
                    self.scope.pop()

                def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
                    self.scope.append(node.name)
                    self.generic_visit(node)
                    self.scope.pop()

                def visit_Call(self, node: ast.Call) -> None:
                    call_name = (
                        node.func.id
                        if isinstance(node.func, ast.Name)
                        else node.func.attr
                        if isinstance(node.func, ast.Attribute)
                        else None
                    )
                    target_keyword = TestClientTargetQueryParity._target_type_keyword(node)
                    if self.scope and call_name == "Q" and target_keyword is not None:
                        findings[(self.source_module, ".".join(self.scope), ast.unparse(target_keyword.value))] += 1
                    self.generic_visit(node)

            InlineTargetQVisitor(module_name).visit(ast.parse(module.read_text(encoding="utf-8")))

        return findings

    @pytest.mark.parametrize(
        ("source", "expected_value"),
        [
            ("Q(target_type='Client')", "'Client'"),
            ("Q(target_type__in=['Client', 'Event'])", "['Client', 'Event']"),
            ("Q(target_id=identifier)", None),
        ],
    )
    def test_target_type_keyword_detection_covers_exact_and_lookup_forms(self, source, expected_value):
        expression = ast.parse(source, mode="eval").body
        assert isinstance(expression, ast.Call)

        keyword = self._target_type_keyword(expression)
        assert (ast.unparse(keyword.value) if keyword is not None else None) == expected_value

    def test_known_consumers_keep_calling_shared_builders(self):
        missing = []
        for relative_module, consumers in self._KNOWN_BUILDER_CONSUMERS.items():
            module = self._CLIENT_SERVICE_DIR / relative_module
            functions = {
                node.name: node
                for node in ast.parse(module.read_text(encoding="utf-8")).body
                if isinstance(node, ast.FunctionDef)
            }
            for consumer, helper in consumers.items():
                function = functions.get(consumer)
                if function is None:
                    missing.append(f"{relative_module}:{consumer} fehlt")
                elif helper not in self._called_names(function):
                    missing.append(f"{relative_module}:{consumer} ruft {helper} nicht auf")

        assert not missing, "Bekannte Art.-15/17-Verbraucher haben ihren zentralen Zielquery verloren:\n" + "\n".join(
            missing
        )

    def test_no_inline_target_q_outside_builders_and_documented_extensions(self):
        findings = self._inline_target_q_calls()
        unexpected = findings - self._INLINE_TARGET_Q_EXEMPTIONS
        stale_exemptions = self._INLINE_TARGET_Q_EXEMPTIONS - findings

        assert not unexpected, (
            "Diese Art.-15/17-Zielqueries werden ausserhalb von "
            "core/services/client/targets.py inline gebaut (Refs #1833):\n"
            + "\n".join(f"{key} ({count}x)" for key, count in sorted(unexpected.items()))
        )
        assert not stale_exemptions, (
            "Veraltete Ausnahmen im Inline-Zielquery-Guard; entfernen oder an "
            "der weiterhin bewussten Abweichung belegen:\n"
            + "\n".join(f"{key} ({count}x)" for key, count in sorted(stale_exemptions.items()))
        )


class TestZentraleSuppressionsfunktion:
    """Jedes Berichts-Artefakt mit Randsumme + Aufschluesselung benutzt DIESELBE
    Suppressionsmaschinerie (K1/K2-Regressionsschutz, Refs #1770).

    Die Disclosure-Analyse zu #1742
    hat drei Fehlerklassen belegt, die ein statischer Guard und nur ein
    statischer Guard zuverlaessig ausschliesst:

    1. **Eigenbau-Suppression.** ``ExampleBackend`` trug eine zweite,
       pauschalere Regel („faellt eine Zelle, faellt auch ``total``") neben der
       zentralen. Solange jede Kopie fuer sich richtig ist, faellt das nie auf —
       bis eine Haertung nur in einer Kopie landet (genau die Parity-Drift, die
       #1750 erzeugt hat).
    2. **Fail-open bei neuer Zeilenform (K5).** Die kanonische Ordnung wurde
       frueher an der Zeilen*form* erkannt. Eine kuenftige count-sortierte
       Tabelle mit anderer Form waere still unkanonisiert geblieben — kein Test
       waere rot geworden, weil kein Test die neue Tabelle kannte. Deshalb ist
       ``order`` heute ein Pflicht-Keyword, und dieser Guard prueft, dass jede
       Aufrufstelle es setzt.
    3. **Fehlende Randsummen-Deklaration (K2).** Ohne ``margin`` weiss das
       Machbarkeits-Audit nicht, ob es eine Gleichung gibt, an der es rechnen
       kann. Ein Default waere in beide Richtungen falsch: ``None`` liesse eine
       echte Randsumme ungeschuetzt, ein geratener Wert wuerde ohne Not
       unterdruecken.

    Der Guard ist AST-basiert und deshalb unabhaengig von Formatierung und
    Argument-Reihenfolge; er nennt bei jedem Verstoss Datei und Zeile.
    """

    _CENTRAL_MODULE = Path("src/core/reporting/external_report.py")
    _BACKEND_DIR = Path("src/core/reporting/backends")
    # Fuer die Eigenbau-Suche: der ganze Anwendungsbaum, nicht nur die
    # Backends. Ein neues Artefakt entsteht genauso gut in ``views/`` oder
    # ``services/`` — die Fehlerklasse haengt am Marker, nicht am Verzeichnis.
    _APP_DIR = Path("src/core")
    # Aufrufstellen ausserhalb des zentralen Moduls, die suppressieren duerfen.
    _SUPPRESSION_CALLS = ("_suppress_small", "_suppress_stage_dict")
    # Pflicht-Keywords je Suppressionsfunktion.
    _REQUIRED_KEYWORDS = {"_suppress_small": {"margin", "order"}, "_suppress_stage_dict": {"margin", "persons"}}

    @property
    def _KNOWN_ORDERS(self) -> set[str]:  # noqa: N802 — Konstantenname bleibt, Herkunft wird abgeleitet
        """Erlaubte Werte fuer ``order`` — **abgeleitet** aus ``_CANONICAL_ORDERS``.

        Eine neue Ordnung muss im zentralen Modul definiert **und** dort
        registriert werden, nicht an der Aufrufstelle erfunden. Die Ableitung
        (statt einer zweiten Liste hier) verhindert genau die Drift, die eine
        handgepflegte Kopie erzeugt: eine registrierte Ordnung, die der Guard
        nicht kennt, oder umgekehrt.
        """
        from core.reporting import external_report

        registriert = set(external_report._CANONICAL_ORDERS)
        return {
            name
            for name in dir(external_report)
            if name.startswith("ORDER_") and getattr(external_report, name) in registriert
        }

    @staticmethod
    def _calls(path: Path, name: str) -> list[ast.Call]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        return [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name
        ]

    def _suppression_modules(self, reporting_dir: Path | None = None) -> list[Path]:
        """Zentrales Modul, Reporting-Backends und Definitionspfad."""
        reporting_dir = reporting_dir if reporting_dir is not None else self._BACKEND_DIR.parent
        definitions = sorted(reporting_dir.glob("definition*.py"))
        assert {"definition.py", "definition_engine.py"} <= {path.name for path in definitions}
        return [
            reporting_dir / self._CENTRAL_MODULE.name,
            *sorted((reporting_dir / "backends").glob("*.py")),
            *definitions,
        ]

    # --- Guard-Logik, von den Guards UND der Positiv-Kontrolle aufgerufen ---
    # Refs #1775: Vorher stand die Erkennung inline in den Testkoerpern und die
    # "Positiv-Kontrolle" parste einen eigenen AST-Schnipsel — sie belegte damit
    # nur, dass ``ast`` funktioniert, nie dass der Guard trifft. Als gemeinsame
    # Methode laeuft in der Kontrolle dieselbe Logik wie im Guard.

    @classmethod
    def _fehlende_pflicht_keywords(cls, modules) -> list[str]:
        violations = []
        for module in modules:
            for function, required in cls._REQUIRED_KEYWORDS.items():
                for call in cls._calls(module, function):
                    given = {keyword.arg for keyword in call.keywords if keyword.arg}
                    missing = required - given
                    if missing:
                        violations.append(f"{module}:{call.lineno} {function}() ohne {sorted(missing)}")
        return violations

    def _fremde_ordnungen(self, modules) -> list[str]:
        violations = []
        for module in modules:
            for call in self._calls(module, "_suppress_small"):
                for keyword in call.keywords:
                    if keyword.arg != "order":
                        continue
                    if not isinstance(keyword.value, ast.Name) or keyword.value.id not in self._KNOWN_ORDERS:
                        violations.append(f"{module}:{call.lineno} order={ast.unparse(keyword.value)}")
        return violations

    @staticmethod
    def _eigenbau_unterdrueckungen(modules) -> list[str]:
        violations = []
        for module in modules:
            tree = ast.parse(module.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if (
                            isinstance(target, ast.Subscript)
                            and isinstance(target.slice, ast.Constant)
                            and target.slice.value == "suppressed"
                        ):
                            violations.append(f"{module}:{node.lineno} setzt den Unterdrueckungs-Marker selbst")
                if isinstance(node, ast.Dict):
                    for key in node.keys:
                        if isinstance(key, ast.Constant) and key.value == "suppressed":
                            violations.append(f"{module}:{node.lineno} baut eine Zeile mit eigenem ``suppressed``")
        return violations

    def test_jede_aufrufstelle_deklariert_randsumme_und_ordnung(self):
        violations = self._fehlende_pflicht_keywords(self._suppression_modules())
        assert not violations, (
            "Diese Aufrufstellen der zentralen Suppression lassen ein Pflicht-Keyword weg. "
            "``margin`` sagt, ob es eine publizierte Randsumme gibt, an der das "
            "Machbarkeits-Audit rechnen kann (K2); ``order`` benennt die kanonische "
            "Ausgabeordnung unterdrueckter Zeilen (K5). Beides fail-closed, damit eine "
            "neue Tabelle nicht still ungeschuetzt bleibt:\n" + "\n".join(violations)
        )

    def test_order_kommt_aus_der_zentralen_liste(self):
        violations = self._fremde_ordnungen(self._suppression_modules())
        assert not violations, (
            "``order`` muss eine der zentral definierten Ordnungen sein "
            f"({sorted(self._KNOWN_ORDERS)}) — eine an der Aufrufstelle erfundene "
            "Ordnung entzieht sich dem K5-Schutz:\n" + "\n".join(violations)
        )

    def test_kein_artefakt_baut_eigene_unterdrueckung(self):
        """Ausserhalb des zentralen Moduls darf niemand ``suppressed`` setzen.

        Geprueft wird das Setzen des Markers (``row["suppressed"] = ...`` bzw.
        ``suppressed=...`` in einem Dict-Literal) — Lesen ist erlaubt und
        ueblich (Templates, Rueckprojektion der Records).
        """
        kandidaten = [
            module
            for module in sorted(self._APP_DIR.rglob("*.py"))
            if module != self._CENTRAL_MODULE and "migrations" not in module.parts
        ]
        violations = self._eigenbau_unterdrueckungen(kandidaten)
        assert not violations, (
            "Nur core/reporting/external_report.py darf ueber Unterdrueckung "
            "entscheiden. Eine zweite Kopie der Regel driftet garantiert — genau das "
            "war der Befund hinter K2 (``_suppress_stage_dict`` trug eine eigene "
            "Sekundaer-Heuristik):\n" + "\n".join(violations)
        )

    def test_jedes_backend_mit_randsumme_ruft_den_residual_guard(self):
        """Ein ``prepare_export``, das eine Randsumme publiziert, muss den
        Fixpunkt-Guard aufrufen — sonst bleibt die Rueckrechnung offen.

        Erkannt wird die Randsumme daran, dass ``prepare_export`` ein
        ``summary`` schreibt; die Ausnahme fuer Backends ohne Randsumme
        (``summary`` unveraendert durchgereicht) faellt damit automatisch heraus.
        """
        violations = []
        for module in self._suppression_modules():
            if module == self._CENTRAL_MODULE:
                continue
            tree = ast.parse(module.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not (isinstance(node, ast.FunctionDef) and node.name == "prepare_export"):
                    continue
                source = ast.unparse(node)
                if '"summary"' not in source and "summary=" not in source and "summary[" not in source:
                    continue
                calls = {
                    child.func.id
                    for child in ast.walk(node)
                    if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
                }
                if "apply_residual_guard" in calls:
                    continue
                # Wrapper, die die zentrale Suppression komplett delegieren
                # (``suppress_sample_report_1_stats`` ruft den Guard intern),
                # sind erfuellt. ``suppress_single_margin`` (Refs #1835) ebenso —
                # sie kapselt Schwelle/R14/``_suppress_small``/Residual-Guard fuer
                # Backends mit genau einer Randsumme.
                if calls & {
                    "suppress_sample_report_1_stats",
                    "suppress_report_stats",
                    "build_external_report",
                    "suppress_single_margin",
                }:
                    continue
                violations.append(f"{module}:{node.lineno} prepare_export ohne Residual-Guard")
        assert not violations, (
            "Diese Backends publizieren eine Randsumme neben ihrer Aufschluesselung, "
            "ohne den zentralen Fixpunkt-Guard (K1) zu durchlaufen:\n" + "\n".join(violations)
        )

    def test_synthetischer_verstoss_wird_erkannt(self, tmp_path):
        """Positiv-Kontrolle: die drei GUARDS muessen ihren Trefferfall zeigen.

        Refs #1775: Vorher parste dieser Test einen eigenen AST-Schnipsel und
        pruefte damit nur, dass ``ast`` noch funktioniert — die Guard-Logik
        selbst lief nie mit. Belegt per Mutationsprobe: ``missing = required -
        given`` zu ``given - required`` zu entkernen liess ALLE Tests dieser
        Klasse gruen. Jetzt bekommen die Guards ein synthetisches Modul mit
        genau den Verstoessen zu sehen, gegen die sie schuetzen sollen.
        """
        modul = tmp_path / "definition_engine.py"
        (tmp_path / "definition.py").write_text("", encoding="utf-8")
        (tmp_path / "external_report.py").write_text("", encoding="utf-8")
        modul.write_text(
            "ORDER_ERFUNDEN = 'an der Aufrufstelle erfunden'\n"
            "rows = _suppress_small(rows, threshold)\n"
            "stage = _suppress_stage_dict(stage, margin=total)\n"
            "mehr = _suppress_small(rows, margin=total, order=ORDER_ERFUNDEN)\n"
            'zeile["suppressed"] = True\n'
            'eigenbau = {"suppressed": False}\n',
            encoding="utf-8",
        )

        module = self._suppression_modules(tmp_path)
        fehlende = self._fehlende_pflicht_keywords(module)
        assert len(fehlende) == 2, fehlende
        assert "_suppress_small() ohne ['margin', 'order']" in fehlende[0]
        assert "_suppress_stage_dict() ohne ['persons']" in fehlende[1]

        fremde = self._fremde_ordnungen(module)
        assert len(fremde) == 1, fremde
        assert "order=ORDER_ERFUNDEN" in fremde[0]

        eigenbau = self._eigenbau_unterdrueckungen(module)
        assert len(eigenbau) == 2, eigenbau
        assert "setzt den Unterdrueckungs-Marker selbst" in eigenbau[0]
        assert "baut eine Zeile mit eigenem ``suppressed``" in eigenbau[1]

    def test_die_suche_findet_die_bekannten_aufrufstellen(self):
        """Zweiter Anker: die Menge der gefundenen Aufrufstellen darf nicht
        stillschweigend auf null schrumpfen."""
        total = sum(
            len(self._calls(module, function))
            for module in self._suppression_modules()
            for function in self._SUPPRESSION_CALLS
        )
        assert total >= 6, f"nur {total} Aufrufstellen gefunden — AST-Suche pruefen"


class TestJedesBackendUeberschreibtPrepareExport:
    """Jedes Reporting-Backend definiert ``prepare_export`` — statisch geprueft
    (Refs #2069).

    **Warum eine zweite Klasse und nicht eine Erweiterung von
    ``TestZentraleSuppressionsfunktion``?** Der dortige Residual-Guard
    (``test_jedes_backend_mit_randsumme_ruft_den_residual_guard``) filtert seine
    Kandidaten ueber ``isinstance(node, ast.FunctionDef) and node.name ==
    "prepare_export"``. Ein Backend **ohne** Override erzeugt diesen Knoten gar
    nicht erst — es gibt nichts zu pruefen, also entsteht kein Violation-Eintrag
    und der Guard bleibt gruen. Das ist keine Nachlaessigkeit, sondern eine
    prinzipielle Blindstelle: er beantwortet „wer suppressiert, tut es richtig",
    nie „wer suppressiert ueberhaupt". Die **Existenzfrage** ist eine andere
    Frage als die **Korrektheitsfrage**; beide an dieselbe Schleife zu haengen
    machte sie unleserlich.

    Der Guard ist die Ergaenzung zur Laufzeitpruefung
    ``core.reporting.export.enforce_suppression_contract``: der statische Guard
    greift beim **Entwickeln**, der Runtime-Check beim **Export**. Zwei Regeln
    statt einer sind hier gerechtfertigt, weil sie an verschiedenen Zeitpunkten
    wirken.

    **Bekannter blinder Fleck (bewusst):** eine Klasse, die von einer *anderen*
    Backend-Klasse erbt statt direkt von ``DatasetBackend``, ist fuer diesen
    Guard kein Kandidat — sie koennte den Override der Basisklasse erben (dann
    ist alles gut) oder ihn wegkonfigurieren (dann sieht der Guard es nicht).
    Genau diesen Rest deckt der Laufzeit-Check ab, der auf dem **Objekt**
    arbeitet statt auf dem Syntaxbaum.

    **Erzwungene Konvention (bewusst, nicht verfeinert):** der Guard akzeptiert
    ``prepare_export`` nur im **eigenen Klassenkoerper**. Zwei an sich legitime
    Bauformen meldet er deshalb als Verstoss — eine abstrakte Zwischenbasis mit
    direkter ``DatasetBackend``-Ableitung und eine konkrete Klasse, die den
    Override aus einem Mixin erbt. Beides kommt unter
    ``src/core/reporting/backends/`` heute nicht vor (9 von 9 Klassen sind
    konkret und tragen einen lokalen Override), und beides soll dort auch nicht
    entstehen: bei einem sicherheitsrelevanten Hook ist es ein Wert an sich,
    dass die Suppression **in der Datei sichtbar ist, die den Bericht baut**,
    statt am Ende einer MRO-Kette. Die Alternative — ein AST-Aufloeser fuer
    Basisklassen und Mixins — waere genau die Cleverness, die den Positiv-
    Kontrollen dieser Datei schon einmal die Aussagekraft genommen hat
    (Refs #1775); sie braeuchte selbst Tests, um vertrauenswuerdig zu sein.
    Der Guard irrt hier also **in die sichere Richtung**: er kann nie eine echte
    Luecke durchlassen, nur eine unerwuenschte Bauform zu frueh anhalten — mit
    einer Meldung, die sagt, was zu tun ist.
    """

    # Bewusst eine EIGENE Konstante: die gleichnamige in
    # ``TestZentraleSuppressionsfunktion`` gehoert zum Bestand und bleibt
    # unangetastet.
    _BACKENDS_DIR = Path("src/core/reporting/backends")

    @classmethod
    def _backends_ohne_override(cls, modules) -> list[str]:
        """Guard-Logik — von der Regel UND der Positiv-Kontrolle aufgerufen.

        Refs #1775 (Lehre der Nachbarklasse): eine Kontrolle, die einen eigenen
        AST-Schnipsel parst, belegt nur, dass ``ast`` funktioniert. Deshalb
        laeuft in der Kontrolle unten dieselbe Methode wie im Guard.
        """
        violations = []
        for module in modules:
            tree = ast.parse(module.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ClassDef):
                    continue
                basen = {ast.unparse(base) for base in node.bases}
                if "DatasetBackend" not in basen:
                    continue
                methoden = {
                    child.name for child in node.body if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef)
                }
                if "prepare_export" not in methoden:
                    violations.append(f"{module}:{node.lineno} {node.name} ohne prepare_export")
        return violations

    @classmethod
    def _kandidaten(cls, modules) -> list[str]:
        namen = []
        for module in modules:
            tree = ast.parse(module.read_text(encoding="utf-8"))
            namen += [
                node.name
                for node in ast.walk(tree)
                if isinstance(node, ast.ClassDef) and "DatasetBackend" in {ast.unparse(base) for base in node.bases}
            ]
        return namen

    def _module(self, reporting_dir: Path | None = None) -> list[Path]:
        reporting_dir = reporting_dir if reporting_dir is not None else self._BACKENDS_DIR.parent
        definitions = sorted(reporting_dir.glob("definition*.py"))
        assert {"definition.py", "definition_engine.py"} <= {path.name for path in definitions}
        return [*sorted((reporting_dir / "backends").glob("*.py")), *definitions]

    def test_kein_backend_bleibt_am_identity_default(self):
        violations = self._backends_ohne_override(self._module())
        assert not violations, (
            "Diese Backends stehen am Identity-Default von ``DatasetBackend.prepare_export`` "
            "und exportierten damit unsuppressierte Zahlen. Jedes extern zirkulierende "
            "Berichts-Artefakt unterdrueckt Kleinstfallzahlen (ADR-038 § 5, Refs #1278/T1, "
            "Security R4+R14). Erbst du den Override bewusst aus einer Mixin- oder "
            "Zwischenklasse, oder ist die gemeldete Klasse eine abstrakte Basis: dieser Guard "
            "verlangt den Override per Konvention im EIGENEN Klassenkoerper (Begruendung im "
            "Klassen-Docstring). Zieh die Methode in die Backend-Klasse — oder aendere die "
            "Konvention hier bewusst und begruende es:\n" + "\n".join(violations)
        )

    def test_synthetisches_backend_ohne_override_wird_erkannt(self, tmp_path):
        """Positiv-Kontrolle: DIESELBE Guard-Methode gegen ein synthetisches Modul.

        Nie eine Probe in den echten Baum schreiben — ein paralleler Testlauf
        sieht sie sonst als echten Verstoss (xdist-Race).
        """
        modul = tmp_path / "definition_engine.py"
        (tmp_path / "definition.py").write_text("", encoding="utf-8")
        modul.write_text(
            "class OhneOverrideBackend(DatasetBackend):\n"
            "    slug = 'ohne-override'\n"
            "\n"
            "    def build_dataset(self, facility, date_from, date_to):\n"
            "        return None\n"
            "\n"
            "\n"
            "class MitOverrideBackend(DatasetBackend):\n"
            "    def prepare_export(self, facility, result):\n"
            "        return result\n",
            encoding="utf-8",
        )

        violations = self._backends_ohne_override(self._module(tmp_path))

        assert len(violations) == 1, violations
        assert "OhneOverrideBackend ohne prepare_export" in violations[0]

    def test_die_suche_findet_die_ausgelieferten_backends(self):
        """Zweiter Anker: die Kandidatenmenge darf nicht still auf null schrumpfen.

        Faengt insbesondere den Fall ab, dass pytest nicht aus dem Repo-Root
        laeuft — ``Path("src/core/...")`` zeigte dann ins Leere und der Guard
        waere gruen ueber einem leeren Verzeichnis.
        """
        kandidaten = self._kandidaten(self._module())
        assert len(kandidaten) >= 9, f"nur {len(kandidaten)} Backend-Klassen gefunden — AST-Suche pruefen"
