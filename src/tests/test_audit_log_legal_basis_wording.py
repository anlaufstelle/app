"""Guard: the legal basis of the audit log reads the same everywhere (Refs #3255).

The record of processing activities (template, section 3.3) and the system
area view (``vvt.py``) must name the same legal basis for the audit log. The
reference to § 80 SGB X does not belong to the audit log. The information
notice for employees (template, section 2) states the legal bases of the
employee data, including those of the audit log.
"""

import re
from pathlib import Path

from django.utils import translation

from core.services.compliance.vvt import PROCESSING_ACTIVITIES

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = REPO_ROOT / "src" / "core" / "dsgvo_templates"

AUDIT_LOG_LEGAL_BASIS = (
    "Art. 6 Abs. 1 lit. c DSGVO i. V. m. Art. 32 und Art. 5 Abs. 2 DSGVO sowie Art. 6 Abs. 1 lit. f DSGVO"
)

EMPLOYEE_LEGAL_BASES = (
    "Rechtsgrundlagen sind Art. 6 Abs. 1 lit. b DSGVO in Verbindung mit § 26 BDSG für Zwecke des "
    "Beschäftigungsverhältnisses sowie Art. 6 Abs. 1 lit. c DSGVO in Verbindung mit Art. 32 und "
    "Art. 5 Abs. 2 DSGVO für gesetzliche Nachweis- und Sicherheitsmaßnahmen und "
    "Art. 6 Abs. 1 lit. f DSGVO für das Audit-Log."
)
EMPLOYEE_FURTHER_BASIS = (
    "Soweit eine andere Rechtsgrundlage erforderlich ist, ergänzt die Einrichtung sie vor Ausgabe dieser Information."
)


def _template_section_3_3() -> list[str]:
    text = (TEMPLATES / "verarbeitungsverzeichnis.md").read_text(encoding="utf-8")
    match = re.search(r"^### 3\.3 Rechtsgrundlage\n(.*?)(?=^### )", text, re.MULTILINE | re.DOTALL)
    assert match, "section 3.3 of the audit log not found"
    return [line[2:].strip() for line in match.group(1).splitlines() if line.startswith("- ")]


def _employee_notice_section_2() -> str:
    text = (TEMPLATES / "mitarbeiter_informationspflichten.md").read_text(encoding="utf-8")
    match = re.search(r"^## 2\. Zwecke und Rechtsgrundlagen\n(.*?)(?=^## )", text, re.MULTILINE | re.DOTALL)
    assert match, "section 2 of the employee notice not found"
    return " ".join(match.group(1).split())


def _view_legal_basis(language: str) -> str:
    activity = next(a for a in PROCESSING_ACTIVITIES if a["id"] == "auditlog")
    with translation.override(language):
        return str(activity["legal_basis"])


def test_template_names_the_approved_legal_basis_once():
    assert _template_section_3_3() == [AUDIT_LOG_LEGAL_BASIS]


def test_view_names_the_approved_legal_basis():
    assert _view_legal_basis("de") == AUDIT_LOG_LEGAL_BASIS


def test_template_and_view_agree():
    assert _view_legal_basis("de") == _template_section_3_3()[0]


def test_audit_log_does_not_cite_sgb_x_in_either_language():
    assert "SGB X" not in " ".join(_template_section_3_3())
    assert "SGB X" not in _view_legal_basis("de")
    assert "SGB X" not in _view_legal_basis("en")


def test_employee_notice_states_the_approved_legal_bases():
    assert f"{EMPLOYEE_LEGAL_BASES} {EMPLOYEE_FURTHER_BASIS}" in _employee_notice_section_2()
