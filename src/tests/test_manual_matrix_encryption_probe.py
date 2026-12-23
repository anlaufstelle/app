"""Guard for the encryption probe in matrix D (Refs #3342).

DEV-DSGVO-Art32-02 once named a column that does not exist. The SQL statement
and the shell line are taken from the committed matrix and executed as written.
"""

from __future__ import annotations

import re

import pytest
from django.db import connection
from django.utils import timezone

from core.models import DocumentType, DocumentTypeField, Event, FieldTemplate
from core.services.file_vault.encryption import encrypt_dynamic_fields
from tests._matrix_text import MATRIX_D, case_section, matrix_case

# Reads files under docs/ — not available inside the mutation sandbox.
pytestmark = [pytest.mark.architecture, pytest.mark.django_db]

CASE = "#### DEV-DSGVO-Art32-02 "
SECRET = "Vertraulich-XYZ"


def _documented(prefix):
    steps = case_section(matrix_case(MATRIX_D, CASE), "Schritte")
    (command,) = [code for code in re.findall(r"`([^`]+)`", steps) if code.startswith(prefix)]
    return command


def test_the_documented_probe_shows_the_token_and_the_plain_value(facility, admin_user, capsys):
    kind = DocumentType.objects.create(facility=facility, name="Probe")
    for order, (name, is_encrypted) in enumerate([("Protected", True), ("Open", False)]):
        template = FieldTemplate.objects.create(facility=facility, name=name, is_encrypted=is_encrypted)
        DocumentTypeField.objects.create(document_type=kind, field_template=template, sort_order=order)
    protected, open_field = FieldTemplate.objects.filter(facility=facility).order_by("-is_encrypted")
    event = Event.objects.create(
        facility=facility,
        document_type=kind,
        occurred_at=timezone.now(),
        created_by=admin_user,
        data_json=encrypt_dynamic_fields({protected.slug: SECRET, open_field.slug: "open"}, {protected.slug}),
    )

    with connection.cursor() as cursor:
        cursor.execute(_documented("SELECT ").replace("<uuid>", str(event.pk)))
        rows = cursor.fetchall()

    assert [key for key, _token in rows] == [protected.slug]
    assert rows[0][1].startswith("gAAAAA")
    assert SECRET not in rows[0][1]

    line = _documented("from core.models").replace("<uuid>", str(event.pk)).replace("<key aus Schritt 3>", rows[0][0])
    exec(line, {})  # noqa: S102 - the line comes from the committed matrix
    assert capsys.readouterr().out.strip() == SECRET
