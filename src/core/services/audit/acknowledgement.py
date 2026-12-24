"""Acknowledge one known break of an audit chain (Refs #3035).

The acknowledgement is an audit row in the chain it concerns
(``AUDIT_CHAIN_BREAK_ACKNOWLEDGED``). Its own chain hash authenticates it, so
``verify_chain`` trusts it like a prune checkpoint. The audit rows themselves
are never rewritten. The external anchor is written only by the nightly
``verify_audit_chain`` run, never here.
"""

from __future__ import annotations

import hmac

from django.core.exceptions import ValidationError
from django.db import OperationalError, connection, transaction
from django.db.models import Q
from django.utils.translation import gettext as _

from core.services.audit.chain import (
    BREAK_ANCHOR,
    BREAK_LINKAGE,
    BREAK_MISMATCH,
    BREAK_UNHASHED,
    REASON_ANCHOR_UNVERIFIED,
    REASON_LINKAGE,
    REASON_MISMATCH,
    ChainAcknowledgements,
    _checkpoint_boundaries,
    advisory_lock_name,
    break_fingerprint,
    verify_chain,
)
from core.services.audit.helpers import audit_event
from core.utils.deadlock import is_deadlock

JUSTIFICATION_MAX_LENGTH = 1000

# How long a confirmation waits for the chain lock before it gives up. A
# regular writer holds that lock only for its own insert.
LOCK_TIMEOUT = "5s"

# lock_not_available: the chain lock was not free within LOCK_TIMEOUT.
_LOCK_NOT_AVAILABLE = "55P03"


def clean_justification(justification) -> str:
    text = (justification or "").strip()
    if not text:
        raise ValidationError(_("Bitte eine Begründung angeben."), code="justification_required")
    if len(text) > JUSTIFICATION_MAX_LENGTH:
        raise ValidationError(
            _("Die Begründung darf höchstens %(max)d Zeichen lang sein.") % {"max": JUSTIFICATION_MAX_LENGTH},
            code="justification_too_long",
        )
    return text


def _same(expected: str, given: str) -> bool:
    return given.isascii() and hmac.compare_digest(expected, given)


def _kind(reason: str) -> str:
    kinds = {REASON_MISMATCH: BREAK_MISMATCH, REASON_LINKAGE: BREAK_LINKAGE, REASON_ANCHOR_UNVERIFIED: BREAK_ANCHOR}
    return kinds.get(reason, BREAK_UNHASHED)


def _changed_since_check(facility_id, row_id, kind, fingerprint, predecessor_hash) -> str | None:
    """Re-check one break under the chain lock with a fixed amount of work.

    Returns ``None`` if the break is still open exactly as checked before the
    lock, otherwise the error code (``not_open`` or ``changed``). Read are the
    row and its fingerprint, the hashed row before it (the predecessor the
    full check sees), the acknowledgements of this row and the checkpoints
    that name one of the hashes that matter here. None of this grows with
    the chain, its prune history or the acknowledgements of other rows.
    """
    from core.models import AuditLog

    chain = AuditLog.objects.filter(facility_id=facility_id)
    row = chain.filter(pk=row_id).first()
    if row is None or not _same(break_fingerprint(row, kind), fingerprint):
        return "not_open"
    predecessor = (
        chain.filter(Q(timestamp__lt=row.timestamp) | Q(timestamp=row.timestamp, pk__lt=row.pk))
        .exclude(entry_hash__isnull=True)
        .exclude(entry_hash="")
        .order_by("-timestamp", "-id")
        .values_list("entry_hash", flat=True)
        .first()
    ) or ""
    if not _same(predecessor, predecessor_hash):
        return "changed"
    own_acks = list(
        chain.filter(action=AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED, detail__break_row_id=row_id).order_by(
            "timestamp", "id"
        )
    )
    wanted = {row.prev_hash or ""} | {
        value for value in ((ack.detail or {}).get("predecessor_hash") for ack in own_acks) if isinstance(value, str)
    }
    wanted.discard("")
    named = Q(pk__in=[])
    for value in wanted:
        named |= Q(detail__boundary_hash=value) | Q(detail__boundary_hashes__contains=[value])
    boundaries = _checkpoint_boundaries(chain.filter(named, action=AuditLog.Action.AUDIT_PRUNE_CHECKPOINT)) & wanted
    if kind == BREAK_LINKAGE and (row.prev_hash or "") in boundaries:
        return "not_open"
    if ChainAcknowledgements(own_acks, boundaries).match(row, kind, predecessor)[1] is not None:
        return "not_open"
    return None


def _error(code: str) -> ValidationError:
    if code == "changed":
        return ValidationError(_("Der Bruch hat sich seit der Anzeige geändert, bitte neu prüfen."), code="changed")
    return ValidationError(_("Dieser Bruch ist in der Kette nicht oder nicht mehr offen."), code="not_open")


def _chain_busy(exc: OperationalError) -> bool:
    """Whether the confirmation lost the chain lock to a writer: timed out waiting or broken out of a deadlock."""
    return is_deadlock(exc) or getattr(exc.__cause__, "sqlstate", None) == _LOCK_NOT_AVAILABLE


def acknowledge_chain_break(
    facility, *, row_id, fingerprint, predecessor_hash, justification, user, ip_address=None, hwm=None
):
    """Record the acknowledgement of one open break of ``facility``'s chain.

    ``facility`` is a ``Facility`` or ``None`` for the system chain. The break
    must be open in exactly this chain right now and look exactly as it was
    shown: row id, fingerprint and observed predecessor hash must name one of
    its unacknowledged row breaks. Raises :class:`ValidationError` otherwise:
    ``not_open`` if no open break has this row and fingerprint, ``changed`` if
    it has but its predecessor differs (e.g. because the gap grew), ``busy``
    if the chain lock is not free within :data:`LOCK_TIMEOUT`.

    Only a fresh server-side anchor (``hwm``) can identify a break of the anchored tail.
    The full check of the chain runs before the chain lock. Under the lock,
    taken like every regular audit writer takes it and with no table or row
    lock before it, only a few bounded queries confirm that the break is
    unchanged and not yet acknowledged; then the row is written. So regular
    writers of the chain never wait for a full check, and of concurrent
    confirmations of one break only the first one writes.
    """
    from core.models import AuditLog

    text = clean_justification(justification)
    row_id = str(row_id or "")
    fingerprint = str(fingerprint or "")
    predecessor_hash = str(predecessor_hash or "")
    result = verify_chain(facility, hwm=hwm)
    for key in result.breaks:
        if key[0] == row_id and key in result.fingerprints and _same(result.fingerprints[key], fingerprint):
            reason = key[1]
            break
    else:
        raise _error("not_open")
    if not _same(result.predecessors[(row_id, reason)], predecessor_hash):
        raise _error("changed")

    facility_id = facility.pk if facility is not None else None
    try:
        with transaction.atomic():
            if connection.vendor == "postgresql":
                with connection.cursor() as cur:
                    cur.execute("SELECT set_config('lock_timeout', %s, true)", [LOCK_TIMEOUT])
                    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [advisory_lock_name(facility_id)])
            code = _changed_since_check(facility_id, row_id, _kind(reason), fingerprint, predecessor_hash)
            if code is not None:
                raise _error(code)
            return audit_event(
                AuditLog.Action.AUDIT_CHAIN_BREAK_ACKNOWLEDGED,
                user=user,
                facility=facility,
                target_type="AuditLog",
                target_id=row_id,
                detail={
                    "break_row_id": row_id,
                    "break_reason": reason,
                    "break_fingerprint": fingerprint,
                    "predecessor_hash": predecessor_hash,
                    "justification": text,
                },
                ip_address=ip_address,
            )
    except OperationalError as exc:
        if not _chain_busy(exc):
            raise
        raise ValidationError(
            _("Die Kette wird gerade geschrieben, bitte gleich erneut bestätigen."), code="busy"
        ) from exc
