"""Architecture-Guards — Model-Guards (Facility-Scoping, Event-Access-Policy) (Refs #929).

Der Tenant-Model-Scope-Guard (:class:`TestTenantModelScopeGuard`) leitet seine
Modellmenge seit Refs #2132 aus der **Django-Modell-Registry** ab statt aus
einer Hand-Liste: erfasst ist jedes Modell, dessen ``_default_manager`` eine
``FacilityScopedManager``-Ableitung ist (``EventManager``/``AttachmentManager``
kommen ueber die Vererbung mit), vereinigt mit den drei Tenant-Modellen
``User``/``Facility``/``Organization``, die keinen solchen Manager tragen. Neue
facility-gescopte Modelle fallen damit automatisch unter den Guard.

**Bewusst NICHT erfasst** sind facility-tragende Modelle mit eigenem, nicht von
``FacilityScopedManager`` abgeleitetem Manager — heute ``RecentClientVisit``
(``core/models/recent_client_visit.py``) — sowie die Auth-Fremdmodelle
``TOTPDevice``/``WebAuthnCredential``. Ihre Zugriffe scopen ueber ``user=``
bzw. einen expliziten ``facility=``-Filter; der Guard sieht sie nicht.

**Scan-Grenze:** gescannt werden ``src/core/views/``, ``src/core/forms/`` und
``src/core/services/``. ``src/core/retention/`` ist ein eigenes Top-Level-
Package **neben** ``services/`` und liegt damit ausserhalb des Scans — ein
Allowlist-Eintrag fuer ``retention/enforcement.py``/``retention/legal_holds.py``
ist weder noetig noch moeglich (Korrektur zur Ticket-Aufzaehlung in #2132).
"""

import ast
import copy
import re
from functools import cache
from pathlib import Path

import pytest

pytestmark = pytest.mark.architecture


_GET_OBJECT_OR_404_CALL = re.compile(r"get_object_or_404\s*\(")
_MODEL_TOKEN = re.compile(r"\(\s*([A-Za-z_][A-Za-z0-9_]*)")
_FACILITY_KWARG = re.compile(r"\bfacility\s*=")


def _extract_balanced_call(source: str, open_paren_idx: int) -> str:
    """Extrahiert den ``get_object_or_404(...)``-Aufruf per Klammer-Balance.

    Multiline-Aufrufe (die typische ``get_object_or_404(\\n    Model,\\n    pk=pk,\\n)``-
    Form) werden dadurch vollstaendig erfasst, unabhaengig von Zeilenumbruechen.
    """
    depth = 0
    for i in range(open_paren_idx, len(source)):
        ch = source[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return source[open_paren_idx : i + 1]
    return source[open_paren_idx:]


def _facility_scoped_model_names() -> set[str]:
    """Model-Namen mit direktem ``facility``-Feld — dynamisch aus core.models
    introspiziert statt hart codiert, damit neue Models automatisch erfasst
    werden."""
    import core.models as core_models

    names = set()
    for name in core_models.__all__:
        model = getattr(core_models, name)
        field_names = {f.name for f in model._meta.get_fields()}
        if "facility" in field_names:
            names.add(name)
    return names


def find_unscoped_get_object_or_404(scan_dir: Path, *, whitelist_prefixes: tuple[str, ...] = ()) -> list[str]:
    """Findet ``get_object_or_404(<FacilityModel>, ...)``-Aufrufe ohne ``facility=``.

    Ein Model gilt als facility-gescopt, wenn es (per Introspektion) einen
    direkten ``facility``-Feldnamen traegt. Kind-Models ohne eigenen FK
    (Episode, OutcomeGoal, Milestone, ...) fallen automatisch nicht unter
    diesen Guard — sie sind bereits transitiv ueber ihr Parent-Objekt
    gescoped (``case=``/``goal__case=``).
    """
    scoped_names = _facility_scoped_model_names()
    violations: list[str] = []
    for py_file in sorted(scan_dir.rglob("*.py")):
        if py_file.name == "__init__.py":
            continue
        rel = py_file.relative_to(scan_dir).as_posix()
        if any(rel.startswith(prefix) for prefix in whitelist_prefixes):
            continue
        source = py_file.read_text()
        for match in _GET_OBJECT_OR_404_CALL.finditer(source):
            call_text = _extract_balanced_call(source, match.end() - 1)
            model_match = _MODEL_TOKEN.match(call_text)
            if not model_match:
                continue
            model_name = model_match.group(1)
            if model_name not in scoped_names:
                continue
            if _FACILITY_KWARG.search(call_text):
                continue
            line_no = source.count("\n", 0, match.start()) + 1
            violations.append(f"{rel}:{line_no}: get_object_or_404({model_name}, ...) ohne facility=")
    return violations


# --- Tenant-Model-Scope-Guard (Refs #1658, ausgeweitet mit #2132) ------------
#
# ``core_user``/``core_facility``/``core_organization`` liegen ausserhalb von
# RLS (Auth-Grenze, siehe ``NOT_RLS_SCOPED`` in ``src/tests/test_rls.py``).
# Fuer diese drei Models ist der explizite Filter die EINZIGE Huerde — sie
# stehen deshalb hart drin, obwohl sie keinen ``FacilityScopedManager`` tragen.
_EXPLICIT_TENANT_MODELS = frozenset({"User", "Facility", "Organization"})


@cache
def _tenant_model_names() -> frozenset[str]:
    """Alle Modelle, die der Guard bewacht — aus der Registry abgeleitet (Refs #2132).

    ``FacilityScopedQuerySet.for_facility()`` (``src/core/models/managers.py:9-11``,
    **nicht** ``src/core/managers.py`` wie in #2132 zitiert) filtert nur, wenn es
    aufgerufen wird; der Default-Manager scoped bewusst nicht (#1658). Ein
    vergessener Filter in einer neuen View waere damit Cross-Facility-IDOR — auf
    SQLite (dev/test) ohne RLS-Backstop unbemerkt.

    Die Ableitung ueber ``isinstance(model._default_manager, FacilityScopedManager)``
    nimmt ``EventManager``/``AttachmentManager`` per Vererbung mit und erfasst
    kuenftige Modelle automatisch. Modelle mit eigenem Manager (heute
    ``RecentClientVisit``) bleiben bewusst draussen — siehe Modul-Docstring.
    """
    from django.apps import apps

    from core.models.managers import FacilityScopedManager

    derived = {
        model.__name__ for model in apps.get_models() if isinstance(model._default_manager, FacilityScopedManager)
    }
    return frozenset(derived | _EXPLICIT_TENANT_MODELS)


# Scope-Evidenz: taucht eines dieser Tokens im *entparsten Quelltext der
# Manager-Kette* (bzw. im Namen der umschliessenden Aufruf-Funktion, siehe
# ``_evidence_source``) auf, gilt der Zugriff als gescoped. Bewusst tokenbasiert
# (statt Keyword-Introspektion), damit auch ``Q(facility=...)``-Ausdruecke,
# ``**{"facility": …}``-Lookups und Follow-Filter in derselben Kette zaehlen.
# ``request.user``/``current_facility`` decken den Selbst-Scope ab
# (``filter(pk=request.user.pk)``) — ein reines ``pk=<irgendwas>`` gilt
# absichtlich NICHT als Scope, genau das ist das IDOR-Muster.
#
# Refs #2132: Mit der Ausweitung auf alle facility-tragenden Modelle kommen zwei
# weitere Evidenz-Klassen dazu. Tokens sind bewusst so gewaehlt, dass sie nicht
# von einem laengeren Bezeichner verschluckt werden koennen — ``user=`` waere
# z.B. untauglich, weil ``is_superuser=True`` es als Teilstring enthaelt und
# damit eine deploymentweite Abfrage faelschlich blessen wuerde.
#
# Refs #2132 (Cross-Review): Die Substring-Suche laeuft ueber den
# Quelltext OHNE String-Literale (``_blanked_source``) — sonst blesst ein
# ``Value("case=")`` in der Kette den Zugriff. Das leere QuerySet ist keine
# Token-Evidenz mehr, sondern eine strukturelle Regel
# (:func:`_chain_is_empty_queryset`), weil ``none()`` in einer laengeren Kette
# (``…none().union(Model.objects.all())``) nichts mehr aussagt.
_SCOPE_EVIDENCE = (
    # (1) direkte Facility-Grenze
    "facility=",
    "facility_id=",
    "facility__",
    "current_facility",
    # (2) Selbst-Scope auf die eigene Identitaet
    "request.user",
    # (3) gescopte Manager/Helfer — ``get_scoped_object``/``get_visible_event_or_404``
    #     ziehen den Facility-Filter aus ``request.current_facility``, die
    #     Manager-Methoden aus dem uebergebenen Objekt.
    "for_facility(",
    "visible_to(",
    "get_scoped_object(",
    "get_visible_event_or_404(",
    # (4) transitive Anker: gefiltert wird ueber ein *bereits gescoptes*
    #     Besitzer-Objekt. Dessen eigener Zugriff faellt seinerseits unter diesen
    #     Guard, die Kette bleibt damit geschlossen. Die ``…__``-Formen zaehlen
    #     nur mit einem Lookup-Pfad, der einen Objektbezug herstellt — siehe
    #     ``_NON_SCOPING_LOOKUPS``.
    "client=",
    "client_id=",
    "client__",
    "case=",
    "case_id=",
    "case__",
    "event=",
    "event_id=",
    "event__",
    "document_type=",
    "document_type__",
    "field_template=",
    "owner=",
    "owner.attachments",
    "requested_by=request.user",
)

#: Relationale Evidenz-Tokens: sie zaehlen nur mit einem Lookup-Pfad, der einen
#: OBJEKTBEZUG herstellt (``client__facility=…``, ``client__in=…``). Refs #2132
#: (Cross-Review).
_RELATION_EVIDENCE = frozenset(
    {
        "facility__",
        "client__",
        "case__",
        "event__",
        "document_type__",
    }
)

#: Lookup-Segmente, die KEINEN Objektbezug herstellen. ``client__isnull=False``
#: sagt nur „irgendeine Person", nicht „diese Person" — es liefert weiterhin
#: alle Faelle aller Einrichtungen. Taucht eines dieser Segmente im Lookup-Pfad
#: auf, zaehlt das relationale Token an dieser Stelle nicht als Evidenz.
#: Bekannte Restluecke: ein Feld-Lookup mit Gleichheit
#: (``client__pseudonym="x"``) wuerde weiterhin blessen — er kommt im Bestand
#: nicht vor und liesse sich nur mit einer Feldnamen-Introspektion sauber
#: ausschliessen.
_NON_SCOPING_LOOKUPS = frozenset(
    {
        "isnull",
        "is_active",
        "is_deleted",
        "iexact",
        "contains",
        "icontains",
        "startswith",
        "istartswith",
        "endswith",
        "iendswith",
        "regex",
        "iregex",
        "gt",
        "gte",
        "lt",
        "lte",
        "range",
        "year",
        "month",
        "day",
        "week",
        "week_day",
        "hour",
        "minute",
        "second",
        "date",
        "time",
    }
)

#: Ein QuerySet, das aus nichts als ``Model.objects.none()`` besteht, liefert per
#: Definition keine Zeile (Fail-closed-Platzhalter der Formulare). Sobald die
#: Kette weitergeht — ``none().union(Model.objects.all())`` — gilt das nicht mehr,
#: deshalb die Vollmatch-Regel statt eines Tokens (Cross-Review).
_EMPTY_QUERYSET_CHAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\.objects\.none\(\)")

#: Lookup-Pfad hinter einem relationalen Token (``client__facility__id``).
_LOOKUP_PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:__[A-Za-z_][A-Za-z0-9_]*)*")


class _StringBlanker(ast.NodeTransformer):
    """Ersetzt String-Literale durch ``''`` — Evidenz darf nicht aus Text kommen."""

    def visit_Constant(self, node: ast.Constant) -> ast.Constant:
        if isinstance(node.value, str):
            return ast.copy_location(ast.Constant(value=""), node)
        return node


def _blanked_source(node: "ast.AST") -> str:
    """``ast.unparse`` des Knotens, aber mit geleerten String-Literalen."""
    stripped = _StringBlanker().visit(copy.deepcopy(node))
    ast.fix_missing_locations(stripped)
    return ast.unparse(stripped)


def _chain_is_empty_queryset(chain_source: str) -> bool:
    """``True`` nur fuer die Kette ``Model.objects.none()`` als GANZES."""
    return _EMPTY_QUERYSET_CHAIN.fullmatch(chain_source) is not None


def _relation_token_is_scoping(source: str, token: str) -> bool:
    """Stellt mindestens ein Vorkommen von *token* einen Objektbezug her?"""
    start = 0
    while (index := source.find(token, start)) != -1:
        start = index + len(token)
        match = _LOOKUP_PATH.match(source, start)
        rest = match.group(0) if match else ""
        if not set(rest.split("__")) & _NON_SCOPING_LOOKUPS:
            return True
    return False


def _has_scope_evidence(evidence_source: str) -> bool:
    """Traegt der (string-freie) Quelltext eine Scope-Evidenz?"""
    for token in _SCOPE_EVIDENCE:
        if token not in evidence_source:
            continue
        if token in _RELATION_EVIDENCE and not _relation_token_is_scoping(evidence_source, token):
            continue
        return True
    return False


def _parent_map(tree: "ast.AST") -> dict:
    """child -> parent fuer den gesamten Baum (ast kennt keine Rueckwaertskante)."""
    parents: dict = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    return parents


def _enclosing_qualname(parents: dict, node: "ast.AST") -> str:
    """``Klasse.methode`` des umschliessenden def/class — stabiler als Zeilennummern."""
    parts: list[str] = []
    current = parents.get(node)
    while current is not None:
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            parts.append(current.name)
        current = parents.get(current)
    return ".".join(reversed(parts)) or "<module>"


def _chain_top(parents: dict, node: "ast.AST") -> "ast.AST":
    """Aeusserster Ausdruck der Attribut-/Call-Kette ab ``node``.

    ``User.objects`` -> ``User.objects.filter(...).order_by(...)``. Damit
    erfasst der Guard multi-line-Ketten vollstaendig, ohne Regex-Heuristik.
    """
    current = node
    while True:
        parent = parents.get(current)
        extends_chain = (isinstance(parent, ast.Attribute) and parent.value is current) or (
            isinstance(parent, ast.Call) and parent.func is current
        )
        if not extends_chain:
            return current
        current = parent


def _evidence_source(parents: dict, node: "ast.AST") -> str:
    """Quelltext, in dem nach Scope-Evidenz gesucht wird (Refs #2132).

    Das ist die volle Manager-Kette — PLUS der *Name* der Funktion, als deren
    Argument die Kette steht. Ohne diesen zweiten Teil koennte
    ``get_scoped_object(`` niemals als Evidenz greifen: bei
    ``get_scoped_object(Client.objects.select_related(…), request, pk=pk)`` ist
    die Kette ein Argument, nicht Teil des Aufrufs.

    Bewusst nur der ``func``-Teil und nicht der ganze umschliessende Aufruf:
    sonst wuerde ein Nachbar-Argument (``log(request.user, Client.objects.all())``)
    die Kette faelschlich blessen.

    String-Literale werden geleert (:func:`_blanked_source`), damit ein
    ``Value("case=")`` in der Kette keine Evidenz
    vortaeuscht.
    """
    top = _chain_top(parents, node)
    source = _blanked_source(top)
    parent = parents.get(top)
    if isinstance(parent, ast.Call) and top is not parent.func:
        source = f"{_blanked_source(parent.func)}(\n{source}"
    return source


def find_unscoped_tenant_access(
    scan_dir: Path,
    *,
    allowlist: dict[str, str] | None = None,
    whitelist_prefixes: tuple[str, ...] = (),
) -> list[str]:
    """Findet Manager-Zugriffe auf facility-tragende Modelle ohne Facility-Scope.

    Die Modellmenge kommt aus :func:`_tenant_model_names` (Registry-Ableitung +
    ``User``/``Facility``/``Organization``, Refs #2132), die Evidenz aus
    :func:`_has_scope_evidence` (Tokens aus :data:`_SCOPE_EVIDENCE`, relationale
    Formen zusaetzlich gegen :data:`_NON_SCOPING_LOOKUPS` geprueft) sowie der
    strukturellen Regel :func:`_chain_is_empty_queryset`.

    AST-basiert: gesucht wird der Knoten ``<Model>.objects``; bewertet wird die
    gesamte umschliessende Kette (siehe :func:`_evidence_source`). Kommentare,
    Docstrings und Strings koennen dadurch nicht faelschlich matchen (anders als
    bei reiner Textsuche).

    ``allowlist``-Schluessel: ``"<relpath>:<qualname>:<Model>"``, Wert = kurze
    Begruendung. Die Granularitaet ist bewusst zeilenunabhaengig, aber pro
    Model getrennt — ein neuer ``User``-Zugriff in einer nur fuer ``Facility``
    freigegebenen Funktion faellt weiterhin auf.
    """
    allowlist = allowlist or {}
    tenant_models = _tenant_model_names()
    violations: list[str] = []
    for py_file in sorted(scan_dir.rglob("*.py")):
        if py_file.name == "__init__.py":
            continue
        rel = py_file.relative_to(scan_dir).as_posix()
        if any(rel.startswith(prefix) for prefix in whitelist_prefixes):
            continue
        tree = ast.parse(py_file.read_text())
        parents = _parent_map(tree)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Attribute) and node.attr == "objects"):
                continue
            if not (isinstance(node.value, ast.Name) and node.value.id in tenant_models):
                continue
            model = node.value.id
            chain_source = ast.unparse(_chain_top(parents, node))
            if _chain_is_empty_queryset(chain_source) or _has_scope_evidence(_evidence_source(parents, node)):
                continue
            identifier = f"{rel}:{_enclosing_qualname(parents, node)}:{model}"
            if identifier in allowlist:
                continue
            violations.append(f"{identifier} (Zeile {node.lineno}): {chain_source[:120]}")
    return violations


@pytest.mark.django_db
class TestFacilityScopingGuard:
    """Ensure views always scope queries to the current facility."""

    # Refs #867 / #904: das ``views/system/``-Subpackage ist der
    # Superadmin-/System-Bereich. Cross-facility-Lookups sind dort *die
    # Aufgabe* — RLS-Bypass via ``app.is_super_admin`` (Migration 0085)
    # gibt super_admin alle Zeilen frei, der Manager-Filter waere
    # kontraproduktiv. Whitelist statt Manager-Workaround, damit die
    # Absicht des Subpackages explizit bleibt.
    #
    # Pfade relativ zu ``src/core/views/`` — alles unter ``system/``
    # ist erlaubt; Top-Level-System-Datei gibt es nach #904 nicht mehr.
    _OBJECTS_ALL_WHITELIST_PREFIXES = ("system/",)

    def test_no_unfiltered_objects_all_in_views(self):
        """Views must not use Model.objects.all() without facility filter."""
        views_dir = Path("src/core/views")
        violations = []
        for py_file in views_dir.rglob("*.py"):
            if py_file.name == "__init__.py":
                continue
            rel = py_file.relative_to(views_dir).as_posix()
            if any(rel.startswith(prefix) for prefix in self._OBJECTS_ALL_WHITELIST_PREFIXES):
                continue
            source = py_file.read_text()
            # Check for .objects.all() which could be cross-facility
            if ".objects.all()" in source:
                violations.append(f"{rel}: uses .objects.all()")
        assert not violations, f"Facility scoping violations: {violations}"


class TestScopedObjectGuard:
    """Kein ``get_object_or_404(<FacilityModel>, ...)`` ohne ``facility=``-Scope (Refs #1346).

    ``core.services.scoping.get_scoped_object`` macht das Facility-Filter fuer
    neue Call-Sites strukturell unvergesslich; dieser Guard verhindert das
    Wiederauftauchen des alten copy-paste-Musters OHNE Filter — genau das
    latente IDOR-Risiko, das der Scoping-Review #1346 identifiziert hat. Ein
    Model gilt als "facility-gescopt", wenn es (dynamisch introspektiert)
    einen direkten ``facility``-Feldnamen traegt. Transitive Kind-Lookups
    (``Episode``/``OutcomeGoal``/``Milestone`` ueber ``case=``/``goal__case=``)
    haben keinen eigenen FK und werden dadurch automatisch nicht erfasst.
    """

    _WHITELIST_PREFIXES = ("system/",)

    def test_synthetic_violation_is_detected(self, tmp_path):
        (tmp_path / "offender.py").write_text(
            "from django.shortcuts import get_object_or_404\n"
            "from core.models import Client\n\n"
            "def view(request, pk):\n"
            "    return get_object_or_404(Client, pk=pk)\n"
        )
        violations = find_unscoped_get_object_or_404(tmp_path)
        assert violations
        assert "offender.py" in violations[0]

    def test_scoped_call_with_facility_kwarg_is_not_flagged(self, tmp_path):
        (tmp_path / "ok.py").write_text(
            "from django.shortcuts import get_object_or_404\n"
            "from core.models import Client\n\n"
            "def view(request, pk):\n"
            "    return get_object_or_404(Client, pk=pk, facility=request.current_facility)\n"
        )
        assert not find_unscoped_get_object_or_404(tmp_path)

    def test_transitive_case_lookup_is_not_flagged(self, tmp_path):
        (tmp_path / "ok.py").write_text(
            "from django.shortcuts import get_object_or_404\n"
            "from core.models.episode import Episode\n\n"
            "def view(request, case, pk):\n"
            "    return get_object_or_404(Episode, pk=pk, case=case)\n"
        )
        assert not find_unscoped_get_object_or_404(tmp_path)

    def test_whitelisted_prefix_is_skipped(self, tmp_path):
        system_dir = tmp_path / "system"
        system_dir.mkdir()
        (system_dir / "audit.py").write_text(
            "from django.shortcuts import get_object_or_404\n"
            "from core.models import AuditLog\n\n"
            "def view(request, pk):\n"
            "    return get_object_or_404(AuditLog, pk=pk)\n"
        )
        assert not find_unscoped_get_object_or_404(tmp_path, whitelist_prefixes=self._WHITELIST_PREFIXES)

    def test_multiline_call_without_facility_is_detected(self, tmp_path):
        (tmp_path / "offender.py").write_text(
            "from django.shortcuts import get_object_or_404\n"
            "from core.models import WorkItem\n\n"
            "def view(request, pk):\n"
            "    return get_object_or_404(\n"
            "        WorkItem.objects.select_for_update(),\n"
            "        pk=pk,\n"
            "    )\n"
        )
        assert find_unscoped_get_object_or_404(tmp_path)

    def test_multiline_call_with_facility_is_not_flagged(self, tmp_path):
        (tmp_path / "ok.py").write_text(
            "from django.shortcuts import get_object_or_404\n"
            "from core.models import WorkItem\n\n"
            "def view(request, pk, facility):\n"
            "    return get_object_or_404(\n"
            "        WorkItem.objects.select_for_update(),\n"
            "        pk=pk,\n"
            "        facility=facility,\n"
            "    )\n"
        )
        assert not find_unscoped_get_object_or_404(tmp_path)

    def test_no_unscoped_get_object_or_404_in_views(self):
        views_dir = Path("src/core/views")
        violations = find_unscoped_get_object_or_404(views_dir, whitelist_prefixes=self._WHITELIST_PREFIXES)
        assert not violations, (
            "get_object_or_404(<FacilityModel>, ...) ohne facility=-Kwarg gefunden — "
            "core.services.scoping.get_scoped_object nutzen (Refs #1346).\n"
            f"Betroffen: {violations}"
        )


class TestEventAccessPolicyGuard:
    """Direct Event loads must go through get_visible_event_or_404.

    Reason: views bypassing the central loader leak the existence of
    higher-sensitivity events to lower roles via 403/masked-200 responses.
    """

    _EVENT_GET_PATTERN = re.compile(
        r"get_object_or_404\s*\(\s*Event(\s|\.|,|\()",
    )

    def test_no_direct_event_get_object_or_404_in_views(self):
        views_dir = Path("src/core/views")
        violations = []
        for py_file in views_dir.glob("*.py"):
            if py_file.name == "__init__.py":
                continue
            source = py_file.read_text()
            if self._EVENT_GET_PATTERN.search(source):
                violations.append(
                    f"{py_file.name}: direct get_object_or_404(Event, ...) — "
                    "use core.services.compliance.sensitivity.get_visible_event_or_404 instead"
                )
        assert not violations, f"Event access policy violations: {violations}"


class TestTenantModelScopeGuard:
    """Kein ungescopter Manager-Zugriff auf facility-tragende Modelle (Refs #1658, #2132).

    ``core_user``, ``core_facility`` und ``core_organization`` liegen bewusst
    **ausserhalb** von RLS (Auth-Grenze — siehe ``NOT_RLS_SCOPED`` in
    ``src/tests/test_rls.py`` und ADR-005); fuer sie ist der explizite Filter
    die **einzige** Huerde. Fuer die uebrigen facility-tragenden Tabellen faengt
    Postgres ein vergessenes Filter zwar ab — aber erst in Prod: auf SQLite
    (dev/test) gibt es keinen RLS-Backstop, und ein Cross-Facility-IDOR faellt
    dort still durch. Refs #2132 zieht den Guard deshalb ueber **alle** Modelle
    mit ``FacilityScopedManager`` (Registry-Ableitung, :func:`_tenant_model_names`).

    Der Guard scannt die request-nahen Schichten (``views/``, ``forms/``,
    ``services/``) nach ``<Model>.objects``-Ketten und verlangt eine Scope-
    Evidenz aus :data:`_SCOPE_EVIDENCE` (direkter ``facility=``-Filter, gescopter
    Helfer wie ``for_facility``/``visible_to``/``get_scoped_object``, leeres
    QuerySet oder ein transitiver Anker wie ``client=``/``case=``/``event=``).
    Alles andere muss mit Begruendung in einer der drei Allowlists stehen
    (``_VIEWS_ALLOWLIST``/``_FORMS_ALLOWLIST``/``_SERVICES_ALLOWLIST`` — #2132
    spricht verkuerzt von *einer* ``_ALLOWLIST``).

    Nicht erfasst: facility-tragende Modelle mit eigenem Manager
    (``RecentClientVisit``) und die Auth-Fremdmodelle ``TOTPDevice``/
    ``WebAuthnCredential``; ausserhalb der Scan-Verzeichnisse liegt
    ``src/core/retention/`` (siehe Modul-Docstring).
    """

    def test_synthetic_unscoped_filter_is_detected(self, tmp_path):
        (tmp_path / "offender.py").write_text(
            "from core.models import User\n\ndef view(request):\n    return User.objects.filter(is_active=True)\n"
        )
        violations = find_unscoped_tenant_access(tmp_path)
        assert violations
        assert "offender.py" in violations[0]
        assert "User.objects" in violations[0]

    def test_synthetic_unscoped_facility_access_is_detected(self, tmp_path):
        (tmp_path / "offender.py").write_text(
            "from core.models import Facility\n\ndef view(request):\n    return Facility.objects.all()\n"
        )
        assert find_unscoped_tenant_access(tmp_path)

    def test_facility_kwarg_is_not_flagged(self, tmp_path):
        (tmp_path / "ok.py").write_text(
            "from core.models import User\n\n"
            "def view(request, facility):\n"
            "    return User.objects.filter(facility=facility, is_active=True)\n"
        )
        assert not find_unscoped_tenant_access(tmp_path)

    def test_multiline_chain_with_facility_kwarg_is_not_flagged(self, tmp_path):
        (tmp_path / "ok.py").write_text(
            "from core.models import User\n\n"
            "def view(request, facility):\n"
            "    return (\n"
            "        User.objects.filter(\n"
            "            facility=facility,\n"
            "        )\n"
            "        .order_by('username')\n"
            "    )\n"
        )
        assert not find_unscoped_tenant_access(tmp_path)

    def test_self_scoped_request_user_is_not_flagged(self, tmp_path):
        (tmp_path / "ok.py").write_text(
            "from core.models import User\n\n"
            "def view(request):\n"
            "    return User.objects.filter(pk=request.user.pk).update(preferred_language='de')\n"
        )
        assert not find_unscoped_tenant_access(tmp_path)

    def test_non_tenant_model_is_not_flagged(self, tmp_path):
        """Ein Modell OHNE ``FacilityScopedManager`` bleibt ausserhalb des Guards.

        Refs #2132: Bis zur Registry-Ableitung pinnte dieser Test ``Client`` —
        genau das Modell, das der Guard jetzt bewachen SOLL. Der Pin ist damit
        auf ``RecentClientVisit`` umgestellt: es traegt zwar ein ``facility``-
        Feld, aber einen eigenen ``RecentClientVisitManager``, faellt also
        bewusst nicht unter die Ableitung (siehe Modul-Docstring).
        """
        assert "RecentClientVisit" not in _tenant_model_names()
        (tmp_path / "ok.py").write_text(
            "from core.models import RecentClientVisit\n\n"
            "def view(request):\n"
            "    return RecentClientVisit.objects.filter(is_favorite=True)\n"
        )
        assert not find_unscoped_tenant_access(tmp_path)

    def test_registry_derived_model_unscoped_filter_is_detected(self, tmp_path):
        """Ein facility-tragendes Modell aus der Registry faellt jetzt auch auf (Refs #2132)."""
        (tmp_path / "offender.py").write_text(
            "from core.models import Client\n\ndef view(request):\n    return Client.objects.filter(is_active=True)\n"
        )
        violations = find_unscoped_tenant_access(tmp_path)
        assert violations
        assert "offender.py" in violations[0]
        assert "Client.objects" in violations[0]

    def test_registry_derivation_covers_facility_scoped_models(self):
        """Die Ableitung sieht die ``FacilityScopedManager``-Modelle — inkl. Erben (Refs #2132)."""
        names = _tenant_model_names()
        # Direkte FacilityScopedManager-Nutzer …
        assert names >= {"Client", "Case", "WorkItem", "DeletionRequest"}
        # … EventManager/AttachmentManager kommen per Vererbung mit …
        assert names >= {"Event", "Attachment"}
        # … und die drei Tenant-Modelle ohne solchen Manager bleiben drin.
        assert names >= _EXPLICIT_TENANT_MODELS

    def test_for_facility_and_visible_to_are_evidence(self, tmp_path):
        """Die gescopten Manager-Methoden gelten als Evidenz (Refs #2132)."""
        (tmp_path / "ok.py").write_text(
            "from core.models import Client, Event\n\n"
            "def view(request, f):\n"
            "    people = Client.objects.for_facility(f)\n"
            "    events = Event.objects.visible_to(request.user)\n"
            "    return people, events\n"
        )
        assert not find_unscoped_tenant_access(tmp_path)

    def test_transitive_owner_anchor_is_evidence(self, tmp_path):
        """``client=``/``requested_by=request.user`` scopen ueber das Besitzer-Objekt."""
        (tmp_path / "ok.py").write_text(
            "from core.models import Case, DeletionRequest\n\n"
            "def view(request, person):\n"
            "    cases = Case.objects.filter(client=person)\n"
            "    requests = DeletionRequest.objects.filter(requested_by=request.user)\n"
            "    return cases, requests\n"
        )
        assert not find_unscoped_tenant_access(tmp_path)

    def test_get_scoped_object_wrapper_is_evidence(self, tmp_path):
        """Die Kette steht als ARGUMENT im Aufruf — ``_evidence_source`` faengt das."""
        (tmp_path / "ok.py").write_text(
            "from core.models import Client\n"
            "from core.services.scoping import get_scoped_object\n\n"
            "def view(request, pk):\n"
            "    return get_scoped_object(Client.objects.select_related('document_type'), request, pk=pk)\n"
        )
        assert not find_unscoped_tenant_access(tmp_path)

    def test_sibling_argument_does_not_bless_the_chain(self, tmp_path):
        """Nur der Funktions-NAME zaehlt, nicht ein Nachbar-Argument (Refs #2132)."""
        (tmp_path / "offender.py").write_text(
            "from core.models import Client\n\ndef view(request):\n    return log(request.user, Client.objects.all())\n"
        )
        assert find_unscoped_tenant_access(tmp_path)

    def test_bare_pk_lookup_is_still_flagged(self, tmp_path):
        """Reines ``pk=<Request-Wert>`` bleibt bewusst KEINE Evidenz — das IDOR-Muster."""
        (tmp_path / "offender.py").write_text(
            "from core.models import Client\n\ndef view(request, pk):\n    return Client.objects.get(pk=pk)\n"
        )
        violations = find_unscoped_tenant_access(tmp_path)
        assert violations
        assert "Client.objects" in violations[0]

    def test_empty_queryset_placeholder_is_not_flagged(self, tmp_path):
        """``Model.objects.none()`` liefert per Definition keine Zeile (Formular-Platzhalter)."""
        (tmp_path / "ok.py").write_text(
            "from core.models import DocumentType\n\n"
            "class Form:\n"
            "    document_type = Field(queryset=DocumentType.objects.none())\n"
        )
        assert not find_unscoped_tenant_access(tmp_path)

    def test_empty_queryset_union_evasion_is_detected(self, tmp_path):
        """``none()`` blesst NUR die ganze Kette (Cross-Review, Refs #2132).

        ``Client.objects.none().union(Client.objects.all())`` liefert alle Personen
        aller Einrichtungen — der Freibrief des leeren QuerySets darf sich nicht auf
        eine weitergefuehrte Kette uebertragen.
        """
        (tmp_path / "offender.py").write_text(
            "from core.models import Client\n\n"
            "def view(request):\n"
            "    return Client.objects.none().union(Client.objects.all())\n"
        )
        violations = find_unscoped_tenant_access(tmp_path)
        assert violations
        assert all("Client.objects" in violation for violation in violations)

    def test_relational_state_lookup_is_not_evidence(self, tmp_path):
        """``client__isnull``/``client__is_active`` sind Zustands-, keine Objektfilter."""
        (tmp_path / "offender.py").write_text(
            "from core.models import Case\n\n"
            "def view(request):\n"
            "    return Case.objects.filter(client__isnull=False, client__is_active=True)\n"
        )
        violations = find_unscoped_tenant_access(tmp_path)
        assert violations
        assert "Case.objects" in violations[0]

    def test_relational_object_lookup_is_still_evidence(self, tmp_path):
        """Gegenprobe: ein Lookup-Pfad MIT Objektbezug bleibt Evidenz."""
        (tmp_path / "ok.py").write_text(
            "from core.models import Case\n\n"
            "def view(request, people):\n"
            "    scoped = Case.objects.filter(client__facility=request.current_facility)\n"
            "    listed = Case.objects.filter(client__in=people)\n"
            "    return scoped, listed\n"
        )
        assert not find_unscoped_tenant_access(tmp_path)

    def test_evidence_inside_a_string_literal_does_not_count(self, tmp_path):
        """Ein Token im String-Literal ist keine Evidenz (Cross-Review)."""
        (tmp_path / "offender.py").write_text(
            "from django.db.models import Value\n\n"
            "from core.models import Case\n\n"
            "def view(request):\n"
            "    return Case.objects.annotate(marker=Value('case=')).all()\n"
        )
        violations = find_unscoped_tenant_access(tmp_path)
        assert violations
        assert "Case.objects" in violations[0]

    def test_allowlisted_call_site_is_skipped(self, tmp_path):
        (tmp_path / "auth.py").write_text(
            "from core.models import User\n\n"
            "class ResetView:\n"
            "    def form_valid(self, form):\n"
            "        return User.objects.filter(email__iexact='a@b.c').first()\n"
        )
        assert find_unscoped_tenant_access(tmp_path)
        assert not find_unscoped_tenant_access(
            tmp_path,
            allowlist={"auth.py:ResetView.form_valid:User": "pre-auth"},
        )

    def test_allowlist_is_per_model_not_per_function(self, tmp_path):
        """Ein Freibrief fuer ``Facility`` deckt keinen ``User``-Zugriff mit ab."""
        (tmp_path / "mixed.py").write_text(
            "from core.models import Facility, User\n\n"
            "def report(request):\n"
            "    return Facility.objects.count(), User.objects.count()\n"
        )
        remaining = find_unscoped_tenant_access(
            tmp_path,
            allowlist={"mixed.py:report:Facility": "systemweite Kennzahl"},
        )
        assert len(remaining) == 1
        assert "mixed.py:report:User" in remaining[0]

    def test_whitelisted_prefix_is_skipped(self, tmp_path):
        system_dir = tmp_path / "system"
        system_dir.mkdir()
        (system_dir / "dashboard.py").write_text(
            "from core.models import Facility\n\ndef view(request):\n    return Facility.objects.all()\n"
        )
        assert not find_unscoped_tenant_access(tmp_path, whitelist_prefixes=("system/",))

    # --- Bestandsaufnahme: Scan-Bereiche + begruendete Allowlist ------------
    #
    # Gescannt werden die drei request-nahen Schichten. ``views/system/`` ist
    # wie bei ``TestFacilityScopingGuard._OBJECTS_ALL_WHITELIST_PREFIXES``
    # ausgenommen (Refs #867/#904): cross-facility-Sicht ist dort die Aufgabe
    # des Subpackages, RLS gibt super_admin per ``app.is_super_admin`` ohnehin
    # alle Zeilen frei.
    _VIEWS_DIR = Path("src/core/views")
    _FORMS_DIR = Path("src/core/forms")
    _SERVICES_DIR = Path("src/core/services")
    _VIEW_WHITELIST_PREFIXES = ("system/",)

    # Pre-Auth-Identitaetslookups: zum Zeitpunkt des Lookups existiert noch
    # keine Session und damit kein ``request.current_facility`` — die Facility
    # ist erst das *Ergebnis* der Identifikation, nicht ihre Voraussetzung.
    _VIEWS_ALLOWLIST = {
        "auth.py:RateLimitedPasswordResetView._audit_request:User": (
            "Passwort-Reset: E-Mail-Lookup vor jeder Authentifizierung; Anti-Enumeration "
            "ist separat geloest (identische Antwort mit/ohne Treffer, Refs #598/#791)."
        ),
        "lockout_recovery.py:_recovery_recipients:User": (
            "Lockout recovery by e-mail runs before authentication without a facility "
            "context; each active account of the address gets only its own link."
        ),
        "lockout_recovery.py:LockoutRecoveryBackupCodeView.form_valid:User": (
            "Backup-Code-Recovery per Benutzername — pre-auth, kein Facility-Kontext."
        ),
    }

    # Forms bauen facility-gefilterte Auswahl-Querysets
    # (``assigned_to``/``lead_user``); eine Ausnahme fuer das gespeicherte Konto.
    _FORMS_ALLOWLIST: dict[str, str] = {
        "mixins.py:stored_account:User": (
            "Reads only the account a record of the own facility already names, never a submitted "
            "key; the forms label an account of another facility without its name (Refs #3356)."
        ),
    }

    # Fuenf legitime Kategorien: (1) deploymentweite Compliance-/Super-Admin-
    # Kennzahlen, (2) Identitaets-Reloads eines bereits serverseitig
    # aufgeloesten Subjekts per Primaerschluessel, (3) instanzweite Wartung
    # (Schluesselrotation, Datei-/Job-Aufraeumung) ohne Facility-Bezug,
    # (4) die Auth-Grenze (Lockout/Recovery) — sie liegt VOR der Facility-Wahl,
    # (5) Generic-FK-Ziele, deren ``target_id`` serverseitig aus einer bereits
    # gescopten Menge stammt (der Guard sieht dort kein ``client=``/``event=``,
    # weil die Spalte generisch ``target_id`` heisst).
    #
    # Refs #2132: Die Kategorien (3)-(5) und der Grossteil der Eintraege kamen
    # mit der Ausweitung auf alle FacilityScopedManager-Modelle dazu. Jeder
    # Eintrag wurde einzeln am Code geprueft; ein echter Cross-Facility-Zugriff
    # ist NICHT darunter (sonst waere er ein Befund, kein Allowlist-Eintrag).
    _SERVICES_ALLOWLIST = {
        "extended_list_tables.py:_users:User": (
            "The system audit filter includes accounts from all facilities only for an installation administrator "
            "outside facility mode. The facility branch filters by the administrator's own facility."
        ),
        "extended_list_tables.py:_facilities:Facility": (
            "The system audit and Legal Hold filters list every facility only for an installation administrator "
            "outside facility mode."
        ),
        "compliance/retention_approvers.py:_retention_approver_checks:Facility": (
            "Installation-wide compliance card for the super admin: counts active reviewers with "
            "the retention roles and deletion right in every facility under rls_bypass_for_read."
        ),
        "compliance/app_superuser.py:_app_superuser_checks:User": (
            "Compliance-Check auf DB-Superuser — deploymentweit per Definition; "
            "gerendert nur im Super-Admin-Bereich (views/system/compliance.py)."
        ),
        "compliance/deletion_approvers.py:_deletion_approver_checks:Facility": (
            "Installation-wide compliance card for the super admin: counts the active approvers "
            "of every facility, read under ``rls_bypass_for_read`` like ``_retention_config_checks``."
        ),
        "compliance/retention.py:_retention_config_checks:Facility": (
            "Aggregierte Warnung fuer explizit unbegrenzte Audit-Aufbewahrung — "
            "deploymentweit per Definition, vollstaendig in rls_bypass_for_read gekapselt "
            "und nur im Super-Admin-Compliance-Bereich gerendert (Refs #2053)."
        ),
        "compliance/mfa.py:_mfa_checks:User": (
            "MFA-Quote ueber alle MFA-pflichtigen Rollen — deploymentweite Kennzahl "
            "des Compliance-Dashboards, nicht facility-bezogen."
        ),
        "dashboard/main.py:super_admin_dashboard_context:Facility": (
            "Super-Admin-Dashboard: Anzahl aller Einrichtungen ist der Zweck der Kachel."
        ),
        "dashboard/main.py:super_admin_dashboard_context:User": (
            "Super-Admin-Dashboard: deploymentweite Nutzerzahl ist der Zweck der Kachel."
        ),
        "compliance/breach_detection.py:_record_candidates:User": (
            "Reloads the account of a server-side facility finding by its resolved pk (Refs #3316)."
        ),
        "compliance/breach_detection.py:record_super_admin_login_alarm:User": (
            "Locks the signed-in system account's own row by its resolved pk; "
            "``role=SUPER_ADMIN`` is the selection, with or without an assigned facility (Refs #3316)."
        ),
        "compliance/breach_detection.py:_sign_in_scopes:Facility": (
            "Facilities whose own chain holds the account's failed sign-ins, read by the "
            "breach cron to count those rows there; never a tenant view (Refs #3316)."
        ),
        "compliance/breach_detection.py:_lock_finding_accounts:User": (
            "Locks the accounts of server-side system findings by pk before the duplicate check; "
            "both scans supply server-side account ids (Refs #3316)."
        ),
        "user_access.py:create_invited_user:Facility": (
            "Asks only whether the facility the caller has already resolved still exists, after the commit of the "
            "new account has failed; the answer decides between two refusals and never reaches a list (Refs #3360)."
        ),
        "user_access.py:resend_invitation_for_any_user:User": (
            "Installation-wide invitation by the system administration: the function refuses every actor but an "
            "active ``super_admin`` first and then locks the one account by its resolved pk (Refs #3356)."
        ),
        "security/credentials.py:rotate_offline_salt:User": (
            "Signalfreies ``update()`` auf die EIGENE, bereits aufgeloeste PK des Users "
            "(Salt-Rotation im Credential-Widerruf, Refs #1965) — kein Request-Input. "
            "``QuerySet.update()`` ist hier Pflicht, nicht Stil: die Rotation laeuft auch "
            "aus dem ``post_save``-Receiver des Rechteentzugs, ein ``save()`` wuerde sich "
            "selbst erneut ausloesen. Die Stelle lag bis #1965 in "
            "``signals/offline_invalidation.py`` und damit ausserhalb dieses Scans."
        ),
        "security/credentials.py:_store_new_password:User": (
            "Locks the account whose password is replaced, by the primary key of the signed-in session, of the "
            "verified link or of the account named on the command line; no other request input (Refs #3356)."
        ),
        "security/lockout_recovery.py:verify_recovery_token:User": (
            "Aufloesung der PK aus einem signierten Recovery-Token — pre-auth."
        ),
        "demo_scenarios.py:facility_for_scenario:Facility": (
            "Demo-Bereichsauswahl (Refs #2285): loest die Facility zu einem Szenario "
            "AUF — der Name kommt ausschliesslich aus dem serverseitigen Katalog "
            "(core.seed.scenarios, Refs #2279), nie aus Request-Parametern, und laeuft "
            "pre-auth (kein request.current_facility). Strukturell identisch zu "
            "security/lockout_recovery.py:verify_recovery_token:User oben."
        ),
        "security/login_lockout.py:is_locked:User": (
            "``select_for_update()``-Reload des bereits aufgeloesten Users per eigener "
            "PK (Lock-Reihenfolge, Refs #1000) — kein Request-Input."
        ),
        "security/mfa.py:store_backup_codes:User": (
            "Lock and clear the recovery proof for the authenticated account supplied by setup or renewal. "
            "The primary key comes from the resolved user. Backup codes are account-wide (Refs #2856)."
        ),
        "security/mfa.py:issue_backup_recovery_proof:User": (
            "Write the proof to the same account already locked by the facility-scoped mfa_change_transaction "
            "after successful verification (Refs #2856)."
        ),
        "file_vault/policy.py:refuse_deleted_account:User": (
            "Asks whether the signed-in account of the running request still exists, by its own primary key; no other "
            "request input. An account that was moved to another facility meanwhile still exists (Refs #3356)."
        ),
        # --- (2) Reload/Sperre per bereits serverseitig aufgeloester PK ----
        "client/main.py:_delete_event_attachments_for_client:Event": (
            "``event_ids`` stammt aus der Loeschkaskade der bereits aufgeloesten Person "
            "(Anhang-Abraeumung, M24/Refs #1738) — serverseitig erzeugte ID-Menge."
        ),
        "client/main.py:_delete_owned_attachments_for_client:Case": (
            "``case_ids`` stammt aus ``_redact_cases_and_episodes`` derselben Kaskade — "
            "serverseitig erzeugte ID-Menge, kein Request-Input."
        ),
        "client/main.py:_generalize_event_timestamps:Event": (
            "Zeitstempel-Bucketing auf ``event_ids`` der anonymisierten Person; das "
            "``bulk_update`` schreibt genau die zuvor gelesenen Zeilen zurueck."
        ),
        "client/main.py:anonymize_eligible_soft_deleted_clients:Client": (
            "``select_for_update()``-Reload per ``client_pk`` aus der zuvor ermittelten "
            "Kandidatenmenge der K-Anon-Bridge (Cron-Pfad, kein Request-Input)."
        ),
        "client/locking.py:lock_clients:Client": (
            "Gemeinsamer Personen-Sperrhelfer (Refs #2268): sperrt genau die bereits "
            "aufgeloesten PKs der Aufruferin in PK-Reihenfolge — Deadlock-Vermeidung, "
            "kein neuer Lookup. Loest ``client/merge.py:_locked_clients:Client`` ab."
        ),
        "client/restriction.py:_restricted_flag:Client": (
            "Liest die eine Art.-18-Spalte frisch zur uebergebenen Personen-PK/-Instanz; "
            "die Person hat der Aufrufer bereits gescopt aufgeloest (Refs #2045)."
        ),
        "client/dsgvo_package.py:_read_package_row:Facility": (
            "The primary key comes from the facility the caller has already resolved; the one statement reads "
            "that facility's row and settings row, Exists values over the records of that one facility and its "
            "document type periods, each filtered by it. The facility row is the base so that a facility "
            "without a settings row still gives one row with the module defaults (Refs #3317)."
        ),
        "events/crud.py:_lock_client_row:Client": (
            "Koordinationspunkt ADR-050 D2: sperrt die Personenzeile zur ``client_id`` "
            "des bereits gescopten Ereignisses — reine Sperre, liest nur ``pk``."
        ),
        "events/crud.py:_assert_current_client_binding:Event": (
            "Revalidierung der Personenzuordnung an der EIGENEN Ereigniszeile nach der "
            "Sperrwartezeit (ADR-050 D2) — ``pk=event.pk``, kein Request-Input."
        ),
        "config/report_display.py:save_report_display:ReportDisplaySetting": (
            "Upsert of the rows the function builds itself with ``facility=request.current_facility`` under that "
            "facility's ``configuration_write`` lock; the conflict target ``facility, report_slug`` updates only "
            "the own facility's rows, the slugs come from the backend registry (Refs #3143)."
        ),
        # --- (5) Generic-FK-Ziele aus serverseitig gescopten ID-Mengen ------
        "case/deletion.py:_redact_case_deletion_request:DeletionRequest": (
            "Generic-FK-Redaktion zum EIGENEN, bereits gescopten Fall "
            "(``target_id=case.pk``); die generische Spalte heisst ``target_id``, "
            "deshalb greift der ``case=``-Anker hier nicht."
        ),
        "client/main.py:_redact_deletion_requests:DeletionRequest": (
            "Generic-FK-Redaktion auf ``target_id__in=event_ids`` der anonymisierten "
            "Person — serverseitig erzeugte ID-Menge."
        ),
        "client/main.py:_redact_client_deletion_request:DeletionRequest": (
            "Generic-FK-Redaktion zur EIGENEN Person (``target_id=client.pk``)."
        ),
        "client/main.py:_redact_case_deletion_requests:DeletionRequest": (
            "Generic-FK-Redaktion auf ``target_id__in=case_ids`` derselben Kaskade."
        ),
        "client/main.py:_redact_merged_source_references:DeletionRequest": (
            "Merge-Nachlauf: Redaktion der Antraege zu ``moved_event_ids`` — die IDs "
            "stammen aus der gerade durchgefuehrten, gescopten Zusammenfuehrung."
        ),
        "client/main.py:_redact_retention_proposals:RetentionProposal": (
            "Generic-FK-Redaktion der Aufbewahrungs-Vorschlaege zu ``event_ids`` der anonymisierten Person."
        ),
        "client/main.py:_redact_merged_source_references:RetentionProposal": (
            "Merge-Nachlauf, Vorschlags-Seite: dieselbe ``moved_event_ids``-Menge wie beim DeletionRequest-Zweig."
        ),
        # --- (1) deploymentweite Compliance-/Super-Admin-Kennzahlen ---------
        "compliance/breach_detection.py:detect_anonymous_login_bursts:AuditLog": (
            "Anonyme Login-Bursts sind per Definition facility-LOS: die Zeilen tragen "
            "``facility=None`` (unbekannter Username, keine Zuordnung moeglich). "
            "``facility__isnull=True`` ist hier die Auswahl, nicht ihr Fehlen."
        ),
        "compliance/breach_detection.py:_already_reported_system:AuditLog": (
            "Deduplicates the installation-wide (``facility=None``) findings, for the same "
            "reason as the burst detector next to it."
        ),
        "compliance/breach_detection.py:_sign_in_alarm_exists:AuditLog": (
            "Deduplicates sign-in alarms by kind and account across chains: an alarm a facility "
            "or the system scan recorded before the account changed its role or facility "
            "stands for the ongoing pattern for 24 hours (Refs #3316). Read by the breach cron, never a tenant view."
        ),
        "compliance/breach_detection.py:_sign_in_scope:AuditLog": (
            "The system scan finds candidates in all chains. A system account counts rows by its current "
            "role, in whichever chain an earlier release or a former role wrote them "
            "(Refs #3316). A facility's scan filters by its facility and adds only the "
            "system chain's rows of its own accounts, such as a demoted system account's."
        ),
        "compliance/breach_detection.py:count_failed_webhook_deliveries:AuditLog": (
            "Exit code of the installation-wide breach cron: counts failed webhook "
            "deliveries of the current run across all facilities and the system scope "
            "(Refs #2719); only the cron command reads it, never a tenant view."
        ),
        "compliance/audit_events.py:_audit_event_checks:AuditLog": (
            "Zahl kritischer Audit-Events der letzten 24h ueber die ganze Instanz — "
            "Zweck der Compliance-Kachel, gerendert nur im Super-Admin-Bereich."
        ),
        "compliance/backup.py:_restore_checks:AuditLog": (
            "Letzte verifizierte Wiederherstellung der INSTANZ (Backup ist nicht "
            "facility-granular) — deploymentweite Betriebskennzahl."
        ),
        "compliance/db_roles.py:_latest_db_roles_marker:AuditLog": (
            "Latest result of check_db_roles (Refs #2415) — the DB roles apply to the "
            "whole instance; only system rows (facility IS NULL) are read."
        ),
        "compliance/cron.py:_latest:AuditLog": (
            "Letzter Lauf eines Hintergrundjobs; die Jobs laufen instanzweit, ihre "
            "Audit-Zeilen tragen keine sinnvolle Facility-Einschraenkung."
        ),
        "compliance/retention.py:_retention_checks:AuditLog": (
            "Letzter abgeschlossener Aufbewahrungslauf der Instanz — Gegenstueck zu "
            "``_retention_config_checks`` (Refs #2053), gleiche Begruendung."
        ),
        "dashboard/main.py:super_admin_dashboard_context:AuditLog": (
            "Super-Admin-Dashboard: deploymentweite Audit-Zahlen (gesamt/kritisch) sind "
            "der Zweck der Kachel — wie die Facility-/User-Zaehler daneben."
        ),
        # --- (3) instanzweite Wartung ohne Facility-Bezug -------------------
        "file_vault/cleanup.py:cleanup_orphan_storage_files:Attachment": (
            "Waisen-Sweep auf dem MEDIA_ROOT: die Menge der bekannten "
            "``storage_filename`` MUSS instanzweit sein — eine facility-gefilterte "
            "Liste wuerde fremde, sehr wohl referenzierte Dateien als Waisen loeschen."
        ),
        "file_vault/cleanup.py:cleanup_orphan_storage_files:ImportJob": (
            "Gleicher Sweep, Schutzmenge der offenen Importlaeufe — instanzweit aus demselben Grund."
        ),
        "file_vault/rotation.py:_reencrypt_events:Event": (
            "Schluesselrotation verschluesselt ALLE Zeilen der Instanz neu (der Schluessel "
            "ist deploymentweit) — bewusst facility-uebergreifend, Ops-Pfad ohne Request."
        ),
        "file_vault/rotation.py:_reencrypt_rectification_requests:RectificationRequest": (
            "Schluesselrotation, Berichtigungsantrags-Zweig — gleiche Begruendung."
        ),
        "file_vault/rotation.py:_reencrypt_attachments:Attachment": (
            "Schluesselrotation, Anhang-Zweig — gleiche Begruendung."
        ),
        "file_vault/rotation.py:_reencrypt_saved_list_filters:SavedListFilter": (
            "Deployment-wide key rotation must include personal definitions from every facility (Refs #2911)."
        ),
        "file_vault/rotation.py:_rotate_article_revisions:KnowledgeArticleRevision": (
            "Enumerate revision IDs across the deployment for key rotation. Every payload is read and updated "
            "inside its facility scope with the article locked (Refs #3041)."
        ),
        "file_vault/rotation.py:_reencrypt_shift_handover_notes:ShiftHandoverNote": (
            "Schluesselrotation, Schichtnotiz-Zweig (Refs #2042) — gleiche Begruendung."
        ),
        "file_vault/rotation.py:_reencrypt_personal_notes:PersonalNote": (
            "Schluesselrotation, Notizblock-Zweig (Refs #2935) — gleiche Begruendung."
        ),
        "file_vault/file_rotation.py:rotate_files:Attachment": (
            "File re-encryption rewrites ALL attachment files of the installation (the key "
            "ring is deployment-wide); ops path behind the maintenance role, no request input. "
            "The optional facility filter only narrows the run (Refs #2526)."
        ),
        "file_vault/file_rotation.py:verify_files:Attachment": (
            "Primary-key-only verification of all referenced attachment files — same reasoning."
        ),
        "file_vault/file_rotation.py:_rotate_attachment:Attachment": (
            "Row lock on the attachment being rotated (pk and facility re-checked after the lock) — same reasoning."
        ),
        # --- (4) Auth-Grenze: Lockout/Recovery vor der Facility-Wahl --------
        "security/lockout_recovery.py:_latest_failed_anchor:AuditLog": (
            "Fehlversuchs-Anker zum bereits aufgeloesten ``user`` — die Sperre gilt am "
            "Login und damit VOR jedem Facility-Kontext (pre-auth)."
        ),
        "security/recovery_mail.py:unlock_mail_anchor:AuditLog": (
            "Latest unlock of the already resolved ``user`` that keys the unlock-mail "
            "cooldown (Refs #3232) -- pre-auth like the recovery token next to it."
        ),
        "security/lockout_recovery.py:verify_recovery_token:AuditLog": (
            "Prueft Anker und Entsperrung zum ``user`` aus dem signierten Token — "
            "pre-auth, kein ``request.current_facility`` vorhanden."
        ),
        "security/login_lockout.py:_locked_among:AuditLog": (
            "Failed-login and unlock rows of accounts the caller already resolved: the "
            "``user`` of the login (pre-auth, Refs #1000) or the list of "
            "``manageable_users(facility)``; ``user_id__in`` carries the facility. One "
            "decision for list and detail (Refs #3316)."
        ),
        # --- Basis-QuerySets, die der Aufrufer scoped ------------------------
        "case/cases.py:cases_with_live_client:Case": (
            "Basis-QuerySet ohne Facility-Filter — bewusst: es liefert ein "
            "``FacilityScopedQuerySet``, das JEDER Aufrufer scoped "
            "(``.for_facility(...)`` in ``views/cases.py:266`` bzw. "
            "``get_scoped_object(cases_with_live_client(), request, pk=...)`` in "
            "``views/cases.py:400,483`` und ``views/case_episodes.py:46,57,85,92,119``). "
            "Die Funktion zieht nur die Papierkorb-/Widerrufsgrenze (Refs #1737/#1771/#1818). "
            "Aufgefallen erst mit der Lookup-Suffix-Haertung: ``client__is_deleted``/"
            "``client__is_active`` sind Zustands-, keine Objektfilter."
        ),
        # --- Einzelfaelle mit eigener Begruendung ---------------------------
        "client/main.py:_normalize_document_type_kwarg:DocumentType": (
            "Aufloesung der ``document_type_id``-Schreibweise; die Facility-Grenze zieht "
            "unmittelbar danach ``check_document_type`` in ``clean_dynamic_data`` "
            "(``document_type.facility_id != facility.pk`` -> ValidationError, Refs "
            "#1833). Bewusst hier belassen: ein Vorab-Scope wuerde die fachliche "
            "Meldung 'gehoert nicht zu dieser Einrichtung' gegen 'existiert nicht' "
            "tauschen."
        ),
        "dashboard/activity.py:activity_target_prefetch:Event": (
            "``GenericPrefetch``-Queryset zum Aufloesen der GenericFK-Ziele bereits "
            "gescopter ``Activity``-Zeilen — es waehlt keine Zeilen aus, es folgt den "
            "``target_id`` der Elternmenge."
        ),
    }

    _FAILURE_HINT = (
        "Ungescopter Manager-Zugriff auf ein facility-tragendes Modell gefunden "
        "(Modellmenge: alle FacilityScopedManager-Modelle aus der Registry plus "
        "User/Facility/Organization). Bei den drei Tenant-Tabellen ist der explizite "
        "Filter die EINZIGE Huerde (Auth-Grenze, siehe NOT_RLS_SCOPED in "
        "src/tests/test_rls.py); bei allen uebrigen faengt RLS den Fehler erst in Prod "
        "ab — auf SQLite (dev/test) gibt es keinen DB-Backstop. Bitte ``facility=…`` "
        "ergaenzen bzw. ``.for_facility(…)``/``.visible_to(…)``/"
        "``core.services.scoping.get_scoped_object`` nutzen; ein Filter ueber ein "
        "bereits gescoptes Besitzer-Objekt (``client=``/``case=``/``event=``) zaehlt "
        "ebenfalls. Ist der Zugriff bewusst facility-uebergreifend, gehoert er mit "
        "Begruendung in die passende Allowlist von TestTenantModelScopeGuard.\n"
        "Refs #1658 / #1376 / #2132.\nBetroffen: "
    )

    def test_no_unscoped_tenant_access_in_views(self):
        violations = find_unscoped_tenant_access(
            self._VIEWS_DIR,
            allowlist=self._VIEWS_ALLOWLIST,
            whitelist_prefixes=self._VIEW_WHITELIST_PREFIXES,
        )
        assert not violations, f"{self._FAILURE_HINT}{violations}"

    def test_no_unscoped_tenant_access_in_forms(self):
        violations = find_unscoped_tenant_access(self._FORMS_DIR, allowlist=self._FORMS_ALLOWLIST)
        assert not violations, f"{self._FAILURE_HINT}{violations}"

    def test_no_unscoped_tenant_access_in_services(self):
        violations = find_unscoped_tenant_access(self._SERVICES_DIR, allowlist=self._SERVICES_ALLOWLIST)
        assert not violations, f"{self._FAILURE_HINT}{violations}"

    @pytest.mark.parametrize(
        ("scan_dir_attr", "allowlist_attr", "prefixes_attr"),
        [
            ("_VIEWS_DIR", "_VIEWS_ALLOWLIST", "_VIEW_WHITELIST_PREFIXES"),
            ("_FORMS_DIR", "_FORMS_ALLOWLIST", None),
            ("_SERVICES_DIR", "_SERVICES_ALLOWLIST", None),
        ],
    )
    def test_allowlist_has_no_stale_entries(self, scan_dir_attr, allowlist_attr, prefixes_attr):
        """Jeder Allowlist-Eintrag muss einer real existierenden Call-Site entsprechen.

        Verhindert, dass ein Freibrief nach einem Refactor stehen bleibt und
        spaeter unbemerkt eine *neue* ungescopte Stelle mit abdeckt.
        """
        prefixes = getattr(self, prefixes_attr) if prefixes_attr else ()
        found = {
            violation.split(" (Zeile ")[0]
            for violation in find_unscoped_tenant_access(getattr(self, scan_dir_attr), whitelist_prefixes=prefixes)
        }
        stale = sorted(set(getattr(self, allowlist_attr)) - found)
        assert not stale, (
            "Veraltete Allowlist-Eintraege in TestTenantModelScopeGuard — die Call-Site "
            f"existiert nicht mehr oder ist inzwischen gescoped. Bitte entfernen: {stale}"
        )


# --- Slug-Bulk-Mutation-Guard (Refs #1709, #1058) ----------------------------
#
# FieldGroup/FieldTemplate/DocumentType.slug ist der M2-Paketformat-Identifier
# und seit Migration 0116 (FieldGroup/FieldTemplate) bzw. 0117 (DocumentType)
# per DB-Trigger unveraenderlich (ENABLE ALWAYS). Der Trigger ist die
# Wahrheit — dieser Guard verhindert nur, dass ein ORM-Bulk-Pfad, der ihn
# zwangslaeufig zum Scheitern bringen wuerde (statt frueh und lesbar im Code
# aufzufallen), ueberhaupt erst geschrieben wird.
_SLUG_IMMUTABLE_MODELS = frozenset({"FieldGroup", "FieldTemplate", "DocumentType"})


def _guarded_core_python_files(scan_dir: Path) -> list[Path]:
    """Core-``.py``-Dateien fuer den Slug-Bulk-Mutation-Guard.

    Migrationen sind bewusst ausgenommen: Backfill-``RunPython``-Schritte
    operieren auf eingefrorenen historischen Modellen (``apps.get_model``)
    und laufen kontrolliert VOR dem Anlegen des jeweiligen Slug-Immutable-
    Triggers fuer die betroffene Tabelle (z. B. Migration 0117 backfuellt
    ``DocumentType.slug`` per ``bulk_update`` und legt den Trigger erst
    danach an) — ein manuell reviewter Einzelfall pro Migration, kein
    Laufzeit-ORM-Bypass-Risiko wie im App-Code, gegen das dieser Guard
    schuetzt.
    """
    return [
        f
        for f in sorted(scan_dir.rglob("*.py"))
        if f.name != "__init__.py" and "migrations" not in f.relative_to(scan_dir).parts
    ]


def find_slug_mutating_bulk_calls(source: str) -> list[str]:
    """Findet ``.update(slug=...)`` / ``bulk_update(..., ["slug", ...])`` auf
    ``FieldGroup``/``FieldTemplate``/``DocumentType`` (siehe
    ``_SLUG_IMMUTABLE_MODELS``).

    AST-basiert (Muster ``find_unscoped_tenant_access``): Kommentare/Docstrings/
    Strings ausserhalb echter Call-Argumente koennen nicht faelschlich matchen.

    (a) ``<chain>.update(slug=…)``: die volle Call-Kette muss den Modellnamen
        ``FieldGroup``/``FieldTemplate``/``DocumentType`` als Token enthalten
        (z.B. ``FieldGroup.objects.filter(pk=x)``) — ein Update auf einem
        anderen Modell mit zufaellig gleichnamigem ``slug=``-Kwarg wird NICHT
        geflaggt.
    (b) ``<chain>.bulk_update(objs, [...])``: die Feldliste (2. Positions-
        argument) enthaelt das String-Literal ``"slug"`` UND die Call-Kette
        nennt eines der drei Modelle.
    """
    tree = ast.parse(source)
    parents = _parent_map(tree)
    violations: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute):
            continue

        if func.attr == "update":
            if not any(kw.arg == "slug" for kw in node.keywords):
                continue
        elif func.attr == "bulk_update":
            if len(node.args) < 2 or not isinstance(node.args[1], (ast.List, ast.Tuple)):
                continue
            if not any(isinstance(elt, ast.Constant) and elt.value == "slug" for elt in node.args[1].elts):
                continue
        else:
            continue

        chain_source = ast.unparse(_chain_top(parents, node))
        if not any(model in chain_source for model in _SLUG_IMMUTABLE_MODELS):
            continue
        violations.append(f"Zeile {node.lineno} ({_enclosing_qualname(parents, node)}): {chain_source[:160]}")
    return violations


class TestSlugMutationGuard:
    """Kein ``.update(slug=…)``/``bulk_update(…, ["slug"])`` auf FieldGroup/
    FieldTemplate/DocumentType (Refs #1709, #1058) — der DB-Trigger aus
    Migration 0116 (FieldGroup/FieldTemplate) bzw. 0117 (DocumentType)
    wuerde jeden solchen Aufruf ohnehin mit ``DatabaseError`` scheitern
    lassen; der Guard macht das strukturell unmoeglich statt es dem Trigger
    zur Laufzeit zu ueberlassen.
    """

    def test_synthetic_update_call_is_detected(self) -> None:
        source = (
            "from core.models import FieldGroup\n\n"
            "def reorder(pk):\n"
            "    FieldGroup.objects.filter(pk=pk).update(slug='x')\n"
        )
        violations = find_slug_mutating_bulk_calls(source)
        assert violations
        assert "FieldGroup" in violations[0]

    def test_synthetic_bulk_update_call_is_detected(self) -> None:
        source = (
            "from core.models import FieldTemplate\n\n"
            "def sync(objs):\n"
            "    FieldTemplate.objects.bulk_update(objs, ['name', 'slug'])\n"
        )
        assert find_slug_mutating_bulk_calls(source)

    def test_documenttype_update_call_is_detected(self) -> None:
        """M2 (Refs #1058): DocumentType.slug ist seit Migration 0117 ebenso
        per DB-Trigger unveraenderlich wie FieldGroup/FieldTemplate.slug."""
        source = (
            "from core.models import DocumentType\n\n"
            "def rename(pk, value):\n"
            "    DocumentType.objects.filter(pk=pk).update(slug=value)\n"
        )
        violations = find_slug_mutating_bulk_calls(source)
        assert violations
        assert "DocumentType" in violations[0]

    def test_sort_order_update_is_not_flagged(self) -> None:
        source = (
            "from core.models import FieldGroup\n\n"
            "def reorder(pk, position):\n"
            "    FieldGroup.objects.filter(pk=pk).update(sort_order=position)\n"
        )
        assert not find_slug_mutating_bulk_calls(source)

    def test_unrelated_model_with_slug_kwarg_is_not_flagged(self) -> None:
        # DocumentType war hier vor M2/#1058 das Beispiel fuer ein
        # "unbeteiligtes" Modell — seit Migration 0117 gehoert es selbst zu
        # ``_SLUG_IMMUTABLE_MODELS`` (siehe
        # ``test_documenttype_update_call_is_detected`` oben), daher hier ein
        # echt unbeteiligtes Modell.
        source = (
            "from core.models import Client\n\n"
            "def rename(pk, value):\n"
            "    Client.objects.filter(pk=pk).update(slug=value)\n"
        )
        assert not find_slug_mutating_bulk_calls(source)

    def test_bulk_update_without_slug_in_fields_is_not_flagged(self) -> None:
        source = (
            "from core.models import FieldGroup\n\n"
            "def sync(objs):\n"
            "    FieldGroup.objects.bulk_update(objs, ['name', 'sort_order'])\n"
        )
        assert not find_slug_mutating_bulk_calls(source)

    def test_bare_slug_string_literal_outside_bulk_update_is_not_flagged(self) -> None:
        source = (
            "from core.models import FieldGroup\n\n"
            "def audit_payload(group):\n"
            "    return {'slug': group.slug, 'operation': 'slug'}\n"
        )
        assert not find_slug_mutating_bulk_calls(source)

    def test_migrations_directory_is_excluded_from_scan(self) -> None:
        # Refs #1058: Migration 0117 backfuellt DocumentType.slug per
        # ``bulk_update`` innerhalb ihres eigenen RunPython-Schritts, bevor
        # ihr eigener Slug-Immutable-Trigger existiert — ein legitimer,
        # manuell reviewter Fall, den dieser Guard nicht als Verstoss werten
        # darf (sonst waere die Migration selbst nicht schreibbar).
        files = _guarded_core_python_files(Path("src/core"))
        assert not any("migrations" in f.parts for f in files)
        assert any(f.name == "document_type.py" for f in files), "Sanity-Check: Modelle bleiben im Scan"

    def test_no_slug_mutating_bulk_calls_in_core(self) -> None:
        scan_dir = Path("src/core")
        violations = []
        for py_file in _guarded_core_python_files(scan_dir):
            rel = py_file.relative_to(scan_dir).as_posix()
            for hit in find_slug_mutating_bulk_calls(py_file.read_text()):
                violations.append(f"{rel}: {hit}")
        assert not violations, (
            "Bulk-Update auf FieldGroup/FieldTemplate/DocumentType.slug gefunden — verletzt den DB-Trigger "
            f"aus Migration 0116/0117 (Refs #1709, #1058). Betroffen: {violations}"
        )


class TestModelModuleLayout:
    """Guard: ein Model pro Datei (AGENTS.md § Projekt & Architektur, Refs #1834).

    ``document_type.py`` hielt vier Models gleichzeitig — der groesste
    Verstoss gegen die Konvention. Der Guard pinnt den Split: jedes der vier
    Models lebt in seinem eigenen Modul, und die geteilten Slug-Helfer liegen
    in ``core.models.slug`` (sonst wandern sie beim naechsten Split wieder mit
    einem der Models mit).
    """

    _EXPECTED_MODULES = {
        "DocumentType": "core.models.document_type",
        "FieldTemplate": "core.models.field_template",
        "FieldGroup": "core.models.field_group",
        "DocumentTypeField": "core.models.document_type_field",
    }

    @pytest.mark.parametrize(("model_name", "module"), sorted(_EXPECTED_MODULES.items()))
    def test_model_lives_in_its_own_module(self, model_name: str, module: str) -> None:
        import core.models as core_models

        assert getattr(core_models, model_name).__module__ == module

    @pytest.mark.parametrize("module", sorted(set(_EXPECTED_MODULES.values())))
    def test_module_holds_exactly_one_model(self, module: str) -> None:
        from django.apps import apps

        defined = [m.__name__ for m in apps.get_models() if m.__module__ == module]
        assert len(defined) == 1, f"{module} definiert mehr als ein Model: {defined}"

    def test_slug_helpers_live_in_their_own_module(self) -> None:
        from core.models import slug as slug_module

        for helper in ("_UMLAUT_MAP", "_SLUG_RE", "_RESERVED_SLUGS", "slug_base", "generate_unique_slug"):
            assert hasattr(slug_module, helper), f"{helper} fehlt in core.models.slug"

    def test_model_modules_do_not_re_export_the_slug_helpers(self) -> None:
        """Kein Bequemlichkeits-Re-Export — sonst driften die Importpfade wieder."""
        import core.models.document_type as document_type_module

        for helper in ("_RESERVED_SLUGS", "slug_base", "generate_unique_slug"):
            assert not hasattr(document_type_module, helper), (
                f"{helper} ist aus core.models.document_type importierbar — Helfer gehoeren nach core.models.slug"
            )


# --- for_facility()-Konvention (Refs #1834) ----------------------------------
#
# ``Model.objects.filter(facility=f)`` und ``Model.objects.for_facility(f)``
# erzeugen dasselbe SQL — die Hausform ist trotzdem ``for_facility()``: sie
# benennt die Absicht (Mandanten-Scope, nicht irgendein Filter), sie ist die
# Stelle, an der ein kuenftiger Scope-Zusatz EINMAL landet, und sie macht die
# ungescopten Stellen im Review sichtbar.
#
# Ausnahmen: ``User`` und ``AuditLog``. Beide tragen eine ``facility``, die
# fachlich auch NULL sein darf (Systemnutzer, systemweite Audit-Zeilen); ihre
# Manager bieten ``for_facility`` gar nicht erst an bzw. sollen nicht so
# gelesen werden.
_FOR_FACILITY_EXEMPT_MODELS = frozenset({"User", "AuditLog"})


def _for_facility_model_names() -> set[str]:
    """Models, deren Default-Manager ``for_facility()`` anbietet."""
    import core.models as core_models

    names = set()
    for name in core_models.__all__:
        if name in _FOR_FACILITY_EXEMPT_MODELS:
            continue
        if hasattr(getattr(core_models, name)._default_manager, "for_facility"):
            names.add(name)
    return names


def find_adhoc_facility_filter(source: str) -> list[str]:
    """Findet ``<Model>.objects.filter(facility=…)`` statt ``.for_facility(…)``.

    AST-basiert und bewusst eng: gesucht ist ``.filter()`` **direkt** am
    Manager mit einem ``facility``-Keyword. Ketten wie
    ``Event.objects.visible_to(user).filter(facility=…)`` bleiben ausserhalb —
    sie laufen ueber einen fachlichen Einstiegspunkt, und der Guard soll die
    Hausform einfordern, nicht jede Kette umschreiben.
    """
    scoped = _for_facility_model_names()
    hits: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "filter"):
            continue
        manager = func.value
        if not (isinstance(manager, ast.Attribute) and manager.attr == "objects"):
            continue
        if not (isinstance(manager.value, ast.Name) and manager.value.id in scoped):
            continue
        if not any(kw.arg == "facility" for kw in node.keywords):
            continue
        hits.append(f"Zeile {node.lineno}: {manager.value.id}.objects.filter(facility=…)")
    return hits


class TestForFacilityConventionGuard:
    """Der Facility-Scope wird als ``for_facility()`` geschrieben (Refs #1834)."""

    # Refs #1834/#1835: ``core/reporting/`` ist seit dem Backend-Sweep
    # (Merge beider Worktrees) ebenfalls auf der Hausform und wird mitbewacht.
    @pytest.mark.parametrize("scan_dir", ["src/core/services", "src/core/views", "src/core/reporting"])
    def test_no_adhoc_facility_filter(self, scan_dir: str) -> None:
        root = Path(scan_dir)
        violations = []
        for py_file in sorted(root.rglob("*.py")):
            rel = py_file.relative_to(root).as_posix()
            for hit in find_adhoc_facility_filter(py_file.read_text()):
                violations.append(f"{rel}: {hit}")
        assert not violations, (
            "objects.filter(facility=…) gefunden — bitte .for_facility(…) verwenden "
            f"(Refs #1834). Betroffen: {violations}"
        )

    def test_guard_detects_the_pattern(self) -> None:
        source = (
            "from core.models import Client\n\n"
            "def q(f):\n"
            "    return Client.objects.filter(facility=f, is_active=True)\n"
        )
        assert find_adhoc_facility_filter(source)

    def test_for_facility_is_not_flagged(self) -> None:
        source = (
            "from core.models import Client\n\n"
            "def q(f):\n"
            "    return Client.objects.for_facility(f).filter(is_active=True)\n"
        )
        assert not find_adhoc_facility_filter(source)

    def test_exempt_models_are_not_flagged(self) -> None:
        source = (
            "from core.models import AuditLog, User\n\n"
            "def q(f):\n"
            "    User.objects.filter(facility=f)\n"
            "    return AuditLog.objects.filter(facility=f)\n"
        )
        assert not find_adhoc_facility_filter(source)

    def test_create_and_get_are_not_flagged(self) -> None:
        """``for_facility()`` ist ein Queryset-Einstieg — Schreib-/Einzelzugriffe bleiben."""
        source = (
            "from core.models import Client, WorkItem\n\n"
            "def q(f):\n"
            "    WorkItem.objects.create(facility=f, title='x')\n"
            "    return Client.objects.get(pk=1, facility=f)\n"
        )
        assert not find_adhoc_facility_filter(source)


# --- Refs #1884: Facility <-> Settings ist 1:1 und muss ab Anlage bestehen ---

_FACILITY_CREATING_CALLS = {"create", "get_or_create", "update_or_create", "bulk_create"}
_SETTINGS_ENSURING_CALLS = {"create", "get_or_create", "update_or_create"}
_SETTINGS_ENSURING_HELPER = "ensure_settings_for_facility"


def find_facility_creations(source: str) -> list[str]:
    """Findet Aufrufe, die eine ``Facility``-Zeile anlegen.

    Erfasst ``Facility(...)`` (Direktkonstruktion) ebenso wie
    ``Facility.objects.create/get_or_create/update_or_create/bulk_create(...)``.
    """
    hits: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "Facility":
            hits.append(f"Zeile {node.lineno}: Facility(...)")
            continue
        if isinstance(func, ast.Attribute) and func.attr in _FACILITY_CREATING_CALLS:
            owner = func.value
            if isinstance(owner, ast.Attribute) and owner.attr == "objects":
                owner = owner.value
            if isinstance(owner, ast.Name) and owner.id == "Facility":
                hits.append(f"Zeile {node.lineno}: Facility.objects.{func.attr}(...)")
    return hits


def ensures_settings_row(source: str) -> bool:
    """Prueft, ob dieselbe Quelle auch eine ``Settings``-Zeile garantiert."""
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == _SETTINGS_ENSURING_HELPER:
            return True
        if isinstance(func, ast.Attribute):
            if func.attr == _SETTINGS_ENSURING_HELPER:
                return True
            if func.attr in _SETTINGS_ENSURING_CALLS:
                owner = func.value
                if isinstance(owner, ast.Attribute) and owner.attr == "objects":
                    owner = owner.value
                if isinstance(owner, ast.Name) and owner.id == "Settings":
                    return True
    return False


def _facility_creation_scan_files() -> list[Path]:
    """Produktionscode unter ``src/core`` fuer den Facility/Settings-Guard.

    Ausgenommen: ``migrations/`` (historische Modelle, kontrolliert reviewt)
    und ``seed/`` — die Architektur-Guards behandeln ``core/seed`` als
    Test-/Fixture-Territorium, nicht als Laufzeit-Anlagepfad.
    """
    scan_dir = Path("src/core")
    return [
        f for f in sorted(scan_dir.rglob("*.py")) if not {"migrations", "seed"} & set(f.relative_to(scan_dir).parts)
    ]


class TestFacilitySettingsRowGuard:
    """Refs #1884: Keine Einrichtung ohne ``Settings``-Zeile.

    ``enforce_retention`` und ``create_statistics_snapshots`` ueberspringen
    Einrichtungen ohne ``Settings`` — fuer sie laeuft dann **keine**
    Aufbewahrungsfrist (Art. 5 Abs. 1 lit. e DSGVO) und es entstehen keine
    Statistik-Snapshots. Der ``post_migrate``-Seed
    (``core/signals/settings_seed.py``) schliesst die Luecke erst beim
    naechsten Deploy. Diese beiden Guards pinnen, dass kein **zweiter**
    Laufzeit-Anlagepfad die Luecke still wieder aufreisst.
    """

    def test_facility_creating_modules_also_ensure_settings(self) -> None:
        violations = []
        for py_file in _facility_creation_scan_files():
            source = py_file.read_text()
            hits = find_facility_creations(source)
            if hits and not ensures_settings_row(source):
                rel = py_file.as_posix()
                violations.append(f"{rel}: {hits}")
        assert not violations, (
            "Facility-Anlage ohne garantierte Settings-Zeile gefunden — betroffene Einrichtungen "
            "werden von enforce_retention/create_statistics_snapshots uebersprungen (Refs #1884). "
            f"Betroffen: {violations}"
        )

    def test_facility_admin_overrides_save_model(self) -> None:
        """Der Admin ist der einzige Laufzeit-Anlagepfad — sein ``save_model`` haelt den Hook.

        Geprueft wird das **Herkunftsmodul**, nicht bloss die Abweichung von
        ``django.contrib.admin.ModelAdmin``: django-unfold bringt ein eigenes
        ``save_model`` mit, gegen das ein reiner Identitaetsvergleich immer
        gruen waere.
        """
        from core.admin_site import anlaufstelle_admin_site
        from core.models import Facility

        registered = anlaufstelle_admin_site._registry.get(Facility)
        assert registered is not None, "Facility ist im Anlaufstelle-Admin nicht registriert"
        origin = type(registered).save_model.__module__
        assert origin.startswith("core."), (
            f"FacilityAdmin.save_model kommt aus '{origin}' statt aus core/ — im Admin "
            "angelegte Einrichtungen bekommen dann keine Settings-Zeile (Refs #1884)"
        )

    def test_guard_detects_the_pattern(self) -> None:
        source = (
            "from core.models import Facility\n\n"
            "def make(org):\n"
            "    return Facility.objects.create(organization=org, name='x')\n"
        )
        assert find_facility_creations(source)
        assert not ensures_settings_row(source)

    def test_guard_accepts_a_module_that_seeds_settings(self) -> None:
        source = (
            "from core.models import Facility, Settings\n\n"
            "def make(org):\n"
            "    facility = Facility.objects.get_or_create(organization=org, name='x')[0]\n"
            "    Settings.objects.get_or_create(facility=facility)\n"
            "    return facility\n"
        )
        assert find_facility_creations(source)
        assert ensures_settings_row(source)

    def test_guard_accepts_the_shared_helper(self) -> None:
        source = (
            "from core.models import Facility\n"
            "from core.services.facility import ensure_settings_for_facility\n\n"
            "def make(org):\n"
            "    facility = Facility(organization=org, name='x')\n"
            "    facility.save()\n"
            "    ensure_settings_for_facility(facility)\n"
            "    return facility\n"
        )
        assert find_facility_creations(source)
        assert ensures_settings_row(source)

    def test_seed_and_migrations_are_excluded_from_scan(self) -> None:
        files = _facility_creation_scan_files()
        assert not any("migrations" in f.parts or "seed" in f.parts for f in files)
        assert any(f.as_posix().endswith("core/admin/organization.py") for f in files), (
            "Sanity-Check: der Admin bleibt im Scan"
        )


# --- Refs #1970: eine angelegte Einrichtung ist ohne Grundausstattung unbenutzbar ---

_BASELINE_ENSURING_HELPER = "ensure_facility_baseline"


def ensures_facility_baseline(source: str) -> bool:
    """Prueft, ob eine Quelle die Grundausstattung einer Einrichtung anstoesst.

    Erkannt wird der Aufruf des einen Einstiegs
    ``core.services.facility_bootstrap.ensure_facility_baseline`` — als
    direkter Name (``ensure_facility_baseline(f)``) wie als Attributzugriff
    (``facility_bootstrap.ensure_facility_baseline(f)``). Bewusst **nicht**
    erkannt werden ``DocumentType.objects.create``/``TimeFilter.objects.create``
    & Co.: der Guard soll genau den einen Einstieg erzwingen und nicht eine
    zweite, handgeschriebene Grundausstattung durchwinken — das war die Falle
    aus Refs #1884.
    """
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == _BASELINE_ENSURING_HELPER:
            return True
        if isinstance(func, ast.Attribute) and func.attr == _BASELINE_ENSURING_HELPER:
            return True
    return False


class TestFacilityBaselineGuard:
    """Refs #1970: Wer eine Einrichtung anlegt, stattet sie auch aus.

    Ohne mindestens einen Dokumentationstyp mit ``entity_type: event`` bleibt
    die Typ-Auswahl in ``EventCreateView`` leer — es laesst sich **kein
    einziger Kontakt** dokumentieren, die Einrichtung ist fachlich unbenutzbar.
    Schichtfenster und Schnellvorlagen sind Komfort und blockieren nichts,
    gehoeren aber zum selben Startbestand.

    Der Guard laeuft ueber dieselbe Dateiliste wie der Settings-Guard
    (Refs #1884) — ``migrations/`` und ``seed/`` bleiben aussen vor.
    """

    def test_facility_creating_modules_also_provision_it(self) -> None:
        violations = []
        for py_file in _facility_creation_scan_files():
            source = py_file.read_text()
            hits = find_facility_creations(source)
            if hits and not ensures_facility_baseline(source):
                violations.append(f"{py_file.as_posix()}: {hits}")
        assert not violations, (
            "Facility-Anlage ohne Grundausstattung gefunden — die Einrichtung startet ohne "
            "Dokumentationstypen und ist damit nicht dokumentierbar (Refs #1970). "
            f"Betroffen: {violations}"
        )

    def test_facility_admin_save_model_provisions_it(self) -> None:
        """Der Admin legt die Zeile nicht selbst an — sein ``save_model`` haelt den Hook.

        Das Herkunftsmodul kommt aus der Admin-Registrierung, damit ein
        Verschieben von ``FacilityAdmin`` den Guard nicht ins Leere laufen
        laesst.
        """
        import importlib
        import inspect

        from core.admin_site import anlaufstelle_admin_site
        from core.models import Facility

        registered = anlaufstelle_admin_site._registry.get(Facility)
        assert registered is not None, "Facility ist im Anlaufstelle-Admin nicht registriert"
        module = importlib.import_module(type(registered).save_model.__module__)
        source = Path(inspect.getfile(module)).read_text()
        assert ensures_facility_baseline(source), (
            "FacilityAdmin.save_model stoesst keine Grundausstattung an — im Admin angelegte "
            "Einrichtungen starten dann ohne Dokumentationstypen (Refs #1970)"
        )

    def test_guard_detects_the_pattern(self) -> None:
        source = (
            "from core.models import Facility\n"
            "from core.services.facility import ensure_settings_for_facility\n\n"
            "def make(org):\n"
            "    facility = Facility.objects.create(organization=org, name='x')\n"
            "    ensure_settings_for_facility(facility)\n"
            "    return facility\n"
        )
        assert find_facility_creations(source)
        assert ensures_settings_row(source), "Settings-Guard bleibt gruen — nur die Ausstattung fehlt"
        assert not ensures_facility_baseline(source)

    def test_guard_accepts_the_shared_helper(self) -> None:
        source = (
            "from core.models import Facility\n"
            "from core.services.facility_bootstrap import ensure_facility_baseline\n\n"
            "def make(org):\n"
            "    facility = Facility.objects.create(organization=org, name='x')\n"
            "    ensure_facility_baseline(facility)\n"
            "    return facility\n"
        )
        assert ensures_facility_baseline(source)

    def test_guard_accepts_the_qualified_call(self) -> None:
        source = (
            "from core.models import Facility\n"
            "from core.services import facility_bootstrap\n\n"
            "def make(org):\n"
            "    facility = Facility.objects.create(organization=org, name='x')\n"
            "    facility_bootstrap.ensure_facility_baseline(facility)\n"
            "    return facility\n"
        )
        assert ensures_facility_baseline(source)

    def test_a_hand_written_second_bootstrap_does_not_satisfy_the_guard(self) -> None:
        """Kein Freibrief fuer einen zweiten Weg mit abweichendem Ergebnis (Refs #1884)."""
        source = (
            "from core.models import DocumentType, Facility\n\n"
            "def make(org):\n"
            "    facility = Facility.objects.create(organization=org, name='x')\n"
            "    DocumentType.objects.create(facility=facility, slug='kontakt', name='Kontakt')\n"
            "    return facility\n"
        )
        assert find_facility_creations(source)
        assert not ensures_facility_baseline(source)


_CONFIGURATION_MODELS = {"DocumentType", "FieldTemplate", "DocumentTypeField", "FieldGroup"}
_CONFIGURATION_OPERATIONS = {
    "select_for_update",
    "update",
    "bulk_update",
    "bulk_create",
    "delete",
    "update_or_create",
    "get_or_create",
}


def _configuration_root(node):
    """Resolve the receiver of an ORM chain without inspecting its arguments."""
    while isinstance(node, (ast.Call, ast.Attribute)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.id if isinstance(node, ast.Name) else None


def _is_exclusive_configuration_gate(node, *, entered=False):
    if not isinstance(node, ast.Call):
        return False
    name = node.func.id if isinstance(node.func, ast.Name) else None
    return (entered and name == "configuration_write") or (
        name in {"lock_dynamic_protection", "lock_dynamic_protection_many"}
        and any(
            keyword.arg == "exclusive" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True
            for keyword in node.keywords
        )
    )


def _configuration_call_is_gated(node, function, parents):
    """Require an enclosing entered context or an earlier immediate lock."""
    current = node
    while current is not function:
        parent = parents[current]
        if isinstance(parent, (ast.With, ast.AsyncWith)) and current in parent.body:
            if any(_is_exclusive_configuration_gate(item.context_expr, entered=True) for item in parent.items):
                return True
        for attribute in ("body", "orelse", "finalbody"):
            siblings = getattr(parent, attribute, [])
            if current in siblings and any(
                isinstance(previous, ast.Expr) and _is_exclusive_configuration_gate(previous.value)
                for previous in siblings[: siblings.index(current)]
            ):
                return True
        current = parent
    return False


def _configuration_local_sql(node, constants):
    """Resolve string literals, local constant aliases and literal concatenation."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _configuration_local_sql(node.left, constants)
        right = _configuration_local_sql(node.right, constants)
        if left is not None and right is not None:
            return left + right
    return None


def find_ungated_configuration_writes(source):
    """Find direct ORM/SQL configuration writes outside an exclusive gate.

    Model save hooks are a separate contract. This guard covers low-level
    operations that bypass or precede those hooks, including annotated local
    queryset aliases, upserts and local literal SQL constants. Context managers
    count only inside their entered ``with`` body; immediate lock calls must
    precede the write in the same enclosing statement block. Private helpers
    delegated to a gated entry are checked at their callers.

    This is a lexical guard, not a control-flow or interprocedural proof. It
    cannot resolve dynamically constructed model/SQL/gate names, returned
    querysets or arbitrary wrappers, nor prove facility arguments, transaction
    lifetime, conditional exits or lock upgrades. Runtime races cover those
    contracts. Qualified model/gate receivers and module-level SQL constants
    also need separate review. Nested functions keep separate local alias scopes.
    """
    tree = ast.parse(source)
    aliases = set(_CONFIGURATION_MODELS)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            aliases.update(alias.asname or alias.name for alias in node.names if alias.name in _CONFIGURATION_MODELS)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    writes = []
    for function in (node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))):
        query_aliases = set(aliases)
        sql_constants = {}
        for node in sorted(ast.walk(function), key=lambda item: getattr(item, "lineno", 0)):
            owner = node
            while owner is not function and owner in parents:
                owner = parents[owner]
                if isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    break
            if owner is not function:
                continue
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names = {target.id for target in targets if isinstance(target, ast.Name)}
                is_configuration = _configuration_root(node.value) in query_aliases
                constant = _configuration_local_sql(node.value, sql_constants)
                query_aliases.difference_update(names)
                if is_configuration:
                    query_aliases.update(names)
                for name in names:
                    if constant is None:
                        sql_constants.pop(name, None)
                    else:
                        sql_constants[name] = constant
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            direct_orm = (
                node.func.attr in _CONFIGURATION_OPERATIONS and _configuration_root(node.func.value) in query_aliases
            )
            raw_sql = (
                node.func.attr in {"execute", "executemany"}
                and node.args
                and any(
                    (sql := _configuration_local_sql(part, sql_constants)) is not None
                    and re.search(r"\b(?:UPDATE|INSERT|DELETE|FOR\s+UPDATE)\b", sql, re.I)
                    and re.search(r"\bcore_(?:documenttype|fieldtemplate|documenttypefield|fieldgroup)\b", sql, re.I)
                    for part in ast.walk(node.args[0])
                )
            )
            if not (direct_orm or raw_sql):
                continue
            if not _configuration_call_is_gated(node, function, parents):
                writes.append((function.name, node.lineno))
    return writes


def find_hook_gated_configuration_upserts(source, hook_sources):
    """Verify explicitly registered get-or-create delegates against save hooks.

    Get-or-create reads before creation; its create path enters the model save
    hook without an earlier row lock. Update-or-create locks first and is never
    covered here. Ordinary source snippets still require a visible outer gate.
    """
    gated_models = set()
    for model, hook_source in hook_sources.items():
        tree = ast.parse(hook_source)
        function = tree.body[0]
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        persistence = [
            node
            for node in ast.walk(function)
            if isinstance(node, ast.Yield)
            or (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "save"
                and _configuration_root(node.func.value) == "super"
            )
        ]
        if persistence and all(_configuration_call_is_gated(node, function, parents) for node in persistence):
            gated_models.add(model)
    return [
        (function.name, node.lineno)
        for function in ast.walk(ast.parse(source))
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get_or_create"
        and _configuration_root(node.func.value) in gated_models
    ]


def test_runtime_configuration_writers_require_an_exclusive_gate():
    import inspect
    from textwrap import dedent

    from core.models import DocumentType, DocumentTypeField

    root = Path(__file__).resolve().parents[1] / "core"
    delegated = {
        ("packages/loader.py", "_apply_conditions"): ("load_package", "_apply_package"),
        ("seed/doc_types.py", "_delete_orphan_field_groups"): ("seed_document_types",),
    }
    hook_delegates = {
        ("seed/attachments.py", "_owner_doc_type"): {
            "DocumentType": dedent(inspect.getsource(DocumentType._save_context)),
            "DocumentTypeField": dedent(inspect.getsource(DocumentTypeField.save)),
        },
    }
    violations = []
    for path in sorted(root.rglob("*.py")):
        if "migrations" in path.relative_to(root).parts or path == root / "services/dynamic_protection.py":
            # Historical migrations have no live writers. The canonical gate's
            # lock acquisition is checked separately by real database races.
            continue
        source = path.read_text()
        relative = path.relative_to(root).as_posix()
        for function, line in find_ungated_configuration_writes(source):
            hooks = hook_delegates.get((relative, function))
            if hooks and (function, line) in find_hook_gated_configuration_upserts(source, hooks):
                continue
            callers = delegated.get((relative, function))
            if callers:
                tree = ast.parse(source)
                entry = next(
                    node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == callers[0]
                )
                parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
                called = [
                    node
                    for node in ast.walk(entry)
                    if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == (callers[1] if len(callers) > 1 else function)
                ]
                if called and all(_configuration_call_is_gated(node, entry, parents) for node in called):
                    continue
            violations.append(f"{relative}:{line}: {function}")
    assert not violations, "Configuration writes without an exclusive gate:\n" + "\n".join(violations)


@pytest.mark.parametrize("operation", ["select_for_update", "update", "bulk_update", "bulk_create", "delete"])
def test_configuration_guard_detects_new_low_level_writers(operation):
    source = (
        f"def write():\n    templates = FieldTemplate.objects.filter(is_active=True)\n    templates.{operation}()\n"
    )
    assert find_ungated_configuration_writes(source) == [("write", 3)]
    gated = "def write():\n    with configuration_write(facility_id):\n        FieldTemplate.objects.update()\n"
    assert find_ungated_configuration_writes(gated) == []


def test_configuration_guard_detects_raw_sql_and_rejects_shared_gates():
    source = """def write():
    lock_dynamic_protection(facility_id)
    cursor.execute("UPDATE core_documenttype SET is_active = false")
"""
    assert find_ungated_configuration_writes(source) == [("write", 3)]


def test_configuration_guard_rejects_ordinary_ungated_writers():
    cases = {
        "annotated_queryset_update": (
            "def write():\n    rows: QuerySet = FieldTemplate.objects.all()\n    rows.update(is_active=False)\n",
            3,
        ),
        "annotated_queryset_lock": (
            "def write():\n    rows: QuerySet = DocumentType.objects.all()\n    rows.select_for_update().get()\n",
            3,
        ),
        "unentered_context_manager": (
            "def write():\n    configuration_write(facility_id)\n    FieldTemplate.objects.update(is_active=False)\n",
            3,
        ),
        "assignment_update_or_create": (
            "def write():\n    DocumentTypeField.objects.update_or_create(pk=pk, defaults=values)\n",
            2,
        ),
        "literal_sql_variable": (
            "def write():\n    sql = 'UPDATE core_fieldtemplate SET is_active = false'\n    cursor.execute(sql)\n",
            3,
        ),
    }
    misses = {}
    for name, (source, line) in cases.items():
        actual = find_ungated_configuration_writes(source)
        if actual != [("write", line)]:
            misses[name] = actual
    assert not misses, f"Unprotected writers accepted by the guard: {misses}"


@pytest.mark.parametrize("model", ["DocumentType", "FieldTemplate", "DocumentTypeField"])
@pytest.mark.parametrize("operation", ["get_or_create", "update_or_create"])
def test_configuration_guard_requires_entered_gate_for_upserts(model, operation):
    write = f"{model}.objects.{operation}(pk=pk, defaults=values)"
    assert find_ungated_configuration_writes(f"def write():\n    {write}\n") == [("write", 2)]
    assert (
        find_ungated_configuration_writes(
            f"def write():\n    with configuration_write(facility_id):\n        {write}\n"
        )
        == []
    )


def test_configuration_guard_rejects_context_outside_the_write_scope():
    source = """def write():
    with configuration_write(facility_id):
        pass
    FieldTemplate.objects.update(is_active=False)
"""
    assert find_ungated_configuration_writes(source) == [("write", 4)]


def test_configuration_guard_keeps_function_aliases_separate():
    source = """def configuration():
    rows: QuerySet = FieldTemplate.objects.all()
    with configuration_write(facility_id):
        rows.update(is_active=False)

def unrelated():
    rows: QuerySet = User.objects.all()
    rows.update(is_active=False)
"""
    assert find_ungated_configuration_writes(source) == []


def test_configuration_guard_resolves_annotated_sql_constants_and_aliases():
    source = """def write():
    sql: str = 'UPDATE core_' + 'fieldtemplate SET is_active = false'
    statement = sql
    cursor.execute(statement)
"""
    assert find_ungated_configuration_writes(source) == [("write", 4)]


def test_configuration_guard_rejects_late_gates_and_accepts_immediate_exclusive_locks():
    source = """def write():
    DocumentType.objects.select_for_update().get()
    lock_dynamic_protection(facility_id, exclusive=True)
"""
    assert find_ungated_configuration_writes(source) == [("write", 2)]
    source = """def write():
    lock_dynamic_protection(facility_id, exclusive=True)
    DocumentType.objects.select_for_update().get()
"""
    assert find_ungated_configuration_writes(source) == []


def test_configuration_hook_delegate_requires_an_entered_save_gate():
    source = "def write():\n    DocumentType.objects.get_or_create(pk=pk)\n"
    hooks = {
        "DocumentType": "def _save_context(self):\n    with configuration_write(self.facility_id):\n        yield\n"
    }
    assert find_hook_gated_configuration_upserts(source, hooks) == [("write", 2)]
    hooks = {"DocumentType": "def _save_context(self):\n    configuration_write(self.facility_id)\n    yield\n"}
    assert find_hook_gated_configuration_upserts(source, hooks) == []


@pytest.mark.parametrize("operation", ["update_or_create", "update", "select_for_update"])
def test_configuration_hook_delegate_never_covers_operations_before_save(operation):
    source = f"def write():\n    DocumentType.objects.{operation}(pk=pk)\n"
    hooks = {
        "DocumentType": "def _save_context(self):\n    with configuration_write(self.facility_id):\n        yield\n"
    }
    assert find_hook_gated_configuration_upserts(source, hooks) == []
    assert find_ungated_configuration_writes(source) == [("write", 2)]


_KEY_LOCKED_CONFIGURATION_MODELS = {"DocumentType", "FieldTemplate", "DocumentTypeField"}


def _registered_admin_models(class_node):
    """Return model names passed to ``admin.register`` on an admin class."""
    return {
        argument.id
        for decorator in class_node.decorator_list
        if isinstance(decorator, ast.Call) and _configuration_root(decorator.func) == "admin"
        for argument in decorator.args
        if isinstance(argument, ast.Name)
    }


def find_key_strength_configuration_locks(source):
    """Find configuration row locks that block deferred FK checks outside deletions.

    ``select_for_update()`` without ``no_key=True`` takes ``FOR UPDATE``, which
    conflicts with the ``FOR KEY SHARE`` lock of every referencing insert at
    commit. Configuration writers serialize through the exclusive gate, so
    rows they read or update without changing a key need only
    ``FOR NO KEY UPDATE``. Functions whose name contains ``delete`` keep the
    full lock; deletion takes it anyway.

    Lexical limits: receivers are resolved through model names, imported
    aliases, local queryset aliases and ``queryset``/``self`` inside admin
    classes registered for these models. Generic helpers that lock
    ``type(instance)`` or a passed model, querysets returned from other
    functions and raw SQL are not resolved; ``no_key`` must be a literal.
    A model ``save()`` still takes PostgreSQL's key-strength lock for its own
    update, so FK writers stay behind the shared gate (Refs #2525).
    """
    tree = ast.parse(source)
    aliases = set(_KEY_LOCKED_CONFIGURATION_MODELS)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            aliases.update(
                alias.asname or alias.name for alias in node.names if alias.name in _KEY_LOCKED_CONFIGURATION_MODELS
            )
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    locks = []
    for function in (node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))):
        if "delete" in function.name:
            continue
        query_aliases = set(aliases)
        owner = parents.get(function)
        if isinstance(owner, ast.ClassDef) and _registered_admin_models(owner) & aliases:
            query_aliases.update({"queryset", "self"})
        for node in sorted(ast.walk(function), key=lambda item: getattr(item, "lineno", 0)):
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names = {target.id for target in targets if isinstance(target, ast.Name)}
                if _configuration_root(node.value) in query_aliases:
                    query_aliases.update(names)
                else:
                    query_aliases.difference_update(names)
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "select_for_update"
                and _configuration_root(node.func.value) in query_aliases
            ):
                continue
            if not any(
                keyword.arg == "no_key" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True
                for keyword in node.keywords
            ):
                locks.append((function.name, node.lineno))
    return locks


def test_configuration_row_locks_leave_fk_checks_free_outside_deletions():
    root = Path(__file__).resolve().parents[1] / "core"
    violations = [
        f"{path.relative_to(root).as_posix()}:{line}: {function}"
        for path in sorted(root.rglob("*.py"))
        if "migrations" not in path.relative_to(root).parts
        for function, line in find_key_strength_configuration_locks(path.read_text())
    ]
    assert not violations, "Configuration row locks without no_key=True:\n" + "\n".join(violations)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("def write():\n    DocumentType.objects.select_for_update().get()\n", [("write", 2)]),
        ("def write():\n    FieldTemplate.objects.select_for_update(no_key=False).get()\n", [("write", 2)]),
        ("def write():\n    rows = DocumentTypeField.objects.all()\n    rows.select_for_update()\n", [("write", 3)]),
        (
            "from core.models import FieldTemplate as Template\n"
            "def write():\n    Template.objects.select_for_update(of=('self',)).get()\n",
            [("write", 3)],
        ),
        (
            "@admin.register(FieldTemplate, site=site)\nclass TemplateAdmin(ModelAdmin):\n"
            "    def toggle(self, request, queryset):\n        queryset.select_for_update().update()\n",
            [("toggle", 4)],
        ),
        ("def write():\n    DocumentType.objects.select_for_update(no_key=True, of=('self',)).get()\n", []),
        ("def delete_selected():\n    DocumentType.objects.select_for_update().get()\n", []),
        ("def write():\n    Event.objects.select_for_update().get()\n", []),
        (
            "@admin.register(Settings, site=site)\nclass SettingsAdmin(ModelAdmin):\n"
            "    def save(self, request, queryset):\n        queryset.select_for_update().get()\n",
            [],
        ),
    ],
)
def test_configuration_lock_strength_guard_cases(source, expected):
    assert find_key_strength_configuration_locks(source) == expected


def _configuration_update_fields(node, aliases):
    """Resolve literal field lists and their local aliases without executing code."""
    if isinstance(node, ast.Name):
        return aliases.get(node.id)
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return {item.value for item in node.elts if isinstance(item, ast.Constant) and isinstance(item.value, str)}
    return set()


def find_configuration_facility_updates(source):
    """Find type/template facility moves that bypass the model save guard.

    An exclusive gate does not make a facility move valid (Refs #2525).
    Resolve direct model receivers, imported aliases, annotated local queryset
    aliases and literal field lists. Nested functions have separate scopes;
    rebinding a local alias clears its previous meaning. Dynamic receivers,
    returned querysets, raw SQL and computed field lists require separate review.
    """
    tree = ast.parse(source)
    models = {"DocumentType", "FieldTemplate"}
    models.update(
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.name in {"DocumentType", "FieldTemplate"}
    )
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    violations = []
    for function in (node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))):
        query_aliases = set(models)
        field_aliases = {}
        for node in sorted(ast.walk(function), key=lambda item: getattr(item, "lineno", 0)):
            owner = node
            while owner is not function and owner in parents:
                owner = parents[owner]
                if isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    break
            if owner is not function:
                continue
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names = {target.id for target in targets if isinstance(target, ast.Name)}
                is_configuration = _configuration_root(node.value) in query_aliases
                fields = _configuration_update_fields(node.value, field_aliases)
                query_aliases.difference_update(names)
                if is_configuration:
                    query_aliases.update(names)
                for name in names:
                    field_aliases[name] = fields
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if _configuration_root(node.func.value) not in query_aliases:
                continue
            fields = set()
            if node.func.attr == "update":
                fields = {keyword.arg for keyword in node.keywords}
            elif node.func.attr == "bulk_update":
                argument = next((keyword.value for keyword in node.keywords if keyword.arg == "fields"), None)
                if argument is None and len(node.args) > 1:
                    argument = node.args[1]
                fields = _configuration_update_fields(argument, field_aliases)
            if fields and fields.intersection({"facility", "facility_id"}):
                violations.append((function.name, node.lineno))
    return violations


def test_runtime_configuration_facilities_are_not_updated_through_querysets():
    root = Path(__file__).resolve().parents[1] / "core"
    violations = [
        (path.relative_to(root).as_posix(), function, line)
        for path in sorted(root.rglob("*.py"))
        if "migrations" not in path.relative_to(root).parts
        for function, line in find_configuration_facility_updates(path.read_text())
    ]
    assert not violations, f"Type/template facility moves bypass their save guard: {violations}"


@pytest.mark.parametrize(
    "source",
    [
        "def write(facility):\n    DocumentType.objects.update(facility=facility)\n",
        "def write(facility):\n    FieldTemplate.objects.update(facility_id=facility.pk)\n",
        "def write(rows):\n    DocumentType.objects.bulk_update(rows, ['name', 'facility'])\n",
        "def write(rows):\n    FieldTemplate.objects.bulk_update(rows, fields=['facility_id'])\n",
        "from core.models import FieldTemplate as Template\n"
        "def write(rows):\n    selected: object = Template.objects.all()\n"
        "    fields = ['name', 'facility']\n    selected.bulk_update(rows, fields)\n",
        "def write(facility):\n    with configuration_write(facility.pk):\n"
        "        DocumentType.objects.update(facility=facility)\n",
    ],
)
def test_configuration_facility_update_guard_rejects_model_bypasses(source):
    assert find_configuration_facility_updates(source)


@pytest.mark.parametrize(
    "source",
    [
        "def write(facility):\n    Event.objects.update(facility=facility)\n",
        "def write(facility):\n    DocumentType.objects.filter(facility=facility).update(name='Renamed')\n",
        "def write(rows):\n    FieldTemplate.objects.bulk_update(rows, ['name'])\n",
        "def write(facility):\n    selected = DocumentType.objects.all()\n"
        "    selected = Event.objects.all()\n    selected.update(facility=facility)\n",
        "def write(rows):\n    fields = ['facility']\n    fields = ['name']\n"
        "    FieldTemplate.objects.bulk_update(rows, fields)\n",
        "def write(rows):\n    fields = ['facility']\n"
        "    def inner():\n        FieldTemplate.objects.bulk_update(rows, ['name'])\n",
    ],
)
def test_configuration_facility_update_guard_preserves_unrelated_writes(source):
    assert not find_configuration_facility_updates(source)
