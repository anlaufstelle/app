"""Shared building blocks for the online/offline parity acceptance (Refs #2989).

The parity tests open the same page online and after a cold offline start in one
browser context and compare what a person sees and reaches there: navigation,
header, "Neu erstellen", search, tab order and the dossier. The building blocks:

* :func:`parity_context` opens a context at 1280 px or 390 px (390 px with touch
  and mobile emulation), signs in for real as Fachkraft (``miriam``) or Assistenz
  (``lena``) in German or English and stores the facility snapshot the offline
  navigation is built from.
* :func:`go_cold_offline` turns the HTTP and renderer cache off and goes offline,
  so the page comes from the service worker's precache, then opens a path.
* :func:`describe_chrome`, :func:`describe_create_menu` and :func:`describe_more_menu`
  describe navigation, header, search slot, "Neu erstellen" and the mobile "Mehr" menu;
  :func:`tab_sequence` records every tab stop with its region; :func:`describe_dossier`
  reduces the online and the offline dossier to the same shape.
* :func:`create_person` sets up a person with profile fields, case, task and contacts.
* :func:`record_evidence` keeps a screenshot and the compared values, but only when
  ``E2E_EVIDENCE_DIR`` is set (pattern of ``test_demo_preacceptance.py``); nothing is
  written into the source tree.

Older offline test files keep their own file-local copies of the cache isolation;
this module does not replace them.
"""

from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager, suppress
from pathlib import Path

from playwright.sync_api import expect

from ._helpers import django_shell, do_real_login, wait_for_active_service_worker

VIEWPORTS = {1280: {"width": 1280, "height": 900}, 390: {"width": 390, "height": 844}}
USERNAMES = {"staff": "miriam", "assistant": "lena"}
LOCALES = {"de": "de-DE", "en": "en-US"}
BOX_TOLERANCE_PX = 2
"""Allowed drift of a compared box; layout differences of a few subpixels are rounding, not a moved control."""


def set_language(e2e_env, username: str, code: str) -> str:
    """Store ``code`` as the account language of ``username`` and return the previous one."""
    script = (
        "from core.models import User; "
        f"u = User.objects.get(username={username!r}); "
        "print('prev=' + u.preferred_language); "
        f"User.objects.filter(pk=u.pk).update(preferred_language={code!r})"
    )
    line = next(line for line in django_shell(e2e_env, script) if line.startswith("prev="))
    return line.removeprefix("prev=")


def context_options(width: int, language: str = "de") -> dict:
    options = {"locale": LOCALES[language], "viewport": VIEWPORTS[width]}
    if width < 768:
        options.update(is_mobile=True, has_touch=True, device_scale_factor=2)
    return options


@contextmanager
def parity_context(
    browser, base_url, e2e_env, *, width: int, role: str = "staff", language: str = "de", timezone_id: str | None = None
):
    """Yield a signed-in page whose service worker controls it and whose facility snapshot is stored.

    The sign-in goes through the real form: only then is the offline key derived, without which
    neither a person bundle nor the facility snapshot can be stored. The device language is set
    before the first page, as on a device that has been used in that language before. The account
    language is restored afterwards, and the context is closed in any case.
    """
    username = USERNAMES[role]
    previous = set_language(e2e_env, username, language)
    try:
        context = browser.new_context(**context_options(width, language), timezone_id=timezone_id)
        try:
            # The worker script carries texts in the language of the request (core.views.pwa). Without
            # the cookie the first registration on the sign-in page gets German texts, the English
            # account then fetches a different script, a second worker takes over and reloads the
            # open page mid-test.
            context.add_cookies([{"name": "django_language", "value": language, "url": base_url}])
            page = context.new_page()
            page.set_default_timeout(30000)
            do_real_login(page, base_url, username)
            wait_for_active_service_worker(page)
            store_facility_snapshot(page)
            yield page
        finally:
            with suppress(Exception):
                context.set_offline(False)
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()
    finally:
        set_language(e2e_env, username, previous)


def store_facility_snapshot(page) -> None:
    status = page.evaluate("async () => window.offlineStore.revalidateCachedFacility()")
    assert status in {"refreshed", "not-modified"}, status


def take_person_offline(page, client_pk: str) -> None:
    """Store the bundle of a person, as the "Offline mitnehmen" action does."""
    result = page.evaluate(
        """async (pk) => {
            const resp = await fetch(`/api/v1/offline/bundle/client/${pk}/`, {headers: {Accept: 'application/json'}});
            if (!resp.ok) return {ok: false, status: resp.status};
            await window.offlineStore.saveClientBundle(await resp.json());
            return {ok: true};
        }""",
        client_pk,
    )
    assert result["ok"], result


def take_offline_from_dossier(page) -> None:
    """Use "Offline mitnehmen" on the open online dossier and wait for "Lokal verfügbar".

    Fachkraft finds the action in the "Weitere Aktionen" menu, Assistenz directly in the bar
    (Refs #1864); at 390 px the mobile form of either is used.
    """
    take = page.locator("[data-testid=take-offline-btn]:visible, [data-testid=mobile-take-offline-btn]:visible")
    if not take.count():
        page.locator(
            "[data-testid=client-actions-desktop] [aria-haspopup]:visible, "
            "[data-testid=client-actions-mobile] [aria-haspopup]:visible"
        ).click()
    take.first.click()
    expect(page.get_by_test_id("offline-available-badge")).to_be_visible(timeout=15000)


def isolate_http_cache(page):
    """Clear and switch off the HTTP and renderer cache of this page (Chromium, CDP).

    Without it the renderer serves scripts of pages loaded online before the service worker
    is asked, and a gap in the precache stays hidden. Cache Storage and IndexedDB stay. The
    session is returned and must stay open: the setting holds until it is detached.
    """
    cdp = page.context.new_cdp_session(page)
    cdp.send("Network.enable")
    cdp.send("Network.clearBrowserCache")
    cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})
    return cdp


def go_offline(page) -> None:
    page.context.set_offline(True)
    page.evaluate("window.dispatchEvent(new Event('offline'))")


def expect_offline_shell(page, offline: bool = True) -> None:
    """Assert that the open document is (or is not) an offline shell from the service worker.

    ``set_offline`` does not cover the worker's own ``fetch()``: a page the worker fetched from the
    server would be compared online against online. Each offline step therefore checks the shell.
    """
    expect(page.locator("body[data-offline-shell]")).to_have_count(1 if offline else 0)


def go_cold_offline(page, base_url: str, path: str):
    """Go offline with a cold runtime cache and open ``path``; returns the CDP session.

    Limit of the harness: ``set_offline`` does not cover the service worker's own ``fetch()``;
    that the precache is complete is shown by the cache content tests, not here.
    """
    cdp = isolate_http_cache(page)
    go_offline(page)
    page.goto(f"{base_url}{path}", wait_until="domcontentloaded")
    expect_offline_shell(page)
    return cdp


def settle(page) -> None:
    """Wait until Alpine has started and, in an offline shell, the navigation is hydrated.

    ``offline-shell.js`` reveals the entries, the create entry and the marking in one pass, after it
    has read the encrypted facility snapshot; until then the shell shows its safe default (Zeitstrom
    and Personen only). The shown create entry marks the end of that pass (both roles of these tests
    may record a contact offline); the marking itself is left to the comparison.
    """
    page.wait_for_function("() => document.readyState === 'complete' && !!window.Alpine")
    if page.locator("body[data-offline-shell]").count():
        page.wait_for_function(
            "() => !!document.querySelector('[data-offline-create-wrapper]:not([hidden])')", timeout=15000
        )
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")


_CHROME_JS = r"""() => {
    const shown = (el) => !!el && el.checkVisibility({visibilityProperty: true});
    const box = (el) => {
        const r = el.getBoundingClientRect();
        return {x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height)};
    };
    const squash = (text) => (text || '').replace(/\s+/g, ' ').trim();
    // Visible label without counters and screen-reader-only additions.
    const label = (el) => {
        const copy = el.cloneNode(true);
        copy.querySelectorAll('[data-nav-badge-slot], .sr-only, svg, [hidden]').forEach(node => node.remove());
        return squash(copy.textContent);
    };
    const icon = (el) => {
        const svg = el.querySelector('svg');
        return svg ? squash(svg.innerHTML) : null;
    };
    const area = (el) => el.parentElement && el.parentElement.tagName === 'NAV' ? 'brand'
        : (el.closest('form') || el.getAttribute('href') === '/account/') ? 'account' : 'entry';
    // The visible marking: colour, background and weight as the browser renders them.
    const look = (el) => {
        const style = getComputedStyle(el);
        return {color: style.color, background: style.backgroundColor, weight: style.fontWeight};
    };
    const entry = (el) => ({
        area: area(el),
        tag: el.tagName.toLowerCase(),
        href: el.getAttribute('href'),
        label: label(el),
        name: squash(el.getAttribute('aria-label') || el.innerText),
        icon: icon(el),
        current: el.getAttribute('aria-current'),
        look: look(el),
        testid: el.getAttribute('data-testid'),
        box: box(el),
    });
    const controls = 'a[href], button, summary, input:not([type=hidden]), select';
    const nav = [...document.querySelectorAll('nav')].find(shown) || null;
    const search = document.getElementById('application-header-search');
    const searchControl = search && [...search.querySelectorAll(
        'input:not([type=hidden]), [data-testid=offline-header-search-placeholder]')].find(shown);
    const exit = document.getElementById('quick-exit-button');
    const bar = document.getElementById('quick-exit-bar');
    return {
        path: location.pathname + location.search,
        offline: document.body.hasAttribute('data-offline-shell'),
        lang: document.documentElement.lang,
        nav: nav && {
            label: nav.getAttribute('aria-label'),
            box: box(nav),
            entries: [...nav.querySelectorAll(controls)].filter(shown).map(entry),
        },
        header: {
            bar: bar && box(bar),
            exit: shown(exit)
                ? {name: squash(exit.getAttribute('aria-label') || exit.innerText), box: box(exit)} : null,
            search: shown(search) ? {box: box(search), control: searchControl ? {
                tag: searchControl.tagName.toLowerCase(),
                placeholder: searchControl.getAttribute('placeholder'),
                text: squash(searchControl.innerText),
                box: box(searchControl),
            } : null} : null,
        },
    };
}"""


def park_pointer(page) -> None:
    """Move the pointer to the middle of the right page edge, away from navigation and header.

    The entries change colour on hover; a pointer left over from an earlier click would otherwise
    colour one entry in one mode only.
    """
    viewport = page.viewport_size
    page.mouse.move(viewport["width"] - 2, viewport["height"] // 2)


def describe_chrome(page) -> dict:
    """Navigation, header and search slot of the current page as plain data (visible parts only)."""
    park_pointer(page)
    settle(page)
    return page.evaluate(_CHROME_JS)


def describe_create_menu(page) -> list[dict]:
    """Open "Neu erstellen" (sidebar disclosure or the mobile toggle) and describe its visible entries.

    The menu is closed again with Escape. Returns an empty list when the page shows no create entry.
    """
    desktop = page.get_by_test_id("sidebar-create-btn")
    mobile = page.get_by_test_id("mobile-nav-create")
    if desktop.is_visible():
        trigger, menu = desktop, page.get_by_test_id("sidebar-create-dropdown")
    elif mobile.is_visible():
        trigger, menu = mobile, page.get_by_test_id("mobile-create-dropdown")
    else:
        return []
    trigger.click()
    expect(menu).to_be_visible()
    entries = menu.locator("a[href]:visible").evaluate_all(
        """nodes => nodes.map(node => ({
            href: node.getAttribute('href'),
            label: (node.querySelector('strong')?.textContent || node.textContent).replace(/\\s+/g, ' ').trim(),
            icon: (node.querySelector('svg')?.innerHTML || '').replace(/\\s+/g, ' ').trim(),
        }))"""
    )
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    return entries


_ACTIVE_JS = r"""() => {
    const el = document.activeElement;
    if (!el || el === document.body) return null;
    const squash = (text) => (text || '').replace(/\s+/g, ' ').trim();
    const copy = el.cloneNode(true);
    copy.querySelectorAll('[data-nav-badge-slot], .sr-only, svg, [hidden]').forEach(node => node.remove());
    const main = document.getElementById('main-content');
    return {
        tag: el.tagName.toLowerCase(),
        href: el.getAttribute('href'),
        label: squash(el.getAttribute('aria-label') || copy.textContent || el.getAttribute('placeholder')),
        testid: el.getAttribute('data-testid'),
        region: main && main.contains(el) ? 'main'
            : el.closest('#offline-status') ? 'status'
            : el.closest('nav') ? (el.parentElement.tagName === 'NAV' ? 'brand'
                : (el.closest('form') || el.getAttribute('href') === '/account/') ? 'account' : 'nav')
            : 'header',
        visible: el.checkVisibility(),
    };
}"""

_FOCUS_START_JS = """() => {
    window.scrollTo(0, 0);
    const body = document.body;
    body.setAttribute('tabindex', '-1');
    body.focus();
    body.removeAttribute('tabindex');
}"""


def tab_sequence(page, *, limit: int = 300) -> list[dict]:
    """Press Tab from the start of the document until the focus leaves it; return every stop.

    The sequential focus starting point is moved to the start of ``<body>`` first, so a menu that
    was opened and closed before does not shift the start. Each stop names its region (header,
    brand, nav, account, status, main): page content and connection status are recorded but are not
    part of the frame that has to match.
    """
    settle(page)
    page.evaluate(_FOCUS_START_JS)
    stops: list[dict] = []
    for _ in range(limit):
        page.keyboard.press("Tab")
        active = page.evaluate(_ACTIVE_JS)
        if active is None or (stops and active == stops[0]):
            return stops
        stops.append(active)
    raise AssertionError(f"the focus did not leave the page within {limit} tab stops")


_MORE_JS = r"""() => [...document.querySelectorAll('#mobile-more-items a[href], #mobile-more-items button')]
    .filter(el => el.checkVisibility()).map(el => {
        // Live counters belong to the online page, outside the label parity.
        const copy = el.cloneNode(true);
        copy.querySelectorAll('[data-nav-badge-slot]').forEach(node => node.remove());
        return {
            href: el.getAttribute('href'),
            label: (copy.textContent || '').replace(/\s+/g, ' ').trim(),
            account: !!el.closest('form') || el.getAttribute('href') === '/account/',
        };
    })"""


def describe_more_menu(page) -> list[dict]:
    """Open the mobile "Mehr" menu, describe its visible entries and close it again."""
    trigger = page.get_by_test_id("mobile-nav-more")
    trigger.click()
    expect(page.get_by_test_id("mobile-more-items")).to_be_visible()
    entries = page.evaluate(_MORE_JS)
    page.keyboard.press("Escape")
    expect(page.get_by_test_id("mobile-more-items")).to_be_hidden()
    return entries


def frame_stops(stops: list[dict]) -> list[dict]:
    """The tab stops of header, brand, navigation and account (without page content and connection status)."""
    return [stop for stop in stops if stop["region"] not in {"main", "status"}]


_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")


def record_evidence(page, name: str, values) -> None:
    """Print the compared values; keep screenshot and JSON only when ``E2E_EVIDENCE_DIR`` is set."""
    print("OFFLINE-PARITY " + name + " " + json.dumps(values, sort_keys=True, ensure_ascii=False))
    directory = os.environ.get("E2E_EVIDENCE_DIR")
    if not directory:
        return
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    stem = _SAFE_NAME.sub("_", name)
    page.screenshot(path=str(target / f"{stem}.png"), full_page=True)
    (target / f"{stem}.json").write_text(json.dumps(values, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


_PERSON_SCRIPT = """
import json
from datetime import timedelta
from uuid import uuid4

from django.utils import timezone

from core.models import Case, Client, DocumentType, DocumentTypeField, Event, FieldTemplate, User, WorkItem

spec = json.loads(SPEC)
staff = User.objects.get(username='miriam')
facility = staff.facility
suffix = uuid4().hex[:8]
profile = DocumentType.objects.create(
    facility=facility, name=f'E2E-Parity-Profile-{suffix}',
    entity_type=DocumentType.EntityType.CLIENT, sensitivity=DocumentType.Sensitivity.NORMAL)
values = {}
templates = []
for order, (name, value) in enumerate((('Treffpunkt', 'Bahnhof Nord'), ('Sprache', 'Polnisch'))):
    template = FieldTemplate.objects.create(
        facility=facility, name=f'E2E {name} {suffix}', slug=f'e2e-parity-{order}-{suffix}',
        field_type=FieldTemplate.FieldType.TEXT, is_encrypted=False, sensitivity='')
    DocumentTypeField.objects.create(document_type=profile, field_template=template, sort_order=order)
    values[template.slug] = value
    templates.append(template)
person = Client.objects.create(
    facility=facility, contact_stage=spec['stage'], age_cluster=spec['age'],
    pseudonym=spec['pseudonym'] or f'E2E-Parity-{suffix}', created_by=staff, document_type=profile, data_json=values)
case = Case.objects.create(facility=facility, client=person, title=f'Wohnungssuche {suffix}', created_by=staff)
task = WorkItem.objects.create(
    facility=facility, client=person, created_by=staff, title=f'Rueckruf {suffix}', item_type='task', status='open')
if spec['distinct_kinds']:
    kinds = [
        DocumentType.objects.create(
            facility=facility, name=f'E2E-Parity-Kind-{order}-{suffix}', slug=f'e2e-parity-kind-{order}-{suffix}',
            entity_type=DocumentType.EntityType.EVENT, sensitivity=DocumentType.Sensitivity.NORMAL)
        for order in range(len(spec['contact_hours']))
    ]
else:
    kinds = [DocumentType.objects.get(facility=facility, slug='kontakt')] * len(spec['contact_hours'])
now = timezone.now()
contacts = [
    Event.objects.create(facility=facility, client=person, document_type=kind, created_by=staff,
                         occurred_at=now - timedelta(hours=hours), data_json={'dauer': 10 + hours})
    for hours, kind in zip(spec['contact_hours'], kinds)
]
print('person=' + json.dumps({
    'pk': str(person.pk), 'pseudonym': person.pseudonym, 'case': case.title, 'task': task.title,
    'contacts': [str(contact.pk) for contact in contacts], 'profile': str(profile.pk),
    'kinds': [kind.name for kind in kinds],
    'own_kinds': [str(kind.pk) for kind in kinds] if spec['distinct_kinds'] else [],
    'templates': [str(template.pk) for template in templates],
    'fields': [template.name for template in templates], 'values': [values[t.slug] for t in templates],
}))
"""


def create_person(
    e2e_env,
    *,
    pseudonym: str = "",
    stage: str = "qualified",
    age: str = "18_26",
    contact_hours: tuple[int, ...] = (3, 27),
    distinct_kinds: bool = False,
) -> dict:
    """A person in the Hauptstelle with two profile fields, an open case, an open task and contacts.

    ``contact_hours`` places one contact that many hours before now each; the newest comes first in
    the chronicle and decides the last contact of the person list. With ``distinct_kinds`` every
    contact gets its own document type, so the chronicle rows can be told apart by their type;
    ``kinds`` lists the type names in the order of ``contact_hours``.
    """
    spec = json.dumps(
        {
            "pseudonym": pseudonym,
            "stage": stage,
            "age": age,
            "contact_hours": list(contact_hours),
            "distinct_kinds": distinct_kinds,
        }
    )
    script = f"SPEC = {spec!r}\n" + _PERSON_SCRIPT
    line = next(line for line in django_shell(e2e_env, script) if line.startswith("person="))
    return json.loads(line.removeprefix("person="))


def delete_person(e2e_env, person: dict) -> None:
    django_shell(
        e2e_env,
        "from core.models import Case, Client, DocumentType, DocumentTypeField, Event, FieldTemplate, WorkItem; "
        f"pk = {person['pk']!r}; "
        "Event.objects.filter(client_id=pk).delete(); WorkItem.objects.filter(client_id=pk).delete(); "
        "Case.objects.filter(client_id=pk).delete(); Client.objects.filter(pk=pk).delete(); "
        f"DocumentTypeField.objects.filter(document_type_id={person['profile']!r}).delete(); "
        f"DocumentType.objects.filter(pk={person['profile']!r}).delete(); "
        f"FieldTemplate.objects.filter(pk__in={person['templates']!r}).delete(); "
        f"DocumentType.objects.filter(pk__in={person['own_kinds']!r}).delete(); print('deleted')",
    )


_DOSSIER_JS = r"""() => {
    const main = document.getElementById('main-content');
    const offline = document.body.hasAttribute('data-offline-shell');
    const shown = (el) => !!el && el.checkVisibility();
    const squash = (text) => (text || '').replace(/\s+/g, ' ').trim();
    const all = (scope, selector) => scope ? [...scope.querySelectorAll(selector)].filter(shown) : [];
    const one = (scope, selector) => all(scope, selector)[0] || null;
    const box = (el) => {
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return {x: Math.round(r.left), y: Math.round(r.top + window.scrollY),
            w: Math.round(r.width), h: Math.round(r.height)};
    };
    const name = (el) => squash(el.getAttribute('aria-label') || el.innerText);
    const header = offline
        ? one(main, '[data-testid=offline-client-header]') : one(main, '[x-data=offlineClientBadge]');
    // The page heading may sit in the mobile header (online, below 768 px), so it is looked up page-wide.
    const title = one(document, offline ? '[data-testid=offline-pseudonym]' : 'h1');
    const status = '[data-testid=offline-available-badge], [data-testid=offline-last-synced]';
    const badges = all(header, 'h1 ~ div > span').filter(el => !el.matches(status));
    const fieldsCard = one(main, offline
        ? '[data-testid=offline-client-fields]' : '[data-testid=dynamic-data-section]');
    const bars = ['desktop', 'mobile'].map(variant => `[data-testid=client-actions-${variant}]`);
    const actions = offline ? all(header, 'button')
        : all(main, bars.map(bar => `${bar} > a, ${bar} > button, ${bar} [aria-haspopup]`).join(', '));
    const eventLink = /^\/events\/[0-9a-f-]{36}\/$/;
    const chronicleRows = offline ? all(main, '[data-testid=offline-event]')
        : all(main, 'a[href^="/events/"]').filter(a => eventLink.test(a.getAttribute('href')));
    const back = one(document, '[data-testid=back-link]');
    return {
        offline,
        title: title && squash(title.textContent),
        badges: badges.map(el => squash(el.textContent)),
        sections: all(main, 'h2').map(h => squash(h.textContent)),
        fields: all(fieldsCard, 'dt').map(dt => [squash(dt.textContent), squash(dt.nextElementSibling?.textContent)]),
        chronicle: chronicleRows.map(row => ({
            time: squash(one(row, '.font-mono')?.textContent),
            type: squash(one(row, offline ? '.badge' : '.rounded-full')?.textContent),
        })),
        actions: actions.map(name),
        text: squash(main.innerText),
        back: back && {href: back.getAttribute('href'), inHeader: !main.contains(back)},
        boxes: {
            title: box(title),
            actions: actions.length ? box(actions[0].parentElement) : null,
            chronicle: box(chronicleRows[0] || null),
            fields: box(fieldsCard),
        },
    };
}"""


def describe_dossier(page) -> dict:
    """Header, profile fields, chronicle, actions and section order of the dossier on screen.

    Online and offline markup differ; both are reduced to the same shape. Mode-specific status
    (online "Lokal verfügbar", offline "Lokaler Datenstand") is left out.
    """
    settle(page)
    return page.evaluate(_DOSSIER_JS)
