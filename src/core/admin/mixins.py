"""Admin-Mixins: Delegates an die zentralisierte AdminSite-Logik.

Refs #785 — Custom AdminSite mit Sudo + Rollen-Gate.
Refs #958 (M-1) — aus ``core/admin.py`` extrahiert.
Refs #958 (M-2) — Rollen-/Facility-Logik in ``AnlaufstelleAdminSite`` zentralisiert;
die Mixins delegieren jetzt an ``self.admin_site.has_role_permission(...)`` und
``self.admin_site.scope_to_facility(...)``, damit es nur eine Definition gibt.

Wenn sich die Rollen-Logik aendert (Stichwort: 5-Rollen-Modell, weitere Sub-Rollen)
gibt es genau **einen** Ort, an dem das passieren muss:
``core/admin_site.AnlaufstelleAdminSite``.
"""

import logging

from django.contrib import messages
from django.contrib.admin.utils import model_ngettext, unquote
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.db.models import Q
from django.utils.translation import gettext as _

from core.models import Facility, User
from core.services.account_labels import ACCOUNT_STATE_TEXT, account_label, account_text, visible_account_q

logger = logging.getLogger(__name__)


def require_admin_read_audit(request, target_obj=None, *, target_type=None, **detail):
    """Deny super-admin reads if the shared audit writer is unavailable."""
    if not getattr(request.user, "is_super_admin", False):
        return
    from core.services.audit import audit_admin_view
    from core.signals.audit import _set_session_vars

    try:
        _set_session_vars(None, is_super_admin=True)
        audit_admin_view(request, target_obj, target_type=target_type, **detail)
    except Exception as exc:
        logger.exception("Admin read audit failed")
        raise PermissionDenied from exc


def _configuration_facility_ids(objects):
    """Include configuration removed through facility/organization cascades."""
    from core.models import DocumentType, FieldTemplate, Organization

    facility_ids = set()
    organization_ids = set()
    for obj in objects:
        if isinstance(obj, (DocumentType, FieldTemplate)):
            facility_ids.add(obj.facility_id)
        elif isinstance(obj, Facility):
            facility_ids.add(obj.pk)
        elif isinstance(obj, Organization):
            organization_ids.add(obj.pk)
    if organization_ids:
        facility_ids.update(Facility.objects.filter(organization_id__in=organization_ids).values_list("pk", flat=True))
    return facility_ids


class _HiddenAccount:
    """Stands in for an account whose name the facility may not see."""

    def get_username(self):
        return str(ACCOUNT_STATE_TEXT["unavailable"])

    def get_full_name(self):
        return ""


class _HistoryEntry:
    """A ``LogEntry`` of the object history with the acting account replaced."""

    def __init__(self, entry, user):
        self._entry = entry
        self.user = user

    def __getattr__(self, name):
        return getattr(self._entry, name)


def _mask_history_accounts(response, facility_id):
    """Name the acting accounts of an object history by the shared rule (Refs #3316).

    Facility administrators see an account's name only where the facility
    views would show it; system and foreign accounts read as unavailable.
    """
    page = getattr(response, "context_data", None) and response.context_data.get("action_list")
    if not page:
        return
    page.object_list = [
        entry if account_label(entry.user, facility_id)[0] == "value" else _HistoryEntry(entry, _HiddenAccount())
        for entry in page.object_list
    ]


class DeletionTargetGoneError(Exception):
    """The row to delete is gone, or out of the admin's reach, since it was read."""


def _lock_rewritten_records(model, pks):
    """Lock the records whose reference to the rows *pks* their deletion clears.

    Refs #3258: deleting an account sets ``created_by`` and the other
    references of persons, cases, events, episodes and work items to NULL.
    That update came after the chain locks, while the audit prune locks the
    same records before the chain lock of their facility. The records are
    locked here, before any chain lock, in the order of the prune: by model
    as in ``DYNAMIC_DATA_MODELS``, by primary key within a model. They come
    before the rows to delete, as in the approval of retention proposals,
    which locks its target records and then the accounts of the reviewers.
    Not the key lock: the deletion changes no key column of these records.
    """
    from django.db.models import SET_NULL, Q

    from core.services.dynamic_records import DYNAMIC_DATA_MODELS

    if not pks:
        return
    for record_model in DYNAMIC_DATA_MODELS:
        condition = Q()
        for field in record_model._meta.concrete_fields:
            if field.is_relation and field.related_model is model and field.remote_field.on_delete is SET_NULL:
                condition |= Q(**{f"{field.name}__in": pks})
        if condition:
            list(
                record_model._base_manager.filter(condition)
                .order_by("pk")
                .select_for_update(no_key=True)
                .values_list("pk", flat=True)
            )


class AdminReadAuditMixin:
    """Require a successful audit before super-admin content is returned."""

    def _audit_admin_read(self, request, target_obj=None, *, target_type=None, **detail):
        require_admin_read_audit(request, target_obj, target_type=target_type, **detail)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        self._audit_admin_read(
            request, target_type=self.model.__name__, target_id=unquote(object_id), admin_view="change"
        )
        return super().change_view(request, object_id, form_url, extra_context)

    def changelist_view(self, request, extra_context=None):
        self._audit_admin_read(request, target_type=self.model.__name__, admin_view="changelist")
        return super().changelist_view(request, extra_context)

    def add_view(self, request, form_url="", extra_context=None):
        self._audit_admin_read(request, target_type=self.model.__name__, admin_view="add")
        return super().add_view(request, form_url, extra_context)

    def delete_view(self, request, object_id, extra_context=None):
        self._audit_admin_read(
            request, target_type=self.model.__name__, target_id=unquote(object_id), admin_view="delete"
        )
        return super().delete_view(request, object_id, extra_context)

    def history_view(self, request, object_id, extra_context=None):
        self._audit_admin_read(
            request, target_type=self.model.__name__, target_id=unquote(object_id), admin_view="history"
        )
        response = super().history_view(request, object_id, extra_context)
        if not request.user.is_super_admin:
            facility = getattr(request, "current_facility", None)
            _mask_history_accounts(response, facility.pk if facility is not None else None)
        return response

    def get_search_results(self, request, queryset, search_term):
        if getattr(request, "resolver_match", None) and request.resolver_match.url_name == "autocomplete":
            self._audit_admin_read(request, target_type=self.model.__name__, admin_view="autocomplete")
        return super().get_search_results(request, queryset, search_term)


class AdminWriteAuditMixin:
    """Audit admin mutations atomically, including bulk deletion and inlines."""

    admin_audit_save_actions = ("create", "update")

    def get_admin_audit_changed_fields(self, request, obj, form, change):
        return list(getattr(form, "changed_data", ()))

    @staticmethod
    def _audit_facility(obj, action):
        """The facility whose audit chain records *action* on *obj*."""
        facility = (
            (None if action == "delete" else obj) if isinstance(obj, Facility) else getattr(obj, "facility", None)
        )
        if facility is None and hasattr(obj, "document_type"):
            facility = obj.document_type.facility
        return facility

    def _audit_admin_write(self, request, obj, action, changed_fields, *, target_id=None):
        from core.models import AuditLog
        from core.services.audit import audit_event
        from core.signals.audit import get_client_ip

        facility = self._audit_facility(obj, action)
        audit_event(
            getattr(AuditLog.Action, f"CONFIG_{action.upper()}"),
            user=request.user,
            actor=request.user,
            facility=facility,
            target_obj=obj,
            target_id=target_id,
            detail={"changed_fields": changed_fields},
            ip_address=get_client_ip(request),
        )

    @transaction.atomic
    def save_model(self, request, obj, form, change):
        action = "update" if change else "create"
        changed_fields = self.get_admin_audit_changed_fields(request, obj, form, change)
        super().save_model(request, obj, form, change)
        if action in self.admin_audit_save_actions and changed_fields is not None:
            self._audit_admin_write(request, obj, action, changed_fields)

    def delete_view(self, request, object_id, extra_context=None):
        try:
            return super().delete_view(request, object_id, extra_context)
        except DeletionTargetGoneError:
            # Refs #3258: the row went away between the confirmation page and
            # the lock. The answer of the admin for an object that does not
            # exist; the view's transaction, with its log entry, rolled back.
            return self._get_obj_does_not_exist_redirect(request, self.opts, object_id)

    # Refs #3258: the lock order of every admin deletion, shared with the
    # audit prune, the event import, the anonymisation, the approval of
    # retention proposals and the MFA bulk action: protection gates, the
    # records the deletion rewrites, the rows to delete in primary-key order,
    # every chain lock in key order, and only then the first audit row.

    def _lock_deletion_target(self, request, obj):
        """Take the locks of a single deletion and return the row as it is now."""
        from core.services.dynamic_protection import lock_dynamic_protection_many

        protection_facilities = _configuration_facility_ids([obj])
        if protection_facilities:
            lock_dynamic_protection_many(protection_facilities, exclusive=True)
        model = type(obj)
        _lock_rewritten_records(model, [obj.pk])
        # Refs #3258: lock the row before the chain lock of the audit row, in
        # the order its writers use. Not the key lock: foreign key checks of
        # writers that hold a chain lock need a key share lock on the row.
        locked = list(model._base_manager.filter(pk=obj.pk).select_for_update(no_key=True).values_list("pk", flat=True))
        # Read the row again under the lock, within the admin's reach: another
        # deletion may have committed while this one waited, and a second
        # audit row for it would record a deletion that never happened.
        # A row that left the admin's queryset counts as gone: for the user
        # admin that includes an account promoted to super admin, which a
        # facility admin no longer sees. Only a change of the permission that
        # keeps the row in the queryset reaches the check below.
        current = self.get_queryset(request).filter(pk__in=locked).first()
        if current is None:
            raise DeletionTargetGoneError(obj.pk)
        if not self.has_delete_permission(request, current):
            raise PermissionDenied
        return current

    @transaction.atomic
    def delete_model(self, request, obj):
        # The bulk deletion hands over rows it locked and read again itself;
        # after its chain locks no further row lock may follow.
        if not getattr(obj, "_admin_deletion_locked", False):
            obj = self._lock_deletion_target(request, obj)
        target_id = str(obj.pk)
        # Record the target before deletion clears its primary key.
        # The transaction rolls this entry back if deletion is rejected.
        self._audit_admin_write(request, obj, "delete", [], target_id=target_id)
        super().delete_model(request, obj)

    @transaction.atomic
    def delete_queryset(self, request, queryset):
        from core.services.audit.chain import advisory_lock_id, advisory_lock_name

        objects = list(queryset.order_by("pk"))
        from core.services.dynamic_protection import lock_dynamic_protection_many

        protection_facilities = _configuration_facility_ids(objects)
        if protection_facilities:
            lock_dynamic_protection_many(protection_facilities, exclusive=True)
        # Refs #3258: lock the rows in primary-key order before the chain
        # locks below; a writer of one of them holds its row and then waits
        # for the chain lock of its audit row. Not the key lock (see
        # ``_lock_deletion_target``). The rows read first bound the deletion:
        # a row that only matches the selection since then is not deleted.
        # Under the lock the selection is read again within that bound, so a
        # row that is gone or no longer matches is neither deleted nor audited.
        model = queryset.model
        selected = [obj.pk for obj in objects]
        _lock_rewritten_records(model, selected)
        locked = list(
            model._base_manager.filter(pk__in=selected)
            .order_by("pk")
            .select_for_update(no_key=True)
            .values_list("pk", flat=True)
        )
        objects = list(queryset.filter(pk__in=locked).order_by("pk"))
        # The object permission on the row as it is now, as in the single
        # deletion: the selection page checked it on the row it read first.
        # A row the admin may no longer delete stays, before any chain lock.
        # A selection built from the admin's queryset, as the changelist
        # builds it, has already dropped a row that left that queryset (an
        # account promoted to super admin for a facility admin) without a
        # warning.
        denied = {obj.pk for obj in objects if not self.has_delete_permission(request, obj)}
        if denied:
            objects = [obj for obj in objects if obj.pk not in denied]
            self.message_user(
                request,
                _("%(count)d %(items)s nicht gelöscht: Die Berechtigung zum Löschen fehlt.")
                % {"count": len(denied), "items": model_ngettext(self.opts, len(denied))},
                messages.WARNING,
            )
        for obj in objects:
            obj._admin_deletion_locked = True
        facility_ids = {obj.pk if isinstance(obj, Facility) else getattr(obj, "facility_id", None) for obj in objects}
        lock_ids = {fid: advisory_lock_id(fid) or 0 for fid in facility_ids}
        objects.sort(
            key=lambda obj: (
                lock_ids[obj.pk if isinstance(obj, Facility) else getattr(obj, "facility_id", None)],
                str(obj.pk),
            )
        )
        # Refs #3258: every chain lock in key order BEFORE the first audit
        # row. The audit prune holds the chain lock of its facility and then
        # needs SHARE ROW EXCLUSIVE on ``core_auditlog``; after its first
        # audit row this deletion holds ROW EXCLUSIVE there and must not wait
        # for another chain lock.
        chain_ids = {getattr(self._audit_facility(obj, "delete"), "pk", None) for obj in objects}
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                for facility_id in sorted(chain_ids, key=lambda fid: (advisory_lock_id(fid) or 0, str(fid))):
                    cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [advisory_lock_name(facility_id)])
        for obj in objects:
            self.delete_model(request, obj)

    @transaction.atomic
    def save_formset(self, request, form, formset, change):
        mutations = []
        for inline_form in formset.forms:
            if not inline_form.has_changed():
                continue
            obj = inline_form.instance
            if inline_form.cleaned_data.get("DELETE"):
                if not obj._state.adding:
                    mutations.append((obj, "delete", [], str(obj.pk)))
            else:
                action = "create" if obj._state.adding else "update"
                fields = [name for name in inline_form.changed_data if name != "DELETE"]
                mutations.append((obj, action, fields, None))
        super().save_formset(request, form, formset, change)
        for obj, action, changed_fields, target_id in mutations:
            self._audit_admin_write(request, obj, action, changed_fields, target_id=target_id)


class AccountNameAdminMixin:
    """Facility administrators see account names by the shared rule (Refs #3316).

    Lists and read-only fields name an account only if the record's facility
    may see it; system administrators keep every name. Writable fields stay
    untouched.
    """

    def account_facility_id(self, obj):
        return obj.facility_id

    def _names_all_accounts(self, request):
        return request.user.is_super_admin

    def _account_fields(self):
        return {
            field.name
            for field in self.model._meta.get_fields()
            if field.many_to_one and field.concrete and field.related_model is User
        }

    def _masked_account(self, name):
        attribute = f"account_{name}"
        if attribute not in self.__dict__:

            def column(obj):
                account = getattr(obj, name)
                return account_text(account, self.account_facility_id(obj)) if account is not None else "-"

            column.short_description = self.model._meta.get_field(name).verbose_name
            column.__name__ = attribute
            setattr(self, attribute, column)
        return attribute

    def _mask(self, request, names):
        if self._names_all_accounts(request):
            return names
        accounts = self._account_fields()
        return [self._masked_account(name) if isinstance(name, str) and name in accounts else name for name in names]

    def get_list_display(self, request):
        return self._mask(request, super().get_list_display(request))

    def _read_only_accounts(self, request, obj, readonly):
        if self._names_all_accounts(request):
            return set()
        accounts = self._account_fields()
        return accounts if not self.has_change_permission(request, obj) else accounts.intersection(readonly)

    def get_fields(self, request, obj=None):
        fields = super().get_fields(request, obj)
        hidden = self._read_only_accounts(request, obj, super().get_readonly_fields(request, obj))
        return list(
            dict.fromkeys(
                self._masked_account(name) if isinstance(name, str) and name in hidden else name for name in fields
            )
        )

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        hidden = self._read_only_accounts(request, obj, fields)
        return fields + [self._masked_account(name) for name in sorted(hidden)]

    def visible_account_search(self, request, queryset, search_term, relations):
        """Search account names only where the facility may see them."""
        facility = getattr(request, "current_facility", None)
        condition = None
        for relation in relations:
            match = visible_account_q(relation + "__", facility) & Q(
                **{relation + "__username__icontains": search_term}
            )
            condition = match if condition is None else condition | match
        return queryset.filter(condition)


class RoleBasedPermissionMixin(AdminReadAuditMixin, AdminWriteAuditMixin):
    """Delegiert ModelAdmin-Permissions an ``self.admin_site.has_role_permission``.

    Einzelne ModelAdmins (EventHistoryAdmin, AuditLogAdmin, etc.) ueberschreiben
    has_add/change/delete_permission explizit auf False — das gewinnt durch MRO
    gegen diesen Mixin.
    """

    def has_module_permission(self, request):
        return self.admin_site.has_role_permission(request)

    def has_view_permission(self, request, obj=None):
        return self.admin_site.has_role_permission(request)

    def has_add_permission(self, request):
        return self.admin_site.has_role_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.admin_site.has_role_permission(request)

    def has_delete_permission(self, request, obj=None):
        return self.admin_site.has_role_permission(request)


class SuperAdminOnlyAdminMixin(AdminReadAuditMixin, AdminWriteAuditMixin):
    """Permissions nur fuer super_admin (A2.3, Refs #1021).

    Fuer installationsweite Modelle oberhalb der Facility-Ebene (z.B.
    ``Organization``), die ein facility_admin nicht verwalten darf. Delegiert an
    ``self.admin_site.has_super_admin_permission`` (Single Source of Truth) —
    analog ``RoleBasedPermissionMixin``.
    """

    def has_module_permission(self, request):
        return self.admin_site.has_super_admin_permission(request)

    def has_view_permission(self, request, obj=None):
        return self.admin_site.has_super_admin_permission(request)

    def has_add_permission(self, request):
        return self.admin_site.has_super_admin_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.admin_site.has_super_admin_permission(request)

    def has_delete_permission(self, request, obj=None):
        return self.admin_site.has_super_admin_permission(request)


class FacilityScopedAdminMixin(RoleBasedPermissionMixin):
    """Delegiert Facility-Scoping an ``self.admin_site.scope_to_facility``.

    Verwendung als zusaetzliche Base-Klasse vor `ModelAdmin`:

        @admin.register(Client, site=anlaufstelle_admin_site)
        class ClientAdmin(FacilityScopedAdminMixin, ModelAdmin):
            ...
    """

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return self.admin_site.scope_to_facility(qs, request)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        """facility-FK zentral auf die eigene Facility begrenzen (A2.2, Refs #1021).

        non-super_admin darf in JEDEM facility-gescopten Admin nur die eigene
        Facility zuweisen; der ``ModelChoiceField``-Queryset validiert die
        geposteten PK serverseitig. Single Source of Truth statt Duplikat pro
        ModelAdmin (vgl. die lokale A2.1-Loesung im ``UserAdmin``).
        """
        if db_field.name == "facility" and not request.user.is_super_admin:
            current = getattr(request, "current_facility", None)
            kwargs["queryset"] = Facility.objects.filter(pk=current.pk) if current else Facility.objects.none()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        """facility serverseitig erzwingen (A2.2, Refs #1021).

        Defense-in-Depth gegen umgangene Form-Validierung: ein non-super_admin
        kann ueber einen gefaelschten POST keine fremde Facility setzen — die
        eigene Facility wird vor dem Speichern erzwungen. super_admin behaelt
        die freie Wahl.
        """
        if not request.user.is_super_admin:
            current = getattr(request, "current_facility", None)
            if current is not None:
                obj.facility = current
        super().save_model(request, obj, form, change)


class ReadOnlyDomainAdminMixin(FacilityScopedAdminMixin):
    """Fachobjekte im Admin strikt read-only (AUTHZ-1).

    Refs #1341: Client/Case/Event/WorkItem tragen reiche Service-Invarianten
    (Feld-Verschlüsselung, EventHistory-Diff, Vier-Augen-Löschung, Legal-Hold/
    Retention) und ihr Domänen-AuditLog entsteht ausschließlich in der
    Service-Schicht. Ein direkter Admin-Save würde all das umgehen. Deshalb ist
    Schreiben (Add/Change/Delete) gesperrt; die Read-Only-Sicht (View) bleibt
    erhalten — konsistent mit den bereits append-only gestellten Admins
    (EventHistory/Attachment/AuditLog/DeletionRequest).

    Erbt das Facility-Scoping (get_queryset) aus
    :class:`FacilityScopedAdminMixin`; die Write-Pfade (save_model,
    formfield_for_foreignkey) bleiben ererbt, greifen aber wegen der gesperrten
    Permissions nicht mehr.
    """

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
