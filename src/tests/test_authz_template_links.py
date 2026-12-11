"""Template-Guard-Test: keine Aktion, die enger gegated ist als ihre Seite (Refs #1735).

**Soll-Quelle ist ausschliesslich** ``src/tests/_authz_expectations.py`` — dieselbe
deklarative Tabelle, die schon ``test_authz_matrix.py`` (vertikal),
``test_authz_idor.py`` (horizontal) und ``e2e/test_authz_audit.py`` speist. Hier
kommt die dritte Achse dazu: **was die Seite anbietet**.

Der Test rendert fuer jede Rolle jede Seite, die sie laut Tabelle per GET
erreichen darf, sammelt alle Ziel-URLs aus dem Markup (``href``, ``action``,
``hx-get``/``hx-post``/…, ``data-…-url``), loest sie ueber die URLconf zurueck auf
ihren Endpoint-Namen und prueft ihn gegen dieselbe Tabelle. Ein Link auf eine
Route, die fuer die aktuelle Rolle **enger** berechtigt ist als die Seite selbst,
ist ein Befund: serverseitig greift der Guard (403), fuer die Nutzerin sieht es
nach einer kaputten Anwendung aus (Refs #1735, Fundstellen 1–5).

**Bewusst ableitungsbasiert, keine gepflegte Seitenliste:** Seiten, Rollen und
Erlaubnisse kommen alle aus ``EXPECTATIONS``. Neue Endpoints muessen dort ohnehin
deklariert werden (Vollstaendigkeits-Gate in ``test_authz_matrix``) und fallen
damit automatisch in diese Pruefung — auch wenn die Templates parallel von
jemand anderem geaendert werden. Es gibt keinen eingefrorenen Snapshot: der Test
vergleicht immer gegen den aktuellen Soll-Zustand.

Grenzen (bewusst):

* Geprueft wird nur, was mit den Test-Fixtures **tatsaechlich gerendert** wird.
  Ein Link in einem Zweig ohne Testdaten faellt durch das Raster — deshalb legt
  ``guard_content`` zu jeder Fixture-Person Fall, Ereignis, Aufgabe, Loeschantrag
  usw. an, damit Listen und Detailseiten gefuellt sind.
* Rein clientseitig zusammengebaute URLs (String-Konkatenation in JS) sind nicht
  sichtbar; das ``data-…-url``-Muster deckt den im Projekt ueblichen Weg ab, die
  Basis-URL aus dem Template zu reichen (genau Fundstelle 5).
"""

from __future__ import annotations

import re

import pytest
from django.urls import Resolver404, resolve, reverse

from tests._authz_expectations import EXPECTATIONS, ROLES, SUPER_ONLY, SYSTEM_LIST_KINDS
from tests._rbac_helpers import resolve_fixture_kwargs

# Kategorien, die nie eine HTML-Seite mit Links liefern (Downloads, JSON-APIs).
# Sie wuerden ohnehin am Content-Type-Filter scheitern — der PDF-Export kostet
# aber echte Sekunden (WeasyPrint), deshalb gar nicht erst anfordern.
SKIPPED_CATEGORIES = frozenset({"export", "offline-api"})

# Attribute, in denen im Projekt Ziel-URLs stehen, samt HTTP-Methode, mit der
# sie aufgerufen werden. ``data-…-url`` ist das etablierte Muster, eine URL aus
# dem Template an eine Alpine-/JS-Komponente zu reichen (per fetch = GET).
#
# ``formaction`` MUSS eigens aufgezaehlt werden: ``\baction`` matcht darin
# nicht (vor ``action`` steht ein Wortzeichen), und ohne den Eintrag waere jede
# per Submit-Button angesteuerte Route still ungeprueft — genau der Fall der
# Statistik-Export-Aktionen seit
# #1770. Es steht
# bewusst VOR ``action``, damit die Absicht beim Lesen nicht untergeht.
_LINK_ATTR_RE = re.compile(
    r'\b(href|formaction|action|hx-get|hx-post|hx-put|hx-patch|hx-delete|data-[\w-]*url)\s*=\s*"([^"]*)"',
    re.IGNORECASE,
)
_POST_ATTRS = frozenset({"action", "hx-post", "hx-put", "hx-patch", "hx-delete"})

# ``formaction`` traegt seine Methode NICHT im Attributnamen — sie steht am
# Button (``formmethod``) oder am umschliessenden ``<form>`` (``method``). Die
# frueher pauschale GET-Annahme passte zu den damaligen Fundstellen, war aber
# fail-open: ein POST-``formaction`` auf eine POST-only-Route findet keine
# GET-Erwartung und wird **still uebersprungen** — ausgerechnet bei der
# Methode, die etwas veraendert (Refs #1772, Punkt 4).
#
# Ausgewertet wird deshalb wie im Browser: ``formmethod`` am Element schlaegt
# ``method`` am Formular, und ohne beides bleibt es beim HTML-Default GET
# (auch fuer ein ``formaction`` ausserhalb jedes Formulars — das ist schlicht
# wirkungslos). Geraten wird nirgends.
_FORM_TAG_RE = re.compile(r"<\s*(/?)form\b([^>]*)>", re.IGNORECASE)
_METHOD_RE = re.compile(r'\bmethod\s*=\s*"([^"]*)"', re.IGNORECASE)
_FORMMETHOD_RE = re.compile(r'\bformmethod\s*=\s*"([^"]*)"', re.IGNORECASE)

# Praefixe, die nie auf eine View zeigen (Resolver404 waere nur teurer).
_NON_VIEW_PREFIXES = ("/static/", "/media/")

EXPECTATION_BY_NAME = {e.url_name: e for e in EXPECTATIONS}

# Begruendete Ausnahmen: (Seite, Ziel, Rolle) -> Grund. Bewusst als Triple, damit
# eine Ausnahme nie versehentlich fuer alle Seiten gilt. Jeder Eintrag ist eine
# bewusste, begruendete Abweichung — nicht „Rauschen abschalten".
#
# Die Rolle ``"*"`` gilt fuer alle Rollen: die beiden Offline-Shells werden vom
# Service Worker EINMAL zur Install-Zeit vorgecacht und danach jeder Rolle aus
# demselben Cache-Eintrag ausgeliefert. Ein rollenabhaengiger Template-Guard
# waere dort aktiv falsch (er wuerde die Sicht des Erst-Installierenden
# einfrieren); die Rollenschranke liegt in beiden Faellen im Client
# (leeres ``assignable_users``-Roster blendet das Formular aus) und am Server
# beim Replay der Queue.
EXEMPTIONS: dict[tuple[str, str, str], str] = {
    (
        "offline_fallback",
        "core:client_list",
        "*",
    ): "SW-vorgecachte Statikseite, eine Kopie fuer alle Rollen (views/offline.py)",
    ("offline_fallback", "core:workitem_inbox", "*"): "wie oben — SW-Precache ist rollenagnostisch",
    ("offline_fallback", "core:zeitstrom", "*"): "wie oben — SW-Precache ist rollenagnostisch",
    (
        "core:offline_workitem_shell",
        "core:workitem_create",
        "*",
    ): "SW-vorgecachter Shell an der kanonischen /workitems/new/-URL; Staff+-Gate liegt im Client (Refs #1522)",
    (
        "core:offline_event_shell",
        "core:event_create",
        "*",
    ): "SW-vorgecachter Shell an der kanonischen /events/new/-URL (Refs #1322)",
    (
        "login",
        "password_reset",
        "*",
    ): "sign-in help for visitors who are not signed in; a signed-in session gets the sign-out notice (Refs #2391)",
    ("login", "core:lockout_recovery_request", "*"): "same as above: unlock help for signed-out visitors",
    ("login", "core:lockout_recovery_backup_code", "*"): "same as above: unlock help for signed-out visitors",
}

# Refs #1966: Die acht pk-losen In-Place-Shells erben seit dem
# Neutralitaets-Fix ein gemeinsames, STATISCHES Basistemplate
# (``templates/offline_base.html``) samt fester Offline-Navigation. Die
# regulaere Navigation kann dort nicht stehen: sie ist rollen- UND
# personenabhaengig, und der Service Worker holt jede Shell genau einmal und
# liefert sie danach jeder Sitzung auf dem Geraet aus demselben Cache-Eintrag
# aus — die Rollen-Sicht des Erst-Installierenden waere eingefroren (und mit
# ihr dessen Name, Rolle und Einrichtung, genau der geschlossene Befund).
#
# Dieselbe Begruendung wie bei ``offline_fallback`` oben, nur fuer acht statt
# eine Seite; die vier Ziele sind exakt die, die der SW selbst precacht und
# offline in-place bedient. Beim ONLINE-Aufruf greift die Rollenschranke am
# Server unveraendert.
_PRECACHED_SHELL_PAGES = (
    "core:offline_client_shell",
    "core:offline_event_shell",
    "core:offline_workitem_shell",
    "core:offline_client_list_shell",
    "core:offline_workitem_list_shell",
    "core:offline_zeitstrom_shell",
    "core:offline_conflict_shell",
    "core:offline_conflict_list",
)


# Refs #2789, #2982: the shells now carry the whole registered navigation and
# the "new" menu, every link ``hidden`` without ``href``. ``offline-shell.js``
# reveals only the links that the per-role navigation in the offline bundle
# lists, so the targets come from the same registry the shell renders from.
def _offline_shell_nav_targets():
    from core import nav

    rendered = (item for item in nav.all_items() if not item.external and item is not nav.HANDOVER)
    created = (item for item, _description in nav.QUICK_CREATE)
    return tuple(dict.fromkeys(item.url_name for item in (*rendered, *created) if item.url_name))


_OFFLINE_NAV_TARGETS = (
    "core:zeitstrom",
    "core:client_list",
    "core:workitem_inbox",
    "core:event_create",
    *_offline_shell_nav_targets(),
)
_OFFLINE_NAV_REASON = (
    "statische Offline-Navigation in offline_base.html — SW-Precache ist rollenagnostisch (Refs #1966)"
)
EXEMPTIONS.update(
    {
        (page, target, "*"): _OFFLINE_NAV_REASON
        for page in _PRECACHED_SHELL_PAGES
        for target in _OFFLINE_NAV_TARGETS
        if (page, target, "*") not in EXEMPTIONS
    }
)


@pytest.fixture
def guard_users(matrix_users):
    """Use the registry's shared actors, including the saved-filter owner."""
    return matrix_users


@pytest.fixture
def guard_content(request):
    """Datenbestand, damit Listen/Details nicht leer rendern.

    Ohne Inhalt bliebe der Test blind fuer genau die Klasse Fundstellen, die
    erst mit Daten erscheint (z. B. die Fall-Links im Personen-Detail).
    """
    for name in (
        "client_identified",
        "case_open",
        "episode",
        "outcome_goal",
        "milestone",
        "sample_event",
        # Refs #1802: haengt ``sample_event`` an ``case_open``. Ohne diesen
        # Zweig blieb der Guard blind fuer den Fall-Link auf der Ereignisseite —
        # genau die oben dokumentierte Grenze („ein Link in einem Zweig ohne
        # Testdaten faellt durch das Raster"), und genau dort sass das
        # AuthZ-Loch aus Konzept #1802 §1.4.
        "case_event",
        "sample_workitem",
        "deletion_request",
        "retention_proposal",
        "legal_hold",
        "audit_entry",
        "settings_obj",
    ):
        request.getfixturevalue(name)


def _form_spans(html: str) -> list[tuple[int, int, str]]:
    """``(start, ende, methode)`` je ``<form>``-Element (Formulare schachteln nicht)."""
    spans: list[tuple[int, int, str]] = []
    offen: tuple[int, str] | None = None
    for match in _FORM_TAG_RE.finditer(html):
        if match.group(1):  # </form>
            if offen is not None:
                spans.append((offen[0], match.start(), offen[1]))
                offen = None
            continue
        methode = _METHOD_RE.search(match.group(2))
        offen = (match.end(), (methode.group(1) if methode else "get").strip().upper() or "GET")
    if offen is not None:  # unbalanciertes Markup: bis zum Dokumentende
        spans.append((offen[0], len(html), offen[1]))
    return spans


def _formaction_method(html: str, position: int, spans: list[tuple[int, int, str]]) -> str:
    """Methode eines ``formaction`` an ``position`` — Browser-Semantik."""
    tag_start = html.rfind("<", 0, position)
    tag_end = html.find(">", position)
    tag = html[tag_start : tag_end if tag_end != -1 else len(html)]
    am_element = _FORMMETHOD_RE.search(tag)
    if am_element:
        return am_element.group(1).strip().upper() or "GET"
    for start, ende, methode in spans:
        if start <= position < ende:
            return methode
    return "GET"


def _iter_link_targets(html: str):
    """``(attribut, methode, pfad)`` fuer jede Ziel-URL im Markup."""
    spans = _form_spans(html)
    for match in _LINK_ATTR_RE.finditer(html):
        attr = match.group(1).lower()
        path = match.group(2).split("#", 1)[0].split("?", 1)[0].strip()
        if not path or not path.startswith("/") or path.startswith("//"):
            continue
        if path.startswith(_NON_VIEW_PREFIXES):
            continue
        if attr == "formaction":
            method = _formaction_method(html, match.start(), spans)
        else:
            method = "POST" if attr in _POST_ATTRS else "GET"
        yield attr, method, path


def violations_in_html(page_url_name: str, html: str, role: str) -> list[str]:
    """Befunde einer gerenderten Seite: Links auf fuer ``role`` engere Routen.

    Als eigenstaendige Funktion, damit der Selbsttest unten sie ohne HTTP-Runde
    fuettern kann (Schutz vor einem stumpfen Guard, Muster
    ``test_authz_matrix.test_gate_detects_missing_declaration``).
    """
    found: list[str] = []
    for attr, method, path in _iter_link_targets(html):
        try:
            match = resolve(path)
        except Resolver404:
            continue
        target = match.view_name
        target_exp = EXPECTATION_BY_NAME.get(target)
        if target_exp is None:
            # Nicht deklarierte Namespaces (z. B. Django-Admin) — die
            # Vollstaendigkeit der eigenen URLconf erzwingt test_authz_matrix.
            continue
        target_allowed = dict(target_exp.methods).get(method)
        if target_allowed is not None and match.kwargs.get("list_kind") in SYSTEM_LIST_KINDS:
            target_allowed = SUPER_ONLY
        if target_allowed is None or role in target_allowed:
            continue
        if (page_url_name, target, role) in EXEMPTIONS or (page_url_name, target, "*") in EXEMPTIONS:
            continue
        found.append(f"{page_url_name} → {attr}={path} [{method} {target}]")
    return found


@pytest.mark.django_db
@pytest.mark.parametrize("role", ROLES)
def test_pages_link_only_to_routes_the_role_may_use(client, role, request, guard_users, guard_content):
    """Fuer jede erreichbare Seite: kein Link/Formular auf eine engere Route."""
    client.force_login(guard_users[role])

    violations: list[str] = []
    for exp in EXPECTATIONS:
        if exp.category in SKIPPED_CATEGORIES:
            continue
        allowed_get = dict(exp.methods).get("GET")
        if allowed_get is None or role not in allowed_get:
            continue

        url = reverse(exp.url_name, kwargs=resolve_fixture_kwargs(exp.url_kwargs, request) or None)
        response = client.get(url)
        # Nur echte HTML-Antworten tragen Links; alles andere (Redirect wegen
        # Sudo-Modus, 404 aus ``extra_ok``, Downloads) ist hier uninteressant.
        if response.status_code != 200 or "text/html" not in response.headers.get("Content-Type", ""):
            continue

        violations.extend(violations_in_html(exp.url_name, response.content.decode(), role))

    assert not violations, (
        f"Rolle {role!r}: Seite bietet Aktionen an, die fuer sie im 403 enden "
        f"(Soll-Quelle _authz_expectations.py, Refs #1735):\n  " + "\n  ".join(sorted(set(violations)))
    )


class TestGuardMechanics:
    """Selbsttests: der Guard muss finden, wonach er sucht — und nichts sonst."""

    def test_detects_a_link_to_a_narrower_route(self):
        html = '<a href="/clients/new/">Neue Person</a>'
        assert violations_in_html("core:client_list", html, "assistant")
        assert not violations_in_html("core:client_list", html, "staff")

    def test_system_list_preferences_use_the_system_role(self):
        html = '<a href="/list-columns/system_audit/">Ansicht anpassen</a>'
        assert not violations_in_html("core:system_audit_list", html, "super_admin")
        assert violations_in_html("core:system_audit_list", html, "facility_admin")

    def test_checks_personal_list_links_against_the_target_list_kind(self):
        html = '<a href="/list-columns/events/">Spalten anpassen</a>'
        assert violations_in_html("core:system_audit_list", html, "super_admin")

    def test_detects_a_form_action_to_a_narrower_route(self):
        html = '<form method="post" action="/clients/new/"></form>'
        assert violations_in_html("core:client_list", html, "assistant")

    def test_detects_a_formaction_on_a_submit_button(self):
        """``formaction`` ist eine vollwertige Ziel-URL — und war ein blinder
        Fleck.

        Das Muster ist keine Exotik: seit der Freigabe-Erfassung
        (#1770) tragen
        die Export-Aktionen der Statistikseite ihre Ziele als ``formaction``
        eines GET-Formulars, damit die optionalen Felder Empfaenger/Zweck ohne
        JavaScript an allen Zielen ankommen. ``\b(href|action|…)`` matchte dort
        NICHT (in ``formaction`` steht vor ``action`` ein Wortzeichen) — drei
        Routen waren still ungeprueft.
        """
        html = '<form method="get"><button type="submit" formaction="/clients/new/">x</button></form>'
        assert violations_in_html("core:client_list", html, "assistant")
        assert not violations_in_html("core:client_list", html, "staff")

    def test_formaction_erbt_die_methode_des_umschliessenden_formulars(self):
        """Refs #1772 (Punkt 4): ``formaction`` galt unbedingt als GET.

        Ein POST-``formaction`` auf eine POST-only-Route lief damit ins Leere:
        die Route deklariert kein GET, der Guard fand also keine Erwartung und
        uebersprang die Fundstelle **still** — ausgerechnet bei der Methode,
        die etwas veraendert.
        """
        html = '<form method="post"><button type="submit" formaction="/system/lockouts/unlock/">x</button></form>'

        assert violations_in_html("core:client_list", html, "lead")
        assert not violations_in_html("core:client_list", html, "super_admin")

    def test_formmethod_am_button_schlaegt_die_formular_methode(self):
        """Das Attribut am Button ist die spezifischere Angabe (HTML-Semantik)."""
        from tests.test_authz_template_links import _iter_link_targets

        in_get_form = (
            '<form method="get"><button formmethod="post" formaction="/system/lockouts/unlock/">x</button></form>'
        )
        in_post_form = '<form method="POST"><button formmethod="get" formaction="/clients/new/">x</button></form>'

        assert [m for _attr, m, _p in _iter_link_targets(in_get_form)] == ["POST"]
        assert [m for _attr, m, _p in _iter_link_targets(in_post_form)] == ["GET"]

    def test_formaction_ohne_formular_bleibt_get(self):
        """HTML-Default: ein ``<form>`` ohne ``method`` ist GET — und ein
        ``formaction`` ausserhalb jedes Formulars ist wirkungslos. Beide Faelle
        bleiben GET, damit die Erkennung nicht raet.
        """
        from tests.test_authz_template_links import _iter_link_targets

        assert [
            m for _attr, m, _p in _iter_link_targets('<form><button formaction="/clients/new/">x</button></form>')
        ] == ["GET"]
        assert [m for _attr, m, _p in _iter_link_targets('<button formaction="/clients/new/">x</button>')] == ["GET"]

    def test_zwei_formulare_verwechseln_ihre_methoden_nicht(self):
        """Positionsgenau: das zweite ``formaction`` gehoert zum zweiten Formular."""
        from tests.test_authz_template_links import _iter_link_targets

        html = (
            '<form method="get"><button formaction="/clients/new/">a</button></form>'
            '<form method="post"><button formaction="/system/lockouts/unlock/">b</button></form>'
        )

        assert [(m, p) for _attr, m, p in _iter_link_targets(html)] == [
            ("GET", "/clients/new/"),
            ("POST", "/system/lockouts/unlock/"),
        ]

    def test_formaction_wird_als_get_gewertet(self):
        """``formaction`` erbt die Methode seines Formulars; im Projekt ist das
        durchgaengig ``method="get"`` (Download-Ausloeser). Wuerde es als POST
        gewertet, meldete der Guard bei jeder GET-only-Route einen Fehlalarm."""
        html = '<form method="get"><button type="submit" formaction="/clients/new/">x</button></form>'

        attrs = {attr: method for attr, method, _path in _iter_link_targets(html)}

        assert attrs["formaction"] == "GET"

    def test_detects_a_data_url_attribute(self):
        """Fundstelle 5 aus #1735 kam ausschliesslich ueber ``data-…-url``."""
        html = '<form data-cases-for-client-url="/partials/cases/for-client/"></form>'
        assert violations_in_html("core:event_create", html, "assistant")

    def test_ignores_static_external_and_fragment_targets(self):
        html = (
            '<a href="/static/js/app.js">s</a><a href="https://example.org/clients/new/">x</a>'
            '<a href="#main">a</a><a href="mailto:x@example.org">m</a>'
        )
        assert not violations_in_html("core:client_list", html, "assistant")

    def test_query_string_and_fragment_are_stripped_before_resolving(self):
        html = '<a href="/clients/new/?from=list#top">Neue Person</a>'
        assert violations_in_html("core:client_list", html, "assistant")

    def test_exemptions_reference_real_endpoints(self):
        """Tippfehler in EXEMPTIONS duerfen nicht lautlos ins Leere zeigen."""
        stray = [
            key
            for key in EXEMPTIONS
            if key[0] not in EXPECTATION_BY_NAME or key[1] not in EXPECTATION_BY_NAME or key[2] not in (*ROLES, "*")
        ]
        assert not stray, f"EXEMPTIONS-Eintraege ohne Endpoint/Rolle: {stray}"

    def test_exemptions_have_a_reason(self):
        assert all(reason.strip() for reason in EXEMPTIONS.values())
