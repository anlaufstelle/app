"""K-anonymization service (Refs #535).

K-anonymization is an alternative to hard-delete for GDPR compliance: instead
of destroying a record, identifying fields are generalized so the record is no
longer re-identifiable, while aggregated trends (e.g. age_cluster distribution)
are preserved for long-term statistics.

This service is *additive* to :meth:`Client.anonymize` — the latter keeps the
existing semantics of clearing cascading personal data in cases, episodes and
workitems. ``k_anonymize_client`` targets the client record itself and maps
the pseudonym to a stable, non-reversible hash bucket.
"""

from __future__ import annotations

import hashlib

from django.db import transaction


def _pseudonym_hash(client) -> str:
    """Return a short, stable, non-reversible bucket id for a client.

    Uses SHA-256 over the client's primary key (UUID). Deterministic so that
    repeated k-anonymization of the same record produces the same bucket id,
    but not reversible to the original pseudonym.
    """
    digest = hashlib.sha256(str(client.pk).encode("utf-8")).hexdigest()
    return f"anon-{digest[:12]}"


@transaction.atomic
def k_anonymize_client(client):
    """Generalize identifying fields of ``client`` for k-anonymity.

    Generalization rules:

    * ``pseudonym`` → ``anon-<sha256[:12]>`` (non-reversible hash bucket)
    * ``data_json`` → ``{}`` (M2 P4b, Refs #1058)
    * ``document_type`` → ``None`` (M2 P4b, Refs #1058)
    * ``age_cluster`` stays as-is (already bucketed)
    * ``contact_stage`` stays as-is (low-cardinality category)
    * ``is_active`` → ``False``
    * ``k_anonymized`` → ``True``

    Linked cases / episodes / workitems are *not* modified — use
    :meth:`Client.anonymize` for the cascading case, or combine both modes.

    M2 P4b (Refs #1058): Diese Primitive redigiert die Client-Zeile
    **eigenstaendig** (nicht ueber ``anonymize_client``), muss die seit P4b dort
    liegenden Dynamikdaten also selbst mit abraeumen — sonst bliebe der freie
    Feldinhalt aus ``data_json`` in einem als „anonymisiert" markierten
    Datensatz stehen. Der ``document_type``-Verweis faellt aus demselben Grund
    wie im Hard-Pfad auf ``NULL``: mit leerem ``data_json`` hat er keine
    Bedeutung mehr, wuerde den Typ aber per ``PROTECT`` dauerhaft blockieren.
    Die Nicht-Kaskade auf Cases/Episoden/Workitems bleibt davon unberuehrt.

    Refs #2265: der Funktionskoerper las den frueheren Parameter ``k`` an
    keiner Stelle — die tatsaechliche Schwellenpruefung liegt und lag bei
    :func:`is_k_anonymous`, die der Aufrufer VOR dieser Funktion einsetzt
    (:func:`core.retention.anonymization.anonymize_clients`). Ein Default
    ``k: int = 5`` suggerierte eine hier wirksame Schwelle, die es nie gab —
    entfernt statt nachtraeglich angewendet, weil ein Anwenden neues Verhalten
    waere (kein Ticket-Auftrag dafuer).
    """
    from core.retention.legal_holds import assert_record_unheld
    from core.services.client.locking import lock_clients

    locked = lock_clients([client.pk], facility=client.facility_id)[client.pk]
    assert_record_unheld(locked)
    client.pseudonym = _pseudonym_hash(client)
    client.data_json = {}
    client.document_type = None
    client.is_active = False
    client.k_anonymized = True
    client.save(
        update_fields=[
            "pseudonym",
            "data_json",
            "document_type",
            "is_active",
            "k_anonymized",
        ]
    )
    # Refs #1917: der Hash-Bucket ersetzt das im Hausverbots-Banner gezeigte
    # Pseudonym — Revision bumpen, falls die Person Ban-Events hat
    # (EXISTS-Guard im Helfer). Bewusst NACH dem Save: so ist der Bump auch
    # ohne umschließende Transaktion nie vor den Daten sichtbar.
    from core.services.system.ban_revision import bump_ban_revision_for_client_change

    bump_ban_revision_for_client_change(client)
    return client


def count_clients_in_bucket(facility, age_cluster, contact_stage=None) -> int:
    """Count clients of ``facility`` sharing the given equivalence class.

    The equivalence class is ``(age_cluster, contact_stage)``. When
    ``contact_stage`` is ``None`` only ``age_cluster`` is matched.
    Used as input for the k-anonymity check.

    **Nicht fuer den Berichtspfad verwenden** (K0-b, Refs #1770): Diese
    Funktion gehoert dem Retention-/Anonymisierungspfad und zaehlt **alle**
    Klienten der Einrichtung — sie kennt keinen Zeitraumfilter. Als
    Suppressionskriterium fuer Berichts-Artefakte waere sie *fail-open*: sie
    meldet einen Bucket gross, dessen Personenmenge im Berichtszeitraum aus
    einer einzigen Person besteht. Die zeitraum-skopierten Personenzahlen der
    Berichte liefert ``core.services.dashboard.statistics`` (``get_statistics``
    je Bucket, ``count_unique_clients`` fuer den Gesamtzeitraum).

    Hart-anonymisierte ``Gelöscht-``-Tombstones werden bewusst AUSGESCHLOSSEN
    (Refs #1442): ``Client.anonymize`` setzt ihren ``age_cluster`` auf
    ``UNKNOWN`` zurueck und vergibt ein am Praefix erkennbares Pseudonym. Sie
    tragen also keine echten Quasi-Identifikatoren mehr, blaehen aber gerade den
    UNKNOWN-Bucket auf — ein Angreifer mit DB-Read filtert sie am Pseudonym-
    Praefix weg, sodass das *effektive* k unter die konfigurierte Schwelle
    faellt. Fail-safe-Richtung: eher Hard-Anonymize.

    Bereits k-anonymisierte Zeilen (``k_anonymized=True``, ``anon-``-Pseudonym)
    bleiben dagegen GEZAEHLT: sie behalten ihre echten Quasi-Identifikatoren
    (age_cluster, contact_stage) und vergroessern die echte Anonymitaetsmenge
    ehrlich — anders als die Tombstones wuerde ein Ausschluss hier das k zu
    konservativ druecken, ohne dass die Zeilen re-identifizierbar waeren.
    """
    from core.models.client import Client

    qs = (
        Client.objects.for_facility(facility).filter(age_cluster=age_cluster).exclude(pseudonym__startswith="Gelöscht-")
    )
    if contact_stage is not None:
        qs = qs.filter(contact_stage=contact_stage)
    return qs.count()


def is_k_anonymous(client, k: int = 5) -> bool:
    """Check whether ``client``'s equivalence class already has at least ``k`` records.

    Equivalence class is ``(age_cluster, contact_stage)`` within the same facility.
    Returns ``True`` if the bucket size is ``>= k`` (i.e. the record is already
    indistinguishable among at least ``k`` peers and can safely be k-anonymized).
    """
    bucket_size = count_clients_in_bucket(
        facility=client.facility,
        age_cluster=client.age_cluster,
        contact_stage=client.contact_stage,
    )
    return bucket_size >= k
