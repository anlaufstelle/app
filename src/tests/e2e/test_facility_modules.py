"""Combined browser coverage for the anonymous workflow and retained records (#2797)."""

import json
import uuid

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell, do_real_login, enter_sudo_mode, set_facility_module, tally_tile

pytestmark = pytest.mark.e2e
_MODULES = ("feature_clients", "feature_workitems", "feature_file_vault", "feature_handover")


def test_anonymous_facility_hides_work_surfaces_and_keeps_data_subject_rights(
    browser, authenticated_page, e2e_env, base_url
):
    fixture = json.loads(
        django_shell(
            e2e_env,
            """
import json
import uuid
from core.models import Case, DocumentType, Facility, WorkItem
from django.core.serializers.json import DjangoJSONEncoder
f = Facility.objects.get(name="Hauptstelle")
case = Case.objects.filter(facility=f, is_deleted=False, client__is_deleted=False).select_related("client").first()
types = list(
    DocumentType.objects.filter(facility=f, is_active=True).values_list("pk", "min_contact_stage", "system_type")
)
task = WorkItem.objects.filter(facility=f, assigned_to__username="miriam", is_deleted=False).order_by("pk").first()
print(json.dumps([str(case.pk), str(case.client_id), case.client.pseudonym, types, str(task.pk), task.title],
                 cls=DjangoJSONEncoder))
""",
        )[-1]
    )
    case_id, person_id, name, types, task_id, task_title = fixture
    person_url = f"{base_url}/clients/{person_id}/"
    case_url = f"{base_url}/cases/{case_id}/"
    task_url = f"{base_url}/workitems/{task_id}/"
    rights_url = f"{base_url}/privacy/data-subject-rights/"
    with browser.new_context(viewport={"width": 390, "height": 844}) as context:
        staff = context.new_page()
        do_real_login(staff, base_url, "miriam")
        # Give the lead a separate authenticated session without replacing the staff cookies.
        with browser.new_context(viewport={"width": 390, "height": 844}) as lead_context:
            lead = lead_context.new_page()
            do_real_login(lead, base_url, "emma")
            try:
                assert staff.request.get(person_url).ok
                assert staff.request.get(task_url).ok
                django_shell(
                    e2e_env,
                    """
from core.models import DocumentType, Facility
f = Facility.objects.get(name="Hauptstelle")
types = DocumentType.objects.filter(facility=f, is_active=True)
types.filter(system_type=DocumentType.SystemType.BAN).update(is_active=False)
types.exclude(system_type=DocumentType.SystemType.BAN).update(min_contact_stage=None)
""",
                )
                for field in _MODULES:
                    set_facility_module(authenticated_page, base_url, field, False)

                for url in (person_url, case_url, task_url, f"{base_url}/workitems/", f"{base_url}/attachments/"):
                    assert staff.request.get(url).status == 404
                assert staff.request.get(rights_url).status == 403

                staff.goto(f"{base_url}/events/new/")
                expect(staff.locator('input[name="client"]')).to_have_count(0)
                staff.locator("#id_document_type").select_option(label="Kontakt")
                staff.locator('#dynamic-fields [name="dauer"]').fill("8")
                with staff.expect_response(
                    lambda response: response.request.method == "POST" and response.url.endswith("/events/new/")
                ) as posted:
                    staff.locator("#event-submit-btn").click()
                assert posted.value.status == 302

                staff.goto(f"{base_url}/timeline/?time_filter=all", wait_until="domcontentloaded")
                contact = tally_tile(staff, "Kontakt")
                counter = contact.locator('[data-testid^="tally-count-"]')
                count_before = int(counter.inner_text())
                contact.locator('[data-testid^="tally-increment-"]').click()
                expect(counter).to_have_text(str(count_before + 1))
                staff.get_by_test_id("tally-undo").click()
                expect(counter).to_have_text(str(count_before))

                assert lead.goto(f"{base_url}/statistics/", wait_until="domcontentloaded").ok
                expect(lead.get_by_text("Gesamtkontakte", exact=True)).to_be_visible()
                expect(lead.get_by_text("Unterschiedliche Personen", exact=True)).to_have_count(0)

                features = staff.request.get(f"{base_url}/api/v1/offline/bundle/facility/").json()["features"]
                assert not {"clients", "cases", "episodes", "goals", "workitems", "file_vault", "handover"} & set(
                    features
                )

                enter_sudo_mode(lead, base_url)
                lead.goto(rights_url)
                lead.get_by_label("Pseudonym", exact=True).fill(name)
                lead.get_by_role("button", name="Suchen", exact=True).click()
                lead.get_by_role("link", name=name, exact=True).click()
                expect(lead.get_by_role("heading", level=1)).to_contain_text(name)
                with lead.expect_download() as downloaded:
                    lead.get_by_role("link", name="PDF-Auskunft (Art. 15)").click()
                with downloaded.value.path().open("rb") as pdf:
                    assert pdf.read(5) == b"%PDF-"
            finally:
                for field in _MODULES:
                    set_facility_module(authenticated_page, base_url, field, True)
                django_shell(
                    e2e_env,
                    f"""
from core.models import DocumentType
for pk, stage, _type in {types!r}:
    DocumentType.objects.filter(pk=pk).update(is_active=True, min_contact_stage=stage)
""",
                )

        assert staff.request.get(person_url).ok
        assert staff.request.get(case_url).ok
        assert staff.goto(task_url, wait_until="domcontentloaded").ok
        expect(staff.get_by_role("heading", name=task_title, exact=True)).to_be_visible()


def test_service_worker_installs_with_a_session_while_tasks_are_switched_off(browser, authenticated_page, base_url):
    """Refs #2789: a worker installed during a signed-in session precaches all shells.

    The task shells answer 404 to a signed-in request while the module is off.
    The probe registration forces a fresh install with the session cookie in the jar;
    it must reach "activated" with both task shells in the precache.
    """
    with browser.new_context(viewport={"width": 390, "height": 844}) as context:
        staff = context.new_page()
        do_real_login(staff, base_url, "miriam")
        try:
            set_facility_module(authenticated_page, base_url, "feature_workitems", False)
            # Precondition: the cookie-bearing request is the one that fails.
            assert staff.request.get(f"{base_url}/offline/workitems/").status == 404
            assert staff.request.get(f"{base_url}/offline/workitem-shell/").status == 404

            staff.goto(f"{base_url}/", wait_until="domcontentloaded")
            mobile_nav = staff.get_by_role("navigation", name="Mobile Navigation")
            expect(mobile_nav.locator(":scope > div > *")).to_have_count(4)
            expect(mobile_nav.get_by_test_id("mobile-nav-workitems")).to_have_count(0)
            result = staff.evaluate(
                """async (probe) => {
                    const registration = await navigator.serviceWorker.register('/sw.js?' + probe, { scope: '/' });
                    const worker = registration.installing || registration.waiting || registration.active;
                    const state = await new Promise((resolve) => {
                        const settle = () => {
                            if (['activated', 'redundant'].includes(worker.state)) resolve(worker.state);
                        };
                        worker.addEventListener('statechange', settle);
                        settle();
                        setTimeout(() => resolve('timeout:' + worker.state), 20000);
                    });
                    const name = (await caches.keys()).find((key) => /^anlaufstelle-v\\d+$/.test(key));
                    const cache = name ? await caches.open(name) : null;
                    const urls = cache ? (await cache.keys()).map((r) => new URL(r.url)) : [];
                    return { state, shells: urls.map((u) => u.pathname + u.search) };
                }""",
                f"e2e-tasks-off-{uuid.uuid4().hex[:8]}",
            )
            assert result["state"] == "activated", result["state"]
            for path in ("/offline/workitems/", "/offline/workitem-shell/"):
                assert path in result["shells"]
                assert f"{path}?shell_language=de" in result["shells"]
                assert f"{path}?shell_language=en" in result["shells"]
        finally:
            set_facility_module(authenticated_page, base_url, "feature_workitems", True)
