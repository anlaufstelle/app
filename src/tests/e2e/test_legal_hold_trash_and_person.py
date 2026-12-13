"""Legal hold status in the person record and both trash bins (Refs #3169).

The hold sits on a linked case, so the person and the trashed records show
an inherited hold. Desktop (1280 px) and mobile (390 px) widths both show the
text status and keep the refused actions away; an unheld entry beside it keeps
its actions.
"""

import uuid

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell

pytestmark = pytest.mark.e2e

STATUS = "Aufbewahrungssperre (Legal Hold) · Schreibgeschützt"
REASON = "E2E-Grund-3169"
WIDTHS = ({"width": 1280, "height": 850}, {"width": 390, "height": 844})


def _create(e2e_env, marker):
    script = (
        "from django.utils import timezone; "
        "from core.models import Case, Client, LegalHold, User; "
        "u = User.objects.get(username='miriam'); f = u.facility; now = timezone.now()\n"
        "def person(name, **kw): return Client.objects.create(facility=f, contact_stage='identified', "
        "pseudonym=name, created_by=u, **kw)\n"
        f"held = person('LH-Akte-{marker}'); "
        f"held_case = Case.objects.create(facility=f, client=held, title='LH-Fall-{marker}', created_by=u); "
        f"trashed = person('LH-Korb-{marker}', is_deleted=True, deleted_at=now); "
        f"trashed_case = Case.objects.create(facility=f, client=trashed, title='LH-Korbfall-{marker}', created_by=u, "
        "is_deleted=True, deleted_at=now); "
        f"free = person('LH-Frei-{marker}', is_deleted=True, deleted_at=now); "
        f"free_case = Case.objects.create(facility=f, client=free, title='LH-Freifall-{marker}', created_by=u, "
        "is_deleted=True, deleted_at=now); "
        "holds = [LegalHold.objects.create(facility=f, target_type='Case', target_id=case.pk, created_by=u, "
        f"reason='{REASON}') for case in (held_case, trashed_case)]; "
        "print('held=' + str(held.pk)); print('trashed=' + str(trashed.pk)); print('free=' + str(free.pk)); "
        "print('trashed_case=' + str(trashed_case.pk)); print('free_case=' + str(free_case.pk)); "
        "print('holds=' + ','.join(str(h.pk) for h in holds))"
    )
    return dict(line.partition("=")[::2] for line in django_shell(e2e_env, script) if "=" in line)


def _dismiss(e2e_env, ids):
    django_shell(
        e2e_env,
        "from django.utils import timezone; from core.models import LegalHold; "
        f"LegalHold.objects.filter(pk__in={ids['holds'].split(',')!r}).update(dismissed_at=timezone.now())",
    )


def _row(page, text):
    return page.locator("tr").filter(has_text=text)


def test_person_record_and_trash_show_the_hold_and_hide_refused_actions(
    staff_page, authenticated_page, base_url, e2e_env
):
    marker = uuid.uuid4().hex[:8]
    ids = _create(e2e_env, marker)
    admin = authenticated_page
    try:
        for size in WIDTHS:
            # Person record: inherited hold from the case, edits gone, new contact stays.
            staff_page.set_viewport_size(size)
            staff_page.goto(f"{base_url}/clients/{ids['held']}/", wait_until="domcontentloaded")
            status = staff_page.get_by_role("status").and_(staff_page.get_by_test_id("legal-hold-status"))
            expect(status).to_be_visible()
            expect(status).to_contain_text("Aufbewahrungssperre (Legal Hold)")
            expect(status).to_contain_text("Schreibgeschützt")
            case_link = staff_page.get_by_role("link", name=f"LH-Fall-{marker}")
            case_status = case_link.get_by_test_id("legal-hold-status")
            expect(case_status).to_be_visible()
            expect(case_status).to_have_text(STATUS)
            expect(staff_page.get_by_test_id("client-action-edit")).to_have_count(0)
            expect(staff_page.get_by_test_id("client-action-contact").filter(visible=True)).to_have_count(1)
            expect(staff_page.get_by_text(REASON)).to_have_count(0)

            # Person trash: the held row shows the status instead of its actions.
            admin.set_viewport_size(size)
            admin.goto(f"{base_url}/clients/trash/?q=LH-", wait_until="domcontentloaded")
            held_row = _row(admin, f"LH-Korb-{marker}")
            expect(held_row.get_by_test_id("legal-hold-status")).to_have_text(STATUS)
            expect(held_row.get_by_role("button", name="Wiederherstellen")).to_have_count(0)
            expect(held_row.get_by_test_id("client-anonymize-now-btn")).to_have_count(0)
            free_row = _row(admin, f"LH-Frei-{marker}")
            expect(free_row.get_by_test_id("legal-hold-status")).to_have_count(0)
            expect(free_row.get_by_role("button", name="Wiederherstellen")).to_be_visible()
            expect(free_row.get_by_test_id("client-anonymize-now-btn")).to_be_visible()

            # Case trash: same rule for the held case.
            admin.goto(f"{base_url}/cases/trash/?q=LH-", wait_until="domcontentloaded")
            held_case = _row(admin, f"LH-Korbfall-{marker}")
            expect(held_case.get_by_test_id("legal-hold-status")).to_have_text(STATUS)
            expect(held_case.get_by_test_id("case-restore-btn")).to_have_count(0)
            expect(held_case.get_by_test_id("case-anonymize-now-btn")).to_have_count(0)
            free_case = _row(admin, f"LH-Freifall-{marker}")
            expect(free_case.get_by_test_id("case-restore-btn")).to_be_visible()
            expect(admin.get_by_text(REASON)).to_have_count(0)
    finally:
        _dismiss(e2e_env, ids)

    admin.goto(f"{base_url}/clients/trash/?q=LH-Korb-{marker}", wait_until="domcontentloaded")
    expect(_row(admin, f"LH-Korb-{marker}").get_by_role("button", name="Wiederherstellen")).to_be_visible()
    expect(admin.get_by_test_id("legal-hold-status")).to_have_count(0)
