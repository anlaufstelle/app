"""Publish the Markdown examples as part of the demo seed."""

from pathlib import Path

from django.db import transaction
from django.urls import reverse

from core.models import KnowledgeArticleRevision
from core.services.dynamic_protection import lock_dynamic_protection
from core.services.knowledge import save_article
from core.services.knowledge_schema import KNOWLEDGE_BODY, KNOWLEDGE_CATEGORY, KNOWLEDGE_TITLE

MARKDOWN_TITLE = "Markdown und interne Links"
GUIDE_TITLE = "Beispiel – Wissensbereich verwenden"
GUIDE_BODY = """## Artikel finden

In der [Wissensbasis]({knowledge_index}) kannst du nach Titeln und Begriffen im Artikeltext suchen.

## Artikel pflegen

In der Redaktion kannst du eine Überarbeitung als Entwurf speichern.
Die Lesefassung wechselt mit der nächsten Veröffentlichung.
"""


@transaction.atomic
def seed_knowledge_articles(facility, users):
    editor = next(
        (user for user in users if user.is_active and user.is_lead_or_admin and user.facility_id == facility.pk), None
    )
    if editor is None:
        return

    lock_dynamic_protection(facility.pk, exclusive=True)
    revisions = KnowledgeArticleRevision.objects.for_facility(facility).filter(published_at__isnull=False)
    title_key = f"data_json__{KNOWLEDGE_TITLE}"
    if revisions.filter(**{title_key: MARKDOWN_TITLE}).exists():
        return

    index_url = reverse("core:knowledge_index")
    guide = revisions.filter(**{title_key: GUIDE_TITLE}).select_related("article").order_by("created_at", "pk").first()
    if guide is None:
        related = save_article(
            facility,
            editor,
            {
                KNOWLEDGE_TITLE: GUIDE_TITLE,
                KNOWLEDGE_CATEGORY: "ablaeufe",
                KNOWLEDGE_BODY: GUIDE_BODY.format(knowledge_index=index_url),
            },
            publish=True,
        )
    else:
        related = guide.article

    related_title, related_url = "Wissensbasis", index_url
    if related.archived_at is None:
        related_title = GUIDE_TITLE
        related_url = reverse("core:knowledge_detail", args=[related.pk])

    body = Path(__file__).with_name("knowledge_markdown.md").read_text(encoding="utf-8")
    body = body.format(
        knowledge_index=index_url,
        tables_anchor="#abschnitt-tabellen",
        related_title=related_title,
        related_url=related_url,
        **{
            name: reverse(f"core:{name}")
            for name in ("dashboard", "client_list", "case_list", "event_list", "workitem_inbox")
        },
    )
    save_article(
        facility,
        editor,
        {KNOWLEDGE_TITLE: MARKDOWN_TITLE, KNOWLEDGE_CATEGORY: "internes", KNOWLEDGE_BODY: body},
        publish=True,
    )
