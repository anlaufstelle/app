"""What refers to an account, as its deletion in the admin has to treat it (Refs #3331)."""

from django.db.models import Exists, OuterRef, Q
from django.utils.translation import gettext as _

from core.models import AuditLog, EventHistory, KnowledgeArticle, KnowledgeArticleRevision, LegalHold, User
from core.services.knowledge_holds import ARTICLE_HOLD
from core.services.system import rls_bypass_for_read


def undeletable_accounts(pks, acting_pk):
    """Tell for each of the accounts *pks* that has to stay why, as a message by primary key.

    Audit and history rows are append-only, and an article under an active
    legal hold may not change, so the deletion cannot clear the account
    there. A legal hold keeps the account that created it. The database
    enforces all of this; asked in advance, the admin gets an answer and a
    way out instead of a failed request.

    The rows count in every facility and in the system chain: an account
    keeps the rows of a facility it has left, which the row level security
    hides from the facility administrator. The answer names none of them.
    The acting account has to stay as well, the audit row of its own deletion
    would name it.
    """
    account = OuterRef("pk")
    held_articles = LegalHold.objects.filter(target_type=ARTICLE_HOLD, dismissed_at__isnull=True).values("target_id")
    reasons = (
        (
            Exists(AuditLog.objects.filter(user=account))
            | Exists(AuditLog.objects.filter(actor=account))
            | Exists(EventHistory.objects.filter(changed_by=account))
            | Q(pk=acting_pk),
            _(
                "Dieses Konto lässt sich nicht löschen, weil Protokoll- oder Verlaufseinträge darauf verweisen. "
                "Deaktivieren Sie es stattdessen."
            ),
        ),
        (
            Exists(LegalHold.objects.filter(created_by=account)),
            _(
                "Dieses Konto lässt sich nicht löschen, weil es eine Aufbewahrungssperre angelegt hat. "
                "Deaktivieren Sie es stattdessen."
            ),
        ),
        (
            Exists(
                KnowledgeArticle._base_manager.filter(
                    Q(created_by=account) | Q(deleted_by=account), pk__in=held_articles
                )
            )
            | Exists(KnowledgeArticleRevision._base_manager.filter(created_by=account, article_id__in=held_articles)),
            _(
                "Dieses Konto lässt sich nicht löschen, weil für einen seiner Wissensartikel eine aktive "
                "Aufbewahrungssperre besteht. Deaktivieren Sie es stattdessen."
            ),
        ),
    )
    messages = {}
    with rls_bypass_for_read():
        for condition, message in reasons:
            remaining = User.objects.filter(pk__in=set(pks) - messages.keys())
            messages.update(dict.fromkeys(remaining.filter(condition).values_list("pk", flat=True), message))
    return messages
