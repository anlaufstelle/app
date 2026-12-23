"""Guard: the legal basis of the audit log reads the same everywhere (Refs #3255).

The record of processing activities (template, section 3.3) and the system
area view (``vvt.py``) must name the same legal basis for the audit log. The
impact assessment (template, section 2.3) states it too, with the same
wording. The reference to § 80 SGB X does not belong to the audit log.

The information notice for employees states the legal bases of the employee
data, including those of the audit log, and names the legitimate interest
right after them (section 2). Section 6 points out the right to object to
processing based on it in a paragraph of its own.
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
EMPLOYEE_LEGITIMATE_INTEREST = (
    "Berechtigtes Interesse ist der Nachweis, wer wann auf besonders schutzbedürftige Daten zugegriffen oder "
    "sie geändert hat."
)
EMPLOYEE_FURTHER_BASIS = (
    "Soweit eine andere Rechtsgrundlage erforderlich ist, ergänzt die Einrichtung sie vor Ausgabe dieser Information."
)
EMPLOYEE_RIGHTS = (
    "Beschäftigte haben nach Maßgabe der gesetzlichen Voraussetzungen insbesondere Rechte auf Auskunft, "
    "Berichtigung, Löschung, Einschränkung der Verarbeitung, Datenübertragbarkeit und Widerspruch sowie ein "
    "Beschwerderecht bei der zuständigen Datenschutz-Aufsichtsbehörde."
)
EMPLOYEE_RIGHT_TO_OBJECT = (
    "**Widerspruchsrecht:** Soweit die Verarbeitung auf Art. 6 Abs. 1 lit. f DSGVO beruht, können Beschäftigte "
    "ihr aus Gründen, die sich aus ihrer besonderen Situation ergeben, jederzeit widersprechen (Art. 21 DSGVO)."
)
EMPLOYEE_RIGHTS_CONTACT = "Anlaufstelle für die Ausübung der Rechte: [Kontakt und Verfahren eintragen]"

DSFA_LEGAL_BASIS = f"- **Rechtsgrundlage des Audit-Logs:** {AUDIT_LOG_LEGAL_BASIS}"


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


def _employee_notice_section_6() -> list[str]:
    text = (TEMPLATES / "mitarbeiter_informationspflichten.md").read_text(encoding="utf-8")
    match = re.search(r"^## 6\. Rechte\n(.*?)(?=^## )", text, re.MULTILINE | re.DOTALL)
    assert match, "section 6 of the employee notice not found"
    return [" ".join(paragraph.split()) for paragraph in match.group(1).split("\n\n") if paragraph.strip()]


def _dsfa_section_2_3() -> str:
    text = (TEMPLATES / "dsfa.md").read_text(encoding="utf-8")
    match = re.search(r"^### 2\.3 Speicherbegrenzung\n(.*?)(?=^### )", text, re.MULTILINE | re.DOTALL)
    assert match, "section 2.3 of the impact assessment not found"
    return match.group(1)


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


def test_impact_assessment_states_the_approved_legal_basis_once():
    lines = _dsfa_section_2_3().splitlines()

    assert lines.count(DSFA_LEGAL_BASIS) == 1
    assert (TEMPLATES / "dsfa.md").read_text(encoding="utf-8").count(AUDIT_LOG_LEGAL_BASIS) == 1


def test_employee_notice_names_the_legitimate_interest_between_the_legal_bases():
    expected = f"{EMPLOYEE_LEGAL_BASES} {EMPLOYEE_LEGITIMATE_INTEREST} {EMPLOYEE_FURTHER_BASIS}"

    assert expected in _employee_notice_section_2()


def test_employee_notice_points_out_the_right_to_object_in_its_own_paragraph():
    assert _employee_notice_section_6() == [EMPLOYEE_RIGHTS, EMPLOYEE_RIGHT_TO_OBJECT, EMPLOYEE_RIGHTS_CONTACT]
