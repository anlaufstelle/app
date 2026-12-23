"""Custom User model with 5 roles."""

import base64
import secrets
from contextlib import contextmanager
from contextvars import ContextVar

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import hashers
from django.contrib.auth.models import AbstractUser
from django.db import DatabaseError, models, transaction
from django.utils.crypto import get_random_string, salted_hmac
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _

from core.modules import facility_features

# Sign-in attempts against a hash replaced concurrently before failing closed.
REHASH_ATTEMPTS = 3

# While set, a successful password check does not store an upgraded hash yet;
# the login form applies it only once the login is allowed (Refs #3232).
_DEFER_REHASH: ContextVar[bool] = ContextVar("defer_password_rehash", default=False)


@contextmanager
def deferred_password_rehash():
    """Check passwords without upgrading the stored hash inside this block.

    A refused login (lock, archived facility, missing admin access) must not
    change the hash: the change would end the account's sessions and reset
    links and so reveal that the password was right. Once the login is
    allowed, call ``User.apply_deferred_rehash`` and refuse the login when it
    returns ``False``; on a refused login call
    ``User.discard_deferred_rehash``.
    """
    token = _DEFER_REHASH.set(True)
    try:
        yield
    finally:
        _DEFER_REHASH.reset(token)


class SessionRevocationError(Exception):
    """The account's sessions could not be revoked; nothing was changed."""


class User(AbstractUser):
    """Custom User for Anlaufstelle with role and facility assignment."""

    # Marks a password hash wrapped by ``revoke_sessions``; no hasher uses it.
    SESSION_REVOCATION_PREFIX = "revoked$"

    class Role(models.TextChoices):
        # Refs #867: super_admin operiert installation-weit (Persona Jonas);
        # facility_admin (frueher 'admin') ist auf eine Einrichtung beschraenkt.
        SUPER_ADMIN = "super_admin", _("Systemadministration")
        FACILITY_ADMIN = "facility_admin", _("Anwendungsbetreuung")
        LEAD = "lead", _("Leitung")
        STAFF = "staff", _("Fachkraft")
        ASSISTANT = "assistant", _("Assistenz")

    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.STAFF,
        verbose_name=_("Rolle"),
    )
    facility = models.ForeignKey(
        "core.Facility",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="users",
        verbose_name=_("Einrichtung"),
    )
    display_name = models.CharField(
        max_length=100,
        blank=True,
        verbose_name=_("Anzeigename"),
    )
    phone = models.CharField(
        max_length=50,
        blank=True,
        verbose_name=_("Telefon"),
    )
    notes = models.TextField(
        blank=True,
        verbose_name=_("Notizen"),
    )
    must_change_password = models.BooleanField(
        default=False,
        verbose_name=_("Passwort muss geändert werden"),
    )
    mfa_required = models.BooleanField(
        default=False,
        verbose_name=_("2FA erforderlich"),
        help_text=_(
            "Wenn aktiv, muss der Nutzer ein TOTP-Gerät einrichten, bevor er die "
            "Anwendung weiter nutzen kann. Wird automatisch gesetzt, wenn die "
            "Einrichtung 2FA für alle verlangt."
        ),
    )
    mfa_setup_deadline = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Frist für 2FA-Einrichtung"),
        help_text=_(
            "Ende der Übergangsfrist, bis zu der ein rollen-erzwungener Nutzer "
            "die Zwei-Faktor-Authentifizierung einrichten muss. Wird beim ersten "
            "Login auf 30 Tage gesetzt; nach Ablauf ist der Zugang bis zur "
            "Einrichtung gesperrt (Refs #689)."
        ),
    )
    mfa_backup_recovery_digest = models.CharField(max_length=64, blank=True, default="", editable=False)
    mfa_backup_recovery_expires_at = models.DateTimeField(null=True, editable=False)
    preferred_language = models.CharField(
        max_length=5,
        choices=settings.LANGUAGES,
        default=settings.LANGUAGE_CODE,
        verbose_name=_("Bevorzugte Sprache"),
    )
    show_quick_exit_button = models.BooleanField(default=True, db_default=True)
    can_confirm_deletion = models.BooleanField(
        default=False,
        verbose_name=_("Löschbestätigung"),
        help_text=_(
            "Darf Löschanträge als zweite Person genehmigen (Vier-Augen-"
            "Prinzip). Rollenunabhängig vergebbar, damit auch bei einer "
            "einzelnen Leitung ein Genehmiger verfügbar ist. Eigene "
            "Anträge bleiben ausgeschlossen."
        ),
    )
    offline_key_salt = models.CharField(
        max_length=32,
        blank=True,
        default="",
        verbose_name=_("Offline-Schlüssel-Salt"),
        help_text=_(
            "Base64URL-Salt für die client-seitige PBKDF2-Ableitung. "
            "Lazy generiert beim ersten Salt-Endpoint-Aufruf, "
            "rotiert bei Passwort-Änderung."
        ),
    )

    # Keyed hash of the ban list this user hid in the Zeitstrom; empty = details shown.
    # See ``core.services.system.ban_details``. A user belongs to one facility.
    ban_details_fingerprint = models.CharField(
        max_length=64,
        blank=True,
        default="",
        editable=False,
    )

    class Meta:
        verbose_name = _("Benutzer")
        verbose_name_plural = _("Benutzer")

    def __str__(self):
        return self.display_name or self.get_full_name() or self.username

    def save(self, *args, **kwargs):
        """Store the account together with what follows from the change (Refs #3356).

        The receivers in ``core.signals`` compare with the stored row, write the
        audit entry and end the offline access. In one transaction nobody else
        changes the row after the comparison, and none of the three is missing.
        """
        with transaction.atomic(savepoint=False):
            super().save(*args, **kwargs)

    def _revoked_password_hash(self) -> str | None:
        """The current password hash inside a revocation wrapper, else None."""
        if not (self.password or "").startswith(self.SESSION_REVOCATION_PREFIX):
            return None
        return self.password.split("$", 2)[-1]

    def revoke_sessions(self) -> None:
        """Make every existing session of this account invalid (Refs #2469).

        Django signs a session out at its next request when its stored auth
        hash no longer matches ``get_session_auth_hash()``. A fresh revision
        changes that HMAC for every session of the account at once, unlike
        ``flush_user_sessions``, which has to decode the session table
        (no user index) and stops at
        ``OFFLINE_REVOCATION_SESSION_SCAN_LIMIT``.

        The password stays valid inside ``revoked$<revision>$<hash>``. The
        revision is the session-HMAC basis and survives inner-hash upgrades;
        each revocation replaces it. A real password change replaces the entire
        value, so it also invalidates every session. Unusable passwords get a
        fresh unusable value.

        Only the instance changes; the caller persists ``password``. Raises
        ``SessionRevocationError`` when the wrapped hash does not fit the
        column, so a caller can refuse instead of leaving sessions alive.
        """
        if not self.has_usable_password():
            self.set_unusable_password()
            return
        inner = self._revoked_password_hash()
        if inner is None:
            inner = self.password or ""
        wrapped = f"{self.SESSION_REVOCATION_PREFIX}{get_random_string(12)}${inner}"
        if len(wrapped) > (getattr(self._meta.get_field("password"), "max_length", None) or 0):
            raise SessionRevocationError("The password hash is too long to revoke the sessions of this account.")
        self.password = wrapped

    def _get_session_auth_hash(self, secret=None):
        """Keep a revoked account's revision stable across password rehashes.

        Never use the inner hash as the session basis: that would revive
        sessions issued before revocation. Real password changes replace the
        wrapper; repeated revocations replace its revision (Refs #2640).
        Django's fallback-secret path calls this method too.
        """
        if self._revoked_password_hash() is None:
            return super()._get_session_auth_hash(secret=secret)
        revision = self.password.split("$", 2)[1]
        return salted_hmac(
            "core.models.User.mfa_session_revision",
            revision,
            secret=secret,
            algorithm="sha256",
        ).hexdigest()

    def check_password(self, raw_password, *, rehash=True):
        """Verify and upgrade only the stored hash that was actually checked.

        A revocation wrapper is permanent until the next password change.
        Upgrades replace its inner hash while retaining the session revision.
        Compare-and-swap prevents an upgrade from undoing a concurrent reset;
        even without an upgrade a wrapped hash is rechecked against storage.
        Inside ``deferred_password_rehash`` that storage step waits for
        ``apply_deferred_rehash``, whose result then decides the login.
        """
        for _attempt in range(REHASH_ATTEMPTS):
            verified = self.password
            inner = self._revoked_password_hash()
            valid, outdated = hashers.verify_password(raw_password, verified if inner is None else inner)
            if not valid or self.pk is None or not rehash:
                return valid
            if inner is None and not outdated:
                return True
            if _DEFER_REHASH.get():
                # Only the storage step waits; see deferred_password_rehash.
                self._deferred_rehash = (raw_password, verified, outdated)
                return True
            stored = self._store_checked_password(raw_password, verified, outdated)
            if stored is True:
                return True
            if stored is None:
                return False
            self.password = stored
        return False

    def _store_checked_password(self, raw_password, verified, outdated):
        """Store the upgrade of ``verified`` or confirm it is still current.

        Returns ``True`` on success; otherwise the hash now stored (``None``
        if the account is gone), which the caller has to verify again.
        """
        accounts = type(self)._base_manager.using(self._state.db)
        if not outdated:
            if accounts.filter(pk=self.pk, password=verified).exists():
                return True
        else:
            fresh = hashers.make_password(raw_password)
            if verified.startswith(self.SESSION_REVOCATION_PREFIX):
                revision = verified.split("$", 2)[1]
                fresh = f"{self.SESSION_REVOCATION_PREFIX}{revision}${fresh}"
                if len(fresh) > self._meta.get_field("password").max_length:
                    raise SessionRevocationError("The upgraded password hash does not fit the revocation wrapper.")
            if accounts.filter(pk=self.pk, password=verified).update(password=fresh) == 1:
                self.password = fresh
                return True
        return accounts.filter(pk=self.pk).values_list("password", flat=True).first()

    def apply_deferred_rehash(self) -> bool:
        """Finish the password check held back by ``deferred_password_rehash``.

        Returns whether the password is still valid. ``False`` means it changed
        after the check, so the caller must refuse the login. The password is
        removed from the instance either way.
        """
        deferred = self.__dict__.pop("_deferred_rehash", None)
        if deferred is None:
            return True
        raw_password, verified, outdated = deferred
        stored = self._store_checked_password(raw_password, verified, outdated)
        if stored is True:
            return True
        if stored is None:
            return False
        self.password = stored
        return self.check_password(raw_password)

    def discard_deferred_rehash(self) -> None:
        """Drop a held-back check of a refused login, with its password."""
        self.__dict__.pop("_deferred_rehash", None)

    async def acheck_password(self, raw_password):
        return await sync_to_async(self.check_password)(raw_password)

    @property
    def is_super_admin(self):
        return self.role == self.Role.SUPER_ADMIN

    @property
    def audit_facility(self):
        """Own authentication events belong to the system chain for every system admin."""
        return None if self.is_super_admin else self.facility

    @property
    def is_facility_admin(self):
        return self.role == self.Role.FACILITY_ADMIN

    @property
    def is_lead_or_admin(self):
        return self.role in (self.Role.FACILITY_ADMIN, self.Role.LEAD)

    @property
    def is_staff_or_above(self):
        return self.role in (self.Role.FACILITY_ADMIN, self.Role.LEAD, self.Role.STAFF)

    @property
    def is_assistant_or_above(self):
        return self.role in (self.Role.FACILITY_ADMIN, self.Role.LEAD, self.Role.STAFF, self.Role.ASSISTANT)

    @property
    def sees_arbeitszentrale(self):
        """Navigation gate for ``/`` and ``/start/`` (rule N3, Refs #1813, concept #1801).

        The lead work centre uses the same address as the operational start
        page.
        """
        return self.role == self.Role.LEAD

    @property
    def sees_operational_dashboard(self):
        return self.role in (self.Role.STAFF, self.Role.ASSISTANT, self.Role.FACILITY_ADMIN)

    @cached_property
    def has_open_deletion_requests(self):
        """True, wenn diese Person einen noch offenen Löschantrag gestellt hat.

        Refs #1736 (B): Rückkanal für die Antragstellerin. Ohne ihn verschwand
        ein gestellter Antrag für sie spurlos — die Löschanträge-Liste war auf
        Leitung/Admin bzw. Genehmiger:innen gegated.

        ``cached_property`` (Refs #1755, Perf): Beide Navigationsleisten
        (_navigation_desktop/_mobile) werten das Gate auf JEDER Seite aus — für
        Fachkraft/Assistenz (ohne is_lead_or_admin/can_confirm_deletion) lief so
        pro Request ein ungecachtes ``EXISTS`` **doppelt**. Die Nav teilt sich
        eine Request-``User``-Instanz, der Cache reduziert das auf eine Query.
        Ein Löschantrag wird per POST-Redirect-GET gestellt (``ClientDelete
        RequestView`` → ``redirect`` auf die Detailseite) — die Folge-Seite lädt
        eine frische Instanz, es gibt also kein Stale-Read nach dem Schreiben.
        """
        from core.models.workitem import DeletionRequest

        if self.facility_id is None:
            return False
        return DeletionRequest.objects.filter(
            facility_id=self.facility_id,
            requested_by=self,
            status=DeletionRequest.Status.PENDING,
        ).exists()

    @property
    def can_access_deletion_requests(self):
        """Gate für die Löschanträge-Liste — Navigation UND View teilen es.

        Refs #1053 (Genehmiger-Pool), #1736 (B): Vorher gateten Navigation
        (``is_lead_or_admin``) und View (``DeletionRequestListAccessMixin``)
        unterschiedlich; Träger:innen des Rechts „Löschbestätigung" ohne
        Leitungsrolle fanden den Einstieg nur per Direkt-URL. Die
        Reihenfolge der Prüfungen ist bewusst: die beiden Feld-/Rollen-
        Bedingungen kosten keine Query, der Antragsteller-Zweig eine.
        """
        if self.is_lead_or_admin or self.can_confirm_deletion:
            return True
        return self.has_open_deletion_requests

    @property
    def sees_all_deletion_requests(self):
        """True, wenn die Löschanträge-Liste ALLE Anträge zeigen darf.

        Refs #1736 (B): Wer nur wegen eines eigenen offenen Antrags Zugang
        hat, sieht ausschließlich die eigenen Anträge — die Liste ist sonst
        eine Fremd-PII-Fläche (Begründungen, Ziel-Pseudonyme).
        """
        return self.is_lead_or_admin or self.can_confirm_deletion

    @property
    def has_confirmed_totp_device(self):
        """True when the user has at least one confirmed TOTP device."""
        # App-weit laeuft der TOTP-Zugriff ueber das Proxy-Modell mit at-rest
        # verschluesseltem Secret (Refs #1362); ``exists()`` liest kein Secret,
        # die Wahl ist reine Konsistenz.
        from core.models.mfa import EncryptedTOTPDevice

        return EncryptedTOTPDevice.objects.filter(user=self, confirmed=True).exists()

    @property
    def has_confirmed_webauthn_device(self):
        """True when the user has at least one confirmed WebAuthn credential (Passkey).

        Passkeys sind django-otp-Devices (ADR-032, Refs #1492); ``confirmed=True``
        markiert ein einsatzbereites Credential (bei der Registrierung ueber die
        bereits verifizierte Session sofort gesetzt).
        """
        from django_otp_webauthn.models import WebAuthnCredential

        return WebAuthnCredential.objects.filter(user=self, confirmed=True).exists()

    @property
    def has_confirmed_mfa_device(self):
        """True when the user has ANY confirmed second factor (TOTP oder Passkey).

        Methoden-uebergreifendes Praedikat (ADR-032, Refs #1492): loest das
        TOTP-spezifische ``has_confirmed_totp_device`` in MFA-Enforcement und
        Verify-Flow ab, sodass ein Passkey als vollwertiger zweiter Faktor zaehlt.
        Passkeys werden nur ZUSAETZLICH zu einem TOTP-Geraet vergeben (der
        Backup-Code-Recovery-Anker haengt an der TOTP-Einrichtung), daher
        impliziert ein Passkey in der Praxis stets auch ein TOTP-Geraet.
        """
        return self.has_confirmed_totp_device or self.has_confirmed_webauthn_device

    @cached_property
    def facility_features(self):
        return facility_features(self.facility)

    @property
    def mfa_enforced_deliberately(self):
        """MFA-Zwang aus einer bewussten Einzel-/Einrichtungsentscheidung.

        ``mfa_required`` (per Admin-Aktion/Invite/create_super_admin gesetzt) und
        das facility-weite Flag ``mfa_enforced_facility_wide`` greifen OHNE
        Grace-Frist — der Zwang wurde bewusst und gezielt aktiviert, ein
        sofortiger Setup-Redirect ist gewollt (Refs #689).
        """
        if self.mfa_required:
            return True
        facility = self.facility
        if facility is None:
            return False
        try:
            return bool(facility.settings.mfa_enforced_facility_wide)
        except facility._meta.model.settings.RelatedObjectDoesNotExist:
            return False

    @property
    def mfa_enforced_by_role_immediate(self):
        """SOFORT greifender Rollen-Zwang (Refs #1019).

        Die in ``settings.MFA_ENFORCED_ROLES_IMMEDIATE`` gefuehrten Rollen
        (Default super_admin/facility_admin) erzwingen MFA OHNE Grace-Frist — ein
        solcher Account ohne zweiten Faktor wird von der
        ``MFAEnforcementMiddleware`` sofort auf ``/mfa/setup/`` geleitet.
        Greift nur bei aktivem ``MFA_ENFORCE_PRIVILEGED_ROLES`` (nur Produktion —
        dev/test/e2e/demo bleiben bewusst MFA-frei).
        """
        return settings.MFA_ENFORCE_PRIVILEGED_ROLES and self.role in settings.MFA_ENFORCED_ROLES_IMMEDIATE

    @property
    def mfa_enforced_by_role_grace(self):
        """Rollen-Zwang MIT 30-Tage-Grace-Frist (Refs #689/#1639).

        Die in ``settings.MFA_ENFORCED_ROLES_GRACE`` gefuehrten Rollen (Default
        lead/staff/assistant) erzwingen MFA ueber ihre Rolle, aber erst nach
        Ablauf der Setup-Frist (Durchsetzung in ``MFAEnforcementMiddleware``),
        damit Bestandsnutzer nicht ausgesperrt werden. Greift nur bei aktivem
        ``MFA_ENFORCE_PRIVILEGED_ROLES``.
        """
        return settings.MFA_ENFORCE_PRIVILEGED_ROLES and self.role in settings.MFA_ENFORCED_ROLES_GRACE

    @property
    def mfa_enforced_by_role(self):
        """Rollen-Default-Enforcement gesamt (sofort ODER grace-behaftet).

        Vereint ``mfa_enforced_by_role_immediate`` (A3.1, Refs #1019) und
        ``mfa_enforced_by_role_grace`` (Refs #689) fuer Konsumenten, die nur
        wissen muessen OB die Rolle MFA erzwingt (z.B. ``is_mfa_enforced``).
        WANN der Zwang greift — sofort vs. nach Grace-Frist — entscheidet die
        ``MFAEnforcementMiddleware`` ueber die beiden Teil-Properties.
        """
        return self.mfa_enforced_by_role_immediate or self.mfa_enforced_by_role_grace

    @property
    def is_mfa_enforced(self):
        """True if the user ultimately requires 2FA (deliberate OR role-based).

        Contract unveraendert (genutzt u.a. in ``MFASettingsView`` und
        ``MFADisableView``): sagt, ob 2FA fuer diesen Nutzer verpflichtend IST.
        WANN der Zwang greift — sofort (bewusst) vs. nach Grace-Frist (Rolle) —
        entscheidet die Middleware ueber die beiden Teil-Properties.
        """
        return self.mfa_enforced_deliberately or self.mfa_enforced_by_role

    def ensure_offline_key_salt(self) -> str:
        """Return the user's offline salt, lazily generating one on first access.

        Base64URL-Salt (16 Byte Entropie aus ``secrets.token_bytes``, padding-frei)
        fuer die client-seitige PBKDF2-Ableitung des AES-GCM-256-Session-Keys.
        Der Salt wird nicht rotiert ausser bei Passwort-Aenderung (gesetzt in
        ``CustomPasswordChangeView.form_valid``), damit ein aktiver Session-Tab
        nach Reload denselben Key re-derivieren kann.

        Refs #958 — ersetzt den frueheren ``services/offline_keys``-Service.

        Refs #1968: die Erstvergabe ist ein atomares Compare-and-set. Der
        Endpunkt ``OfflineKeySaltView`` ist POST-only und wird direkt nach dem
        Login gerufen — zwei Tabs genuegen fuer zwei gleichzeitige Erstabrufe.
        Ein Check-generate-save-Muster wuerfelte dabei zwei Salts, der zweite
        ``save`` gewann, und der Client mit dem ersten Salt leitete einen
        Schluessel ab, der zu nichts mehr passte. Das ``filter(...).update()``
        (Muster analog ``services.security.credentials.rotate_offline_salt``)
        laesst nur den ersten Schreiber gewinnen; der zweite liest per
        ``refresh_from_db`` den bereits vergebenen Wert nach und liefert ihn
        zurueck — beide Tabs leiten denselben Schluessel ab.

        Zugesichert bleibt dabei: der Rueckgabewert ist NIE leer. Bleibt der
        Schreibvorgang wirkungslos und steht in der Datenbank weiterhin kein
        Salt, wirft die Methode ``DatabaseError`` — so wie es das ersetzte
        ``save(update_fields=[...])`` tat. Sonst antwortete
        ``OfflineKeySaltView`` mit ``{"salt": ""}`` und der Client leitete
        seinen Offline-Schluessel aus einem leeren Salt ab.
        """
        if self.offline_key_salt:
            return self.offline_key_salt
        candidate = base64.urlsafe_b64encode(secrets.token_bytes(16)).decode().rstrip("=")
        # Die WHERE-Bedingung auf den leeren Salt macht den Schreibvorgang zum
        # Compare-and-set: unter READ COMMITTED blockiert der zweite UPDATE bis
        # zum Commit des ersten und trifft danach keine Zeile mehr.
        type(self).objects.filter(pk=self.pk, offline_key_salt="").update(offline_key_salt=candidate)
        self.refresh_from_db(fields=["offline_key_salt"])
        if not self.offline_key_salt:
            # Compare-and-set wirkungslos UND weiterhin Leerwert in der DB: der
            # Aufrufer bekaeme ``{"salt": ""}`` zurueck und leitete seinen
            # Offline-Schluessel aus einem leeren Salt ab. Heute unerreichbar
            # (auf ``core_user`` liegt keine RLS-Policy), aber das ersetzte
            # ``save(update_fields=[...])`` war in genau dieser Lage fail-loud
            # (``DatabaseError``) — die Zusage "liefert immer einen nicht-leeren
            # Salt" darf nicht still an einer kuenftigen Policy-/Grant-Aenderung
            # brechen.
            raise DatabaseError(
                "Offline-Salt konnte nicht vergeben werden: der Schreibvorgang traf keine Zeile "
                f"und in der Datenbank steht weiterhin kein Salt (Nutzer pk={self.pk})."
            )
        return self.offline_key_salt


def mfa_enforced_roles():
    """Gesamtmenge aller rollen-erzwungenen MFA-Rollen (sofort + grace).

    EINE gemeinsame Quelle fuer Konsumenten, die nur die Rollenmenge brauchen
    (z.B. die Compliance-Quote ``compliance.mfa._mfa_checks``, Refs #1478/COD-12).
    Die beiden Teilmengen sind per Setting konfigurierbar (Refs #1639):
    ``MFA_ENFORCED_ROLES_IMMEDIATE`` (sofort, Refs #1019) und
    ``MFA_ENFORCED_ROLES_GRACE`` (nach der 30-Tage-Grace-Frist, Refs #689).
    OB sofort oder erst nach der Frist erzwungen wird, entscheidet die
    ``MFAEnforcementMiddleware`` ueber die beiden Teil-Properties.
    """
    return (*settings.MFA_ENFORCED_ROLES_IMMEDIATE, *settings.MFA_ENFORCED_ROLES_GRACE)
