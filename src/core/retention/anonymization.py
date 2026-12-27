"""Klient-Anonymisierungs-Trigger fuer den Retention-Pfad (#744, #780).

Anonymisiert Klienten ohne offenen Fall, deren Events alle soft-geloescht sind — Bridge
zwischen Event-Retention und der eigentlichen Anonymisierungs-Logik in
:mod:`core.services.client.main` (Hard-Anonymize) bzw.
:mod:`core.services.compliance.k_anonymization` (K-Anonymize).

Welcher Pfad gewaehlt wird, haengt am Facility-Setting
``retention_use_k_anonymization`` (Refs #780): Default ``False`` = Hard,
``True`` = K-Anon mit Schwelle aus ``k_anonymity_threshold``.

Security-Review N5: Die Schwelle ``k`` wird jetzt erzwungen — pro Klient
prueft ``is_k_anonymous`` die Aequivalenzklasse ``(age_cluster,
contact_stage)``; unterbesetzte Buckets (< k) fallen fail-safe auf den
Hard-Pfad zurueck, statt faelschlich als ``k_anonymized=True`` markiert zu
werden.

Aktive Legal Holds (Person oder eines ihrer Events) nehmen einen Klienten
vom Lauf aus — derselbe Ausschluss wie im Trash-Expiry-Pfad, geteilt ueber
``core.retention.legal_holds.exclude_clients_with_active_holds`` (Refs #1066,
#1756).

Beide Pfade tilgen dieselbe PII-Kaskade: der Hard-Pfad inline in
``anonymize_client``, der K-Anon-Pfad hier im Bridge-Layer (Refs #1094,
#1750) — die ``k_anonymize_client``-Primitive selbst bleibt client-only.
Die Paritaet beider Helfer-Mengen ist ableitungsbasiert abgesichert
(``tests/test_architecture_guards_services.py``:
``TestKAnonBridgeRedactionParity``), damit ein neuer Helfer im Hard-Pfad
nicht erneut unbemerkt fehlt.
"""

import logging
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce, Greatest
from django.utils import timezone

# Refs #818 — Inline-Imports an Modulkopf gehoben.
from core.models import Attachment, AuditLog, Case, Client, Settings, WorkItem
from core.models.settings import K_ANONYMITY_MIN
from core.reporting.external_report import DEFAULT_K_THRESHOLD, effective_k_threshold
from core.retention.legal_holds import client_has_active_hold, exclude_clients_with_active_holds
from core.services.attachments.crud import AttachmentReferenceBlockedError
from core.services.audit import audit_retention_decision
from core.services.client import (
    _delete_owned_attachments_for_client,
    _delete_recent_visits,
    _event_ids_for_client,
    _generalize_event_timestamps,
    _lock_client_event_rows,
    _redact_activities,
    _redact_case_deletion_requests,
    _redact_case_goals,
    _redact_cases_and_episodes,
    _redact_client_deletion_request,
    _redact_deletion_requests,
    _redact_event_history,
    _redact_legal_holds,
    _redact_merged_source_references,
    _redact_rectification_requests,
    _redact_retention_proposals,
    _redact_workitems,
    _revoke_offline_bundles,
)
from core.services.client.main import _lock_client_case_rows
from core.services.compliance import is_k_anonymous, k_anonymize_client
from core.services.system.settings import lock_current_settings

logger = logging.getLogger(__name__)


def _k_anonymize_with_cascade(client):
    """K-anonymisiert *client* und tilgt dieselbe PII-Kaskade wie der Hard-Pfad.

    ``k_anonymize_client`` ist bewusst client-only (Vertrag der Primitive);
    die Kaskade liegt daher hier. Refs #1750: bis dahin lief nur die
    Fall-/Episoden-/Aufgaben-Kaskade aus #1094 mit — ``EventHistory``,
    ``DeletionRequest.reason`` und der damals gespeicherte Activity-Anzeigetext blieben Klartext,
    obwohl der Datensatz als ``k_anonymized=True`` gilt (Art. 17).

    Refs #2265: reichte ``k`` bis hierher nur noch durch, um es an
    ``k_anonymize_client`` weiterzugeben — die Primitive las den Parameter nie.
    Mit dessen Entfernung waere ein eigener ``k``-Parameter hier derselbe tote
    Durchreicher gewesen; die Schwellenpruefung (:func:`is_k_anonymous`) liegt
    unveraendert beim Aufrufer (:func:`anonymize_clients`), VOR diesem Aufruf.

    ``event_ids`` kommen aus demselben Helfer wie im Hard-Pfad
    (``_event_ids_for_client``, Refs #1782) — bis dahin stand die Query hier
    ein zweites Mal, weil der Hard-Pfad seine IDs als Nebenprodukt der
    Anhang-Loeschung bekam.

    **Anhang-Invariante seit M24 (Refs #1738, ADR-039):** „die Anhaenge sind
    zum Bridge-Zeitpunkt ohnehin schon weg" gilt nur noch fuer
    **Ereignis**-Anhaenge — dort raeumt der Event-Soft-Delete
    (``soft_delete_event`` bzw. ``retention.enforcement``) vor, weil die
    Eintrittsbedingung ``active_events == 0`` das erzwingt. Personen- und
    falleigene Anhaenge haben keinen solchen Vorlaeufer (es gibt keinen
    Fall-Loeschworkflow, ADR-039 §6); sie werden hier ueber denselben Helfer
    wie im Hard-Pfad geloescht — sonst blieben verschluesselte Klientendateien
    samt ``.enc`` liegen (Art. 17). Beide Haelften der Invariante sind in
    ``tests/test_pii_residue_sweep.py``
    (``test_attachments_gone_after_retention_k_anonymization``) gepinnt.

    Bewusst NICHT aufgerufen — beide Ausnahmen haengen an der
    Eintrittsbedingung ``active_events == 0`` bzw. am k-Anon-Vertrag:

    * ``_redact_live_events`` — es gibt keine Live-Events; deren
      ``data_json``/``search_text`` hat der Soft-Delete schon geleert.
    * ``_redact_client_identity`` — die Client-Zeile redigiert
      ``k_anonymize_client`` selbst; ``_redact_client_identity`` wuerde
      zusaetzlich ``age_cluster`` auf UNKNOWN setzen und damit den
      Quasi-Identifikator zerstoeren, auf dem die k-Anonymitaet beruht.

    Die Klammer ``transaction.atomic`` spiegelt ``anonymize_client``: der
    Datensatz darf nicht als anonymisiert markiert sein, waehrend Teile der
    Kaskade fehlschlugen.
    """
    with transaction.atomic():
        # Merge-Tombstones (ADR-045, Refs #1876) erreichen die Bridge nicht —
        # ihre Ereignisse sind zum Ziel gewandert, die Eintrittsbedingung
        # ``total_events > 0`` schliesst sie aus; der Aufruf ist dann ein
        # No-op (``merged_into`` unbesetzt). Er steht trotzdem hier, damit
        # beide Kaskaden identisch bleiben (Paritaets-Guard) und eine spaeter
        # geaenderte Eintrittsbedingung nicht still zur Luecke wird.
        _redact_merged_source_references(client)
        event_ids = _event_ids_for_client(client)
        k_anonymize_client(client)
        case_ids = _redact_cases_and_episodes(client)
        _redact_case_goals(case_ids)
        _redact_workitems(client)
        # Refs #2047: die Zeitachse generalisiert der K-Anon-Pfad genauso.
        # Anders als bei ``age_cluster``/``contact_stage`` gibt es hier keinen
        # Grund zur Ausnahme: die k-Anonymitaet ruht auf den beiden
        # niedrigdimensionalen Quasi-Identifikatoren, NICHT auf der Timeline —
        # die exakten Zeitpunkte tragen nichts zur Aequivalenzklasse bei und
        # sind genau der Single-out-Vektor, den k nicht abdeckt.
        _generalize_event_timestamps(event_ids)
        _redact_event_history(event_ids)
        _redact_deletion_requests(event_ids)
        _redact_client_deletion_request(client)
        _redact_case_deletion_requests(case_ids)
        _redact_rectification_requests(client)
        _redact_retention_proposals(event_ids)
        _redact_legal_holds(client, event_ids)
        _redact_activities(client, event_ids)
        _delete_recent_visits(client)
        _revoke_offline_bundles(client)
        # Refs #1344/#1738: Datei-Block spaet in der Transaktion — der
        # ``.enc``-Unlink ist nicht rollback-bar (Begruendung wie im Hard-Pfad
        # ``anonymize_client``). Hier ist er zugleich der EINZIGE Datei-Zugriff
        # der Kaskade: Ereignis-Anhaenge sind per Eintrittsbedingung
        # (``active_events == 0``) laengst im Soft-Delete-Pfad geloescht. Bis zu
        # dieser Zeile ist also tatsaechlich keine Datei verschwunden — anders
        # als im Hard-Pfad, wo der Ereignis-Zweig frueh laeuft.
        _delete_owned_attachments_for_client(client, case_ids)


def _with_open_case_state(clients):
    """Annotate whether the person has an open case outside the trash (Refs #3443)."""
    return clients.annotate(
        has_open_case=Exists(
            Case.objects.filter(
                facility_id=OuterRef("facility_id"),
                client_id=OuterRef("pk"),
                status=Case.Status.OPEN,
                is_deleted=False,
            )
        )
    )


def _with_inactivity_state(clients):
    """Read eventless activity without multiplying event rows through joins."""
    cases = Case.objects.filter(facility_id=OuterRef("facility_id"), client_id=OuterRef("pk"))
    tasks = WorkItem.objects.filter(facility_id=OuterRef("facility_id"), client_id=OuterRef("pk"))
    attachments = Attachment.objects.filter(facility_id=OuterRef("facility_id")).filter(
        Q(client_id=OuterRef("pk")) | Q(case__client_id=OuterRef("pk"))
    )
    return clients.annotate(
        last_case_activity=Subquery(
            cases.filter(last_activity_at__isnull=False).order_by("-last_activity_at").values("last_activity_at")[:1]
        ),
        last_task_activity=Subquery(tasks.order_by("-updated_at").values("updated_at")[:1]),
        last_attachment_activity=Subquery(
            attachments.annotate(
                changed_at=Greatest(
                    "created_at", Coalesce("deleted_at", "created_at"), Coalesce("superseded_at", "created_at")
                )
            )
            .order_by("-changed_at")
            .values("changed_at")[:1]
        ),
    ).annotate(
        inactivity_anchor=Greatest(
            "updated_at",
            Coalesce("last_case_activity", "updated_at"),
            Coalesce("last_task_activity", "updated_at"),
            Coalesce("last_attachment_activity", "updated_at"),
        )
    )


def anonymize_clients(facility, dry_run, *, deferred_ids=None):
    """Anonymize clients after final event deletion or eventless inactivity.

    With events, every event must have ``is_deleted=True``. Events soft-deleted
    by a user (``deleted_by`` set) do not count as events here: only the
    retention run (``deleted_by=None``) makes a person eligible through its
    events, so a contact deleted by hand never triggers this bridge
    (Refs #3029). Without events, only identified clients qualify. Their
    inactivity period starts at the latest person, case, task or attachment
    change. Qualified clients without events are excluded: proposals currently
    target events only (Refs #2524). An open case protects the person on both
    paths (Refs #3443): the run then only deletes the expired events, and a
    later run anonymizes the person once no case is open. Active holds and
    processing restrictions defer both paths. Already anonymized clients
    (pseudonym starts with ``Gelöscht-`` or ``k_anonymized=True``) are skipped.

    Refs #1756: Klienten mit **aktivem Legal Hold** — auf der Person selbst
    oder auf einem ihrer Events — sind ausgeschlossen, ueber denselben Helfer
    wie der Trash-Expiry-Pfad (:func:`exclude_clients_with_active_holds`,
    Refs #1066). Bis dahin hebelte dieser Einstieg den Spoliations-Schutz aus
    und redigierte seit #1751 sogar die Begruendung eines noch aktiven Holds.
    Der Ausschluss greift VOR der Pfadwahl, gilt also fuer Hard- und K-Anon-
    Pfad; er wirkt nur aufschiebend (naechster Lauf holt nach). Fuer die
    k-Anonymitaet bleibt ein uebersprungener Klient regulaeres Mitglied seiner
    Aequivalenzklasse — die Zeile existiert mit echten Quasi-Identifikatoren
    weiter, ein Abzug wuerde das k grundlos druecken (vgl.
    ``count_clients_in_bucket``, Refs #1442).

    Honors ``Settings.retention_use_k_anonymization`` (Refs #780): when active
    on the facility, a client is k-anonymized via
    :func:`_k_anonymize_with_cascade` **only if** its equivalence class
    is already ``is_k_anonymous`` (checked with ``k=settings.k_anonymity_threshold``,
    bucket >= k). Under-populated buckets — and
    the default (setting off) — take the classical ``Client.anonymize()`` hard
    path (Security-Review N5). Mixed runs audit both categories separately
    (``client_k_anonymized`` / ``client_anonymized``).

    Refs #2122 (Red-Team-Sweep, gleiche Wurzel wie #2107/#2108): Der
    Hold-Ausschluss oben lief EINMAL beim Queryset-Bau. Zwischen dieser Lesung
    und dem Schreiben liegt bei einem Lauf ueber viele Personen ein Fenster von
    Minuten — ein in dieser Zeit angeordneter Hold erreichte die bereits
    eingesammelten Personen nicht mehr, sie wurden trotzdem irreversibel
    redigiert (Spoliation). Deshalb je Person: eigene Transaktion, Zeilensperre
    auf ``core_client``, darunter die Fallzeilen (``_lock_client_case_rows`` —
    beide Kaskaden schreiben die Faelle, und die Ordnung ist Person -> Fall ->
    Ereignis) und danach die Ereigniszeilen (``_lock_client_event_rows`` —
    ein Ereignis-Hold koordiniert ueber ``core_event``, nicht ueber
    ``core_client``), und ALLE Vorbedingungen erneut auf der gesperrten Zeile.
    Exakt die Sequenz des Nacht-Pendants
    :func:`core.services.client.anonymize_eligible_soft_deleted_clients`.

    Returns ``{"count": N, "skipped_holds": M}``: ``count`` zaehlt die
    tatsaechlich anonymisierten Personen (im ``dry_run`` die Kandidaten),
    ``skipped_holds`` die wegen eines waehrend des Laufs entstandenen Holds
    zurueckgestellten. „Nicht geloescht" und „nicht angeschaut" muessen fuer
    die Spoliationsfrage unterscheidbar bleiben (Muster ADR-050 D5.3).
    """
    now = timezone.now()
    try:
        settings_obj = facility.settings
    except Settings.DoesNotExist:
        settings_obj = None
    idle_cutoff = (
        now - timedelta(days=settings_obj.retention_identified_days)
        if settings_obj and settings_obj.retention_identified_days >= 1
        else None
    )
    eligible = Q(total_events__gt=0, active_events=0)
    clients = _with_open_case_state(Client.objects.filter(facility=facility))
    if idle_cutoff is not None:
        clients = _with_inactivity_state(clients)
        eligible |= Q(
            total_events=0,
            contact_stage=Client.ContactStage.IDENTIFIED,
            inactivity_anchor__lt=idle_cutoff,
            is_deleted=False,
        )
    candidates = (
        exclude_clients_with_active_holds(clients, facility)
        .exclude(Q(pseudonym__startswith="Gelöscht-") | Q(k_anonymized=True))
        .annotate(
            # Hand-deleted events (``deleted_by`` set) are not counted (Refs #3029).
            # shortcut: events deleted by hand before 0.96 or by a since-removed user
            # carry NULL and still count, upgrade when a system-path marker exists.
            total_events=Count("events", filter=Q(events__is_deleted=False) | Q(events__deleted_by__isnull=True)),
            active_events=Count("events", filter=Q(events__is_deleted=False)),
        )
        .filter(eligible, has_open_case=False)
    )

    restricted_pks = set(candidates.filter(processing_restricted=True).values_list("pk", flat=True))
    restricted_count = len(restricted_pks)
    if deferred_ids is not None:
        deferred_ids.update(restricted_pks)
    candidates = candidates.filter(processing_restricted=False)
    if dry_run:
        result = {"count": candidates.count(), "skipped_holds": 0}
        if restricted_count:
            result["deferred"] = restricted_count
        return result

    # Die pk-Liste wird vorab materialisiert: der Lauf veraendert genau die
    # Spalten, nach denen die Kandidatenbedingung filtert (Muster
    # ``anonymize_eligible_soft_deleted_clients``).
    candidate_pks = list(candidates.values_list("pk", flat=True))
    if not candidate_pks:
        result = {"count": 0, "skipped_holds": 0}
        if restricted_count:
            result["deferred"] = restricted_count
        return result

    try:
        settings_obj = facility.settings
    except Settings.DoesNotExist:
        settings_obj = None
    use_k_anon = bool(settings_obj and settings_obj.retention_use_k_anonymization)
    # Same threshold rule as the reports: a value below the minimum is either a
    # stored value from before the validator or a write that bypassed validation,
    # so it is logged, never used silently.
    k = DEFAULT_K_THRESHOLD
    if settings_obj:
        stored = settings_obj.k_anonymity_threshold
        k = effective_k_threshold(stored)
        if stored < K_ANONYMITY_MIN:
            logger.warning(
                "Stored k-anonymity threshold %s for facility %s is below the minimum %s; computing with %s.",
                stored,
                facility.pk,
                K_ANONYMITY_MIN,
                k,
            )

    k_count = 0
    hard_count = 0
    skipped_holds = 0
    for client_pk in candidate_pks:
        with transaction.atomic():
            # The idle period in force now decides, not the one the run started
            # with (Refs #2714). Settings come before the person row, the order
            # of :func:`core.services.system.settings.lock_current_settings`.
            current_settings = lock_current_settings(facility) or settings_obj
            current_idle_cutoff = (
                now - timedelta(days=current_settings.retention_identified_days)
                if current_settings and current_settings.retention_identified_days >= 1
                else None
            )
            # ``core_client`` is the first data row in the canonical lock order
            # and the shared coordination point with ``create_hold_for_target``.
            # All reads follow that lock so they describe the protected state,
            # not a snapshot from before the lock.
            locked = Client.objects.select_for_update().filter(pk=client_pk, facility=facility).first()
            if locked is None:
                # Zeile verschwunden oder in eine andere Einrichtung gewandert.
                continue
            if locked.k_anonymized or locked.anonymized_at is not None:
                # Ein paralleler Lauf war schneller.
                continue
            if locked.pseudonym.startswith("Gelöscht-"):
                continue
            # Person -> Fall -> Ereignis: die Faelle vor den Ereignissen, obwohl
            # beide Kaskaden sie erst spaeter schreiben.
            _lock_client_case_rows(locked)
            _lock_client_event_rows(locked)
            # Die Eintrittsbedingung des Querysets unter der Sperre erneut
            # pruefen: ein waehrend des Laufs angelegtes oder wiederhergestelltes
            # Ereignis macht die Person zum Nicht-Kandidaten, und die Bridge
            # redigierte sonst eine Person mit lebender Dokumentation.
            events = locked.events.all()
            if events.filter(is_deleted=False).exists():
                continue
            # A case opened or reopened during the run protects the person as well.
            current = Client.objects.filter(pk=client_pk, facility=facility)
            if _with_open_case_state(current).filter(has_open_case=True).exists():
                continue
            # Re-read the same eligibility under Person -> Case -> Event locks.
            if not events.filter(deleted_by__isnull=True).exists() and (
                current_idle_cutoff is None
                or not _with_inactivity_state(current)
                .filter(
                    contact_stage=Client.ContactStage.IDENTIFIED,
                    is_deleted=False,
                    inactivity_anchor__lt=current_idle_cutoff,
                )
                .exists()
            ):
                continue
            if locked.processing_restricted:
                restricted_count += 1
                if deferred_ids is not None:
                    deferred_ids.add(client_pk)
                continue
            if client_has_active_hold(locked):
                # Nur aufgeschoben — ein spaeterer Lauf holt es nach, sobald der
                # Hold aufgehoben oder abgelaufen ist. Kein Abbruch des Laufs.
                skipped_holds += 1
                if deferred_ids is not None:
                    deferred_ids.add(client_pk)
                logger.warning(
                    "K-Anon-Bridge: Person %s wegen aktivem Legal Hold zurueckgestellt (Refs #2122)",
                    client_pk,
                )
                continue
            # Security N5: k wird erzwungen. Nur wenn die Aequivalenzklasse
            # (age_cluster, contact_stage) mindestens k Mitglieder hat, ist
            # "k-anonymisiert" eine ehrliche Zusicherung. Unterbesetzte
            # Buckets fallen fail-safe auf Hard-Anonymize zurueck — die
            # Retention-Zusage (PII weg) gilt in beiden Faellen.
            try:
                if use_k_anon and is_k_anonymous(locked, k=k):
                    # The bridge redacts the related data alongside the primitive.
                    _k_anonymize_with_cascade(locked)
                    k_count += 1
                else:
                    locked.anonymize()
                    hard_count += 1
            except AttachmentReferenceBlockedError:
                if deferred_ids is not None:
                    deferred_ids.add(client_pk)
                skipped_holds += 1

    if k_count:
        audit_retention_decision(
            facility,
            target_type="Client",
            action=AuditLog.Action.DELETE,
            category="client_k_anonymized",
            command="enforce_retention",
            count=k_count,
        )
    if hard_count:
        audit_retention_decision(
            facility,
            target_type="Client",
            action=AuditLog.Action.DELETE,
            category="client_anonymized",
            command="enforce_retention",
            count=hard_count,
        )
    result = {"count": k_count + hard_count, "skipped_holds": skipped_holds}
    if restricted_count or skipped_holds:
        result["deferred"] = restricted_count + skipped_holds
    return result
