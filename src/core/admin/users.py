"""Admin fuer User-Verwaltung inkl. Invite-Flow + Unlock-Action (Refs #785, #958)."""

import secrets
import string

from django.contrib import admin, messages
from django.contrib.admin.utils import model_ngettext, unquote
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin
from unfold.forms import AdminPasswordChangeForm, UserChangeForm, UserCreationForm
from unfold.widgets import UnfoldAdminSelectWidget

from core.admin.account_references import AccountReferences, accounts_named_out_of_sight, undeletable_accounts
from core.admin.mixins import FacilityScopedAdminMixin
from core.admin_site import anlaufstelle_admin_site
from core.forms.form_state import FormStateForm
from core.forms.user_access import (
    OFFLINE_LOSS_NOTICE,
    announce_deactivation_loss,
    deletion_approval_field,
    resolve_deletion_approval,
)
from core.models import AuditLog, Facility, User
from core.models.user import SessionRevocationError
from core.services.audit import audit_event
from core.services.audit.chain import lock_chains
from core.services.security import is_locked as user_is_locked
from core.services.security import send_invite_email
from core.services.security import unlock as unlock_user
from core.services.user_access import (
    audit_invite,
    resend_invitation_for_any_user,
    resend_user_invitation,
    reset_user_mfa,
)

_INITIAL_PASSWORD_ALPHABET = string.ascii_letters + string.digits
_INITIAL_PASSWORD_LENGTH = 12

# Refs #2018: Grund-Slug der Audit-Zeile eines Admin-Resets. Bewusst KEIN
# ``RevocationReason``-Member: die Enum in
# ``core/services/security/credentials.py`` steuert ueber
# ``REVOCATION_EFFECTS``, WAS ein Ausloeser bewirkt (Salt-Rotation,
# Session-Flush, Zwangswechsel, Lockout-Aufhebung). Der Admin-Reset soll
# genau nichts davon zusaetzlich ausloesen — das neue Passwort entwertet
# Alt-Sessions ohnehin ueber den Session-Auth-Hash und den daraus
# abgeleiteten Offline-Schluessel (Begruendung im Modul-Docstring von
# ``credentials.py``), und ``clear_sudo`` traefe hier die falsche Session
# (die des handelnden Admins, nicht die des Ziels). Was fehlte, war
# ausschliesslich die Rechenschaftszeile.
_ADMIN_PASSWORD_RESET_REASON = "admin_password_reset"  # noqa: S105 — Audit-Slug, kein Passwort


class _AssignedFacilityMixin:
    """Refuse the assignment to a facility that is deleted meanwhile as an error of the form (Refs #3356).

    The foreign key is only checked at commit, so an assignment that met the
    deletion of its facility failed there. The deletion holds the facility row
    before its chain locks. Waiting for that row, behind the account and before
    the first audit entry, decides it in time. Order and strength are those of
    the quick-exit trigger, which takes both facilities of a moved account.
    """

    # The facility the admin saves whatever the form says, see ``UserAdmin.get_form``.
    enforced_facility = None

    def clean(self):
        cleaned_data = super().clean()
        # The instance is the stored row until ``_post_clean`` puts the submitted values on it.
        previous_id = self.instance.facility_id
        facility = self.enforced_facility or self.cleaned_data.get("facility")
        if facility is not None and facility.pk != previous_id:
            rows = Facility.objects.filter(pk__in=[previous_id, facility.pk]).order_by("pk")
            if facility.pk not in set(rows.select_for_update(no_key=True).values_list("pk", flat=True)):
                self.add_error("facility", _("Die Einrichtung ist nicht mehr vorhanden."))
        return cleaned_data


class UserAddForm(_AssignedFacilityMixin, UserCreationForm):
    """Add-Form ohne Passwort-Eingabe (Refs #2073).

    ``UserAdmin.save_model`` (s.u.) vergibt das Passwort beim Anlegen
    IMMER selbst — entweder unusable + Einladungs-Link per E-Mail, oder als
    generiertes Klartext-Initialpasswort im Fallback ohne E-Mail. Ein hier
    eingetipptes Passwort würde von ``save_model`` also ohnehin überschrieben.

    Entscheid (statt ``add_fieldsets`` um ``password1``/``password2``/
    ``usable_password`` zu ergänzen, Djangos Standardmuster): die Felder ganz
    entfernen. Ein Formular, das ein Passwort abfragt, dessen Eingabe
    garantiert verworfen wird, ist irreführende UX — die Person tippt ein
    Passwort ein, das nirgends landet. `add_fieldsets` bot diese Felder
    ohnehin schon nicht an; der eigentliche Fehler war, dass sie trotzdem als
    ``required`` in der Formularvalidierung standen (Djangos
    ``SetPasswordMixin.validate_passwords()`` — genau das reparieren wir hier).

    ``validate_passwords()`` ist der zentrale Hook, den ``SetPasswordMixin``
    (Basisklasse von ``UserCreationForm``) für die Passwort-Pflicht aufruft;
    er setzt ``cleaned_data["set_usable_password"]``, das ``_post_clean``
    (Passwort-Validatoren) UND ``save()`` (Passwort setzen) auswerten. Diese
    eine Override-Stelle reicht daher aus, um beide Folgeschritte sauber
    abzuschalten, ohne ``_post_clean``/``save`` selbst zu duplizieren.
    """

    # Same creation-time default as the invitation form: leads and facility admins
    # approve deletion requests unless deselected, other roles only if chosen.
    can_confirm_deletion = deletion_approval_field()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field_name in ("password1", "password2", "usable_password"):
            self.fields.pop(field_name, None)
        if "can_confirm_deletion" in self.fields:
            self.fields["can_confirm_deletion"].widget = UnfoldAdminSelectWidget(
                choices=self.fields["can_confirm_deletion"].choices
            )

    def clean_can_confirm_deletion(self):
        return resolve_deletion_approval(self.cleaned_data.get("can_confirm_deletion"), self.cleaned_data.get("role"))

    def validate_passwords(self, *args, **kwargs):
        del args, kwargs  # ungenutzt: es gibt keine Passwort-Felder mehr zu validieren.
        self.cleaned_data["set_usable_password"] = False


class UserEditForm(FormStateForm, _AssignedFacilityMixin, UserChangeForm):
    """Refuse a form that was opened before another change of the account (Refs #3356).

    An old role, facility or active state in it would take the other change
    back. ``changeform_view`` holds the row lock.
    """

    form_state_salt = "core.admin.users.form_state"
    form_state_conflict = _(
        "Das Konto wurde geändert, seit Sie diese Seite geöffnet haben, oder der Formularstand ist "
        "ungültig. Es wurde nichts gespeichert. Laden Sie die Seite neu, indem Sie das Konto erneut "
        "öffnen, und tragen Sie Ihre Änderung noch einmal ein."
    )
    # See ``save_model``.
    form_state_display_only = frozenset({"password"})

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "date_joined" in self.fields:
            # Compare with the stored moment. Django compares with a hidden copy in the page,
            # and in a refused page that copy already holds what was entered (Refs #3359).
            self.fields["date_joined"].show_hidden_initial = False
        for name in ("role", "facility"):
            if name in self.fields:
                self.fields[name].help_text = OFFLINE_LOSS_NOTICE
        announce_deactivation_loss(self)

    def clean(self):
        """Keep the stored moment of creation unless somebody enters another one (Refs #3359).

        The page shows local time without microseconds. Writing the shown
        value back would change the account on every first save, and a form
        opened before that would be refused. In the repeated hour of the clock
        change the field even refuses the shown value as ambiguous, so its
        error is dropped as well.
        """
        if "date_joined" not in self.changed_data:
            self.errors.pop("date_joined", None)
            self.cleaned_data["date_joined"] = self.instance.date_joined
        return super().clean()


@admin.action(description=_("Account-Sperre aufheben (Login freigeben)"))
def unlock_selected_users(modeladmin, request, queryset):
    """Admin-Action: LOGIN_UNLOCK-AuditLog schreiben, damit is_locked() künftig
    alle bisherigen LOGIN_FAILED-Einträge dieser User ignoriert."""
    from core.signals.audit import get_client_ip

    unlocked = 0
    for pk in list(queryset.values_list("pk", flat=True)):
        # N9 (Refs #1446): BEWUSST ohne ip_address — die Admin-Aktion fragt
        # „ist dieser Account überhaupt (von irgendeiner IP) gesperrt?" und soll
        # ihn dann ganz freigeben. Die IP-scoped-Prüfung (nur die aktuelle
        # Admin-IP) wäre hier falsch — sie würde reale Sperren von fremden IPs
        # übersehen. Legacy-Verhalten (alle Fehlversuche zählen) ist korrekt.
        # Refs #3356: decided and written under the row lock, one transaction
        # per account. An account that left the selection meanwhile (promoted,
        # moved) is passed over like one that is not locked. The lock takes
        # the account row alone: PostgreSQL refuses it on the nullable side of
        # a joined facility, and after waiting for it reads the account again
        # but not a joined facility, which the entry is written for.
        with transaction.atomic():
            selected = queryset.filter(pk=pk).select_related(None)
            user = selected.select_for_update(no_key=True, of=("self",)).first()
            if user is not None and user_is_locked(user):
                unlock_user(user, unlocked_by=request.user, ip_address=get_client_ip(request))
                unlocked += 1
    if unlocked:
        messages.success(request, gettext("%(count)s Account-Sperre(n) aufgehoben.") % {"count": unlocked})
    else:
        messages.info(request, gettext("Keiner der ausgewählten Accounts war gesperrt."))


@admin.action(description=_("MFA für ausgewählte Nutzende verpflichtend setzen"))
def enforce_mfa_for_selected_users(modeladmin, request, queryset):
    """Setzt ``mfa_required=True`` für die ausgewählten Nutzenden (Refs #689).

    Opt-in-Weg für Bestandskunden („MFA für alle aktivieren"). Das Scoping wird
    HIER explizit erzwungen: Row Level Security deckt die ``user``-Tabelle NICHT
    ab (nur facility-übergreifende Fachtabellen), daher darf ein facility_admin
    über einen manipulierten Changelist-Request keine fremden Konten treffen —
    die Aktion filtert für Nicht-super_admins hart auf die eigene Einrichtung.

    Refs #2019: Der frühere rohe ``queryset.update(mfa_required=True)`` war
    schnell, feuerte aber keine Signale und lief an ``save()`` vorbei — die
    Sammelaktion schwächte bzw. verschärfte den Login-Schutz fremder Konten
    also spurlos, während Rollenwechsel/Deaktivierung längst
    actor-attribuierte Zeilen schreiben (Refs #1369). Sie läuft jetzt je
    Konto über ``save(update_fields=…)`` und schreibt **eine Zeile je
    tatsächlich umgestelltem Konto**.

    ``USER_ACCESS_UPDATED`` mit ``changed_fields=["mfa_required"]`` ist exakt
    die Form, die die Fach-UI für dieselbe Änderung schreibt
    (``services/user_access.update_user_access``, Refs #1871) — der technische
    Admin-Fallback und der Fach-Weg bleiben unter /audit/ dieselbe Zeile, statt
    zwei Vokabeln für einen Vorgang zu führen. Der Service selbst ist hier
    nicht aufrufbar: er verlangt eine Einrichtung im Kontext, die Aktion muss
    aber auch dem einrichtungslosen super_admin offenstehen.

    Die Re-Filter-Logik (``mfa_required=False``) bleibt: ohne sie erzeugte
    jeder Sammelklick eine Zeile je bereits pflichtigem Konto — Audit-Rauschen,
    das die echten Änderungen zudeckt.

    Cross-Review — **Transaktionsklammer + Zeilensperren**:
    Django umschliesst Admin-Actions NICHT automatisch mit
    ``transaction.atomic``. Ohne eigene Klammer blieb ein Flip bestehen, dessen
    Audit-Zeile scheiterte, und bei mehreren Konten entstand ein partiell
    angewandter Lauf. Ohne Sperre konnten zwei parallele Aktionen denselben
    ``mfa_required=False``-Stand materialisieren, beide flippen und beide eine
    Zeile schreiben — zwei Belege fuer EINE tatsaechliche Aenderung, was die
    Zusage „eine Zeile je tatsaechlich umgestelltem Konto" bricht. Die Sperre
    serialisiert den zweiten Klick; danach filtert sein Re-Filter die bereits
    umgestellten Konten korrekt heraus.

    **Ordnung nach dem tatsaechlichen
    Advisory-Lock-Key**: Jeder Audit-Insert nimmt in
    ``services/audit/chain.py`` einen **transaktionsweiten** Advisory-Lock PRO
    FACILITY (``pg_advisory_xact_lock``), der bis zum Commit gehalten wird —
    innerhalb dieser Klammer sammeln sich also die Facility-Locks aller
    auditierten Konten an. Ein super_admin sieht einrichtungsuebergreifend
    (``admin_site.scope_to_facility``), sein Lauf kann somit mehrere
    Facility-Locks halten. Ohne feste Erwerbsreihenfolge deadlocken zwei
    parallele Laeufe — sogar bei voellig disjunkten Kontomengen, wo die
    Zeilensperren nichts serialisieren.

    Nach ``facility_id`` zu ordnen reicht dafuer **nicht**: gesperrt wird
    ``hashtext(name)``, und ``hashtext`` liefert nur 32 Bit, bildet UUIDs also
    nicht injektiv ab. Bei einer Kollision ``h(A) = h(C) = X``, ``h(B) = Y`` mit
    ``A < B < C`` naehme ein Lauf ueber ``{A, B}`` die Keys ``X -> Y``, ein Lauf
    ueber ``{B, C}`` dagegen ``Y -> X`` — der Zyklus bliebe offen. Sortiert wird
    deshalb nach ``(advisory_lock_id, facility_id)``: nach dem echten Lock-Key,
    mit der facility_id als deterministischem Tie-Break bei Kollision. Gleiche
    Keys liegen damit benachbart, der zweite Erwerb desselben xact-Locks ist
    ohnehin ein No-op.

    **Invariante fuer kuenftige Aenderungen:** Wer hier Audit-Zeilen ueber
    mehrere Facilities schreibt, ordnet nach ``advisory_lock_id`` — nicht nach
    facility_id und nicht nach pk.

    Refs #3258: the ROW locks follow the primary key alone, the order of
    every other writer that locks several accounts (the admin deletion). Two
    orders for the same rows deadlock as soon as the selection spans
    facilities whose order contradicts the account order. The chain locks
    are sorted separately below and do not depend on the row order.
    """
    from core.signals.audit import get_client_ip

    if not getattr(request.user, "is_super_admin", False):
        current = getattr(request, "current_facility", None)
        if current is None:
            messages.error(request, gettext("Keine Einrichtung im Kontext — Aktion abgebrochen."))
            return
        queryset = queryset.filter(facility=current)

    actor = request.user
    ip_address = get_client_ip(request)
    updated = 0
    with transaction.atomic():
        # ``list()`` erzwingt, dass ALLE Zeilensperren stehen, bevor der erste
        # Audit-Insert den ersten Facility-Lock nimmt — Sperrklassen bleiben so
        # in fester Reihenfolge (erst Zeilen, dann Facilities).
        # Refs #3258: not the key lock; an audit writer that holds the chain
        # lock of one of these accounts needs a key share lock on the account
        # for the foreign key check of its row.
        # Refs #3346: only the account rows, without the facility the changelist
        # loads along. For a super admin that is a LEFT JOIN, and PostgreSQL
        # refuses a lock on its nullable side. After waiting for an account it
        # also reads only that row again: an account moved meanwhile came back
        # without a facility, and so did the entry about it.
        accounts = queryset.select_related(None).filter(mfa_required=False).order_by("pk")
        betroffen = list(accounts.select_for_update(no_key=True, of=("self",)))
        # Refs #3258: every chain lock BEFORE the first audit row, in key order
        # (see ``lock_chains``). The accounts are processed in that order too.
        chain_order = lock_chains({obj.facility_id for obj in betroffen})
        betroffen.sort(key=lambda obj: chain_order.index(obj.facility_id))
        for user in betroffen:
            user.mfa_required = True
            # Refs #2172: Der Bulk-Pfad besitzt bereits seinen direkten,
            # IP-attribuierten Audit-Write. Das Signal auditiert deshalb nur
            # Einzel-/Command-Saves und wird hier explizit unterdrückt, damit
            # die Sammelaktion weiterhin genau eine Zeile je Konto schreibt.
            user._audit_actor = actor
            user._audit_skip_mfa_required = True
            user.save(update_fields=["mfa_required"])
            audit_event(
                AuditLog.Action.USER_ACCESS_UPDATED,
                user=user,
                facility=user.facility,
                actor=actor,
                target_obj=user,
                detail={
                    "changed_fields": ["mfa_required"],
                    "username": user.username,
                    "actor_id": actor.pk,
                    "actor_username": actor.get_username(),
                },
                ip_address=ip_address,
            )
            updated += 1
    if updated:
        messages.success(request, gettext("MFA für %(count)s Nutzende verpflichtend gesetzt.") % {"count": updated})
    else:
        messages.info(request, gettext("Keine Änderung — alle ausgewählten Nutzenden waren bereits MFA-pflichtig."))


@admin.action(description=_("Einladung erneut senden (Setup-Link)"))
def resend_invitation_for_selected_users(modeladmin, request, queryset):
    """Ausstehende Einladungen rollen- und einrichtungsgetreu erneut senden."""
    from core.signals.audit import get_client_ip

    actor = request.user
    ip_address = get_client_ip(request)
    is_super_admin = getattr(actor, "is_super_admin", False)
    facility = getattr(request, "current_facility", None) or getattr(actor, "facility", None)
    not_allowed = gettext("%(username)s: Erneuter Einladungsversand nicht erlaubt.")

    for target in queryset:
        if not is_super_admin and (
            facility is None
            or not getattr(actor, "is_facility_admin", False)
            or target.facility_id != facility.pk
            or target.is_super_admin
        ):
            messages.warning(request, not_allowed % {"username": target.username})
            continue

        try:
            if is_super_admin:
                sent = resend_invitation_for_any_user(target, actor=actor, ip_address=ip_address)
            else:
                sent = resend_user_invitation(target, facility=facility, actor=actor, ip_address=ip_address)
        except Http404:
            # Out of reach since the selection was read (Refs #3356).
            messages.warning(request, not_allowed % {"username": target.username})
            continue
        except (PermissionDenied, ValidationError) as exc:
            reason = "; ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
            messages.warning(request, f"{target.username}: {reason}")
            continue

        if sent:
            messages.success(request, gettext("Einladungslink an %(email)s gesendet") % {"email": target.email})
        else:
            messages.error(
                request,
                gettext("Einladung an %(recipient)s konnte nicht versendet werden.")
                % {"recipient": target.email or target.username},
            )


@admin.action(description=_("Zweiten Faktor zurücksetzen (Authenticator-App, Passkeys, Backup-Codes)"))
def reset_mfa_for_selected_users(modeladmin, request, queryset):
    """Second-factor reset for the selected accounts (Refs #2469).

    The installation-wide entry for ``super_admin``, who has no facility and
    therefore no access hub; ``facility_admin`` reaches the same service under
    Verwaltung -> Zugaenge. Sudo is enforced by the admin site gate
    (``AnlaufstelleAdminSite.has_permission``) before any action runs.

    ``reset_user_mfa`` repeats the whole permission check per account (own
    account, foreign facility, ``super_admin`` target for a ``facility_admin``)
    -- the changelist queryset is only a pre-filter. Refused accounts are
    reported and skipped.

    Every account runs in its own transaction and writes at most one audit
    row, so each transaction holds at most one facility advisory lock
    (``services/audit/chain.py``) -- no lock cycle with parallel bulk runs is
    possible, unlike a single transaction across several facilities.
    """
    from core.signals.audit import get_client_ip

    actor = request.user
    ip_address = get_client_ip(request)
    for target in queryset.order_by("pk"):
        try:
            result = reset_user_mfa(target, actor=actor, ip_address=ip_address)
        except PermissionDenied:
            messages.warning(
                request,
                gettext("%(username)s: Zurücksetzen des zweiten Faktors nicht erlaubt.")
                % {"username": target.username},
            )
            continue
        except SessionRevocationError:
            messages.error(
                request,
                gettext(
                    "%(username)s: Zweiter Faktor nicht zurückgesetzt, die Sitzungen ließen sich nicht sicher beenden."
                )
                % {"username": target.username},
            )
            continue
        if result.removed_anything:
            messages.success(
                request,
                gettext("%(username)s: Zweiter Faktor zurückgesetzt, alle Sitzungen beendet.")
                % {"username": target.username},
            )
        else:
            messages.info(
                request,
                gettext("%(username)s: Kein zweiter Faktor eingerichtet.") % {"username": target.username},
            )


@admin.register(User, site=anlaufstelle_admin_site)
class UserAdmin(FacilityScopedAdminMixin, BaseUserAdmin, ModelAdmin):
    # Creation and privilege changes already have actor-attributed signal audits.
    admin_audit_save_actions = ("update",)

    def get_admin_audit_changed_fields(self, request, obj, form, change):
        covered = {"role", "mfa_required", "can_confirm_deletion"}
        if not obj.is_active:
            covered.add("is_active")
        remaining = [name for name in getattr(form, "changed_data", ()) if name not in covered]
        return remaining or None

    form = UserEditForm
    # The admin theme shows a label for a hidden field of a fieldset.
    change_form_before_template = "admin/core/form_state.html"
    add_form = UserAddForm
    change_password_form = AdminPasswordChangeForm
    list_display = ("username", "display_name", "role", "facility", "is_active")
    list_filter = ("role", "facility", "is_active", "is_staff")
    # Every sign-in writes it; a form saved later must not put the old value back.
    readonly_fields = ("last_login",)
    actions = [
        unlock_selected_users,
        enforce_mfa_for_selected_users,
        resend_invitation_for_selected_users,
        reset_mfa_for_selected_users,
    ]
    fieldsets = BaseUserAdmin.fieldsets + (
        (
            "Anlaufstelle",
            {
                "fields": (
                    "role",
                    "facility",
                    "display_name",
                    "phone",
                    "notes",
                    "must_change_password",
                    "mfa_required",
                    "preferred_language",
                    # Refs #1053: Grant/Revoke-UI für das Vier-Augen-Recht;
                    # jede Änderung wird via Signal audit-geloggt.
                    "can_confirm_deletion",
                ),
            },
        ),
    )
    add_fieldsets = (
        (
            None,
            {
                "fields": ("username", "email"),
            },
        ),
        (
            "Anlaufstelle",
            {
                "fields": ("role", "facility", "display_name", "can_confirm_deletion"),
            },
        ),
    )

    # Django-native Permission-Felder (Refs #1371, Sicherheitsreview 2026-07-02;
    # adversariales Review 2026-07-11): is_active bleibt fuer ALLE Editoren (auch
    # facility_admin) sichtbar/setzbar — Accounts sperren ist Teil der Facility-
    # Verwaltung. is_staff/is_superuser/groups/user_permissions werden dagegen fuer
    # NIEMANDEN ausgegeben, auch nicht fuer super_admin. Begruendung:
    #   1. Die App nutzt Djangos Permission-Framework nicht — Autorisierung laeuft
    #      ausschliesslich ueber `role` (s. `is_super_admin`-Property).
    #   2. Der Admin-Zugang haengt am Rollen-Gate der Custom-AdminSite
    #      (`AnlaufstelleAdminSite.has_permission` -> `_has_admin_role`), NICHT an
    #      Djangos is_staff/is_superuser (lead/staff/assistant werden geblockt,
    #      selbst mit is_staff=True).
    #   3. Die zur Laufzeit erzwungene Invariante aus #1271/#1297 (Bootstrap-Guard
    #      + CRITICAL-Compliance-Check via `_app_superuser_checks`) verbietet
    #      is_superuser=True fuer App-User ganz.
    # Der legitime Verwaltungsbedarf dieser vier Felder ist damit null; jede
    # Setzbarkeit — auch durch super_admin — waere nur eine latente Privilege-
    # Escalation und ein Widerspruch zur is_superuser-Invariante.
    _HIDDEN_PERMISSION_FIELDS = ("is_staff", "is_superuser", "groups", "user_permissions")

    def get_fieldsets(self, request, obj=None):
        """Djangos native Permission-Felder fuer ALLE Editoren entfernen (Refs #1371).

        is_staff/is_superuser/groups/user_permissions werden bedingungslos aus
        Fieldset UND Form entfernt — auch fuer super_admin, ohne Fruehausstieg.
        Begruendung s. `_HIDDEN_PERMISSION_FIELDS`: die App nutzt Django-Perms
        nicht, der Admin-Zugang haengt am Rollen-Gate der Custom-AdminSite statt
        an is_staff, und die #1271/#1297-Invariante verbietet is_superuser=True
        fuer App-User ganz — der legitime Verwaltungsbedarf ist null.

        `ModelAdmin.get_form` berechnet seine Formfelder aus
        `flatten_fieldsets(self.get_fieldsets(...))` — entfernte Felder existieren
        also serverseitig gar nicht erst im Form. Ein POST-Smuggling-Versuch
        (``is_superuser=on`` im Body ohne zugehoeriges Formfeld) hat dadurch
        keine Wirkung, nicht nur ein UI-Verstecken.
        """
        fieldsets = super().get_fieldsets(request, obj)
        filtered = []
        for name, options in fieldsets:
            fields = options.get("fields", ())
            remaining = tuple(f for f in fields if f not in self._HIDDEN_PERMISSION_FIELDS)
            if remaining == fields:
                filtered.append((name, options))
                continue
            filtered.append((name, {**options, "fields": remaining}))
        return tuple(filtered)

    def get_form(self, request, obj=None, **kwargs):
        """Tell the form which facility ``save_model`` enforces, also if none was chosen (Refs #3360)."""
        form = super().get_form(request, obj, **kwargs)
        if not request.user.is_super_admin:
            form.enforced_facility = getattr(request, "current_facility", None)
        return form

    def formfield_for_choice_field(self, db_field, request, **kwargs):
        """Rollen-Vergabe begrenzen (A2.1, Refs #1020).

        facility_admin darf die installationsweite Rolle super_admin nicht
        vergeben. Die eingeschraenkten Choices wirken als UI-Restriktion **und**
        serverseitige Validierung — ein POST ``role=super_admin`` scheitert an
        Djangos Choice-Validierung.
        """
        if db_field.name == "role":
            kwargs["choices"] = self.admin_site.assignable_roles(request)
        return super().formfield_for_choice_field(db_field, request, **kwargs)

    # facility-FK-Scoping (A2.1) ist nach A2.2 zentral im FacilityScopedAdminMixin
    # (formfield_for_foreignkey + save_model-Erzwingung) — Single Source of Truth.

    def get_queryset(self, request):
        users = super().get_queryset(request)
        return users if request.user.is_super_admin else users.exclude(role=User.Role.SUPER_ADMIN)

    @staticmethod
    def _is_protected_super_admin(request, obj):
        """super_admin-Konto, das ein Nicht-super_admin nicht verwalten darf (A2.1)."""
        return obj is not None and obj.is_super_admin and not getattr(request.user, "is_super_admin", False)

    def has_change_permission(self, request, obj=None):
        """facility_admin darf super_admin-Konten nicht aendern (A2.1, Refs #1020)."""
        if self._is_protected_super_admin(request, obj):
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        """facility_admin darf super_admin-Konten nicht loeschen (A2.1, Refs #1020)."""
        if self._is_protected_super_admin(request, obj):
            return False
        return super().has_delete_permission(request, obj)

    def deletion_references(self, pks):
        return AccountReferences(pks)

    def undeletable_reasons(self, request, pks):
        reasons = undeletable_accounts(pks, acting_pk=request.user.pk)
        if request.user.is_super_admin:
            return reasons
        # The entries may be those of a facility the account has left. One
        # answer for every reason, so that it tells nothing about such entries.
        answer = gettext("Dieses Konto lässt sich nicht löschen. Deaktivieren Sie es stattdessen.")
        return dict.fromkeys(reasons.keys() | accounts_named_out_of_sight(pks), answer)

    def report_undeletable(self, request, undeletable):
        """Pass over the accounts that have to stay and count them in one warning (Refs #3331)."""
        if request.user.is_super_admin:
            warning = gettext(
                "%(count)d %(items)s nicht gelöscht: Geschützte Einträge verweisen darauf (Protokoll, Verlauf oder "
                "Aufbewahrungssperre). Deaktivieren Sie solche Konten stattdessen."
            )
        else:
            warning = gettext("%(count)d %(items)s nicht gelöscht. Deaktivieren Sie solche Konten stattdessen.")
        self.message_user(
            request,
            warning % {"count": len(undeletable), "items": model_ngettext(self.opts, len(undeletable))},
            messages.WARNING,
        )

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        """Lock the account before a submitted form reads it (Refs #3356).

        Rights, form state and the saved row are then those of one state of
        the account. Lock order: the account, then the chain of its entries in
        ``save_model``; the read entry was written before, in ``change_view``.
        """
        if request.method != "POST" or object_id is None:
            return super().changeform_view(request, object_id, form_url, extra_context)
        with transaction.atomic():
            if self._locked_user(request, unquote(object_id)) is None:
                # No locked account, no change: Django would read it again
                # without the lock. The answer for an account that does not exist.
                if not self.has_change_permission(request):
                    raise PermissionDenied
                return self._get_obj_does_not_exist_redirect(request, self.opts, object_id)
            return super().changeform_view(request, object_id, form_url, extra_context)

    def save_model(self, request, obj, form, change):
        """Token-basierter Invite-Flow beim User-Anlegen.

        Primär: User ohne Passwort anlegen (`set_unusable_password`) und
        Einladungs-E-Mail mit Password-Reset-Token an `obj.email` versenden.

        Fallback ohne E-Mail: Klartext-Initialpasswort generieren und in
        der Admin-Oberfläche anzeigen — mit Warnhinweis, dass dieser Weg
        unsicherer ist. Siehe Issue #528.
        """
        from core.signals.audit import get_client_ip

        # Refs #1369: Der handelnde Admin wird als transientes Instanz-Attribut
        # durchgereicht (gleiches Muster wie ``_audit_old_*`` in signals/audit.py).
        # Der ``post_save``-Signal-Handler liest es und schreibt es als ``actor``
        # in die ziel-attribuierten Privileg-Audits (Rollenwechsel/Deaktivierung/
        # Loeschbestaetigung) — sonst traegt der immutable Log nur das Ziel und
        # liest sich, als haette es sich selbst das Flag gesetzt. Nicht-request-
        # getriebene ORM-Pfade (Command/Service) setzen dieses Attribut nicht und
        # werden im Signal explizit als ``system`` markiert.
        obj._audit_actor = request.user

        # Defense-in-Depth gegen umgangene Form-Validierung (A2.1, Refs #1020):
        # nur super_admin darf die installationsweite Rolle super_admin vergeben.
        if obj.role == User.Role.SUPER_ADMIN and not getattr(request.user, "is_super_admin", False):
            raise PermissionDenied(gettext("Nur super_admin darf die Rolle „Systemadministration“ vergeben."))

        if change:
            # The normal change form cannot edit credentials. Reload them under
            # the same row lock as MFA revocation before any full save (Refs #2640).
            # Nor does it show the person's own quick-exit switch. An old value
            # would take back their change and fire the trigger named below.
            with transaction.atomic():
                stored = User.objects.select_for_update(no_key=True).get(pk=obj.pk)
                obj.password = stored.password
                obj.show_quick_exit_button = stored.show_quick_exit_button
                # Lock order: account, facility rows, chain lock, then the
                # UPDATE (Refs #3359).
                # A change of the facility fires the quick-exit trigger, which
                # locks the old and the new facility row. Saving a facility or
                # its settings holds that row and then waits for the chain
                # lock, so the rows come first, in the order of the trigger.
                # A new sign-in name makes the UPDATE take the key lock, which
                # an audit entry naming the account waits for at commit while
                # it holds its chain lock. So the chain lock of the facility
                # the account is saved with comes before the UPDATE; the
                # entries of this change go there.
                facility_id = self._saved_facility_id(request, obj)
                if facility_id != stored.facility_id:
                    rows = Facility.objects.filter(pk__in=[stored.facility_id, facility_id]).order_by("pk")
                    list(rows.select_for_update(no_key=True).values_list("pk", flat=True))
                lock_chains([facility_id])
                super().save_model(request, obj, form, change)
            return

        obj.must_change_password = True

        if obj.email:
            obj.set_unusable_password()
            super().save_model(request, obj, form, change)
            try:
                send_invite_email(obj)
            except Exception:  # pragma: no cover - Mail-Backend-Fehler
                if obj.role == User.Role.SUPER_ADMIN:
                    message = gettext(
                        "Einladungs-E-Mail konnte nicht versendet werden. Einladung im Django-Admin über die Aktion "
                        "„Einladung erneut senden“ auslösen."
                    )
                else:
                    message = gettext(
                        "Einladungs-E-Mail konnte nicht versendet werden. Einladung unter Verwaltung → Zugänge per "
                        "„Einladung erneut senden“ auslösen."
                    )
                messages.error(request, message)
                return
            # Refs #3356: as in the access hub, only for a mail that left.
            audit_invite(obj, request.user, "invite_create", get_client_ip(request))
            messages.success(request, gettext("Einladungslink wurde an %(email)s gesendet.") % {"email": obj.email})
        else:
            password = "".join(secrets.choice(_INITIAL_PASSWORD_ALPHABET) for _ in range(_INITIAL_PASSWORD_LENGTH))
            obj.set_password(password)
            super().save_model(request, obj, form, change)
            messages.warning(
                request,
                gettext(
                    "Keine E-Mail-Adresse hinterlegt — Fallback auf Klartext-Initialpasswort. "
                    "Sicherer Weg: E-Mail nachtragen und Einladung erneut versenden."
                ),
            )
            messages.success(
                request,
                gettext(
                    "Initialpasswort für %(username)s: %(password)s — Bitte notieren, es wird nicht erneut angezeigt!"
                )
                % {"username": obj.username, "password": password},
                extra_tags="password-display",
            )

    @staticmethod
    def _saved_facility_id(request, obj):
        """The facility ``FacilityScopedAdminMixin.save_model`` saves *obj* with."""
        current = getattr(request, "current_facility", None)
        if current is not None and not request.user.is_super_admin:
            return current.pk
        return obj.facility_id

    def user_change_password(self, request, id, form_url=""):
        """Admin-Reset eines FREMDEN Passworts auditieren (Refs #2018).

        Djangos ``UserAdmin.user_change_password`` ruft ``form.save()`` direkt
        auf und umgeht ``save_model()`` vollstaendig — der #1369-Actor-
        Mechanismus (``obj._audit_actor``) greift hier also nicht, und der
        ``post_save``-Diff in ``signals/audit.py`` verfolgt nur Modellfelder
        wie ``role``, ``is_active``, ``mfa_required`` und
        ``can_confirm_deletion``, nicht aber den Passwort-Hash. Uebrig blieb Djangos
        **mutierbares** ``admin.LogEntry``; im append-only, HMAC-verketteten
        AuditLog stand nichts, obwohl ein Credential-Wechsel im Threat-Model
        als Privilegien-Ereignis gilt (Rigor von ``USER_ROLE_CHANGED``, #1369).

        Erkannt wird der Wechsel am **Passwort-Hash vorher/nachher**, nicht am
        Response-Typ. Djangos View kennt zwei Erfolgspfade (neues Passwort und
        „Passwort-Anmeldung deaktivieren") und zwei Redirect-Zweige, von denen
        einer (widerspruechliche Formulardaten) gerade **kein** Wechsel ist —
        der Hash-Vergleich trifft alle vier Faelle richtig und bleibt stabil,
        wenn Django die Zweige umbaut. Der Hash wird ausschliesslich
        verglichen; er landet nie im ``detail``.

        Warum ``CREDENTIALS_REVOKED``: der Vorgang widerruft das bisherige
        Passwort des Ziels samt allem, was daran hing — dieselbe Frage, die
        die Aktion seit #1965 unter /audit/ beantwortet („wann wechselten hier
        zuletzt Zugangsdaten"). Der Grund-Slug unterscheidet den Admin-Reset
        von den drei Selbstbedienungs-Wegen. Kein neuer ``Action``-Wert und
        damit keine Migration.

        Cross-Review — **Transaktionsklammer + Zeilensperre**:
        Diese Django-Sonder-View laeuft weder ueber ``changeform_view`` noch
        unter ``ATOMIC_REQUESTS`` (im Repo nicht gesetzt). Ohne eigene Klammer
        blieb ein Passwortwechsel bestehen, dessen Audit-Insert scheiterte —
        also exakt die Nachweisluecke, die dieses Ticket schliessen soll. Und
        ohne Sperre konnte zwischen dem Vorher- und dem Nachher-Read ein
        paralleler Wechsel einlaufen und diesem Admin zugeschrieben werden,
        sogar bei einem ungueltigen POST (der Hash haette sich ja geaendert).
        Beides deckt jetzt ein ``transaction.atomic`` samt
        ``select_for_update`` auf der Zielzeile ab: Passwortwechsel und
        Audit-Zeile committen gemeinsam oder gar nicht.

        Lock order (Refs #3359): the account first, then the chain lock of
        the one audit row, as in the bulk actions. One chain lock is enough
        for a cycle: an audit entry of another session that names the account
        holds its chain lock and needs a key share lock on the account at
        commit. The account lock is therefore ``FOR NO KEY UPDATE`` (see
        :meth:`_locked_user`), which lets that entry commit. Whoever adds audit
        rows in further chains here takes their locks with ``lock_chains``
        before the first row; the order is the one of the lock keys, not of
        ``facility_id``.
        """
        self._audit_admin_read(request, target_type="User", target_id=str(id), admin_view="password")

        # Lazy wie in ``unlock_selected_users``: ``core.signals.audit`` wird
        # erst nach ``AppConfig.ready()`` importierbar.
        from core.signals.audit import get_client_ip

        if request.method != "POST":
            # GET rendert nur das Formular — nichts zu sperren, nichts zu
            # auditieren. Eine Sperre haette hier nur Kosten und wuerde bis
            # zum Rendern des TemplateResponse gehalten.
            return super().user_change_password(request, id, form_url)

        target_pk = unquote(id)
        with transaction.atomic():
            before = self._locked_user(request, target_pk)
            if before is None:
                # Refs #3316: no locked target, no change. Django reads the
                # account again without the lock; an account that came into
                # reach since (a system account demoted meanwhile) would get
                # a new password without the audit row. Django's answers for
                # a missing object, before its view runs.
                if not self.has_change_permission(request):
                    raise PermissionDenied
                raise Http404
            old_hash = before.password

            response = super().user_change_password(request, id, form_url)

            # Innerhalb der Sperre gelesen: der Hash kann sich seit dem
            # Vorher-Read nur durch DIESEN Request geaendert haben.
            target = self.get_object(request, target_pk)
            if target is None or target.password == old_hash:
                return response

            actor = request.user
            audit_event(
                AuditLog.Action.CREDENTIALS_REVOKED,
                user=target,
                facility=target.audit_facility,
                actor=actor,
                target_obj=target,
                # Nur Allowlist-Schluessel (Refs #1944) und keinerlei Passwort-
                # Material: ``actor_username``/``username`` bleiben lesbar, auch
                # wenn eines der beiden Konten spaeter geloescht wird (beide FKs
                # sind SET_NULL) — Refs #1369.
                detail={
                    "reason": _ADMIN_PASSWORD_RESET_REASON,
                    "username": target.username,
                    "actor_id": actor.pk,
                    "actor_username": actor.get_username(),
                },
                ip_address=get_client_ip(request),
            )
            return response

    def _locked_user(self, request, object_id):
        """Zielkonto per ``select_for_update`` fuer die laufende Transaktion sperren.

        Spiegelt Djangos ``ModelAdmin.get_object`` (inkl. der Toleranz gegen
        ungueltige IDs) und bleibt ueber ``get_queryset`` facility-gescopt —
        nur eben mit Zeilensperre. ``None`` means "missing or out of
        reach"; ``changeform_view`` and ``user_change_password`` refuse the
        request then, before Django's view reads the account again
        (Refs #3316, #3356).

        ``FOR NO KEY UPDATE``: an audit entry that names the account holds its
        chain lock and needs a key share lock on the account at commit; the
        stronger lock would wait for it while it waits for the chain. The
        password is no key column, and the lock still excludes every other
        change of the account (Refs #3359).
        """
        field = self.model._meta.pk
        try:
            pk = field.to_python(object_id)
        except (ValidationError, ValueError):
            return None
        return self.get_queryset(request).select_for_update(no_key=True).filter(pk=pk).first()

    def response_add(self, request, obj, post_url_continue=None):
        response = super().response_add(request, obj, post_url_continue)
        response["Cache-Control"] = "no-store"
        return response
