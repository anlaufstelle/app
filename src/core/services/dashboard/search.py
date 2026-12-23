"""Service layer for search logic."""

import logging

from django.contrib.postgres.search import TrigramSimilarity
from django.db.models import Q
from django.db.models.functions import Collate

from core.constants import PERSON_LIST_COLLATION
from core.models import Client, Event
from core.modules import module_enabled
from core.services.compliance import allowed_sensitivities_for_user
from core.services.search_index import search_label_or_index
from core.services.workitem_visibility import readable_person_filter

logger = logging.getLogger(__name__)

DEFAULT_TRIGRAM_THRESHOLD = 0.3

#: Refs #1803 (Konzept §3.4): unter zwei Zeichen wird keine Query ausgefuehrt.
#: Spart den ``icontains``-Scan ueber die ganze Tabelle bei einem einzelnen
#: Zeichen, haelt das 30/m-Ratelimit-Budget frei (ADR-026) und deckt sich mit
#: der Grenze, die ``search_similar_clients`` schon immer hatte.
MIN_QUERY_LENGTH = 2


def client_search_queryset(facility, query, *, include_fields=False):
    """Find exact person hits, with field matches on global search surfaces.

    Counting, overview and pagination use the same queryset. Person selection
    for merges continues to match the pseudonym.
    """
    # Refs #2983: hits in the order of the person list (German rules).
    queryset = (
        Client.objects.for_facility(facility)
        .filter(is_active=True, is_deleted=False)
        .order_by(Collate("pseudonym", PERSON_LIST_COLLATION), "pk")
    )
    if include_fields:
        return search_label_or_index(queryset, query, label="pseudonym")
    return queryset.filter(pseudonym__ilike=query)


def event_search_queryset(facility, user, query):
    """Search events by pseudonym or indexed values within role and facility scope.

    The write path indexes only unencrypted fields with effective Normal
    sensitivity (ADR-016/043, Refs #2525). The read filter additionally limits
    document types to the user's allowed levels. Pseudonym matches remain
    available for those document types even when their field index is empty.

    Events belonging to deleted or inactive people are excluded, including
    matches found solely through the index. Events without a person remain
    searchable, matching the chronological feed and ordinary event readers.
    """
    allowed_sens = allowed_sensitivities_for_user(user)
    return (
        Event.objects.for_facility(facility)
        .filter(is_deleted=False, document_type__sensitivity__in=allowed_sens)
        .filter(readable_person_filter(facility))
        .filter(Q(client__pseudonym__ilike=query) | Q(search_text__ilike=query))
        # Each card names its recording account (Refs #3367).
        .select_related("document_type", "client", "created_by")
        # Refs #3340: contacts of one moment need a second key, or a cut and the pages may swap them.
        .order_by("-occurred_at", "-pk")
    )


def search_result_counts(facility, user, query):
    """Gesamtzahlen je Gruppe — ``{"clients": n, "events": m}``.

    Refs #1803 (Konzept §3.5, Regel L7): Eine Zahl in einer Gruppenueberschrift
    ist die Gesamtzahl, nie die Anzeige-Kappe. Vorher zeigte ``/search/`` bei 21
    Personen „Personen (20)" und verschwieg den Rest.

    Zwei ``COUNT(*)`` auf denselben Querysets, die auch die Listen liefern. Der
    Dropdown-Pfad ruft das bewusst NICHT auf und bleibt unveraendert schnell.
    """
    if not query or len(query) < MIN_QUERY_LENGTH:
        return {"clients": 0, "events": 0}
    return {
        "clients": (
            client_search_queryset(facility, query, include_fields=True).count()
            if module_enabled(facility, "clients")
            else 0
        ),
        "events": event_search_queryset(facility, user, query).count(),
    }


def search_clients_and_events(facility, user, query, max_clients=20, max_events=20):
    """Search clients and events within a facility, returning two result lists.

    Field matches use the GIN trigram indexes on Client.search_text and
    Event.search_text (Refs #2865, #827). The write path indexes only unencrypted
    fields with effective Normal sensitivity (ADR-016/043, Refs #2525).
    The read path checks the person type for field hits and limits event
    results to document types visible to the user's role.

    Deleted clients and their events are excluded, matching the client list
    and detail visibility rules (Refs #1803).
    """
    if not query:
        return [], []

    clients = (
        list(client_search_queryset(facility, query, include_fields=True)[:max_clients])
        if module_enabled(facility, "clients")
        else []
    )
    events = list(event_search_queryset(facility, user, query)[:max_events])

    return clients, events


def search_similar_clients(facility, query, exclude_pks=None, max_results=10, threshold=None):
    """Return active clients whose pseudonym is similar to ``query`` (pg_trgm).

    Uses ``TrigramSimilarity`` on ``Client.pseudonym`` — tolerant to typos
    and phonetic variants ("Schmidt" vs. "Schmitt").

    Exact substring matches (``pseudonym__ilike=query``) are always excluded,
    including those that overflow the caller's display cap — otherwise excess
    icontains hits would be silently relabeled as fuzzy and displace real
    similar results (Refs #580). ``exclude_pks`` is still honored for
    additional caller-specific dedup.

    ``threshold`` defaults to ``facility.settings.search_trigram_threshold``.

    Refs #1803: ``is_deleted=False`` — der Papierkorb ist auch fuer den
    Fuzzy-Zweig unsichtbar (siehe ``search_clients_and_events``).
    """
    if not query or len(query) < 2 or not module_enabled(facility, "clients"):
        return []

    if threshold is None:
        settings_obj = getattr(facility, "settings", None)
        threshold = getattr(settings_obj, "search_trigram_threshold", DEFAULT_TRIGRAM_THRESHOLD)

    qs = (
        Client.objects.for_facility(facility)
        .filter(is_active=True, is_deleted=False)
        .annotate(similarity=TrigramSimilarity("pseudonym", query))
        .filter(similarity__gte=threshold)
        .exclude(pseudonym__ilike=query)
        # Refs #3340: equal similarity is common; the order of the person list decides who makes the cut.
        .order_by("-similarity", Collate("pseudonym", PERSON_LIST_COLLATION), "pk")
    )
    if exclude_pks is not None:
        qs = qs.exclude(pk__in=exclude_pks)
    return list(qs[:max_results])
