"""Template-Anbindung der Navigations-Registry ``core.nav`` (Refs #1813).

Bewusst **Inclusion-Tags statt Context-Processor**: ein Prozessor liefe auf
jedem Response — auch auf HTMX-Partials, Downloads und Fehlerseiten — und würde
die Gates dort eager auswerten, inklusive ``can_access_deletion_requests``
(eine Query für Fachkraft/Assistenz). Genau deshalb beginnen alle Prozessoren in
``core/context_processors.py`` mit einem ``HX-Request``-Frühausstieg. Ein
Inclusion-Tag wird nur ausgewertet, wo Navigation tatsächlich gerendert wird.

Arbeitsteilung mit ``review_counts`` (Refs #1984): Die Nav-STRUKTUR (Items,
Gates, Aktiv-Zustand) bleibt aus genau diesen Gründen Inclusion-Tag-Sache.
Die Badge-ZÄHLER kommen dagegen bewusst aus einem Context-Processor —
Desktop-Sidebar, mobiles Mehr-Menü und Subnav rendern dieselben Zahlen in
EINEM Request, und nur ein Prozessor stellt sie allen drei Tags aus einer
einzigen Berechnung bereit (die Tags reichen sie unten explizit in ihre
Inclusion-Kontexte durch). Der Prozessor trägt denselben
``HX-Request``-Frühausstieg wie ``workitem_counts`` und teilt sich das
Löschantrags-Gate als ``cached_property`` mit ``is_visible`` (Refs #1755) —
die Query-Sorge, die diesen Docstring begründet, gilt dort also weiterhin.

Die Tags reichen **vorbereitete** :class:`RenderedItem`\\ s weiter, nie rohe
``NavItem``\\ s: ``href`` (inkl. optionalem Query) und ``is_active`` werden hier
in Python berechnet. Die Templates enthalten damit weder Logik noch
Alpine-Ausdrücke — die Aktiv-Berechnung kann nicht erneut ins Template
zurückwandern, wo seinerzeit der Substring-Bug entstand.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django import template
from django.urls import Resolver404, resolve, reverse
from django.utils.functional import Promise
from django.utils.translation import gettext as _

from core import nav
from core.services.zeitstrom_filters import is_retired_home_query, is_retired_timeline_query
from core.views.help import help_slug_for
from core.views.utils import is_get_navigable, is_read_only_page, safe_redirect_path

register = template.Library()


@dataclass(frozen=True)
class RenderedItem:
    """Ein renderfertiger Navigations-Eintrag — alle Entscheidungen bereits getroffen."""

    key: str
    label: str | Promise
    href: str
    testid: str
    is_active: bool
    icon: str
    external: bool
    badge: str
    divider_before: bool = False


def _href(item: nav.NavItem, carry: str = "") -> str:
    url = reverse(item.url_name) if item.url_name else item.url
    query = "&".join(part for part in (item.query, carry) if part)
    return f"{url}?{query}" if query else url


def _carry_query(section: nav.NavSection, context) -> str:
    """Der beim Reiterwechsel mitgeführte Bereichszustand (Refs #1804 §3.5).

    Zwei Quellen, eine Whitelist (``section.carry``):

    * **Aufgelöst.** Eine View, die den Zustand ohnehin parst, veröffentlicht
      ihn als ``subnav_carry`` — dann reisen die kanonischen Werte, und ein
      Alt-Deep-Link (``?period=quarter``) breitet seine Schreibweise nicht über
      die Reiterzeile weiter aus.
    * **Roh.** Ohne ``subnav_carry`` reicht der Tag die benannten Parameter
      unverändert aus ``request.GET`` weiter. Das ist kein Notnagel, sondern
      die Zusage des Freigaben-Reiters: er wertet den Zeitraum bewusst nicht
      aus (er zeigt die *N* jüngsten Herausgaben), darf ihn aber nicht
      verschlucken — sonst kostet jeder Blick in die Herausgaben den Zeitraum,
      mit dem man gekommen ist.

    Die Whitelist ist der Grund, warum der Roh-Pfad ungefährlich ist: es reisen
    nur benannte Parameter, nie beliebige Query-Bestandteile eines Requests.
    """
    if not section.carry:
        return ""
    state = context.get("subnav_carry")
    if state is None:
        request = context.get("request")
        state = request.GET if request is not None else {}
    return urlencode([(key, state[key]) for key in section.carry if state.get(key)])


def _current_url_name(context) -> str:
    """``url_name`` der aktuellen Route (leer, wenn kein Request/Match vorliegt)."""
    match = getattr(context.get("request"), "resolver_match", None)
    return getattr(match, "url_name", "") or ""


@register.simple_tag(takes_context=True)
def context_help_url(context) -> str:
    slug = help_slug_for(_current_url_name(context), _user(context))
    return reverse("core:help_page", kwargs={"slug": slug}) if slug else reverse("core:help_overview")


def _user(context):
    """Die ``User``-Instanz **des Requests** — nie eine frisch geladene.

    Siehe ``core.nav``-Docstring, Regel 1: die ``cached_property``-Garantie von
    ``has_open_deletion_requests`` hängt daran, dass beide Navigationsleisten
    dieselbe Instanz befragen.
    """
    return getattr(context.get("request"), "user", None) or context.get("user")


def _query_matches(item: nav.NavItem, request) -> bool:
    """Trägt die aktuelle Anfrage die Query-Parameter des Eintrags?

    Nur relevant für Reiter mit ``query`` (heute „Datensatz-Berichte" =
    ``core:statistics?ansicht=datensaetze``, Refs #1801 §7.1). Ohne diese Prüfung
    wäre ein solcher Reiter auf **jeder** Seite seiner Route aktiv.

    Refs #1804 (F1/F5): Die kanonische Schreibweise ist deutsch, die frühere
    (``?view=berichte``) bleibt als Alias gültig. Beide müssen **denselben**
    Reiter aktivieren — täte nur die kanonische es, zeigte ein Bookmark von
    gestern zwar den Berichte-Inhalt, aber die Reiterzeile stünde ohne aktiven
    Reiter da (und der query-lose „Übersicht"-Reiter träte nicht zurück, weil
    er nur vor einem AKTIVEN Query-Reiter zurücktritt).
    """
    if not item.query:
        return True
    if request is None:
        return False
    return any(
        all(request.GET.get(key) == value for key, value in parse_qsl(query))
        for query in (item.query, *item.query_aliases)
    )


def _active_keys(items, context) -> set[str]:
    """Die Schlüssel der aktiven Einträge — inklusive der Query-Regel.

    Zwei Reiter dürfen sich eine Route teilen und sich trotzdem gegenseitig
    ausschließen: „Übersicht" (``/statistics/``) und „Datensatz-Berichte"
    (``/statistics/?view=berichte``). Ist der Query-Reiter aktiv, **tritt der
    query-lose Reiter derselben Route zurück** — sonst leuchteten beide Pills,
    und die Reiterzeile sagte nicht mehr, wo man ist.
    """
    request = context.get("request")
    current = _current_url_name(context)
    active = {item.key for item in items if current in item.family and _query_matches(item, request)}
    routes_taken_by_a_query_tab = {item.url_name for item in items if item.key in active and item.query}
    return {
        item.key
        for item in items
        if item.key in active and (item.query or item.url_name not in routes_taken_by_a_query_tab)
    }


def _rendered(items, context, *, mobile: bool = False, carry: str = "") -> list[RenderedItem]:
    offline_shell = context.get("offline_shell", False)
    visible = (
        tuple(item for item in items if not item.external)
        if offline_shell
        else nav.visible_items(items, _user(context))
    )
    active = set() if offline_shell else _active_keys(visible, context)
    return [
        RenderedItem(
            key=item.key,
            label=item.label,
            href=context_help_url(context) if item.key == nav.HILFE.key and not offline_shell else _href(item, carry),
            testid=item.mobile_testid if mobile else item.testid,
            is_active=item.key in active,
            icon=item.icon,
            external=item.external,
            badge=item.badge,
            divider_before=item.divider_before,
        )
        for item in visible
    ]


def _without_leading_divider(items: list[RenderedItem]) -> list[RenderedItem]:
    """Eine Trennlinie über dem ersten sichtbaren Eintrag trennt nichts.

    Die Gliederung der Sidebar hängt an ``divider_before`` **eines** Eintrags;
    welche Einträge davor sichtbar sind, entscheidet die Rolle. Ohne diesen
    Schnitt bekäme eine Rolle, die nur den Hub-Block sieht, eine Linie am
    oberen Rand.
    """
    if items and items[0].divider_before:
        items[0] = replace(items[0], divider_before=False)
    return items


@register.inclusion_tag("partials/_nav_sidebar_items.html", takes_context=True)
def nav_sidebar(context):
    """Die Einträge der Desktop-Sidebar (innerhalb des ``nav-items``-Containers)."""
    offline_shell = context.get("offline_shell", False)
    return {
        "items": _without_leading_divider(_rendered(nav.SIDEBAR, context)),
        "offline_shell": offline_shell,
        "overdue_workitems_count": None if offline_shell else context.get("overdue_workitems_count"),
        "open_workitems_count": None if offline_shell else context.get("open_workitems_count"),
        # Refs #1984: Summen-Badge am Datenschutz-Hub-Anker.
        "datenschutz_review_count": None if offline_shell else context.get("datenschutz_review_count"),
    }


@register.inclusion_tag("partials/_nav_mobile_more_items.html", takes_context=True)
def nav_mobile_more(context):
    """Die Link-Einträge des mobilen „Mehr"-Menüs."""
    offline_shell = context.get("offline_shell", False)
    return {
        "items": _rendered(nav.MOBILE_MORE, context, mobile=True),
        "offline_shell": offline_shell,
        # Refs #1984: Summen-Badge an der Datenschutz-Hub-Zeile (Semantik
        # identisch zur Desktop-Sidebar).
        "datenschutz_review_count": None if offline_shell else context.get("datenschutz_review_count"),
    }


@register.inclusion_tag("partials/_nav_mobile_bottom_items.html", takes_context=True)
def nav_mobile_bottom(context):
    offline_shell = context.get("offline_shell", False)
    return {
        "items": _rendered(nav.MOBILE_BOTTOM, context),
        "offline_shell": offline_shell,
        "overdue_workitems_count": None if offline_shell else context.get("overdue_workitems_count"),
    }


@register.simple_tag(takes_context=True)
def nav_quick_create(context, variant):
    if context.get("offline_shell", False):
        return [entry for entry in nav.QUICK_CREATE if entry[0].key in {"event", "workitem"}]
    user = _user(context)
    actions = [
        (action, description)
        for action, description in nav.QUICK_CREATE
        if nav.is_visible(action, user) and (action.key != "case" or variant != "dashboard")
    ]
    if variant == "zeitstrom":
        return [entry for entry in reversed(actions) if entry[0].key in {"client", "workitem"}]
    return actions


@register.simple_tag
def quick_create_name(action: nav.NavItem, description) -> str:
    """The accessible name of a create action: one text for its menu row and the direct button.

    Online ``quick-create.js`` copies it from the row that moves to the front; the
    precached offline shell renders it on its direct buttons (Refs #2983).
    """
    return f"{action.label}: {description}"


@register.inclusion_tag("partials/_subnav.html", takes_context=True)
def subnav(context, key: str):
    """Die Reiterzeile eines Bereichs (``/system/`` und die Hubs, Refs #1801 §4.5).

    Die Rollen-Gates je Reiter kommen aus der Registry und werden **hier**
    ausgewertet. Damit kann eine ``LEAD_PLUS``-Seite gar keinen
    ``ADMIN_ONLY``-Reiter rendern — die Zusicherung hängt an der Datenstruktur,
    nicht an Template-Disziplin (``test_authz_template_links.py``).

    ``section.carry`` entscheidet, ob der Bereichszustand (heute: der Zeitraum
    der Statistik, Refs #1804 §3.5) an den Reiter-Links mitreist. Ohne
    ``carry`` bleibt die Reiterzeile exakt wie bisher — der Zustandstransport
    ist Opt-in je Bereich, kein Nav-Default.
    """
    area = nav.section(key)
    return {
        "section": area,
        "tabs": _rendered(area.tabs, context, carry=_carry_query(area, context)),
        # Refs #1984: Einzel-Zaehler an den Datenschutz-Reitern.
        "open_deletion_requests_count": context.get("open_deletion_requests_count"),
        "open_rectification_requests_count": context.get("open_rectification_requests_count"),
    }


def _routed_path(request, path):
    """``path`` without the installation's mount point, or ``None`` outside of it (Refs #2036).

    The mount point is what ``request.path`` carries in front of ``path_info``
    (``SCRIPT_NAME`` or ``FORCE_SCRIPT_NAME``); without one the path is unchanged.
    """
    if not request.path.endswith(request.path_info):
        return None
    prefix = request.path[: len(request.path) - len(request.path_info)].rstrip("/")
    if not prefix:
        return path
    if not path.startswith(prefix + "/"):
        return None
    return path[len(prefix) :]


def _source_back_link(request, fallback_url, fallback_label):
    if request is None:
        return None
    try:
        source = urlsplit(request.headers.get("Referer", ""))
        if (source.scheme, source.netloc) != (request.scheme, request.get_host()):
            return None
        url = urlunsplit(("", "", source.path, source.query, ""))
        routed = _routed_path(request, source.path)
        if (
            routed is None
            or safe_redirect_path(url) != url
            or source.path == request.path
            or not is_get_navigable(routed)
        ):
            return None
        match = resolve(routed)
    except (ValueError, Resolver404):
        return None
    if (
        match.namespace != "core"
        or match.url_name not in nav.BACKLINK_SOURCES
        or match.url_name in nav.BACKLINK_NON_PAGE
        or match.url_name in nav.KNOWN_NON_NAV_ROUTES
        or not (is_read_only_page(match) or match.url_name in nav.BACKLINK_SOURCES_WITH_DISPLAY_POST)
        or _is_retired_address(match, source.query)
    ):
        return None
    if source.path == urlsplit(fallback_url).path:
        label = fallback_label
    elif (
        match.url_name in nav.BACKLINK_EXEMPT
        or match.url_name in nav.VIEW_PROVIDED_BACKLINK
        or nav.back_link_for(match.url_name) is not None
    ):
        label = _source_label(match, getattr(request, "user", None))
    else:
        return None
    return {"url": url, "label": label, "contextual": True, "suppress_referrer": True}


def _is_retired_address(match, query: str) -> bool:
    """A retired link form answers 404, so it cannot be the page the user came from (Refs #2991, #3232)."""
    params = dict(parse_qsl(query, keep_blank_values=True))
    if match.url_name == "home":
        return is_retired_home_query(params)
    return match.url_name == "zeitstrom" and is_retired_timeline_query(params)


def _source_label(match, user) -> str | Promise:
    """The navigation label of the origin, preferring the entry *user* can see.

    ``/`` is the start page for most roles and the work centre for the lead;
    both navigation entries point at ``core:home`` (Refs #2991).
    """
    route = nav.BACKLINK_SOURCE_LABEL_ROUTE.get(match.url_name, match.view_name)
    items = [item for item in nav.all_items() if item.url_name == route and not item.query]
    visible = [item for item in items if user is not None and nav.is_visible(item, user)]
    return next((item.label for item in (*visible, *items)), _("Zurück"))


@register.inclusion_tag("components/_back_link.html", takes_context=True)
def back_link(context, url=None, label=""):
    """Resolve the known source page or the registered fallback (Refs #1801, #1802)."""
    if not url:
        override = context.get("back_link")
        if isinstance(override, dict) and override.get("url"):
            url, label = override["url"], override.get("label", "")
        else:
            link = nav.back_link_for(_current_url_name(context))
            if link is None:
                return {}
            url, label = reverse(link.url_name), link.label
    return _source_back_link(context.get("request"), url, label) or {
        "url": url,
        "label": label,
        "suppress_referrer": True,
    }


@register.simple_tag(takes_context=True)
def nav_mobile_more_active(context) -> bool:
    """True, wenn die aktuelle Seite den „Mehr"-Button hervorheben soll."""
    return not context.get("offline_shell", False) and _current_url_name(context) in nav.mobile_more_catalog()


@register.simple_tag(takes_context=True)
def nav_active(context, key: str) -> bool:
    """Aktiv-Zustand eines einzelnen Eintrags — für die handgebauten Bottom-Bar-Slots.

    Die vier Slots der mobilen Bottom-Bar tragen eigene Pixelform (22px-Icon,
    Label darunter, Overdue-Badge) und bleiben deshalb ausgeschriebenes Markup;
    ihre Familie kommt trotzdem aus der Registry.
    """
    return _current_url_name(context) in nav.item(key).family
