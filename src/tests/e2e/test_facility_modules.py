"""Combined browser coverage for the anonymous workflow and retained records (#2797)."""

import json

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell, do_real_login, set_facility_module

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
from core.models import Case, DocumentType, Facility
from django.core.serializers.json import DjangoJSONEncoder
f = Facility.objects.get(name="Hauptstelle")
case = Case.objects.filter(facility=f, is_deleted=False, client__is_deleted=False).select_related("client").first()
types = list(
    DocumentType.objects.filter(facility=f, is_active=True).values_list("pk", "min_contact_stage", "system_type")
)
print(json.dumps([str(case.pk), str(case.client_id), case.client.pseudonym, types], cls=DjangoJSONEncoder))
""",
        )[-1]
    )
    case_id, person_id, name, types = fixture
    person_url = f"{base_url}/clients/{person_id}/"
    case_url = f"{base_url}/cases/{case_id}/"
    rights_url = f"{base_url}/datenschutz/betroffenenrechte/"
    with browser.new_context(viewport={"width": 390, "height": 844}) as context:
        staff = context.new_page()
        do_real_login(staff, base_url, "miriam")
        # Give the lead a separate authenticated session without replacing the staff cookies.
        with browser.new_context(viewport={"width": 390, "height": 844}) as lead_context:
            lead = lead_context.new_page()
            do_real_login(lead, base_url, "emma")
            try:
                assert staff.request.get(person_url).ok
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

                for url in (person_url, case_url, f"{base_url}/workitems/", f"{base_url}/attachments/"):
                    assert staff.request.get(url).status == 404
                assert staff.request.get(rights_url).status == 403

                staff.goto(f"{base_url}/events/new/")
                expect(staff.locator('input[name="client"]')).to_have_count(0)
                features = staff.request.get(f"{base_url}/api/v1/offline/bundle/facility/").json()["features"]
                assert not {"clients", "cases", "episodes", "goals", "workitems", "file_vault", "handover"} & set(
                    features
                )

                lead.goto(rights_url)
                lead.get_by_label("Pseudonym", exact=True).fill(name)
                lead.get_by_role("button", name="Suchen", exact=True).click()
                lead.get_by_role("link", name=name, exact=True).click()
                expect(lead.get_by_role("heading", level=1)).to_contain_text(name)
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
