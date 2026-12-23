"""Audit logging via Django auth signals."""

import logging
from contextlib import contextmanager
from ipaddress import ip_address

from django.conf import settings
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.db import Error, connection
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from core.models import AuditLog
from core.services.audit.detail_policy import validate_audit_detail

logger = logging.getLogger(__name__)


def _set_session_vars(facility, is_super_admin=False):
    """Setzt ``app.current_facility_id`` und ``app.is_super_admin`` fuer die
    laufende Postgres-Session.

    Notwendig fuer Auth-Signal-Handler (login/logout/login_failed): die
    feuern zwischen FacilityScopeMiddleware-Pre und -Post, in einem Request,
    der zu Beginn als ``anonymous`` registriert war (beide Settings='').
    Damit der nachfolgende ``AuditLog``-INSERT die RLS-WITH-CHECK-Policy
    erfuellt, muessen die Settings hier auf den jetzt bekannten User
    aktualisiert werden. Refs #863, #867.

    - ``facility=None`` (System-Event, NULL-AuditLog) -> facility_id=''.
      Der WITH-CHECK-Branch ``facility_id IS NULL`` (Migration 0083)
      greift dann.
    - ``is_super_admin=True`` -> ``app.is_super_admin='true'``. Der
      WITH-CHECK-Branch ``current_setting('app.is_super_admin', true) =
      'true'`` (Migration 0085) greift dann fuer non-NULL facility.
    """
    if connection.vendor != "postgresql":
        return
    facility_id = str(facility.pk) if facility is not None else ""
    is_super = "true" if is_super_admin else ""
    _write_session_vars(facility_id, is_super)


def _write_session_vars(facility_id, is_super):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT set_config('app.current_facility_id', %s, false), "
            "       set_config('app.is_super_admin', %s, false)",
            [facility_id, is_super],
        )


@contextmanager
def restored_session_vars():
    """End the block with the database context it began with, also after an error (Refs #3330).

    For code that takes over the context of an account nobody is signed in
    to: the rest of the request must not run with its facility or, for a
    system account, with its access to every facility. Blocks may be nested.

    Not for a block inside ``rls_bypass_for_read``: the value found there ends
    with the transaction, the one written back here would outlive it.
    """
    if connection.vendor != "postgresql":
        yield
        return
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT coalesce(current_setting('app.current_facility_id', true), ''), "
            "       coalesce(current_setting('app.is_super_admin', true), '')"
        )
        found = cursor.fetchone()
    try:
        yield
    except BaseException:
        try:
            _write_session_vars(*found)
        except Error:
            # The error of the block is the one to report. An aborted transaction
            # takes no statement, and its rollback restores the settings. Outside
            # a transaction the connection is lost; a new one has no context.
            if not connection.in_atomic_block:
                connection.close()
        raise
    _write_session_vars(*found)


def get_client_ip(request):
    """Extract the client IP from the request.

    Nutzt ``settings.TRUSTED_PROXY_HOPS`` für die Interpretation von
    ``X-Forwarded-For``:

    * ``0`` → ``REMOTE_ADDR`` direkt verwenden (spoofing-sicher).
    * ``N >= 1`` → den N-ten Eintrag von rechts aus ``X-Forwarded-For`` nehmen.
      Bei N=1 (Caddy-only) entspricht das ``split(",")[-1]``; bei N=2
      (z.B. CDN → Caddy) ``split(",")[-2]`` usw.

    Bei fehlendem oder ungültigem Hop wird ``REMOTE_ADDR`` zurückgegeben.
    """
    if request is None:
        return None

    trusted_hops = getattr(settings, "TRUSTED_PROXY_HOPS", 1)
    remote_addr = request.META.get("REMOTE_ADDR")

    if trusted_hops <= 0:
        return remote_addr

    forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
    if not forwarded_for:
        return remote_addr

    parts = [part.strip() for part in forwarded_for.split(",") if part.strip()]
    if len(parts) < trusted_hops:
        # Weniger Hops als erwartet — Header könnte unvollständig oder
        # manipuliert sein. Fallback auf REMOTE_ADDR.
        return remote_addr

    forwarded_ip = parts[-trusted_hops]
    try:
        address = ip_address(forwarded_ip)
    except ValueError:
        return remote_addr
    return remote_addr if getattr(address, "scope_id", None) else forwarded_ip


def client_ip_for_ratelimit(request):
    """Resolver für ``settings.RATELIMIT_IP_META_KEY`` (Security N1).

    ``django-ratelimit`` ``key="ip"`` liest ohne diesen Resolver ``REMOTE_ADDR``
    — hinter dem Caddy-Reverse-Proxy immer Caddys Container-IP, also EIN
    gemeinsamer Ratelimit-Eimer fürs ganze Internet (globaler Login-/Reset-DoS,
    zugleich keine echte Brute-Force-Isolierung pro IP). Wir leiten stattdessen
    die echte Client-IP über :func:`get_client_ip` ab (respektiert
    ``TRUSTED_PROXY_HOPS``, nutzt also NICHT den client-spoofbaren rohen
    ``X-Forwarded-For``). Rückgabe ist ein reiner IP-String; django-ratelimit
    maskiert ihn anschließend selbst auf ein ip_network.
    """
    ip = get_client_ip(request)
    if not ip:
        # Defensiv: django-ratelimit maskiert das Ergebnis in ein ip_network und
        # würde bei leerem Wert eine Exception werfen. REMOTE_ADDR ist hinter dem
        # Proxy stets gesetzt.
        ip = request.META.get("REMOTE_ADDR", "")
    return ip


@receiver(user_logged_in)
def on_user_logged_in(sender, request, user, **kwargs):
    """Start the authenticated audit scope at login."""
    facility = user.audit_facility
    _set_session_vars(facility, is_super_admin=user.is_super_admin)
    AuditLog.objects.create(
        facility=facility,
        user=user,
        action=AuditLog.Action.LOGIN,
        ip_address=get_client_ip(request),
    )


@receiver(user_logged_out)
def on_user_logged_out(sender, request, user, **kwargs):
    """End the authenticated audit scope at logout."""
    if user is None:
        return
    facility = user.audit_facility
    _set_session_vars(facility)
    AuditLog.objects.create(
        facility=facility,
        user=user,
        action=AuditLog.Action.LOGOUT,
        ip_address=get_client_ip(request),
    )
    # Nobody is signed in for the rest of the request (Refs #3330). Emptied, not
    # put back: the context found here belongs to the same account or, when the
    # session expires before ``FacilityScopeMiddleware``, to an earlier request.
    _set_session_vars(None)


@receiver(user_login_failed)
def on_user_login_failed(sender, credentials, request, **kwargs):
    """Record failed authentication and any system alarm in the same scope."""
    from core.models import User

    username = credentials.get("username", "")
    user = User.objects.select_related("facility").filter(username=username).first()
    facility = user.audit_facility if user else None
    if facility is None:
        logger.info("Failed login without facility", extra={"user_pk": user.pk} if user is not None else None)

    is_super = user is not None and user.is_super_admin
    # A failed attempt must not lend the target's privileges to the request.
    with restored_session_vars():
        _set_session_vars(facility, is_super_admin=is_super)
        AuditLog.objects.create(
            facility=facility,
            user=user,
            action=AuditLog.Action.LOGIN_FAILED,
            detail=validate_audit_detail(
                {"message": "Fehlgeschlagener Login-Versuch", "username": username},
                source="signals.on_user_login_failed",
            ),
            ip_address=get_client_ip(request),
        )
        if is_super:
            from core.services.compliance.breach_detection import record_super_admin_login_alarm

            record_super_admin_login_alarm(user)


# --- User-Model: Rollenwechsel + Deaktivierung ----------------------------
#
# Django-Admin mutiert User direkt (ohne Service). pre_save erfasst den alten
# Zustand; post_save diffed und schreibt bei echten Änderungen einen Audit-
# Eintrag. Wir setzen temporäre ``_audit_old_*``-Attribute auf der Instanz —
# die sind request-lokal und überleben nicht über den Signal-Fan-Out hinaus.
from core.models import User  # noqa: E402  (nach AppConfig.ready() geladen)
from core.signals._stored_account import values_to_overwrite  # noqa: E402

_AUDITED_COLUMNS = ("role", "is_active", "mfa_required", "can_confirm_deletion")


@receiver(pre_save, sender=User)
def _capture_old_user_state(sender, instance, update_fields=None, **kwargs):
    """Snapshot des alten User-Zustands, bevor save() den neuen Zustand schreibt.

    ``None`` means "not compared": a new account, or a column this ``save()``
    does not write (Refs #3356).
    """
    old = values_to_overwrite(instance, _AUDITED_COLUMNS, update_fields)
    for name in _AUDITED_COLUMNS:
        setattr(instance, f"_audit_old_{name}", old.get(name))


def _resolve_audit_actor(instance):
    """Handelnden Admin (Actor) fuer ziel-attribuierte User-Events aufloesen.

    Refs #1369: Der Admin wird ueber das transiente ``_audit_actor``-Attribut
    durchgereicht, das ``UserAdmin.save_model`` auf ``request.user`` setzt.
    Fehlt es (nicht request-getriebener ORM-Pfad: Management-Command, Service,
    Bootstrap, direkter ``save()``), gibt es keinen menschlichen Actor — der
    Eintrag wird als ``system`` markiert.

    Rueckgabe ``(actor, detail_attribution)``:

    * ``actor`` — die ``User``-Instanz (oder ``None``); wird als ``AuditLog.actor``
      gespeichert und (falls gesetzt) tamper-evident in die Hash-Kette gebunden.
    * ``detail_attribution`` — namens-erhaltende, ebenfalls gehashte Kopie fuers
      ``detail``: ``{"actor_id", "actor_username"}`` bei bekanntem Actor (bleibt
      lesbar, auch wenn der Admin spaeter geloescht wird und ``actor`` per
      ``SET_NULL`` auf NULL faellt), sonst ``{"system": True}`` als explizite
      Systemkennzeichnung.
    """
    actor = getattr(instance, "_audit_actor", None)
    if actor is None or getattr(actor, "pk", None) is None or not getattr(actor, "is_authenticated", False):
        return None, {"system": True}
    return actor, {"actor_id": actor.pk, "actor_username": actor.get_username()}


@receiver(post_save, sender=User)
def _log_user_role_or_deactivation(sender, instance, created, **kwargs):
    """Vergleicht alten und neuen User-Zustand; loggt Rollen-, Zugangs- und
    Deaktivierungsänderungen als eigene AuditLog-Einträge.

    Refs #1369: ``user`` traegt das **Ziel** (der veraenderte User), ``actor``
    den **handelnden Admin**. So attribuiert der immutable Log die Eskalation
    korrekt, statt so zu lesen, als haette das Ziel sich selbst das Flag gesetzt.
    """
    if created:
        # Refs #1871: request-getriebene Anlagen tragen ``_audit_actor`` aus
        # dem zentralen Zugangs-Service bzw. dem Django-Admin. Seed,
        # Bootstrap und Fixtures bleiben ohne Actor bewusst audit-frei.
        actor, attribution = _resolve_audit_actor(instance)
        if actor is not None:
            AuditLog.objects.create(
                facility=getattr(instance, "facility", None),
                user=instance,
                actor=actor,
                action=AuditLog.Action.USER_CREATED,
                target_type="User",
                target_id=str(instance.pk),
                detail=validate_audit_detail(
                    {
                        "new_role": instance.role,
                        "username": instance.username,
                        # The initial grant is part of the creation entry; later
                        # changes are logged as DELETION_CONFIRMER_CHANGED.
                        "can_confirm_deletion": bool(instance.can_confirm_deletion),
                        **attribution,
                    },
                    source="signals.USER_CREATED",
                ),
            )
        return
    old_role = getattr(instance, "_audit_old_role", None)
    old_is_active = getattr(instance, "_audit_old_is_active", None)
    old_mfa_required = getattr(instance, "_audit_old_mfa_required", None)
    update_fields = kwargs.get("update_fields")

    actor, attribution = _resolve_audit_actor(instance)

    if old_role is not None and old_role != instance.role:
        AuditLog.objects.create(
            facility=getattr(instance, "facility", None),
            user=instance,
            actor=actor,
            action=AuditLog.Action.USER_ROLE_CHANGED,
            target_type="User",
            target_id=str(instance.pk),
            detail=validate_audit_detail(
                {
                    "old_role": old_role,
                    "new_role": instance.role,
                    "username": instance.username,
                    **attribution,
                },
                source="signals.USER_ROLE_CHANGED",
            ),
        )

    if old_is_active is True and instance.is_active is False:
        AuditLog.objects.create(
            facility=getattr(instance, "facility", None),
            user=instance,
            actor=actor,
            action=AuditLog.Action.USER_DEACTIVATED,
            target_type="User",
            target_id=str(instance.pk),
            detail=validate_audit_detail(
                {"username": instance.username, **attribution},
                source="signals.USER_DEACTIVATED",
            ),
        )

    # Refs #2172: Der Admin-Einzel-Edit (save ohne update_fields) und der
    # einrichtungslose Bootstrap-super_admin verwenden denselben minimierten
    # Vertrag wie Zugänge-Fach-UI und Admin-Bulk-Aktion. Fach-UI und Bulk
    # speichern gezielt mit update_fields und schreiben bereits direkt samt IP;
    # sie dürfen hier keine zweite Zeile erhalten. Der Command-Sonderfall ist
    # anhand seiner invarianten Kombination (super_admin ohne Facility) sicher
    # vom facility-gebundenen Fach-UI-Pfad zu unterscheiden.
    is_system_super_admin_save = (
        update_fields is not None
        and "mfa_required" in update_fields
        and instance.is_super_admin
        and instance.facility_id is None
    )
    if (
        old_mfa_required is not None
        and old_mfa_required != instance.mfa_required
        and (update_fields is None or is_system_super_admin_save)
        and not getattr(instance, "_audit_skip_mfa_required", False)
    ):
        AuditLog.objects.create(
            facility=getattr(instance, "facility", None),
            user=instance,
            actor=actor,
            action=AuditLog.Action.USER_ACCESS_UPDATED,
            target_type="User",
            target_id=str(instance.pk),
            detail=validate_audit_detail(
                {
                    "changed_fields": ["mfa_required"],
                    "username": instance.username,
                    **attribution,
                },
                source="signals.USER_ACCESS_UPDATED",
            ),
        )

    # Refs #1053: Vergabe/Entzug des Rechts „Löschbestätigung" ist
    # forensisch relevant (kuratiert den Vier-Augen-Genehmiger-Pool).
    old_confirmer = getattr(instance, "_audit_old_can_confirm_deletion", None)
    if old_confirmer is not None and old_confirmer != instance.can_confirm_deletion:
        AuditLog.objects.create(
            facility=getattr(instance, "facility", None),
            user=instance,
            actor=actor,
            action=AuditLog.Action.DELETION_CONFIRMER_CHANGED,
            target_type="User",
            target_id=str(instance.pk),
            detail=validate_audit_detail(
                {
                    "old_value": old_confirmer,
                    "new_value": instance.can_confirm_deletion,
                    "username": instance.username,
                    **attribution,
                },
                source="signals.DELETION_CONFIRMER_CHANGED",
            ),
        )
