"""Guard for the RLS probes in matrix D (Refs #2476, #3342).

The web probes of DEV-SEC-RLS-07 pass even with RLS switched off on
``core_deletionrequest``: the list and review views filter by facility on
their own. Only the SQL probe fails on a returned RLS gap, so it must be
mandatory, must pin role and table flags, and an unrunnable probe must count
as "not checked". The SQL statements are extracted from the committed matrix
and executed as written under a role without BYPASSRLS.

DEV-SEC-RLS-05 and DEV-SEC-RLS-08 name the role as well: as ``postgres`` their
queries bypass RLS and prove nothing.
"""

from __future__ import annotations

import re

import pytest

from tests._matrix_text import MATRIX_D, case_section, matrix_case
from tests.test_rls_functional import (  # noqa: F401
    as_rls_role,
    rls_test_role,
)

# Reads files under docs/ — not available inside the mutation sandbox.
pytestmark = pytest.mark.architecture

RLS_DELETION_CASE = "#### DEV-SEC-RLS-07 "
RLS_CLIENT_CASE = "#### DEV-SEC-RLS-05 "
RLS_RECTIFICATION_CASE = "#### DEV-SEC-RLS-08 "
SWITCH_ROLE = "SET ROLE anlaufstelle; SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user;"


class TestRlsDeletionProbeIsMandatory:
    def test_sql_probe_is_not_optional(self):
        block = matrix_case(MATRIX_D, RLS_DELETION_CASE)
        assert "optional" not in block.lower(), (
            "DEV-SEC-RLS-07: the RLS probe is the only step that fails when RLS on "
            "core_deletionrequest is gone; the web probes pass on the view filters alone."
        )

    def test_unrunnable_probe_is_not_passed(self):
        block = matrix_case(MATRIX_D, RLS_DELETION_CASE)
        assert "nicht geprüft" in case_section(block, "Erwartetes Ergebnis")

    @pytest.mark.parametrize(
        "needle",
        ["rolsuper", "rolbypassrls", "relforcerowsecurity", "app.is_super_admin"],
    )
    def test_probe_pins_role_flags_and_context(self, needle):
        steps = case_section(matrix_case(MATRIX_D, RLS_DELETION_CASE), "Schritte")
        assert needle in steps


def _rls_probe_statements() -> list[str]:
    steps = case_section(matrix_case(MATRIX_D, RLS_DELETION_CASE), "Schritte")
    return [stmt for stmt in re.findall(r"`([^`]+)`", steps) if stmt.lstrip().upper().startswith("SELECT ")]


@pytest.mark.django_db(transaction=True)
@pytest.mark.postgres
class TestRlsDeletionProbeRunsAsWritten:
    def test_documented_sql_separates_facilities(
        self,
        rls_test_role,  # noqa: F811
        facility,
        second_facility,
        admin_user,
    ):
        from core.models import Client
        from core.models.workitem import DeletionRequest

        person = Client.objects.create(
            facility=facility,
            pseudonym="Matrix-Probe",
            contact_stage=Client.ContactStage.IDENTIFIED,
            created_by=admin_user,
        )
        request_f1 = DeletionRequest.objects.create(
            facility=facility,
            target_type=DeletionRequest.TargetType.CLIENT,
            target_id=person.pk,
            requested_by=admin_user,
            reason="matrix probe",
        )
        placeholders = {
            "<F1-uuid>": str(facility.pk),
            "<F2-uuid>": str(second_facility.pk),
            "<F1-dr>": str(request_f1.pk),
        }
        statements = _rls_probe_statements()
        assert len(statements) >= 4, statements

        results = []
        with as_rls_role(rls_test_role, facility_id="") as cur:
            for statement in statements:
                for placeholder, value in placeholders.items():
                    statement = statement.replace(placeholder, value)
                assert "<" not in statement, statement
                cur.execute(statement.rstrip(";"))
                results.append((statement, cur.fetchone()))

        role_rows = [row for stmt, row in results if "pg_roles" in stmt]
        flag_rows = [row for stmt, row in results if "pg_class" in stmt]
        counts = [row[0] for stmt, row in results if stmt.startswith("SELECT count(*)")]
        assert role_rows == [(False, False)]
        assert flag_rows == [(True, True)]
        assert counts == [0, 1], results


def _run_documented_sql(case: str, role: str, placeholders: dict[str, str]) -> list[list[tuple]]:
    """Rows of every documented query after the role change, run under *role* in one session."""
    steps = case_section(matrix_case(MATRIX_D, case), "Schritte")
    commands = [code for code in re.findall(r"`([^`]+)`", steps) if re.match(r"(SET|SELECT) .*;", code)]
    statements = "".join([SWITCH_ROLE, *(code for code in commands if code != SWITCH_ROLE)])
    for placeholder, value in placeholders.items():
        statements = statements.replace(placeholder, value)
    assert "<" not in statements, statements
    results = []
    with as_rls_role(role, facility_id="") as cur:
        for statement in statements.replace("SET ROLE anlaufstelle;", f"SET ROLE {role};").split(";"):
            if statement.strip():
                cur.execute(statement)
                if cur.description:
                    results.append(cur.fetchall())
    return results


@pytest.mark.django_db(transaction=True)
@pytest.mark.postgres
class TestRlsProbesNameTheirRole:
    def test_the_client_probe_shows_one_facility(
        self,
        rls_test_role,  # noqa: F811
        facility,
        second_facility,
    ):
        from core.models import Client

        steps = case_section(matrix_case(MATRIX_D, RLS_CLIENT_CASE), "Schritte")
        assert SWITCH_ROLE in steps
        for number, owner in enumerate((facility, second_facility, second_facility)):
            Client.objects.create(
                facility=owner, pseudonym=f"Matrix-Probe-{number}", contact_stage=Client.ContactStage.IDENTIFIED
            )

        role, count, facilities = _run_documented_sql(
            RLS_CLIENT_CASE, rls_test_role, {"<facility-2-uuid>": str(second_facility.pk)}
        )
        assert role == [(False, False)]
        assert count == [(2,)]
        assert facilities == [(second_facility.pk,)]

    def test_the_rectification_probe_hides_the_other_facility(
        self,
        rls_test_role,  # noqa: F811
        facility,
        second_facility,
        admin_user,
    ):
        from core.models import Client, RectificationRequest

        steps = case_section(matrix_case(MATRIX_D, RLS_RECTIFICATION_CASE), "Schritte")
        assert "DEV-SEC-RLS-05, Schritt 1" in steps
        person = Client.objects.create(
            facility=facility, pseudonym="Matrix-Probe", contact_stage=Client.ContactStage.IDENTIFIED
        )
        RectificationRequest.objects.create(facility=facility, target_client=person, requested_by=admin_user)

        role, *counts = _run_documented_sql(
            RLS_RECTIFICATION_CASE,
            rls_test_role,
            {"<F1-Einrichtung-uuid>": str(facility.pk), "<F2-Einrichtung-uuid>": str(second_facility.pk)},
        )
        assert role == [(False, False)]
        assert counts == [[(0,)], [(0,)], [(1,)]]
