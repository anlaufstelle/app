"""Pins for ``_rewrite_article_revisions`` (``core.services.dynamic_protection``).

Source: historical survivors of the 0.99.12 checkpoint (Refs #3100), review
``3100-config/abgleich.md``, priority A. A field of an article type becomes
encrypted through the field template service; the service rewrites the
stored article revisions.

* 11–13: a legal hold placed after the articles were selected (right after
  their row lock) keeps the held article byte-identical, and the next article
  is still rewritten. The existing test places the hold before the selection.
* 10, 24: once the deadline has passed, the loop stops at its next check. No
  further statement reads or writes article revisions, and the whole change is
  rolled back. The trailing checks of the rewrite would refuse the change as
  well, so the pins observe the work done after the deadline.
"""

import pytest
from django.db import connection
from django.test import override_settings
from django.utils import timezone

from core.forms.config import FieldTemplateForm
from core.models import DocumentType, DocumentTypeField, FieldTemplate, Settings
from core.retention.legal_holds import create_hold_for_target
from core.services import dynamic_protection
from core.services.config import save_field_template
from core.services.dynamic_protection import ConfigurationRewriteTimeoutError, interactive_configuration_rewrite
from core.services.file_vault import generate_key, is_encrypted_value, safe_decrypt
from core.services.knowledge import save_article
from core.services.knowledge_schema import assign_knowledge_core_fields
from tests._row_lock_helpers import mitschnitt

pytestmark = pytest.mark.django_db

ARTICLE_CORE = {"artikel-titel": "Titel", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Text"}
REVISION_TABLE = '"core_knowledgearticlerevision"'


@pytest.fixture(autouse=True)
def _key():
    with override_settings(ENCRYPTION_KEYS=generate_key()):
        yield


@pytest.fixture
def config_request(rf, facility, admin_user):
    request = rf.post("/config/")
    request.user = admin_user
    request.current_facility = facility
    return request


@pytest.fixture
def extra_field(facility):
    article_type = DocumentType.objects.create(facility=facility, name="Anleitung", entity_type="knowledge")
    assign_knowledge_core_fields(article_type)
    field = FieldTemplate.objects.create(facility=facility, name="Zusatzhinweis", field_type="text")
    DocumentTypeField.objects.create(document_type=article_type, field_template=field)
    return article_type, field


def _encrypt_form(field, facility):
    data = {
        "name": field.name,
        "field_type": field.field_type,
        "sensitivity": "normal",
        "is_active": "on",
        "is_encrypted": "on",
    }
    form = FieldTemplateForm(data, instance=field, facility=facility)
    assert form.is_valid(), form.errors
    return form


def _revision_values(article):
    return list(article.revisions.order_by("pk").values_list("data_json", flat=True))


def test_hold_placed_after_the_selection_keeps_the_article_and_the_loop_goes_on(
    facility, admin_user, extra_field, config_request
):
    """11 and 12 miss the new hold, 13 stops at the held article."""
    article_type, field = extra_field
    Settings.objects.update_or_create(facility=facility, defaults={"legal_hold_article_enabled": True})
    values = {**ARTICLE_CORE, field.slug: "Hinweistext"}
    articles = sorted(
        (save_article(facility, admin_user, values, document_type=article_type, publish=True) for _ in range(2)),
        key=lambda article: article.pk,
    )
    held, free = articles
    held_before = _revision_values(held)
    trigger = []

    def place_hold():
        trigger.append(queries[-1].sql)
        create_hold_for_target(
            facility,
            target_type="KnowledgeArticle",
            target_id=held.pk,
            user=admin_user,
            reason="Verfahren",
            review_on=timezone.localdate(),
        )

    with mitschnitt() as queries:
        queries.nach_sperre("core_knowledgearticle", place_hold)
        save_field_template(config_request, _encrypt_form(field, facility), creating=False, facility=facility)

    assert queries.offene_schranken() == []
    assert "core_legalhold" in trigger[0]
    assert _revision_values(held) == held_before
    (stored,) = _revision_values(free)
    assert is_encrypted_value(stored[field.slug])
    assert safe_decrypt(stored[field.slug]) == "Hinweistext"


def _deadline_run(monkeypatch, trips_on):
    """Fake clock that passes the deadline right after the first matching revision statement."""
    clock = {"now": 0.0}
    seen = {"trigger": None, "after": []}
    monkeypatch.setattr(dynamic_protection, "monotonic", lambda: clock["now"])

    def watch(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if REVISION_TABLE in sql:
            if seen["trigger"] is not None:
                seen["after"].append(sql)
            elif trips_on(sql):
                seen["trigger"] = sql
                clock["now"] = 10**9
        return result

    return seen, connection.execute_wrapper(watch)


def test_deadline_at_the_next_article_stops_before_reading_its_revisions(
    facility, admin_user, extra_field, config_request, monkeypatch
):
    """10 skips the article check and reads the revisions of the next article."""
    article_type, field = extra_field
    articles = [save_article(facility, admin_user, ARTICLE_CORE, document_type=article_type, publish=True)]
    articles.append(save_article(facility, admin_user, ARTICLE_CORE, document_type=article_type, publish=True))
    seen, watcher = _deadline_run(monkeypatch, lambda sql: sql.startswith("SELECT") and "?|" in sql)

    with watcher, pytest.raises(ConfigurationRewriteTimeoutError):
        with interactive_configuration_rewrite():
            save_field_template(config_request, _encrypt_form(field, facility), creating=False, facility=facility)

    assert seen["trigger"] is not None
    assert seen["after"] == []
    field.refresh_from_db()
    assert field.is_encrypted is False


def test_deadline_at_the_next_revision_stops_before_writing_it(
    facility, admin_user, extra_field, config_request, monkeypatch
):
    """24 skips the revision check and writes the second revision after the deadline."""
    article_type, field = extra_field
    article = save_article(
        facility, admin_user, {**ARTICLE_CORE, field.slug: "Erste Fassung"}, document_type=article_type, publish=True
    )
    save_article(
        facility,
        admin_user,
        {**ARTICLE_CORE, field.slug: "Zweite Fassung"},
        article=article,
        expected_revision=article.latest_revision_id,
        publish=True,
    )
    before = _revision_values(article)
    assert len(before) == 2
    seen, watcher = _deadline_run(monkeypatch, lambda sql: sql.startswith("UPDATE"))

    with watcher, pytest.raises(ConfigurationRewriteTimeoutError):
        with interactive_configuration_rewrite():
            save_field_template(config_request, _encrypt_form(field, facility), creating=False, facility=facility)

    assert seen["trigger"] is not None
    assert seen["after"] == []
    assert _revision_values(article) == before
