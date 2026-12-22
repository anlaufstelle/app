"""Invarianten der Navigations-Registry ``core.nav`` (Refs #1813, Konzept #1801).

Die Registry ist die **eine** Quelle für Navigations-Einträge: Label, Ziel-Route,
Sichtbarkeits-Gate und die ``url_name``-Familie, die einen Eintrag aktiv macht.
Vorher lagen diese Familien als CSV-Strings verstreut in
``partials/_navigation_desktop.html`` und ``partials/_navigation_mobile.html`` —
neue Routen mussten von Hand nachgezogen werden, und genau das ging wiederholt
schief (M4 vergaß ``import_detail``; der Systembereich vergaß vier Reiter).

Dieser Guard vergleicht **URLconf gegen Registry** und ersetzt damit die
fehlende mypy-Abdeckung von ``src/core/nav.py`` (das Modul liegt außerhalb der
``make typecheck``-Pfade; Begründung im Modul-Docstring). Er ist bewusst ein
reiner Datentest: kein Template-Rendering, kein ``django_db`` — die
gerenderte Wirkung prüfen ``test_navigation_active_state.py`` und
``test_navigation_order.py``.
"""

from __future__ import annotations

from itertools import combinations

import pytest
from django.urls import reverse
from django.urls.resolvers import URLResolver
from django.utils.translation import override

from core import modules, nav
from core.models.user import User
from core.urls import urlpatterns as core_urlpatterns

# Bereichs-Präfixe, deren Seiten per Definition über die Navigation erreichbar
# sein sollen. Alles darunter muss in einer Familie stehen — oder mit
# Begründung in ``KNOWN_NON_NAV_ROUTES``.
NAV_ROUTE_PREFIXES = (
    "system/",
    # Refs #1813 (Etappe 2): die beiden Bereichs-Hubs. Ihre eigenen Landing-
    # Routen stehen ohnehin in einer Reiter-Familie; der Präfix steht hier für
    # das, was noch kommt (F1: Konfigurationspakete/Einrichtungs-Export unter
    # ``/administration/…``) — eine neue Seite unter einem Hub-Präfix ohne
    # Reiter/Familie soll auffallen, nicht erst im Handtest.
    "privacy/",
    "administration/",
    # Verify-Befund #1813: Ereignis-Vollseiten (Detail/Neu/Edit/Lösch-
    # Bestätigung) sind Zeitstrom-Territorium — ohne den Präfix fiele eine
    # neue events/-Seite ohne Familien-Mitgliedschaft nicht auf (dieselbe
    # Defektklasse wie der in T1 behobene audit_detail-Fall).
    "activities/",
    "events/",
    "config/",
    "import/",
    "deletion-requests/",
    "rectification/",
    "free-text-review/",
    "retention/",
    "audit/",
    "gdpr/",
    "statistics/",
    "knowledge/",
)


# Gesamtzahl der ``path()``-Bloetter unter ``core.urls`` (Refs #1835,
# Package-Split von ``core/urls.py``). Reiner Smoke-Test: der Split ist eine
# reine Verschiebung, kein Pattern darf dabei verloren gehen oder sich
# verdoppeln. Bei einer bewussten Aenderung der Routenzahl hier mitziehen.
# +1 Tally-Undo (#1913), +4 Zeitstrom-Watch (#1916), +1 Bans-Watch-Partial (#1917),
# +1 Anhang-Loeschung (#1874), +4 Fall-Loeschweg (#1818: Papierkorb, Antrag,
# Wiederherstellen, Sofort-Tilgung), +3 Duplikat-Merge (#1876: Einstieg/
# Bestaetigung, Aufheben, Aehnlich-Hinweis im Anlagepfad).
# #1885 fuegt genau den Einstellungen-Reiter hinzu; die Baseline bleibt ein
# Verlust-/Duplikat-Guard fuer alle nachfolgenden URLconf-Aenderungen.
# #2045 (0.89-L1) fuegt die beiden Art.-18-Routen hinzu
# (client_restrict_processing, client_lift_processing_restriction): 167 -> 169.
# #2039 fuegt client_inline_create fuer die Anlage aus dem Kontaktformular
# hinzu: 169 -> 170.
# #2044 zieht die read-only Rename-Warnprobe auf eine eigene Partial-Route:
# 170 -> 171.
# #2043 ergänzt Hilfe-Übersicht und die Slug-Whitelist-Route: 171 -> 173.
# #2040 ergänzt die Withdraw-Route des eigenen Löschantrags: 173 -> 174.
# #2505 removes the two statistics PDF special routes: 176 -> 174.
# #2521 adds the contact list route core:event_list: 174 -> 175.
# #2524 adds record protection and downgrade routes: 175 -> 183.
# Free-text review adds a list and one source-field review route.
# Refs #2668: Episode and task forms each add a dynamic-fields partial route.
# Refs #2809: the Zeitstrom ban details switch adds one POST route: 187 -> 188.
# Milestone 61 adds eight routes: 188 -> 196 (Refs #2820).
# #2911: saved_filter_manage, saved_filter_create, saved_filter_detail,
# saved_filter_load and saved_filter_edit (+5).
# #2904: list_columns (+1); #2923: list_bulk_review and list_bulk_execute (+2).
# #94 adds eight knowledge routes and #2935 the personal note route: 196 -> 205.
# #2996 adds the activity list: 205 -> 206.
# #2843 adds quick-template list, create, edit and episode selection: 206 -> 210.
# #94 adds redirects for the eight legacy knowledge routes: 210 -> 218.
# The dashboard layout adds one route: 218 -> 219.
# #2843 adds deleting a quick template: 219 -> 220.
# #3030 removes the four former-address redirects and the eight legacy knowledge redirects: 220 -> 208.
# #2991 adds four article trash routes: 208 -> 212.
# Article statistics and Legal Hold views add five routes: 212 -> 217.
# Both branches counted 222 -> 223 on their own; merged, the navigation badge
# refresh core:nav_badges (#3129) and the home route core:home (#3138) add one
# route each: 222 -> 224.
# The retained-person privacy list and detail (#3141) add two routes: 224 -> 226.
# Refs #2791: the standalone handover adds its own GET route core:handover (#3142): 226 -> 227.
# Report configuration list, reorder and detail (#3143) add three routes: 227 -> 230.
# The corrections move the handover to /handover/ and /handover/note/ (#3142) and the
# timeline to /timeline/ (#3138) without adding or removing a route: 230 -> 230.
# Goal and episode linking, milestone editing and configuration packages add nine routes.
# The field-template suggestions of the administration hub add one route (#3188).
# Refs #2973: the file name search posts to its own route (+1).
# The audit chain check of the system area adds its page and the acknowledgement (#3035, +2).
# The quick-exit state for the offline views adds one route (#3098): 240 -> 241.
# The combined case contact assignment adds one route (#3206).
# The person and case searches of the contacts filter add two routes (#3343): 245 -> 247.
_EXPECTED_TOTAL_PATTERNS = 247


def _prefixed_route_names() -> dict[str, str]:
    """``{url_name: pattern}`` aller ``core:``-Routen unter ``NAV_ROUTE_PREFIXES``.

    Rekursiv (Refs #1835): Der Package-Split von ``core/urls.py`` bindet
    System-/Config-/Offline-Routen ueber ``include()`` ein — in der flachen
    ``core.urls.urlpatterns``-Liste stehen sie dadurch als ``URLResolver``
    ohne eigenes ``.name``. Eine reine Top-Level-Iteration saehe diese Routen
    nicht mehr; die Rekursion summiert ``str(entry.pattern)`` je Ebene auf und
    ist damit unabhaengig davon, ob eine Route flach oder ueber ``include()``
    eingebunden ist. Gegen die heutige (noch flache) Struktur verhaelt sie
    sich identisch zur alten Implementierung.
    """
    found: dict[str, str] = {}

    def _walk(patterns, prefix: str) -> None:
        for entry in patterns:
            full_pattern = prefix + str(entry.pattern)
            if isinstance(entry, URLResolver):
                _walk(entry.url_patterns, full_pattern)
                continue
            name = getattr(entry, "name", None)
            if not name:
                continue
            if full_pattern.startswith(NAV_ROUTE_PREFIXES):
                found[name] = full_pattern

    _walk(core_urlpatterns, "")
    assert found, "Keine Routen unter NAV_ROUTE_PREFIXES gefunden — Guard blind (URLconf umgebaut?)."
    return found


def _count_all_patterns(patterns) -> int:
    """Zaehlt alle ``URLPattern``-Blaetter rekursiv (inkl. ``include()``-Gruppen)."""
    total = 0
    for entry in patterns:
        if isinstance(entry, URLResolver):
            total += _count_all_patterns(entry.url_patterns)
        else:
            total += 1
    return total


def test_total_pattern_count_is_stable():
    """Smoke-Test (Refs #1835/#1885): URL-Leaf-Baseline nach dem neuen Reiter.

    Zaehlt rekursiv ueber flache Patterns UND ``include()``-Gruppen — faellt,
    sobald beim Split ein Pattern verloren geht oder sich verdoppelt.
    """
    assert _count_all_patterns(core_urlpatterns) == _EXPECTED_TOTAL_PATTERNS
    assert reverse("core:episode_fields_partial") == "/partials/episodes/fields/"
    assert reverse("core:workitem_fields_partial") == "/partials/workitems/fields/"


def test_offline_client_list_shell_resolves_to_its_own_path():
    """Ordnungs-Waechter (Refs #1835): ``offline_client_list_shell`` bleibt erreichbar.

    Der Kommentar an der Originalstelle (vor dem Split) verlangt, dass
    ``offline/clients/`` vor ``offline/clients/<uuid:pk>/`` registriert ist
    (Liste vor Detail). Ein Package-Split, der die interne Reihenfolge der
    Offline-Gruppe verschiebt, faellt hier auf: ``reverse()`` muss weiterhin
    exakt den literalen, pk-losen Pfad liefern.
    """
    assert reverse("core:offline_client_list_shell") == "/offline/clients/"


def _all_families() -> list[tuple[str, frozenset[str]]]:
    """``(Herkunft, Familie)`` für jeden Sidebar-Eintrag und jede Section."""
    families = [(f"item:{item.key}", item.family) for item in nav.all_items() if item.family]
    families += [(f"section:{section.key}", nav.section_family(section)) for section in nav.SECTIONS]
    return families


def test_every_section_route_is_in_a_family():
    """Jede Bereichs-Route steht in einer Familie oder ist begründet ausgenommen.

    Das ist die eigentliche Drift-Sicherung: eine neue ``/system/``- oder
    ``/config/``-Seite, die niemand in die Registry einträgt, fällt hier auf —
    nicht erst im Handtest, wenn der Nav-Eintrag beim Aufruf ausgraut.
    """
    covered: set[str] = set()
    for _origin, family in _all_families():
        covered |= family

    routes = _prefixed_route_names()
    unexplained = sorted(name for name in routes if name not in covered and name not in nav.KNOWN_NON_NAV_ROUTES)
    assert not unexplained, (
        f"Bereichs-Routen ohne Navigations-Familie: {unexplained}. Entweder in die passende Familie "
        "in src/core/nav.py aufnehmen — oder, falls die Route strukturell keinen Nav-Zustand hat "
        "(HTMX-Partial, Download, POST-only), mit Begründung in nav.KNOWN_NON_NAV_ROUTES eintragen."
    )

    stale = sorted(set(nav.KNOWN_NON_NAV_ROUTES) & covered)
    assert not stale, (
        f"Ausnahmen in nav.KNOWN_NON_NAV_ROUTES, die inzwischen doch in einer Familie stehen: {stale}. "
        "Ausnahme ersatzlos entfernen."
    )


def test_known_non_nav_routes_are_still_real_routes():
    """Bit-Rot-Schutz: jede Ausnahme zeigt auf eine reale Route und ist begründet."""
    routes = _prefixed_route_names()
    for name, reason in nav.KNOWN_NON_NAV_ROUTES.items():
        assert reason.strip(), f"nav.KNOWN_NON_NAV_ROUTES[{name!r}] braucht eine Begründung."
        assert name in routes, (
            f"nav.KNOWN_NON_NAV_ROUTES[{name!r}] ist keine Route unter {NAV_ROUTE_PREFIXES} mehr — Ausnahme entfernen."
        )


def test_all_url_names_resolve():
    """``reverse()`` für jedes Registry-Ziel — fängt Tippfehler in ``url_name``."""
    for item in nav.all_items():
        if item.url_name:
            assert reverse(item.url_name), f"{item.key}: {item.url_name} reversed zu einem leeren Pfad."
        else:
            assert item.url.startswith("/"), (
                f"{item.key}: ohne url_name muss ein absoluter Pfad in `url` stehen (ist {item.url!r})."
            )


def test_all_gates_exist_on_user_model():
    """Jedes Gate ist ein echtes ``User``-Attribut — ersetzt die fehlende mypy-Abdeckung.

    Ein Tippfehler im Gate-Namen wäre sonst still: ``getattr(user, gate, False)``
    liefert ``False``, der Eintrag verschwände für **alle** Rollen.
    """
    for item in nav.all_items():
        assert item.gates, f"{item.key}: leere Gates — ein Eintrag ohne Gate wäre für jede Rolle sichtbar."
        for gate in item.gates:
            assert hasattr(User, gate), f"{item.key}: Gate {gate!r} existiert nicht auf dem User-Modell."


def test_all_navigation_module_keys_are_registered():
    entries = (*nav.all_items(), *nav.MOBILE_BOTTOM, *(item for item, _ in nav.QUICK_CREATE))
    assert {entry.feature for entry in entries if entry.feature} <= modules.MODULES.keys()


def test_families_are_collections_not_strings():
    """Familien sind Mengen, keine CSV-Strings.

    Der ursprüngliche Bug (``'dashboard' in 'system_dashboard'`` ist wahr) war
    ein Substring-Test auf einem String. Mit einer echten Menge ist die
    Element-Semantik strukturell garantiert statt per ``|split:','``-Filter
    hergestellt.
    """
    for item in nav.all_items():
        assert not isinstance(item.family, str), f"{item.key}: family ist ein String — Substring-Falle."
        assert isinstance(item.family, frozenset), f"{item.key}: family muss ein frozenset sein."


def test_keys_and_testids_are_unique():
    """Schlüssel und Testids kollidieren nicht (Testid-Kollision = mehrdeutiger Selektor)."""
    keys = [item.key for item in nav.all_items()]
    assert len(keys) == len(set(keys)), f"Doppelte NavItem-Schlüssel: {sorted(k for k in keys if keys.count(k) > 1)}"

    section_keys = [section.key for section in nav.SECTIONS]
    assert len(section_keys) == len(set(section_keys)), "Doppelte NavSection-Schlüssel."

    testids = [t for item in nav.all_items() for t in (item.testid, item.mobile_testid) if t]
    assert len(testids) == len(set(testids)), f"Doppelte Testids: {sorted(t for t in testids if testids.count(t) > 1)}"


def test_section_families_are_pairwise_disjoint():
    """Nie zwei Einträge gleichzeitig aktiv — auf Datenebene.

    Geprüft wird innerhalb der beiden Ebenen: keine zwei Sidebar-Einträge und
    keine zwei Sections teilen sich eine Route. Rollenspezifische Links auf
    dieselbe Startseite müssen sich gegenseitig ausschließen. Der
    Sidebar-Eintrag „Systembereich" ist zugleich der Anker der
    ``system``-Section.
    """
    for first, second in combinations(nav.SIDEBAR, 2):
        overlap = first.family & second.family
        if overlap == {"dashboard", "home"} and {first.key, second.key} == {"start", "dashboard"}:
            # The same page has separate links for disjoint roles.
            for role in User.Role.values:
                user = User(role=role)
                assert not (nav.is_visible(first, user) and nav.is_visible(second, user))
            continue
        assert not overlap, f"Sidebar-Einträge {first.key!r} und {second.key!r} teilen sich {sorted(overlap)}."

    sections = [(section.key, nav.section_family(section)) for section in nav.SECTIONS]
    for (key_a, fam_a), (key_b, fam_b) in combinations(sections, 2):
        overlap = fam_a & fam_b
        assert not overlap, f"Sections {key_a!r} und {key_b!r} teilen sich {sorted(overlap)}."


def test_section_gate_is_union_of_tab_gates():
    """Regel N2 als Invariante: ein Bereich ist sichtbar ⟺ mindestens ein Reiter ist es.

    Die Section-Gates werden **berechnet**, nicht gepflegt — dieser Test pinnt
    die Berechnung, damit sie nicht später durch eine Handpflege ersetzt wird.
    """
    assert nav.SECTIONS, "Keine Sections registriert — Guard blind."
    for section in nav.SECTIONS:
        assert section.tabs, f"Section {section.key!r} ohne Reiter."
        expected = {gate for tab in section.tabs for gate in tab.gates}
        assert set(nav.section_gates(section)) == expected, (
            f"Section {section.key!r}: Gates sind nicht die Vereinigung der Reiter-Gates."
        )


def test_contacts_has_its_own_family_and_navigation_entries():
    assert nav.CONTACTS.family == frozenset({"event_list"})
    assert "event_list" not in nav.ZEITSTROM.family
    position = nav.SIDEBAR.index(nav.ZEITSTROM)
    assert nav.SIDEBAR[position : position + 3] == (nav.ZEITSTROM, nav.HANDOVER, nav.CONTACTS)
    assert nav.CONTACTS in nav.MOBILE_MORE
    assert "event_list" in nav.mobile_more_catalog()
    assert nav.CONTACTS.icon == "contacts"


def test_handover_has_its_own_rendered_icon():
    """The handover entry must not borrow another sidebar entry's symbol (Refs #2791)."""
    from django.template.loader import render_to_string

    def rendered(icon):
        return render_to_string("partials/_nav_icons.html", {"icon": icon})

    handover_icon = rendered(nav.HANDOVER.icon)
    assert "<svg" in handover_icon
    others = {item.key: rendered(item.icon) for item in nav.all_items() if item is not nav.HANDOVER and item.icon}
    assert [key for key, icon in others.items() if icon == handover_icon] == []


@pytest.mark.parametrize("role", [*User.Role.values, ""])
def test_contacts_visibility_matches_assistant_gate(role):
    user = User(role=role)
    assert nav.is_visible(nav.CONTACTS, user) == (role in {"assistant", "staff", "lead", "facility_admin"})


@pytest.mark.parametrize(("language", "label"), [("de", "Ereignisse"), ("en", "Events")])
def test_events_navigation_label_follows_the_interface_language(language, label):
    with override(language):
        assert str(nav.CONTACTS.label) == label


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["assistant", "staff", "lead", "admin", "super_admin"])
def test_contacts_sidebar_and_mobile_entry_visibility(client, request, role):
    user = request.getfixturevalue(f"{role}_user")
    client.force_login(user)
    route = "core:system_dashboard" if role == "super_admin" else "core:event_list"
    response = client.get(reverse(route))
    assert response.status_code == 200
    html = response.content.decode()
    visible = role != "super_admin"
    assert ('data-testid="nav-contacts"' in html) == visible
    assert ('data-testid="mobile-nav-contacts"' in html) == visible
    if visible:
        start = html.index('data-testid="nav-items"')
        sidebar = html[start : html.index("</div>", start)]
        assert sidebar.count('aria-current="page"') == 1
        marker = sidebar.index('data-testid="nav-contacts"')
        anchor = sidebar[sidebar.rindex("<a", 0, marker) :]
        assert 'href="/events/" aria-current="page"' in anchor.split(">", 1)[0]
        assert (
            sidebar.index('href="/timeline/"') < sidebar.index('href="/events/"') < sidebar.index('href="/workitems/"')
        )
        assert '<svg aria-hidden="true"' in anchor
        mobile = html[html.index('aria-label="Mobile Navigation"') :]
        marker = mobile.index('data-testid="mobile-nav-more"')
        assert 'aria-current="true"' in mobile[mobile.rindex("<button", 0, marker) : marker]
        assert 'href="/timeline/" aria-current="page"' not in mobile


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["assistant_user", "staff_user", "lead_user", "admin_user", "super_admin_user"])
def test_review_navigation_respects_facility_roles(client, request, role):
    user = request.getfixturevalue(role)
    client.force_login(user)
    response = client.get(
        reverse("core:workitem_inbox") if role != "super_admin_user" else reverse("core:system_dashboard")
    )
    content = response.content.decode()
    # The review is no sidebar entry any more; it is a tab of the privacy hub for lead and admin only.
    assert 'data-testid="nav-free-text-review"' not in content
    assert 'href="/free-text-review/"' not in content
    hub = client.get(reverse("core:datenschutz_uebersicht"))
    has_tab = hub.status_code == 200 and 'data-testid="subnav-tab-free-text-review"' in hub.content.decode()
    assert has_tab == (role in {"lead_user", "admin_user"})
