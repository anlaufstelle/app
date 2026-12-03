"""Changing the documentation type on the six create pages keeps shared input (Refs #3043).

Per page: type A carries a shared and an own field, type B only the shared one.
After typing into both fields and switching to B, the dialog names exactly the
field that would be dropped. "Typ beibehalten" restores type A with every
input; a second switch opens the dialog again, and "Typ wechseln" loads B with
the shared input kept.

Types, fields and the case for the episode page are seeded through the Django
shell with an ``E2E-Sw`` prefix and removed afterwards. Waits use ``expect``
polling and response waits, never ``networkidle``.
"""

import json
import uuid

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell

pytestmark = pytest.mark.e2e

KINDS = ["event", "client", "case", "episode", "workitem", "knowledge"]
TYPE_SELECT = "select[name='document_type'][hx-target]"


def _seed(e2e_env, kind: str) -> dict:
    sfx = uuid.uuid4().hex[:6]
    script = f"""
import json
from core.models import Case, Client, DocumentType, DocumentTypeField, Facility, FieldTemplate
from core.models.user import User
from core.services.knowledge_schema import assign_knowledge_core_fields
f = Facility.objects.get(name='Hauptstelle')
u = User.objects.get(username='emma')
kind, sfx = {kind!r}, {sfx!r}
def ft(role):
    name = f'E2E-Sw-{{role}}-{{sfx}}'
    return FieldTemplate.objects.create(facility=f, name=name, slug=name.lower(), field_type='text')
shared, own = ft('shared'), ft('own')
types = {{}}
for key, fields in (('a', [shared, own]), ('b', [shared])):
    t = DocumentType.objects.create(facility=f, name=f'E2E-Sw-Type{{key.upper()}}-{{sfx}}', entity_type=kind,
                                    sensitivity='normal')
    if kind == 'knowledge':
        assign_knowledge_core_fields(t)
    for position, field in enumerate(fields, start=10):
        DocumentTypeField.objects.create(document_type=t, field_template=field, sort_order=position)
    types[key] = str(t.pk)
case_pk = ''
if kind == 'episode':
    person = Client.objects.create(facility=f, contact_stage='identified', pseudonym=f'E2E-Sw-P-{{sfx}}', created_by=u)
    case_pk = str(Case.objects.create(facility=f, client=person, title=f'E2E-Sw-Case-{{sfx}}', status='open',
                                      created_by=u).pk)
print('JSON|' + json.dumps({{'sfx': sfx, 'case_pk': case_pk, 'shared': shared.slug, 'own': own.slug,
                             'shared_name': shared.name, 'own_name': own.name, **types}}))
"""
    lines = django_shell(e2e_env, script)
    return json.loads([line for line in lines if line.startswith("JSON|")][-1][5:])


def _cleanup(e2e_env, sfx: str) -> None:
    django_shell(
        e2e_env,
        f"""
from core.models import Case, Client, DocumentType, DocumentTypeField, FieldTemplate
Case.objects.filter(title='E2E-Sw-Case-{sfx}').delete()
try:
    Client.objects.filter(pseudonym='E2E-Sw-P-{sfx}').delete()
except Exception as error:  # a protected throwaway person stays, prefixed and unique
    print('KEPT|' + type(error).__name__)
fields = FieldTemplate.objects.filter(slug__in=['e2e-sw-shared-{sfx}', 'e2e-sw-own-{sfx}'])
DocumentTypeField.objects.filter(field_template__in=fields).delete()
DocumentType.objects.filter(name__endswith='-{sfx}', name__startswith='E2E-Sw-Type').delete()
fields.delete()
""",
    )


def _create_url(base_url: str, kind: str, seed: dict) -> str:
    return {
        "event": f"{base_url}/events/new/",
        "client": f"{base_url}/clients/new/",
        "case": f"{base_url}/cases/new/",
        "episode": f"{base_url}/cases/{seed['case_pk']}/episodes/new/",
        "workitem": f"{base_url}/workitems/new/",
        "knowledge": f"{base_url}/knowledge/neu/",
    }[kind]


def _choose_type(page, value: str) -> None:
    """Select a type and wait for its field request; the swap or the dialog follows."""
    with page.expect_response(
        lambda r: r.request.method == "GET" and f"document_type={value}" in r.url
    ) as response_info:
        page.locator(TYPE_SELECT).select_option(value)
    assert response_info.value.status == 200, response_info.value.status


@pytest.mark.parametrize("kind", KINDS)
def test_type_switch_names_lost_input_and_keeps_shared_input(kind, lead_page, base_url, e2e_env):
    seed = _seed(e2e_env, kind)
    page = lead_page
    try:
        page.goto(_create_url(base_url, kind, seed), wait_until="domcontentloaded")
        select = page.locator(TYPE_SELECT)
        shared = page.locator(f"[name='{seed['shared']}']")
        own = page.locator(f"[name='{seed['own']}']")
        dialog = page.locator("#document-type-switch")

        _choose_type(page, seed["a"])
        expect(own).to_be_visible(timeout=10000)
        shared.fill("Gemeinsame Eingabe")
        own.fill("Eingabe nur in A")

        # Cancel: the dialog names exactly the dropped field; type A and both inputs stay.
        _choose_type(page, seed["b"])
        expect(dialog).to_be_visible(timeout=10000)
        expect(dialog.locator("#document-type-switch-fields li")).to_have_text([seed["own_name"]])
        dialog.get_by_role("button", name="Typ beibehalten").click()
        expect(dialog).to_be_hidden()
        expect(select).to_have_value(seed["a"])
        expect(select).to_be_focused()
        expect(shared).to_have_value("Gemeinsame Eingabe")
        expect(own).to_have_value("Eingabe nur in A")

        # Second opening (dialog fix from #3125), then confirm: type B with the shared input.
        _choose_type(page, seed["b"])
        expect(dialog).to_be_visible(timeout=10000)
        expect(dialog.locator("#document-type-switch-fields li")).to_have_text([seed["own_name"]])
        dialog.get_by_role("button", name="Typ wechseln").click()
        expect(dialog).to_be_hidden()
        expect(own).to_have_count(0, timeout=10000)
        expect(select).to_have_value(seed["b"])
        expect(shared).to_have_value("Gemeinsame Eingabe")
    finally:
        _cleanup(e2e_env, seed["sfx"])


def _wait_until_held(page, held: list) -> None:
    """Let Playwright deliver the routed field request before releasing it."""
    for _ in range(100):
        if held:
            return
        page.wait_for_timeout(50)
    raise AssertionError("the type field request never reached the route")


def _assert_disabled_button_style(button):
    expect(button).to_be_disabled()
    expect(button).to_have_css("cursor", "not-allowed")
    expect(button).to_have_css("outline-style", "dashed")
    contrast = button.evaluate(
        """button => {
            const style = getComputedStyle(button);
            const canvas = document.createElement('canvas');
            const ctx = canvas.getContext('2d', {willReadFrequently: true});
            function luminance(color) {
                ctx.fillStyle = color;
                ctx.fillRect(0, 0, 1, 1);
                const [r, g, b] = Array.from(ctx.getImageData(0, 0, 1, 1).data, channel => {
                    const srgb = channel / 255;
                    return srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4;
                });
                return 0.2126 * r + 0.7152 * g + 0.0722 * b;
            }
            const text = luminance(style.color);
            const background = luminance(style.backgroundColor);
            return (Math.max(text, background) + 0.05) / (Math.min(text, background) + 0.05);
        }"""
    )
    assert contrast >= 4.5, f"Disabled button text contrast: {contrast:.2f}:1"


@pytest.mark.parametrize("kind", ["event", "client", "knowledge"])
@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_disabled_save_buttons_stay_readable(kind, color_scheme, browser, base_url, e2e_env, _lead_storage_state):
    """Refs #3152: real loading and missing-type states have a visible disabled style."""
    seed = _seed(e2e_env, kind)
    context = browser.new_context(
        storage_state=_lead_storage_state, locale="de-DE", color_scheme=color_scheme, service_workers="block"
    )
    page = context.new_page()
    selectors = {
        "event": "#event-submit-btn",
        "client": "[data-type-switch-save]",
        "knowledge": "[data-article-save]",
    }
    try:
        page.goto(_create_url(base_url, kind, seed), wait_until="domcontentloaded")
        buttons = page.locator(selectors[kind]).all()
        assert len(buttons) == (2 if kind == "knowledge" else 1)
        if kind == "knowledge":
            expect(page.locator("[data-article-type-hint]")).to_be_visible()
            for button in buttons:
                _assert_disabled_button_style(button)

        _choose_type(page, seed["a"])
        held = []
        page.route(lambda url: f"document_type={seed['b']}" in url, lambda route: held.append(route))
        page.locator(TYPE_SELECT).select_option(seed["b"])
        _wait_until_held(page, held)
        for button in buttons:
            _assert_disabled_button_style(button)
        held.pop().continue_()
        for button in buttons:
            expect(button).to_be_enabled()
            expect(button).to_have_css("cursor", "pointer")
            expect(button).not_to_have_css("outline-style", "dashed")
        if kind == "knowledge":
            for button in buttons:
                button.evaluate("button => button.setAttribute('aria-disabled', 'true')")
                _assert_disabled_button_style(button)
    finally:
        context.close()
        _cleanup(e2e_env, seed["sfx"])


@pytest.mark.parametrize("kind", ["client", "case", "episode", "workitem", "knowledge"])
def test_save_waits_for_the_type_fields_like_the_contact_form(kind, browser, base_url, e2e_env, _lead_storage_state):
    """Refs #3043: the save button is locked while the type fields load, also after a failed load.

    The service worker is blocked so that ``page.route`` sees the field request.
    """
    seed = _seed(e2e_env, kind)
    context = browser.new_context(storage_state=_lead_storage_state, locale="de-DE", service_workers="block")
    page = context.new_page()
    held: list = []
    try:
        page.goto(_create_url(base_url, kind, seed), wait_until="domcontentloaded")
        save = page.locator("[data-article-save]" if kind == "knowledge" else "[data-type-switch-save]").first
        loading = page.locator("[data-type-switch-loading]")
        error = page.locator("[data-type-switch-error]")
        if kind == "knowledge":
            # No configured default and several article types: nothing is preselected.
            hint = page.locator("[data-article-type-hint]")
            expect(page.locator(TYPE_SELECT)).to_have_value("")
            expect(hint).to_be_visible()
            expect(hint).to_have_text(
                "Bitte zuerst einen Dokumentationstyp wählen. Danach lässt sich der Artikel speichern."
            )
            expect(save).to_be_disabled()
            expect(save).to_have_attribute("aria-describedby", "knowledge-type-required")

        _choose_type(page, seed["a"])
        expect(save).to_be_enabled()
        if kind == "knowledge":
            expect(hint).to_be_hidden()

        def hold(route):
            held.append(route)

        page.route(lambda url: f"document_type={seed['b']}" in url, hold)
        page.locator(TYPE_SELECT).select_option(seed["b"])
        expect(loading).to_be_visible()
        expect(save).to_be_disabled()
        expect(save).to_have_attribute("aria-describedby", "type-switch-loading")
        _wait_until_held(page, held)
        held.pop().fulfill(status=500, body="boom")
        expect(error).to_be_visible()
        expect(loading).to_be_hidden()
        expect(save).to_be_enabled()
        expect(save).not_to_have_attribute("aria-describedby", "type-switch-loading")

        page.unroute_all()
        with page.expect_response(lambda r: f"document_type={seed['b']}" in r.url) as response_info:
            error.get_by_role("button", name="Erneut versuchen").click()
        assert response_info.value.status == 200
        expect(error).to_be_hidden()
        expect(loading).to_be_hidden()
        expect(save).to_be_enabled()
    finally:
        context.close()
        _cleanup(e2e_env, seed["sfx"])
