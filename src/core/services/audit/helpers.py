"""Zentrale Helper für AuditLog-Einträge.

Refs #630 (View-Helper) + #901 (typed Domain-Helper):
``AuditLog.objects.create(...)`` wurde an vielen Stellen direkt aufgerufen,
was uneinheitliche ``detail``-Schemata und hohe Schema-Änderungskosten
brachte. Dieser Modul bündelt alle Audit-Inserts in einer typisierten
API. Direkte Calls außerhalb von ``services/audit.py``,
``services/settings.py`` und ``signals/audit.py`` werden vom
Architekturtest (``TestAuditLogCreationAllowlist``) blockiert.

Jeder Schreibvorgang laeuft durch
:func:`core.services.audit.detail_policy.validate_audit_detail` — das
``detail`` darf nur Schluessel tragen, die dort mit Begruendung deklariert
sind (Datenminimierung im append-only Log, Refs #1944).

Übersicht der Helper:

- :func:`log_audit_event` — View-Kontext mit Request-Objekt.
- :func:`log_audit_after_read` — the same for lists that may read from a snapshot.
- :func:`audit_event` — Service-/Cron-Kontext ohne Request (alle Felder explizit).
- :func:`audit_client_event` — Client-CRUD-Events (CLIENT_CREATE, STAGE_CHANGE, …).
- :func:`audit_retention_decision` — Retention-Proposals, Legal Holds,
  Enforcement-Bulk, Anonymisierung.
- :func:`audit_security_violation` — File-Vault-/Breach-Detection-Findings.
- :func:`audit_system_view` — Super-Admin-/System-Views (facility=None).

Beispiele:

    from core.models import AuditLog
    from core.services.audit import log_audit_event, audit_client_event

    # View-Kontext (Request vorhanden)
    log_audit_event(request, AuditLog.Action.EXPORT, target_obj=client)

    # Service-Kontext (kein Request)
    audit_client_event(client, user, AuditLog.Action.CLIENT_UPDATE,
                       changed_fields=["data_json"])
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from typing import Any
from uuid import UUID

from core.services.audit.detail_policy import validate_audit_detail

_UNSET: Any = object()


def log_audit_event(
    request,
    action: str,
    target_obj: Any = None,
    *,
    target_type: str | None = None,
    target_id: str | None = None,
    detail: dict | None = None,
    user: Any = _UNSET,
    facility: Any = _UNSET,
    actor: Any = None,
    refused_login: bool = False,
):
    """Erzeugt einen AuditLog-Eintrag aus einem View-Request.

    ``target_obj`` liefert ``target_type`` (Klassenname) und ``target_id``
    (stringified PK). Über die Keyword-Args ``target_type`` / ``target_id``
    lässt sich das überschreiben (z.B. "Client-JSON" statt "Client").

    ``facility`` wird aus ``request.current_facility`` gezogen (gesetzt durch
    :class:`FacilityScopeMiddleware`), ``user`` aus ``request.user`` (None
    für anonyme Requests), ``ip_address`` aus
    :func:`core.signals.audit.get_client_ip`.

    Für Pre-Auth-Flows (Login-Lockout, Password-Reset) lassen sich ``user``
    und ``facility`` explizit übergeben — z.B. um den **gefundenen** User
    statt ``request.user`` (anonym) zu loggen. ``None`` ist ein gültiger
    Override-Wert; nur wenn das Argument weggelassen wird, fällt der
    Helper auf den Request zurück. Der Helper synct dabei die
    RLS-Session-GUCs auf den übergebenen Kontext (Review R3) and puts the
    context it found back afterwards (Refs #3330).

    ``refused_login`` is for the login forms alone. A signed-in session can
    post them for an account of another facility; the refusal is an event of
    that account, as from an anonymous request. Every other entry of a
    signed-in request keeps the context of the session, so that row-level
    security refuses one that names the wrong facility.
    """
    # Lazy-Imports, um Zirkularitäten mit ``core.models`` zu vermeiden.
    from core.models import AuditLog
    from core.signals.audit import _set_session_vars, get_client_ip, restored_session_vars

    if target_obj is not None:
        if target_type is None:
            target_type = target_obj.__class__.__name__
        if target_id is None:
            target_id = str(target_obj.pk)

    has_override = user is not _UNSET or facility is not _UNSET

    if user is _UNSET:
        user = request.user if getattr(request.user, "is_authenticated", False) else None
    if facility is _UNSET:
        facility = getattr(request, "current_facility", None)

    # Security R3: Pre-Auth-Flows (Login-Lockout, Password-Reset) uebergeben
    # ``facility``/``user`` explizit, waehrend FacilityScopeMiddleware die
    # Session-GUCs fuer den anonymen Request auf '' gesetzt hat. Unter der
    # NOBYPASSRLS-App-Rolle wuerde der INSERT sonst die WITH-CHECK-Policy
    # (Migration 0085) verletzen und der Ketten-Vorgaenger-Read (chain.py)
    # saehe null Zeilen. GUCs daher vor dem Write auf den Ziel-Kontext
    # syncen — exakt wie signals.audit.on_user_login_failed.
    pre_auth = has_override and not getattr(request.user, "is_authenticated", False)
    foreign_context = pre_auth or refused_login
    with restored_session_vars() if foreign_context else nullcontext():
        if foreign_context:
            _set_session_vars(facility, is_super_admin=bool(getattr(user, "is_super_admin", False)))
        return AuditLog.objects.create(
            facility=facility,
            user=user,
            actor=actor,
            action=action,
            target_type=target_type or "",
            target_id=target_id or "",
            detail=validate_audit_detail(detail, source=f"log_audit_event({action})") or {},
            ip_address=get_client_ip(request),
        )


def log_audit_after_read(request, action: str, *, detail: dict) -> None:
    """Write an entry about a list now or, inside :func:`audits_after_read`, at its end."""
    pending = getattr(request, "audits_after_read", None)
    if pending is None:
        log_audit_event(request, action, detail=detail)
    else:
        pending.append((action, detail))


@contextmanager
def audits_after_read(request):
    """Hold back the entries of :func:`log_audit_after_read` until the block has ended.

    Put it around a database snapshot. The snapshot hides the entries other
    sessions commit meanwhile; an entry written in there would link to an
    outdated predecessor and fork the hash chain of the facility (Refs #3354).
    A block that fails writes nothing.
    """
    request.audits_after_read = pending = []
    try:
        yield
    finally:
        request.audits_after_read = None
    for action, detail in pending:
        log_audit_event(request, action, detail=detail)


def audit_event(
    action: str,
    *,
    user,
    facility,
    actor=None,
    target_obj: Any = None,
    target_type: str | None = None,
    target_id: str | UUID | None = None,
    detail: dict | None = None,
    ip_address: str | None = None,
):
    """Erzeugt einen AuditLog-Eintrag im Service-/Cron-Kontext ohne Request.

    Refs #901: spiegelt :func:`log_audit_event` für Stellen ohne Request-
    Objekt — alle Felder müssen explizit übergeben werden, kein Fallback
    auf Middleware-Attribute. ``user=None`` und ``facility=None`` sind
    legitim (Cron-Pfade, System-Events). ``actor`` bezeichnet optional die
    handelnde Person, wenn ``user`` das Ziel des Ereignisses ist.

    ``target_obj`` ist die kanonische Quelle für ``target_type`` /
    ``target_id``; explizite ``target_type`` / ``target_id`` überschreiben
    nur, was übergeben wird.
    """
    from core.models import AuditLog

    if target_obj is not None:
        if target_type is None:
            target_type = target_obj.__class__.__name__
        if target_id is None:
            target_id = str(target_obj.pk)

    return AuditLog.objects.create(
        facility=facility,
        user=user,
        actor=actor,
        action=action,
        target_type=target_type or "",
        target_id=str(target_id) if target_id is not None else "",
        detail=validate_audit_detail(detail, source=f"audit_event({action})") or {},
        ip_address=ip_address or "",
    )


def audit_client_event(client, user, action: str, **detail):
    """Erzeugt einen Client-scoped AuditLog-Eintrag.

    Für CRUD- und Stage-Events am ``Client``-Aggregat (z.B.
    ``CLIENT_CREATE``, ``CLIENT_UPDATE``, ``STAGE_CHANGE``,
    ``CLIENT_SOFT_DELETED``, ``CLIENT_RESTORED``, ``CLIENT_ANONYMIZED``).
    ``facility`` wird aus ``client.facility`` gelesen. ``target_type`` ist
    fix ``"Client"``. ``user=None`` ist legitim für anonymisierungs- oder
    Cron-Pfade.

    Refs #901.
    """
    return audit_event(
        action,
        user=user,
        facility=client.facility,
        target_type="Client",
        target_id=str(client.pk),
        detail=detail or None,
    )


def audit_retention_decision(
    facility,
    *,
    target_type: str,
    action: str,
    category: str,
    target_id=None,
    user=None,
    **detail,
):
    """Erzeugt einen Retention-Audit-Eintrag.

    Für Retention-Proposal-Entscheidungen (approve/defer/reject/auto/
    reactivate), Legal-Hold-Anlage und -Dismiss, Enforcement-Bulk-
    Operationen und Anonymisierungs-Runs. ``action`` ist meist
    ``AuditLog.Action.DELETE`` oder ``LEGAL_HOLD``. ``category`` erzwingt
    semantische Differenzierung (z.B. ``retention_approved``,
    ``legal_hold_created``, ``client_anonymized``). ``user=None`` und
    ``target_id=None`` sind legitim für Cron-/Bulk-Pfade.

    Refs #901.
    """
    payload = {"category": category}
    payload.update(detail)
    return audit_event(
        action,
        user=user,
        facility=facility,
        target_type=target_type,
        target_id=target_id,
        detail=payload,
    )


def audit_security_violation(
    facility,
    user,
    *,
    target_type: str,
    target_id=None,
    reason: str,
    **detail,
):
    """Erzeugt einen ``SECURITY_VIOLATION``-Audit-Eintrag.

    Für File-Vault-Verstöße (Virus, Extension-Allowlist, MIME-Mismatch)
    und Breach-Detection-Findings. ``action`` ist fix
    ``AuditLog.Action.SECURITY_VIOLATION``. ``reason`` ist Pflicht und
    landet in ``detail['reason']``. ``user`` und ``target_id`` dürfen
    ``None`` sein, wenn z.B. eine Datei vor User-Zuordnung scheitert.

    Refs #901.
    """
    from core.models import AuditLog

    payload = {"reason": reason}
    payload.update(detail)
    return audit_event(
        AuditLog.Action.SECURITY_VIOLATION,
        user=user,
        facility=facility,
        target_type=target_type,
        target_id=target_id,
        detail=payload,
    )


def audit_system_view(
    request,
    action: str,
    *,
    target_type: str = "",
    target_id=None,
    **detail,
):
    """Erzeugt einen System-View-Audit-Eintrag (super-admin-only).

    Refs #901: ``facility=None`` (system-wide, kein Mandantenkontext),
    ``user`` und ``ip_address`` aus dem Request. ``target_type`` /
    ``target_id`` referenzieren die betroffene Ressource (z.B.
    ``"User"`` + uuid bei Lockout-Management).

    Verwendung in ``views/system.py`` (Dashboard, Audit-Export,
    Lockouts, Maintenance, …).
    """
    from core.signals.audit import get_client_ip

    return audit_event(
        action,
        user=request.user if getattr(request.user, "is_authenticated", False) else None,
        facility=None,
        target_type=target_type,
        target_id=target_id,
        detail=detail or None,
        ip_address=get_client_ip(request),
    )


def audit_admin_view(
    request,
    target_obj: Any = None,
    *,
    target_type: str | None = None,
    target_id: str | None = None,
    **detail,
):
    """Auditiert einen facility-übergreifenden PII-Read im Django-Admin.

    Refs #1341 (AUTHZ-2): Dünner Wrapper um :func:`audit_system_view` — leitet
    ``target_type`` / ``target_id`` aus ``target_obj`` ab (falls übergeben) und
    schreibt einen ``SYSTEM_VIEW``-Eintrag (``facility=None``). Für den
    Changelist-Sammel-Audit wird ``target_obj`` weggelassen und ``target_type``
    (Model-Name) explizit gesetzt.

    Verwendung ausschließlich aus :class:`core.admin.mixins.AdminReadAuditMixin`;
    der Aufrufer setzt vorher die RLS-Session-GUCs (facility=NULL /
    is_super_admin=true).
    """
    from core.models import AuditLog

    if target_obj is not None:
        if target_type is None:
            target_type = target_obj.__class__.__name__
        if target_id is None:
            target_id = str(target_obj.pk)

    return audit_system_view(
        request,
        AuditLog.Action.SYSTEM_VIEW,
        target_type=target_type or "",
        target_id=target_id,
        **detail,
    )
