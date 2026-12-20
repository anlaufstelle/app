"""Verkettete HMAC-Integritaet fuer den AuditLog (Refs #1070).

Macht den append-only ``AuditLog`` *tamper-evident*: jede Zeile traegt einen
``entry_hash = HMAC(key, prev_hash || canonical(row))``, wobei ``prev_hash``
der ``entry_hash`` der vorherigen Zeile derselben Facility-Kette ist. Wer eine
mittlere Zeile lautlos veraendert oder entfernt — direkt in der DB, am
``save()``-/``delete()``-Guard und am Immutability-Trigger vorbei
(``session_replication_role = replica`` / Owner-Zugriff) — bricht damit den
Hash bzw. die Verkettung, ohne den geheimen ``AUDIT_HASH_KEY`` zu kennen.

Geltungsbereich der Kette ist die **Facility** (Zeilen mit ``facility=NULL``
bilden eine gemeinsame „System"-Kette). Beim Insert serialisiert ein
Postgres-Advisory-Xact-Lock pro Facility die Schreiber, sodass ``prev_hash``
luecken- und kollisionsfrei vergeben wird.

Schluessel: wiederverwendet ``_get_audit_hash_key()`` aus :mod:`.hash`
(separat von ``SECRET_KEY``).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from django.db import connection

from core.services.audit.hash import _get_audit_hash_key

# R15 (Refs #1476/#1665): Reentrancy-Guard fuer das kurze Fenster, in dem der
# System-Ketten-Read die RLS-Sicht transient auf ``app.is_super_admin='true'``
# anhebt. Das angehobene Fenster umschliesst bewusst NUR einen einzigen
# Raw-Cursor-SELECT (kein ORM). Der Guard macht diese Invariante fail-loud
# durchsetzbar: schoebe ein kuenftiges Refactor je eine weitere (ORM-)Query in
# das Fenster, die selbst wieder einen System-Ketten-Read ausloeste, wuerde die
# geschachtelte Elevation hier hart abbrechen — statt lautlos volle Zeilen
# unter Super-Admin-Sicht zu lesen.
_system_read_active = threading.local()


def _canonical_timestamp(ts) -> str:
    """UTC-normalisierter ISO-8601-Zeitstempel fuer den Kettenhash.

    Migration 0097 stellte ``timestamp`` von ``auto_now_add`` auf
    ``default=timezone.now`` um — ein Aufrufer kann also einen naiven oder
    nicht-UTC-aware Wert uebergeben. Beim Schreiben lebt dieser In-Memory-Wert in
    seiner Original-Zone, beim Verify liefert Postgres ihn UTC-aware zurueck.
    Ohne Vereinheitlichung haetten beide unterschiedliche ``isoformat()``-Strings
    und damit verschiedene Hashes — ein falscher „Tamper". Wir normalisieren
    daher konsistent auf UTC (naiv → als UTC interpretiert). Refs #1070.
    """
    if not ts:
        return ""
    if ts.utcoffset() is None:  # naiv → als UTC interpretieren
        ts = ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC).isoformat()


def _canonical_payload(row) -> str:
    """Stabile, sortierte JSON-Serialisierung der semantischen Zeilenfelder.

    ``default=str`` serialisiert UUIDs/Datetimes; ``sort_keys`` + kompakte
    Separatoren machen die Ausgabe deterministisch und unabhaengig von der
    Dict-Einfuegereihenfolge. Identisch beim Schreiben (In-Memory-Instanz) und
    beim Verify (aus der DB geladene Zeile).
    """
    payload = {
        "timestamp": _canonical_timestamp(row.timestamp),
        "action": str(row.action),
        "user_id": row.user_id,
        "facility_id": row.facility_id,
        "target_type": row.target_type,
        "target_id": row.target_id,
        # ``GenericIPAddressField`` hat ``empty_strings_allowed=False`` →
        # die DB persistiert "" als NULL. Auf NULL normalisieren, damit der
        # Write-Hash (In-Memory "") und der Verify-Hash (DB NULL) gleich sind.
        "ip_address": row.ip_address or None,
        "detail": row.detail,
    }
    # Refs #1369: der handelnde Admin (``actor``) geht nur dann in den
    # Kettenhash ein, wenn er gesetzt ist. Bestandszeilen (vor Migration 0101)
    # und system-getriebene Eintraege haben ``actor_id IS NULL`` → der Schluessel
    # bleibt WEG und ihr Canonical-Payload (und damit ihr gespeicherter
    # ``entry_hash``) ist bit-identisch zu vor der Migration; die bestehende
    # Kette bleibt verifizierbar. Neu attribuierte Eintraege binden den Actor
    # dagegen tamper-evident in die Kette ein. ``getattr`` haelt die Funktion
    # robust gegen In-Memory-Rows ohne geladenes ``actor``-Attribut.
    actor_id = getattr(row, "actor_id", None)
    if actor_id is not None:
        payload["actor_id"] = actor_id
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def compute_entry_hash(row, prev_hash: str) -> str:
    """``HMAC_SHA256(key, prev_hash || canonical(row))`` als Hex-Digest."""
    message = ((prev_hash or "") + _canonical_payload(row)).encode("utf-8")
    return hmac.new(_get_audit_hash_key(), message, hashlib.sha256).hexdigest()


def _system_chain_latest_link_raw():
    """``(timestamp, entry_hash)`` der juengsten System-Ketten-Zeile
    (``facility=NULL``) via **einzelnem Raw-Cursor-SELECT** unter transient
    angehobener RLS-Sicht (R15, Refs #1476/#1665).

    Only hashed rows count as the chain head (Refs #2449): a row without
    ``entry_hash`` must never become the predecessor of a new entry.

    NULL-facility-Zeilen sind unter der RLS-USING-Policy nur fuer
    ``app.is_super_admin='true'`` sichtbar (Migration 0085). Ein nicht-super
    Schreiber unter der NOBYPASSRLS-App-Rolle (z.B. LOGIN_FAILED fuer einen
    unbekannten User) saehe den Ketten-Tail sonst NICHT und wuerde faelschlich
    ``prev_hash=""`` setzen — die System-Kette risse.

    Die GUC wird transient (``SET LOCAL`` / ``is_local=true``, Transaktions-
    scoped) angehoben und im ``finally`` exakt auf den Vorwert zurueckgesetzt
    (kein Leak auf gepoolter Connection). **Das angehobene Fenster umschliesst
    ausschliesslich den einen ``SELECT``** — bewusst KEINE ORM-Query (die die
    volle Instanz unter Super-Admin-Sicht materialisieren wuerde); gelesen
    werden nur Hash-/Ordnungs-Metadaten der eigenen Kette, keine PII. Ein
    Reentrancy-Guard bricht eine geschachtelte Elevation fail-loud ab.
    """
    from core.models import AuditLog

    if getattr(_system_read_active, "flag", False):
        raise RuntimeError(
            "geschachtelte System-Ketten-Elevation (R15): das angehobene "
            "app.is_super_admin-Fenster darf ausschliesslich den einen "
            "Raw-Cursor-Read umschliessen — keine weitere (ORM-)Query."
        )

    table = connection.ops.quote_name(AuditLog._meta.db_table)
    ts_col = connection.ops.quote_name(AuditLog._meta.get_field("timestamp").column)
    hash_col = connection.ops.quote_name(AuditLog._meta.get_field("entry_hash").column)
    id_col = connection.ops.quote_name(AuditLog._meta.get_field("id").column)
    fac_col = connection.ops.quote_name(AuditLog._meta.get_field("facility").column)

    _system_read_active.flag = True
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT current_setting('app.is_super_admin', true)")
            previous = cur.fetchone()[0] or ""
            cur.execute("SELECT set_config('app.is_super_admin', 'true', true)")
            try:
                # Alle Identifier stammen aus ``_meta`` + ``quote_name`` (konstant,
                # kein User-Input); die WHERE-Bedingung ist literal.
                sql = (
                    f"SELECT {ts_col}, {hash_col} FROM {table} "  # noqa: S608 — konstante, gequotete Identifier
                    f"WHERE {fac_col} IS NULL AND {hash_col} <> '' "
                    f"ORDER BY {ts_col} DESC, {id_col} DESC LIMIT 1"
                )
                cur.execute(sql)
                return cur.fetchone()
            finally:
                cur.execute("SELECT set_config('app.is_super_admin', %s, true)", [previous])
    finally:
        _system_read_active.flag = False


def _latest_link(facility_id):
    """``(timestamp, entry_hash)`` of the newest *hashed* row of the chain.

    Rows without ``entry_hash`` are ignored (Refs #2449). Otherwise an unhashed
    row at the chain end -- the database refuses to INSERT one, so it can only
    come from before the chain existed or from an owner-level write -- would
    become the predecessor, and the next legitimate entry would restart the
    chain behind it with ``prev_hash=""``.
    """
    from django.db.models import Q

    from core.models import AuditLog

    # System-Kette (facility=NULL) auf PostgreSQL: Raw-Read unter eng
    # gescopeter RLS-Elevation (R15). Facility-Ketten sind fuer den eigenen
    # Schreiber ohnehin RLS-sichtbar; SQLite-Tests kennen keine RLS/GUC.
    if facility_id is None and connection.vendor == "postgresql":
        return _system_chain_latest_link_raw()

    return (
        AuditLog.objects.filter(Q(facility_id=facility_id), ~Q(entry_hash=""), entry_hash__isnull=False)
        .order_by("-timestamp", "-id")
        .values_list("timestamp", "entry_hash")
        .first()
    )


def advisory_lock_name(facility_id) -> str:
    """Der Ressourcen-NAME, aus dem der Advisory-Lock-Key abgeleitet wird.

    Einzige Quelle dieser Zeichenkette — :func:`assign_chain_fields` und jeder
    Aufrufer, der die Lock-Reihenfolge planen muss, gehen hier durch. Eine
    zweite, kopierte Formatierung waere genau die Art stiller Drift, die einen
    Deadlock-Vertrag unbemerkt bricht.
    """
    return f"audit_chain_{facility_id if facility_id is not None else 0}"


def advisory_lock_id(facility_id) -> int | None:
    """Der **tatsaechliche** Advisory-Lock-Key einer Facility (``hashtext``-Wert).

    Refs #2019/#2023: Wer mehrere Facility-Locks in
    einer Transaktion haelt, muss sie in global gleicher Reihenfolge erwerben.
    Nach ``facility_id`` zu ordnen genuegt dafuer **nicht**: gesperrt wird
    ``hashtext(name)``, und ``hashtext`` liefert nur 32 Bit, bildet UUIDs also
    **nicht injektiv** ab. Bei einer Kollision ``h(A) = h(C) = X``, ``h(B) = Y``
    mit ``A < B < C`` nimmt ein Lauf ueber ``{A, B}`` die Keys ``X -> Y``, ein
    Lauf ueber ``{B, C}`` dagegen ``Y -> X`` — der Deadlock-Zyklus bliebe trotz
    sortierter facility_ids offen. Geordnet werden muss deshalb nach diesem
    Wert.

    Die Berechnung laeuft bewusst in Postgres statt als Python-Nachbau: nur so
    ist garantiert, dass hier derselbe Wert entsteht, den
    ``pg_advisory_xact_lock`` spaeter tatsaechlich sperrt.

    Gibt ``None`` auf Nicht-PostgreSQL zurueck — dort nimmt
    :func:`assign_chain_fields` gar keinen Lock, es gibt also auch keine
    Reihenfolge zu planen.
    """
    if connection.vendor != "postgresql":
        return None
    with connection.cursor() as cur:
        cur.execute("SELECT hashtext(%s)", [advisory_lock_name(facility_id)])
        return cur.fetchone()[0]


def lock_chains(facility_ids) -> list:
    """Take the chain locks of *facility_ids* in key order and return the ids in that order (Refs #3331).

    ``None`` stands for the system chain. A transaction that writes audit
    rows to several chains calls this before its FIRST audit row. From that
    row on it holds ROW EXCLUSIVE on ``core_auditlog`` and must not wait for
    another chain lock: the audit prune holds the lock of its chain and then
    needs SHARE ROW EXCLUSIVE on the table, so both would wait for each other
    (Refs #3258). Writing a row takes the lock of its chain again, which the
    transaction then holds already.

    The order is the one of the actual lock keys, see
    :func:`advisory_lock_id`; colliding keys fall back to the facility id.
    The locks last until the transaction, or the savepoint they were taken
    in, ends. Databases other than PostgreSQL have no chain lock.
    """
    ordered = sorted(set(facility_ids), key=lambda facility_id: (advisory_lock_id(facility_id) or 0, str(facility_id)))
    if connection.vendor == "postgresql":
        with connection.cursor() as cur:
            for facility_id in ordered:
                cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [advisory_lock_name(facility_id)])
    return ordered


def assign_chain_fields(instance) -> None:
    """Setzt ``prev_hash``/``entry_hash`` (und sichert streng monoton steigende
    Zeitstempel pro Facility) fuer eine neue ``AuditLog``-Zeile.

    MUSS innerhalb derselben ``transaction.atomic()`` laufen, die den INSERT
    ausfuehrt — so wird der Advisory-Xact-Lock ueber Read+Write gehalten und
    konkurrierende Schreiber derselben Kette serialisieren. Auf Nicht-
    PostgreSQL (SQLite-Tests) entfaellt nur der Lock; die Kette wird trotzdem
    deterministisch gebildet.
    """
    if connection.vendor == "postgresql":
        # Name-Ableitung ausschliesslich ueber ``advisory_lock_name`` — dieselbe
        # Funktion, ueber die Aufrufer ihre Lock-Reihenfolge planen (#2019/#2023).
        with connection.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [advisory_lock_name(instance.facility_id)])

    latest = _latest_link(instance.facility_id)
    prev_hash = (latest[1] if latest else "") or ""

    # Strenge Monotonie pro Facility: kollidiert der Zeitstempel mit dem
    # juengsten Bestand (gleiche Mikrosekunde), um 1 us anheben. Damit ist
    # ``(timestamp, id)`` eine totale Ordnung, die der Insert-Reihenfolge
    # entspricht — Verify liest in derselben Reihenfolge.
    # The reference is the newest hashed row (see ``_latest_link``); an
    # unhashed row may sort after it and is reported by ``verify_chain``.
    if latest and latest[0] and instance.timestamp and instance.timestamp <= latest[0]:
        instance.timestamp = latest[0] + timedelta(microseconds=1)

    instance.prev_hash = prev_hash
    instance.entry_hash = compute_entry_hash(instance, prev_hash)


# Refs #3035: the reasons of row breaks, shared with the prune.
REASON_MISMATCH = "entry_hash mismatch (in-place tampering)"
REASON_LINKAGE = "prev_hash linkage break (row deleted/inserted)"
REASON_ANCHOR_UNVERIFIED = "anchored chain end is a row whose entry_hash does not verify"

# Kinds of row breaks bound into a fingerprint.
BREAK_UNHASHED = "unhashed"
BREAK_MISMATCH = "mismatch"
BREAK_LINKAGE = "linkage"
BREAK_ANCHOR = "anchor"


def unhashed_reason(after_chain_start: bool) -> str:
    where = "after" if after_chain_start else "before"
    return f"unhashed row {where} chain start (inserted without hash)"


def break_fingerprint(row, kind: str) -> str:
    """Digest that pins a row break to the row as it is now (Refs #3035).

    It binds the row id, its stored ``prev_hash`` and ``entry_hash`` and the
    hash its stored fields produce. Any further change to the row gives a new
    fingerprint, so an acknowledgement never covers a later edit. The
    predecessor of a linkage break is bound separately (see
    :class:`ChainAcknowledgements`), because a regular prune may remove it.
    """
    payload = json.dumps(
        [kind, str(row.pk), row.prev_hash or "", row.entry_hash or "", compute_entry_hash(row, row.prev_hash or "")],
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AcknowledgedBreak:
    """A row break covered by an acknowledgement (Refs #3035)."""

    row_id: str
    reason: str
    fingerprint: str
    ack_id: str


class ChainAcknowledgements:
    """Authenticated break acknowledgements of one chain (Refs #3035).

    Only ``AUDIT_CHAIN_BREAK_ACKNOWLEDGED`` rows whose own ``entry_hash``
    verifies count: a role that writes past the triggers but lacks
    ``AUDIT_HASH_KEY`` cannot forge one. An acknowledgement covers a break
    only if the break's fingerprint is the one it names. For a linkage break
    the observed predecessor must also be the one it names, or that
    predecessor must be a boundary of an authenticated prune checkpoint --
    otherwise deleting the row before an acknowledged gap would hide behind
    the acknowledgement. Fingerprint and predecessor are matched together:
    of several acknowledgements of the same row, the youngest one that fits
    the break as observed now applies, so a gap that grew and was
    acknowledged again is covered by the new acknowledgement only.
    """

    def __init__(self, rows, boundaries: set[str]):
        from core.models import AuditLog

        self.boundaries = boundaries
        self.rows: list = []
        self._by_fingerprint: dict[str, list] = {}
        for row in rows:
            if row.action != AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED or not row.entry_hash:
                continue
            if not hmac.compare_digest(compute_entry_hash(row, row.prev_hash or ""), row.entry_hash):
                continue
            detail = row.detail or {}
            fingerprint = detail.get("break_fingerprint")
            if not isinstance(fingerprint, str) or not isinstance(detail.get("break_row_id"), str):
                continue
            self.rows.append(row)
            self._by_fingerprint.setdefault(fingerprint, []).append(row)

    def anchor_entries(self) -> list[dict]:
        """Which breaks are acknowledged, without who, when and why.

        An entry is keyed by the acknowledgement's own ``entry_hash``: its
        HMAC covers the acknowledged break, unlike the row id, which a
        restore may change. The observed predecessor is kept as well, so a
        gap acknowledged again after it grew stays distinguishable from the
        first acknowledgement. The prune keeps the acknowledgement rows
        (Refs #3255); the anchor still tells them apart if rows are removed
        past the prune.
        """
        entries: dict[str, dict] = {}
        for row in self.rows:
            predecessor = row.detail.get("predecessor_hash")
            entries.setdefault(
                row.entry_hash,
                {
                    "ack_hash": row.entry_hash,
                    "row_id": row.detail["break_row_id"],
                    "fingerprint": row.detail["break_fingerprint"],
                    "predecessor_hash": predecessor if isinstance(predecessor, str) else "",
                },
            )
        return list(entries.values())

    def anchor_conflicts(self, anchored) -> list[str]:
        """Row hashes the anchor maps to more than one break, or to another one.

        Independent of the order of the anchored entries and of whether the
        acknowledgement is still in the audit log.
        """
        by_hash: dict[str, list] = {}
        for item in anchored or []:
            if isinstance(item, dict) and isinstance(item.get("ack_hash"), str) and item["ack_hash"]:
                by_hash.setdefault(item["ack_hash"], []).append(item)
        conflicts = {value for value, items in by_hash.items() if any(item != items[0] for item in items)}
        for entry in self.anchor_entries():
            if any(item != entry for item in by_hash.get(entry["ack_hash"], [])):
                conflicts.add(entry["ack_hash"])
        return sorted(conflicts)

    def predecessor_hashes(self) -> set[str]:
        hashes = {(row.detail or {}).get("predecessor_hash") for row in self.rows}
        return {value for value in hashes if isinstance(value, str) and value}

    def match(self, row, kind: str, predecessor: str | None):
        """``(fingerprint, acknowledgement row or None)`` for a row break."""
        fingerprint = break_fingerprint(row, kind)
        for ack in reversed(self._by_fingerprint.get(fingerprint, [])):
            if self._covers(ack, row, kind, predecessor):
                return fingerprint, ack
        return fingerprint, None

    def _covers(self, ack, row, kind: str, predecessor: str | None) -> bool:
        detail = ack.detail or {}
        if detail.get("break_row_id") != str(row.pk):
            return False
        if kind != BREAK_LINKAGE:
            return True
        expected = detail.get("predecessor_hash")
        if not isinstance(expected, str):
            return False
        return (predecessor or "") == expected or expected in self.boundaries


@dataclass
class ChainResult:
    """Ergebnis von :func:`verify_chain` fuer eine Facility-Kette."""

    ok: bool
    # Hashed rows walked, also behind a break (Refs #3029); unhashed rows are
    # reported as breaks and not counted.
    rows_checked: int
    first_break_id: str | None = None
    reason: str = ""
    # R16 (Refs #1476/#1665): ``entry_hash`` der juengsten ueberlebenden Zeile
    # (Tail) — der Anker, den der externe High-Water-Mark fortschreibt. ``None``
    # bei leerer Kette. Rein informativ; aeltere Aufrufer ignorieren das Feld.
    last_entry_hash: str | None = None
    # Refs #2717 (finding no. 9): timestamp of that tail row. The external
    # anchor stores it so that a later prune of the anchored row can be told
    # apart from a truncation (see ``HighWaterMarkStore.check``).
    last_entry_at: datetime | None = None
    # Refs #3029: every break as ``(row id, reason)`` in chain order, the first
    # one equals ``first_break_id``/``reason``. The list is bounded by
    # ``_MAX_LISTED_BREAKS``; ``break_count`` is the full number.
    breaks: list[tuple[str | None, str]] = field(default_factory=list)
    break_count: int = 0
    # Refs #3035: breaks covered by an authenticated acknowledgement. They are
    # neither in ``breaks`` nor in ``break_count``.
    acknowledged: list[AcknowledgedBreak] = field(default_factory=list)
    # Refs #3035: fingerprint and observed predecessor hash of every listed
    # row break, keyed like ``breaks``. A break without a row (anchor) has
    # none and cannot be acknowledged.
    fingerprints: dict[tuple[str, str], str] = field(default_factory=dict)
    predecessors: dict[tuple[str, str], str] = field(default_factory=dict)
    # Refs #3035: every authenticated acknowledgement of the chain as
    # ``{"ack_hash", "row_id", "fingerprint", "predecessor_hash"}``, whether its break still exists
    # or not. The nightly run anchors these: the prune may delete an
    # acknowledged break row before the check runs. Who, when and why stay in
    # the audit row only.
    acknowledgements: list[dict] = field(default_factory=list)


# Breaks listed per chain; a wrong key makes every row a break (Refs #3029).
_MAX_LISTED_BREAKS = 100

# Rows fetched per round trip while streaming a chain (Refs #2717, no. 17).
_VERIFY_CHUNK_SIZE = 2000


def _authenticated_checkpoints(rows):
    """Yield the ``AUDIT_PRUNE_CHECKPOINT`` rows whose own hash verifies.

    See :func:`_checkpoint_boundaries` for why only these may legitimise a gap.
    """
    from core.models import AuditLog

    for row in rows:
        if row.action != AuditLog.Action.AUDIT_PRUNE_CHECKPOINT:
            continue
        if not row.entry_hash:
            continue
        expected = compute_entry_hash(row, row.prev_hash or "")
        if not hmac.compare_digest(expected, row.entry_hash):
            continue
        yield row


def _row_boundaries(row) -> list[str]:
    detail = row.detail or {}
    hashes = [detail.get("boundary_hash")] + list(detail.get("boundary_hashes") or [])
    return [value for value in hashes if value]


def _parse_aware(value) -> datetime | None:
    """Parse an ISO timestamp; ``None`` for anything that is not an aware time."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.utcoffset() is not None else None


def _pruned_before(rows) -> dict[str, datetime]:
    """Map every pruned boundary hash to the latest cutoff that pruned it.

    Refs #2717 (finding no. 9): only authenticated checkpoints count, and only
    those that record their ``cutoff`` -- the cutoff is part of the hashed
    detail, so a role without ``AUDIT_HASH_KEY`` cannot move it.
    """
    pruned: dict[str, datetime] = {}
    for row in _authenticated_checkpoints(rows):
        cutoff = _parse_aware((row.detail or {}).get("cutoff"))
        if cutoff is None:
            continue
        for value in _row_boundaries(row):
            if value not in pruned or pruned[value] < cutoff:
                pruned[value] = cutoff
    return pruned


def _checkpoint_boundaries(rows) -> set[str]:
    """Sammelt die legitimen Prune-Grenzen (``boundary_hash`` +
    ``boundary_hashes``) — aber NUR aus Checkpoint-Zeilen, die selbst
    AUTHENTIFIZIERT sind.

    Der Immutability-Trigger (Migration 0024) schuetzt nur UPDATE/DELETE. Ein
    DB-Angreifer ohne ``AUDIT_HASH_KEY`` koennte sonst eine mittlere Zeile
    loeschen und einen GEFAELSCHTEN Checkpoint einschieben (``entry_hash`` NULL
    oder Schrott, ``detail.boundary_hashes=[<hash der geloeschten Zeile>]``), der
    den dann danglenden ``prev_hash`` des Nachfolgers als legitime Prune-Grenze
    tarnt — und damit die Tamper-Evidenz aushebelt. Da er den Schluessel nicht
    kennt, kann er fuer den Checkpoint keinen gueltigen ``entry_hash`` berechnen.
    Wir vertrauen den Grenzen einer Checkpoint-Zeile daher nur, wenn ihr
    ``entry_hash`` vorhanden ist UND ``compute_entry_hash(cp, cp.prev_hash)`` via
    :func:`hmac.compare_digest` exakt reproduziert. Refs #1070.
    """
    # Nur authentifizierte Checkpoints legitimieren Luecken — ein gefaelschter
    # (NULL/falscher entry_hash) wird ignoriert, die maskierte Loeschung faellt
    # dann beim Verkettungs-Check auf.
    boundaries: set[str] = set()
    for row in _authenticated_checkpoints(rows):
        boundaries.update(_row_boundaries(row))
    return boundaries


def verify_chain(facility, *, hwm=None) -> ChainResult:
    """Verifiziert die HMAC-Kette einer Facility und meldet jeden Bruch.

    The walk does not stop at a break (Refs #3029): a chain with an old, known
    break would otherwise give the same result for ever, whatever happens to
    the rows behind it. After a break the walk goes on from the stored
    ``entry_hash`` of the current row, so one missing row is reported once.

    Pro ueberlebender Zeile (in ``(timestamp, id)``-Reihenfolge):

    1. **Integritaet** — ``entry_hash`` wird aus dem GESPEICHERTEN ``prev_hash``
       + Canonical neu berechnet und verglichen. Erkennt In-Place-Manipulation
       beliebiger semantischer Felder (auch wenn die Verkettung intakt bleibt).
    2. **Verkettung** — ``prev_hash`` muss auf den ``entry_hash`` der
       vorherigen ueberlebenden Zeile zeigen (Kettenstart: ``""``). Eine
       Diskontinuitaet ist nur legitim, wenn ``prev_hash`` eine von einem
       *authentifizierten* Checkpoint protokollierte Prune-Grenze ist (siehe
       :func:`_checkpoint_boundaries`) — sonst wurde eine Zeile
       geloescht/eingeschoben.
    3. **Completeness** -- a row without ``entry_hash`` is a break wherever it
       sits (Refs #2449, #2716): the database refuses such an INSERT
       (migration 0184) and no command reseals rows any more, so the row was
       slipped in past the regular write path. Before the first hashed row it
       gets its own reason; skipping it there would let a backdated row pass.

    ``facility`` darf eine ``Facility``-Instanz, ein PK oder ``None`` (System-
    Kette) sein. Vergleich via :func:`hmac.compare_digest`.

    **Acknowledged breaks (Refs #3035).** A row break covered by an
    authenticated ``AUDIT_CHAIN_BREAK_ACKNOWLEDGED`` row of this chain (see
    :class:`ChainAcknowledgements`) goes to ``acknowledged`` instead of
    ``breaks``; the chain is ``ok`` only if no other break is left. Like a
    checkpoint, every acknowledgement must reappear among the streamed rows.

    **Tail-Truncation / whole-chain wipe (R16, Refs #1476/#1665).** Die
    Zeilen-gegen-Zeilen-Pruefung allein erkennt In-Place-Manipulation und
    MITTIGE Loeschung/Einschuebe, aber NICHT das Abschneiden der *juengsten*
    Zeile(n) am Ketten-Ende bzw. eine komplett geleerte Kette — die Restkette
    bleibt in sich konsistent. Wird ein
    :class:`~core.services.audit.hwm.HighWaterMarkStore` als ``hwm`` uebergeben,
    prueft ``verify_chain`` zusaetzlich, ob der zuletzt extern verankerte
    Tail-``entry_hash`` noch physisch in der Kette liegt; fehlt er, wird der
    Abschnitt/die Leerung als Bruch gemeldet. Ohne ``hwm`` bleibt diese Grenze
    bestehen (Verhalten unveraendert).

    **Pruned anchor (Refs #2717, finding no. 9).** A chain that stays silent
    for longer than its retention period loses its anchored tail to the
    regular prune. The anchor then counts as accounted for only if an
    authenticated checkpoint of this chain records it as a boundary AND the
    anchored row's time stored in the signed anchor file lies before that
    checkpoint's cutoff. The database timestamp alone would not do: a role
    that can bypass the trigger could backdate the tail and let the prune
    remove it. Every checkpoint used as evidence -- for a gap or for the
    anchor -- must reappear unchanged among the streamed rows: a checkpoint
    deleted between the checkpoint read and the stream is a break, so it can
    never vouch for a chain emptied in the meantime.
    """
    from core.models import AuditLog, Facility

    facility_id = facility.pk if isinstance(facility, Facility) else facility
    chain = AuditLog.objects.filter(facility_id=facility_id)
    # Refs #2717 (finding no. 17): the chain is streamed, not loaded as a list.
    # Checkpoints are read up front -- a later checkpoint legitimises an
    # earlier gap -- and they are few (one per prune run that deleted rows).
    checkpoints = list(chain.filter(action=AuditLog.Action.AUDIT_PRUNE_CHECKPOINT).order_by("timestamp", "id"))
    boundaries = _checkpoint_boundaries(checkpoints)
    acks = ChainAcknowledgements(
        chain.filter(action=AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED).order_by("timestamp", "id"), boundaries
    )
    # Every checkpoint used as evidence (gap boundary or pruned anchor) must
    # reappear unchanged in the streamed rows: a checkpoint deleted between
    # the two reads would otherwise vouch for rows the stream no longer
    # contains (Refs #2717, finding no. 9).
    evidence = {row.pk: row.entry_hash for row in _authenticated_checkpoints(checkpoints)}
    ack_evidence = {row.pk: row.entry_hash for row in acks.rows}
    # R16: the anchor must physically be in the chain; otherwise the tail was
    # cut off or the chain emptied. Only the anchor itself is looked for
    # instead of collecting every hash of the chain.
    anchor_entry = hwm.get(facility_id) if hwm is not None else None
    anchor = anchor_entry.get("last_entry_hash") if isinstance(anchor_entry, dict) else None
    anchor_seen = False

    breaks: list[tuple[str | None, str]] = []
    break_count = 0
    acknowledged: list[AcknowledgedBreak] = []
    fingerprints: dict[tuple[str, str], str] = {}
    predecessors: dict[tuple[str, str], str] = {}

    def report(row_id, reason):
        nonlocal break_count
        break_count += 1
        if len(breaks) < _MAX_LISTED_BREAKS:
            breaks.append((row_id, reason))
            return True
        return False

    def report_row(row, kind, reason, predecessor):
        # Refs #3035: an acknowledged break is listed apart and does not count.
        key = (str(row.pk), reason)
        fingerprint, ack = acks.match(row, kind, predecessor)
        if ack is not None:
            acknowledged.append(AcknowledgedBreak(key[0], reason, fingerprint, str(ack.pk)))
        elif not report(*key):
            return None
        fingerprints[key] = fingerprint
        predecessors[key] = predecessor or ""
        return ack

    prev_entry: str | None = None
    prev_unverified = False
    prev_at = None
    checked = 0
    for row in chain.order_by("timestamp", "id").iterator(chunk_size=_VERIFY_CHUNK_SIZE):
        if not row.entry_hash:
            report_row(row, BREAK_UNHASHED, unhashed_reason(bool(checked)), prev_entry)
            continue
        checked += 1
        expected = compute_entry_hash(row, row.prev_hash or "")
        unverified = False
        if not hmac.compare_digest(expected, row.entry_hash):
            # Refs #3035: an acknowledged mismatch no longer counts as a break,
            # but its stored hash stays unproven. It is no evidence for the
            # link after it or for the anchored chain end; both are breaks of
            # their own until acknowledged on their own.
            unverified = report_row(row, BREAK_MISMATCH, REASON_MISMATCH, prev_entry) is not None

        pv = row.prev_hash or ""
        linked = pv == prev_entry if prev_entry is not None else pv == ""
        if pv not in boundaries and (not linked or prev_unverified):
            report_row(row, BREAK_LINKAGE, REASON_LINKAGE, prev_entry)
        if anchor and row.entry_hash == anchor:
            anchor_seen = True
            if unverified:
                report_row(row, BREAK_ANCHOR, REASON_ANCHOR_UNVERIFIED, prev_entry)
        prev_entry = row.entry_hash
        prev_unverified = unverified
        prev_at = row.timestamp
        if evidence.get(row.pk) == row.entry_hash:
            del evidence[row.pk]
        if ack_evidence.get(row.pk) == row.entry_hash:
            del ack_evidence[row.pk]

    for missing in evidence:
        report(str(missing), "prune checkpoint missing from the checked rows (deleted during verification)")
    for missing in ack_evidence:
        report(str(missing), "break acknowledgement missing from the checked rows (deleted during verification)")

    if isinstance(anchor_entry, dict):
        # Refs #3035: an anchored acknowledgement with the same row hash must
        # name the same break; otherwise anchor or audit log was altered.
        for ack_hash in acks.anchor_conflicts(anchor_entry.get("acknowledged")):
            report(None, f"break acknowledgement {ack_hash[:16]} conflicts with the anchor (other break or gap)")

    if hwm is not None:
        present_hashes = {anchor} if anchor_seen and anchor else set()
        reason = hwm.check(facility_id, present_hashes, pruned_before=_pruned_before(checkpoints))
        if reason:
            report(None, reason)

    if breaks:
        return ChainResult(
            False,
            checked,
            *breaks[0],
            last_entry_hash=prev_entry,
            last_entry_at=prev_at,
            breaks=breaks,
            break_count=break_count,
            acknowledged=acknowledged,
            fingerprints=fingerprints,
            predecessors=predecessors,
            acknowledgements=acks.anchor_entries(),
        )
    return ChainResult(
        True,
        checked,
        last_entry_hash=prev_entry,
        last_entry_at=prev_at,
        acknowledged=acknowledged,
        fingerprints=fingerprints,
        predecessors=predecessors,
        acknowledgements=acks.anchor_entries(),
    )
