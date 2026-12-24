"""A field goes away while an online form is open (Refs #3386).

The form comes back with every input, names the field and takes the focus. It is
saved once the person agrees to go without the value. Covered for new records and
edits, for a draft that is restored on the device, and for a change of the
documentation type while the question is open.

Each test creates its own type with two text fields, ``shared`` and ``own``, and
takes them out of use at the end. The records stay in the shared database.
"""

import json
import re
import uuid

import pytest
from playwright.sync_api import expect

from . import test_quick_capture as quick_capture
from ._date_helpers import expect_date_value, fill_date
from ._helpers import django_shell
from .test_document_type_switch import TYPE_SELECT, _choose_type, _create_url

pytestmark = pytest.mark.e2e

ENTERED = "Synthetic entry 4711"
STORED = "Synthetic value 0815"
NOTICE = "[data-testid='removed-fields']"
STARTED_AT = "input[name='started_at']"
PERSON = "input[placeholder='Pseudonym eingeben...']"
SAVE = re.compile("^(Speichern|Änderungen speichern|Person anlegen|Fall anlegen|Episode erstellen)$")
MODELS = {"event": "Event", "client": "Client", "case": "Case", "episode": "Episode", "workitem": "WorkItem"}


@pytest.fixture
def seed(e2e_env):
    """Create the types and, on request, a record; returns the names the page shows."""
    suffix = uuid.uuid4().hex[:6]

    def create(kind, *, record=False):
        lines = django_shell(
            e2e_env,
            f"""
import json
from django.utils import timezone
from core.models import Case, Client, DocumentType, DocumentTypeField, Episode, Event, Facility, FieldTemplate, WorkItem
from core.models.user import User
facility = Facility.objects.get(name='Hauptstelle')
user = User.objects.get(username='emma')
kind = {kind!r}
def field(role):
    name = f'e2e-gone-{{role}}-{suffix}'
    return FieldTemplate.objects.create(facility=facility, name=name.title(), slug=name, field_type='text')
shared, own = field('shared'), field('own')
types = {{}}
for key, fields in (('a', [shared, own]), ('b', [shared])):
    types[key] = DocumentType.objects.create(facility=facility, name=f'E2E-Gone-{{key.upper()}}-{suffix}',
                                             entity_type=kind, sensitivity='normal')
    for position, template in enumerate(fields, start=10):
        DocumentTypeField.objects.create(document_type=types[key], field_template=template, sort_order=position)
result = {{'suffix': '{suffix}', 'shared': shared.slug, 'own': own.slug, 'own_name': own.name,
           'a': str(types['a'].pk), 'b': str(types['b'].pk), 'person': 'E2E-Gone-P-{suffix}'}}
if {record!r} or kind in ('case', 'episode'):
    person = Client.objects.create(facility=facility, contact_stage='identified', pseudonym='E2E-Gone-P-{suffix}',
                                   created_by=user)
    case = Case.objects.create(facility=facility, client=person, title='E2E-Gone-C-{suffix}', status='open',
                               created_by=user)
    result['case'] = str(case.pk)
if {record!r}:
    details = {{'document_type': types['a'], 'data_json': {{shared.slug: 'old', own.slug: {STORED!r}}}}}
    common = {{'facility': facility, 'created_by': user, **details}}
    if kind == 'event':
        record = Event.objects.create(client=person, occurred_at=timezone.now(), **common)
        path = f'/events/{{record.pk}}/edit/'
    elif kind == 'workitem':
        record = WorkItem.objects.create(title='E2E-Gone-W-{suffix}', **common)
        path = f'/workitems/{{record.pk}}/edit/'
    elif kind == 'episode':
        record = Episode.objects.create(case=case, title='E2E-Gone-E-{suffix}', started_at=timezone.localdate(),
                                        created_by=user, **details)
        path = f'/cases/{{case.pk}}/episodes/{{record.pk}}/edit/'
    else:
        record = person if kind == 'client' else case
        type(record).objects.filter(pk=record.pk).update(**details)
        path = f'/{{kind}}s/{{record.pk}}/edit/'
    result.update(pk=str(record.pk), path=path)
print('JSON|' + json.dumps(result))
""",
        )
        return json.loads([line for line in lines if line.startswith("JSON|")][-1][5:])

    yield create
    django_shell(
        e2e_env,
        f"""
from core.models import DocumentType, FieldTemplate
DocumentType.objects.filter(name__startswith='E2E-Gone-', name__endswith='-{suffix}').update(is_active=False)
FieldTemplate.objects.filter(slug__startswith='e2e-gone-', slug__endswith='-{suffix}').update(is_active=False)
""",
    )


def _set_active(e2e_env, slug, is_active):
    change = f"FieldTemplate.objects.filter(slug='{slug}').update(is_active={is_active})"
    django_shell(e2e_env, f"from core.models import FieldTemplate; {change}")


def _stored(e2e_env, kind, slug, value):
    """The details of every record whose shared field has the given value."""
    lines = django_shell(
        e2e_env,
        f"""
import json
from core.models import {MODELS[kind]} as Model
records = Model._base_manager.filter(data_json__contains={{'{slug}': '{value}'}})
print('JSON|' + json.dumps([record.data_json for record in records]))
""",
    )
    return json.loads([line for line in lines if line.startswith("JSON|")][-1][5:])


def _save(page, names):
    form = page.locator("form").filter(has=page.locator(f"[name='{names['shared']}']"))
    form.get_by_role("button", name=SAVE).click()


def _expect_question(page, seed, *texts):
    """The notice has the focus, is announced, and shows what the person entered."""
    notice = page.locator(NOTICE)
    expect(notice).to_be_visible(timeout=10000)
    expect(notice).to_be_focused()
    expect(notice.get_by_role("alert")).to_contain_text(seed["own_name"])
    for text in texts:
        expect(notice).to_contain_text(text)
    return notice.get_by_role("checkbox", name="Ohne diesen Wert speichern")


@pytest.mark.parametrize("kind", MODELS)
def test_new_record_is_saved_after_the_agreement(kind, lead_page, base_url, e2e_env, seed):
    page, names = lead_page, seed(kind)
    page.goto(_create_url(base_url, kind, {"case_pk": names.get("case")}), wait_until="domcontentloaded")
    _choose_type(page, names["a"])
    kept = f"Kept {names['suffix']}"
    page.locator(f"[name='{names['shared']}']").fill(kept)
    page.locator(f"[name='{names['own']}']").fill(ENTERED)
    for name in ("title", "pseudonym"):
        if page.locator(f"form [name='{name}']").count():
            page.locator(f"form [name='{name}']").fill(f"E2E-Gone-N-{names['suffix']}")
    if kind == "episode":
        # The start is required and has no default; without it the browser does not send the form.
        fill_date(page, STARTED_AT, "2026-01-15")
    if kind == "case":
        # A case needs a person; the form takes only one that was chosen from the list.
        page.locator(PERSON).fill(names["person"])
        page.get_by_role("option").filter(has_text=names["person"]).click()
        expect(page.locator("form input[name='client']")).not_to_have_value("")
    _set_active(e2e_env, names["own"], False)

    _save(page, names)

    _expect_question(page, names, ENTERED)
    expect(page.locator(f"input[name='{names['shared']}'], textarea[name='{names['shared']}']")).to_have_value(kept)
    if kind == "episode":
        expect_date_value(page, STARTED_AT, "2026-01-15")
    if kind == "case":
        expect(page.locator(PERSON)).to_have_value(names["person"])
    assert _stored(e2e_env, kind, names["shared"], kept) == []
    # Without the agreement the page asks again.
    page.locator(NOTICE).evaluate("notice => { notice.dataset.seen = '' }")
    _save(page, names)
    expect(page.locator(f"{NOTICE}[data-seen]")).to_have_count(0, timeout=10000)
    agreement = _expect_question(page, names, ENTERED)
    expect(agreement).not_to_be_checked()
    agreement.check()
    _save(page, names)

    expect(page.locator(NOTICE)).to_have_count(0, timeout=10000)
    assert _stored(e2e_env, kind, names["shared"], kept) == [{names["shared"]: kept}]


@pytest.mark.parametrize("kind", MODELS)
def test_edit_keeps_the_stored_value_after_the_agreement(kind, lead_page, base_url, e2e_env, seed):
    page, names = lead_page, seed(kind, record=True)
    page.goto(base_url + names["path"], wait_until="domcontentloaded")
    changed = f"Changed {names['suffix']}"
    page.locator(f"[name='{names['shared']}']").fill(changed)
    page.locator(f"[name='{names['own']}']").fill(ENTERED)
    _set_active(e2e_env, names["own"], False)

    _save(page, names)
    _expect_question(page, names, ENTERED).check()
    assert _stored(e2e_env, kind, names["shared"], changed) == []
    _save(page, names)

    expect(page.locator(NOTICE)).to_have_count(0, timeout=10000)
    assert _stored(e2e_env, kind, names["shared"], changed) == [{names["shared"]: changed, names["own"]: STORED}]


def test_emptied_field_is_asked_about(lead_page, base_url, e2e_env, seed):
    page, names = lead_page, seed("event", record=True)
    page.goto(base_url + names["path"], wait_until="domcontentloaded")
    page.locator(f"[name='{names['own']}']").fill("")
    _set_active(e2e_env, names["own"], False)

    _save(page, names)

    _expect_question(page, names, "Sie haben dieses Feld geleert. Der gespeicherte Wert bleibt erhalten.")
    expect(page.locator(NOTICE)).not_to_contain_text(STORED)


def test_field_that_returns_is_saved_without_the_agreement(lead_page, base_url, e2e_env, seed):
    page, names = lead_page, seed("event", record=True)
    page.goto(base_url + names["path"], wait_until="domcontentloaded")
    page.locator(f"[name='{names['own']}']").fill(ENTERED)
    _set_active(e2e_env, names["own"], False)
    _save(page, names)
    expect(_expect_question(page, names, ENTERED)).not_to_be_checked()
    _set_active(e2e_env, names["own"], True)

    _save(page, names)

    expect(page.locator(NOTICE)).to_have_count(0, timeout=10000)
    assert _stored(e2e_env, "event", names["own"], ENTERED) == [{names["shared"]: "old", names["own"]: ENTERED}]


def test_restored_draft_leads_to_the_question(lead_page, base_url, e2e_env, seed):
    page, names = lead_page, seed("event")
    drafts = quick_capture.TestAutoSave()
    drafts._bootstrap(page, base_url)
    _choose_type(page, names["a"])
    page.locator(f"[name='{names['shared']}']").fill("Kept in the draft")
    page.locator(f"[name='{names['own']}']").fill(ENTERED)
    # Autosave runs every five seconds; see ``test_autosave_restores_data_after_navigation``.
    page.wait_for_timeout(7000)
    assert page.evaluate(drafts._JS_GET)[names["own"]] == ENTERED
    _set_active(e2e_env, names["own"], False)

    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")

    hint = page.locator("#autosave-removed-fields")
    expect(hint).to_be_visible(timeout=10000)
    # The device knows neither the reason nor the current rights, so it names the key only.
    expect(hint).to_contain_text(names["own"])
    expect(page.locator("main")).not_to_contain_text(ENTERED)
    expect(page.locator(f"[name='{names['shared']}']")).to_have_value("Kept in the draft")
    _save(page, names)

    _expect_question(page, names, ENTERED)
    page.evaluate(drafts._JS_CLEAR)


def test_type_switch_names_the_open_question(lead_page, base_url, e2e_env, seed):
    page, names = lead_page, seed("event")
    page.goto(f"{base_url}/events/new/", wait_until="domcontentloaded")
    _choose_type(page, names["a"])
    page.locator(f"[name='{names['shared']}']").fill("Kept")
    page.locator(f"[name='{names['own']}']").fill(ENTERED)
    _set_active(e2e_env, names["own"], False)
    _save(page, names)
    _expect_question(page, names, ENTERED)
    dialog = page.locator("#document-type-switch")

    _choose_type(page, names["b"])
    expect(dialog).to_be_visible(timeout=10000)
    expect(dialog.locator("#document-type-switch-fields li")).to_have_text([names["own_name"]])
    dialog.get_by_role("button", name="Typ beibehalten").click()
    expect(page.locator(NOTICE)).to_contain_text(ENTERED)
    expect(page.locator(TYPE_SELECT)).to_have_value(names["a"])

    _choose_type(page, names["b"])
    expect(dialog).to_be_visible(timeout=10000)
    dialog.get_by_role("button", name="Typ wechseln").click()
    expect(page.locator(NOTICE)).to_have_count(0, timeout=10000)
    expect(page.locator(f"[name='{names['shared']}']")).to_have_value("Kept")
