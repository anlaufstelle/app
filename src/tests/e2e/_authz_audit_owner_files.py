"""Owner-bound sample attachments for every facility (live AuthZ audit only).

The seed attaches its person and case sample files through the ``anhang`` file
template, which only the ``default`` package ships. A second facility on another
package therefore owns no downloadable person/case attachment, and the
cross-facility probes for ``client_attachment_download`` /
``case_attachment_download`` had no object to aim at.

The audit fixture runs :func:`ensure_owner_attachments` in a subprocess against
the E2E database (``manage.py shell``), because the encrypted files must be
written through the real vault code and the pytest process does not talk to
that database. It is idempotent: facilities that already own both attachments
are left alone, and nothing outside the audit run calls it.
"""

from django.db import connection

from core.models import Facility, FieldTemplate, User
from core.seed.attachments import OWNER_FILE_TEMPLATE_SLUG, attach_files_to_client_and_case

ARTICLE_HOLD_REASON = "AuthZ audit article hold"


def ensure_owner_attachments() -> int:
    """Create the missing person/case sample attachments; return how many."""
    with connection.cursor() as cursor:
        # RLS: the ORM below runs without a request, so open the session wide.
        cursor.execute("SELECT set_config('app.is_super_admin', 'true', false)")

    created = 0
    for facility in Facility.objects.order_by("name"):
        FieldTemplate.objects.get_or_create(
            facility=facility,
            slug=OWNER_FILE_TEMPLATE_SLUG,
            defaults={"name": "Anhang", "field_type": FieldTemplate.FieldType.FILE},
        )
        users = list(User.objects.filter(facility=facility).order_by("username"))
        created += attach_files_to_client_and_case(facility, users)
    return created


def ensure_saved_filters() -> int:
    """Provide owner-bound saved-filter anchors in the isolated live-audit seed."""
    from core.models import SavedListFilter
    from core.services.saved_list_filters import mutate_saved_filter

    created = 0
    for facility in Facility.objects.order_by("name"):
        admins = User.objects.filter(facility=facility, role=User.Role.FACILITY_ADMIN)
        owner = admins.filter(username="admin").first() or admins.order_by("username").first()
        if (
            owner is not None
            and not SavedListFilter.objects.filter(facility=facility, owner=owner, list_kind="events").exists()
        ):
            mutate_saved_filter(
                facility,
                owner,
                "events",
                "create",
                name="AuthZ audit filter",
                definition={"version": 1, "params": {}, "fields": []},
            )
            created += 1
    return created


def ensure_knowledge_articles() -> None:
    """Provide distinct published, held, and trashed articles for the live route probes."""
    from django.utils import timezone

    from core.models import KnowledgeArticle, LegalHold, Settings
    from core.retention.legal_holds import create_hold_for_target
    from core.services.knowledge import published_articles, save_article
    from core.services.knowledge_holds import ARTICLE_HOLD

    for facility in Facility.objects.order_by("name"):
        owner = User.objects.filter(facility=facility, role=User.Role.LEAD).order_by("pk").first()
        if owner is None:
            continue
        values = {
            "artikel-titel": "AuthZ audit article",
            "artikel-kategorie": "ablaeufe",
            "artikel-inhalt": "Access boundary sample.",
        }
        if not published_articles(facility, owner).exists():
            save_article(facility, owner, values, publish=True)
        holds = LegalHold.objects.for_facility(facility).filter(target_type=ARTICLE_HOLD, dismissed_at__isnull=True)
        if not holds.exists():
            administrator = User.objects.filter(facility=facility, role=User.Role.FACILITY_ADMIN).order_by("pk").first()
            if administrator is not None:
                Settings.objects.update_or_create(facility=facility, defaults={"legal_hold_article_enabled": True})
                held = save_article(facility, owner, {**values, "artikel-titel": ARTICLE_HOLD_REASON}, publish=True)
                create_hold_for_target(
                    facility,
                    target_type=ARTICLE_HOLD,
                    target_id=held.pk,
                    user=administrator,
                    reason=ARTICLE_HOLD_REASON,
                    review_on=timezone.localdate(),
                )
        if not KnowledgeArticle.objects.for_facility(facility).filter(deleted_at__isnull=False).exists():
            article = save_article(facility, owner, values)
            article.deleted_at = timezone.now()
            article.deleted_by = owner
            article.save(update_fields=["deleted_at", "deleted_by"])
