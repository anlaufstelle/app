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

import dataclasses
import functools
import logging

from django.contrib import messages
from django.contrib.admin.options import ActionLocation
from django.contrib.admin.utils import model_ngettext, unquote
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import OperationalError, transaction
from django.db.models import Q
from django.shortcuts import redirect
from django.utils.html import format_html
from django.utils.text import smart_split, unescape_string_literal
from django.utils.translation import gettext as _

from core.models import Facility, User
from core.services.account_labels import ACCOUNT_STATE_TEXT, account_label, account_text, visible_account_q
from core.utils.deadlock import is_deadlock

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
    from core.models import DocumentType, FieldTemplate, Organization, TimeFilter

    facility_ids = set()
    organization_ids = set()
    for obj in objects:
        if isinstance(obj, (DocumentType, FieldTemplate, TimeFilter)):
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


class DeletionRefusedError(Exception):
    """The rows have to stay; the message tells the admin why and what to do instead (Refs #3331)."""


class DeletionOvertakenError(DeletionRefusedError):
    """Rows that refer to the target arrived during the deletion, or another writer held them in a cycle."""

    def __init__(self):
        super().__init__(
            _(
                "Die Löschung wurde nicht ausgeführt: Während des Löschens kamen neue Einträge hinzu, die auf die "
                "Auswahl verweisen. Bitte versuchen Sie es erneut."
            )
        )


class DeletionReferences:
    """The rows a deletion writes besides its targets; none, unless an admin provides a subclass (Refs #3331)."""

    def lock_before_targets(self):
        """Lock the rows that come before the targets in the shared lock order."""

    def lock_after_targets(self):
        """Lock the rows that come after the targets and before the chain locks."""

    def complete(self):
        """Read the rows again behind the chain locks: is every one of them locked?"""
        return True


class _ReferenceAddedError(Exception):
    """A row started to refer to a target after the deletion had read the rows to lock."""


_DELETION_LOCK_ATTEMPTS = 3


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


# Form field and signing salt of the proof which rows the confirmation page of
# the delete action listed (Refs #3258).
_SELECTION_PROOF = "_confirmed_selection"
_SELECTION_PROOF_SALT = "core.admin.bulk-deletion.listed-rows"
_CONFIRMATION_MARKER = b'<input type="hidden" name="post" value="yes">'


def _bulk_deletion_of_the_confirmed_rows(delete_selected):
    """Django's delete action, bound to the rows its confirmation page listed (Refs #3258).

    The confirmation page carries a signed proof of the rows it listed. The
    confirmed deletion takes its locks first and hands Django only the rows
    that are locked, still within the admin's reach and among the listed
    ones. Django counts, logs and reports exactly the rows it then deletes;
    a row promoted out of reach before the lock is neither logged nor
    counted as deleted, and a posted row the page did not list stays. Listed
    rows that left the admin's reach count in one warning, also when none is
    left to delete. Without a valid proof nothing is deleted and the page
    asks again.
    """

    @functools.wraps(delete_selected)
    def action(modeladmin, request, queryset):
        if not request.POST.get("post"):
            return modeladmin._confirmation_page(delete_selected, request, queryset)
        confirmed = modeladmin._confirmed_selection(request)
        if confirmed is None:
            modeladmin.message_user(
                request,
                _("Die Auswahl ließ sich nicht bestätigen. Bitte bestätigen Sie die Löschung erneut."),
                messages.WARNING,
            )
            request.POST = request.POST.copy()
            del request.POST["post"]
            return modeladmin._confirmation_page(delete_selected, request, queryset)
        try:
            with transaction.atomic():
                objects = modeladmin._lock_bulk_deletion(request, queryset.filter(pk__in=confirmed))
                request._locked_bulk_deletion = objects
                try:
                    response = delete_selected(
                        modeladmin, request, queryset.model._base_manager.filter(pk__in=[obj.pk for obj in objects])
                    )
                finally:
                    del request._locked_bulk_deletion
        except DeletionRefusedError as refusal:
            modeladmin.message_user(request, str(refusal), messages.ERROR)
            return None
        return response

    return action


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

    def deletion_references(self, pks):
        """The rows the deletion of *pks* writes besides them and has to lock before its chain locks."""
        return DeletionReferences()

    def undeletable_reasons(self, request, pks):
        """Tell for each of the rows *pks* that has to stay why, as a message by primary key (Refs #3331).

        The deletion asks before its locks and again behind them.
        """
        return {}

    def _undeletable_on_the_page(self, request, pks):
        """The reasons as the page of this request shows them, asked once (Refs #3356).

        Only for what the page lists. A deletion asks anew behind its locks.
        """
        asked = request.__dict__.setdefault("_undeletable_on_the_page", {})
        rows = frozenset(pks)
        if rows not in asked:
            asked[rows] = self.undeletable_reasons(request, pks)
        return asked[rows]

    def report_undeletable(self, request, undeletable):
        """Decide about the chosen rows of a bulk deletion that have to stay, *undeletable* as above.

        An admin that gives reasons implements this: report them, and the
        deletion goes on with the other rows, or raise
        :class:`DeletionRefusedError`, and nothing is deleted.
        """
        raise NotImplementedError

    def get_deleted_objects(self, objs, request):
        """List on the confirmation page what the deletion removes, without the rows that have to stay.

        Django offers no confirmation as soon as one listed row is under
        ``PROTECT``, which would refuse the whole selection for it. The
        confirmed deletion has just left them out itself, behind its locks.
        """
        if getattr(request, "_locked_bulk_deletion", None) is not None:
            return super().get_deleted_objects(objs, request)
        undeletable = self._undeletable_on_the_page(request, [obj.pk for obj in objs])
        return super().get_deleted_objects([obj for obj in objs if obj.pk not in undeletable], request)

    def delete_view(self, request, object_id, extra_context=None):
        try:
            obj = self.get_object(request, unquote(object_id))
            if obj is not None and self.has_delete_permission(request, obj):
                self._refuse(self._undeletable_on_the_page(request, [obj.pk]).get(obj.pk))
            return super().delete_view(request, object_id, extra_context)
        except DeletionTargetGoneError:
            # Refs #3258: the row went away between the confirmation page and
            # the lock. The answer of the admin for an object that does not
            # exist; the view's transaction, with its log entry, rolled back.
            return self._get_obj_does_not_exist_redirect(request, self.opts, object_id)
        except DeletionRefusedError as refusal:
            self.message_user(request, str(refusal), messages.ERROR)
            change_page = f"{self.admin_site.name}:{self.opts.app_label}_{self.opts.model_name}_change"
            return redirect(change_page, object_id)

    @staticmethod
    def _refuse(reason):
        if reason is not None:
            raise DeletionRefusedError(reason)

    def get_actions(self, request, action_location=ActionLocation.CHANGE_LIST):
        actions = super().get_actions(request, action_location=action_location)
        deletion = actions.get("delete_selected")
        if deletion is not None:
            actions["delete_selected"] = dataclasses.replace(
                deletion, func=_bulk_deletion_of_the_confirmed_rows(deletion.func)
            )
        return actions

    def _selection_salt(self, request):
        # Signing protects integrity but leaves the payload readable. Keep the session key out of it.
        facility = getattr(request, "current_facility", None)
        session = getattr(request, "session", None)
        return ":".join(
            (
                _SELECTION_PROOF_SALT,
                self.opts.label,
                str(request.user.pk),
                str(getattr(facility, "pk", "")),
                getattr(session, "session_key", None) or "",
            )
        )

    def _selection_proof(self, request, pks):
        return signing.dumps(sorted(map(str, pks)), salt=self._selection_salt(request), compress=True)

    def _confirmed_selection(self, request):
        """Return the signed selection from this administrator's confirmation page."""
        try:
            rows = signing.loads(request.POST.get(_SELECTION_PROOF, ""), salt=self._selection_salt(request))
        except signing.BadSignature:
            return None
        return {self.model._meta.pk.to_python(value) for value in rows}

    def _bind_confirmation(self, request, response, pks):
        """Put the proof of the listed rows into the form of Django's confirmation page."""
        if not hasattr(response, "add_post_render_callback"):
            return

        def add_proof(rendered):
            field = format_html('<input type="hidden" name="{}" value="{}">', _SELECTION_PROOF, proof).encode()
            rendered.content = rendered.content.replace(_CONFIRMATION_MARKER, field + _CONFIRMATION_MARKER)

        proof = self._selection_proof(request, pks)
        response.add_post_render_callback(add_proof)

    def _confirmation_page(self, delete_selected, request, queryset):
        response = delete_selected(self, request, queryset)
        if response is not None:
            pks = [obj.pk for obj in queryset]
            self._bind_confirmation(request, response, pks)
            # ``get_deleted_objects`` left these rows out of the list. The page
            # names them, and it offers no confirmation without any other row
            # (``admin/core/delete_selected_confirmation.html``, Refs #3331).
            undeletable = self._undeletable_on_the_page(request, pks)
            response.context_data |= {
                "kept_rows": [(obj, undeletable[obj.pk]) for obj in queryset if obj.pk in undeletable],
                "nothing_to_delete": len(undeletable) == len(pks),
            }
        return response

    def _listed_selection(self, request):
        """The confirmed rows of a confirmed deletion, empty without a valid proof."""
        if request.method != "POST" or not request.POST.get("post"):
            return set()
        return self._confirmed_selection(request) or set()

    def _chosen_rows_out_of_reach(self, request, read_first, kept):
        """Count chosen rows that still exist but left the admin's queryset (Refs #3258).

        Chosen are the rows the deletion read first and the rows the
        confirmation page listed, both within the admin's queryset when they
        were read; the action's queryset drops a row that left it before the
        deletion reads it. Only the server's listing counts, so the key of a
        row the admin never reached tells nothing about that row. A row still
        in the admin's queryset left only the selection's filter and is no
        skipped target.
        """
        chosen = (read_first | self._listed_selection(request)) - kept
        if not chosen:
            return 0
        candidates = set(self.model._base_manager.filter(pk__in=chosen).values_list("pk", flat=True))
        candidates.difference_update(self.get_queryset(request).filter(pk__in=candidates).values_list("pk", flat=True))
        return len(candidates)

    def _warn_skipped(self, request, skipped):
        """One warning for the skipped targets of a bulk deletion, naming none of them."""
        if skipped:
            self.message_user(
                request,
                _("%(count)d %(items)s nicht gelöscht: Die Berechtigung zum Löschen fehlt.")
                % {"count": skipped, "items": model_ngettext(self.opts, skipped)},
                messages.WARNING,
            )

    # Refs #3258: the lock order of every admin deletion, shared with the
    # audit prune, the event import, the anonymisation, the approval of
    # retention proposals and the MFA bulk action: protection gates, the
    # records the deletion rewrites, the rows to delete in primary-key order,
    # every chain lock in key order, and only then the first audit row.
    # A facility that disappears while the deletion waits for its gate took
    # its rows along; they are missing when the rows are read again, and the
    # deletion answers as for any row that is gone (Refs #3331).

    def _lock_rows_and_chains(self, model, pks, read_again):
        """Take every lock of a deletion after its gates; return the rows to delete in chain order.

        *read_again* gets the keys of the rows that are locked by then and
        returns those to delete, as they are now. Not the key lock on them:
        foreign key checks of writers that hold a chain lock need a key share
        lock on the row (Refs #3258).

        A record may start to refer to a target after the deletion read what
        to lock. Behind the chain locks such a record must not be locked any
        more: its other writers hold it and then wait for a chain. The rows
        are therefore read again at the end. With a new one among them the
        savepoint is rolled back, which releases the locks of this attempt,
        and the locks start over with that row included. After
        ``_DELETION_LOCK_ATTEMPTS`` the deletion is refused (Refs #3331).

        A writer with another order closes a cycle: a package import writes
        the quick templates before it rewrites the cases. If PostgreSQL aborts
        the deletion for it, the deletion is refused right away (Refs #3359).
        """
        from core.services.audit.chain import lock_chains

        for _attempt in range(_DELETION_LOCK_ATTEMPTS):
            try:
                with transaction.atomic():
                    references = self.deletion_references(pks)
                    references.lock_before_targets()
                    locked = list(
                        model._base_manager.filter(pk__in=pks)
                        .order_by("pk")
                        .select_for_update(no_key=True)
                        .values_list("pk", flat=True)
                    )
                    references.lock_after_targets()
                    objects = read_again(locked)
                    # Every chain lock in key order BEFORE the first audit row (see ``lock_chains``).
                    chains = {obj.pk: getattr(self._audit_facility(obj, "delete"), "pk", None) for obj in objects}
                    chain_order = lock_chains(chains.values())
                    if not references.complete():
                        raise _ReferenceAddedError
                    return sorted(objects, key=lambda obj: (chain_order.index(chains[obj.pk]), str(obj.pk)))
            except _ReferenceAddedError:
                continue
            except OperationalError as exc:
                if not is_deadlock(exc):
                    raise
                raise DeletionOvertakenError from exc
        raise DeletionOvertakenError

    def _lock_deletion_target(self, request, obj):
        """Take the locks of a single deletion and return the row as it is now."""
        from core.services.dynamic_protection import lock_dynamic_protection_many

        protection_facilities = _configuration_facility_ids([obj])
        if protection_facilities:
            lock_dynamic_protection_many(protection_facilities, exclusive=True, skip_missing=True)

        def read_again(locked):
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
            return [current]

        [current] = self._lock_rows_and_chains(type(obj), [obj.pk], read_again)
        # Ask again behind the chain lock: no further row naming the account can
        # enter the chain of the account's facility until the deletion ends. The
        # chain of another facility and the system chain are not held; a row
        # added there meanwhile makes the database refuse the deletion, which
        # then rolls back as a whole.
        self._refuse(self.undeletable_reasons(request, [current.pk]).get(current.pk))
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

    def _lock_bulk_deletion(self, request, queryset):
        """Take the locks of a bulk deletion, report the rows it passes over and return the rows to delete.

        The caller's transaction holds the locks. The returned rows are
        locked, read again under the lock and may be deleted by the admin;
        until that transaction ends no other session changes or deletes them.
        They come in the order of their chain locks.
        """
        from core.services.dynamic_protection import lock_dynamic_protection_many

        objects = list(queryset.order_by("pk"))
        undeletable = self.undeletable_reasons(
            request, [obj.pk for obj in objects if self.has_delete_permission(request, obj)]
        )
        objects = [obj for obj in objects if obj.pk not in undeletable]
        protection_facilities = _configuration_facility_ids(objects)
        if protection_facilities:
            lock_dynamic_protection_many(protection_facilities, exclusive=True, skip_missing=True)
        # Refs #3258: the rows read first bound the deletion: a row that only
        # matches the selection since then is not deleted. Under the lock the
        # selection is read again within that bound, so a row that is gone or
        # no longer matches is neither deleted nor audited.
        selected = [obj.pk for obj in objects]
        skipped = 0

        def read_again(locked):
            # The object permission on the row as it is now, as in the single
            # deletion: the selection page checked it on the row it read first.
            # A row the admin may no longer delete stays, before any chain lock.
            # So does a chosen row that left the admin's queryset (an account
            # promoted to super admin for a facility admin); both count as
            # skipped, in one warning that names none of them (Refs #3258).
            nonlocal skipped
            objects = list(queryset.filter(pk__in=locked).order_by("pk"))
            allowed = [obj for obj in objects if self.has_delete_permission(request, obj)]
            skipped = (len(objects) - len(allowed)) + self._chosen_rows_out_of_reach(
                request, set(selected), {obj.pk for obj in objects} | undeletable.keys()
            )
            return allowed

        objects = self._lock_rows_and_chains(queryset.model, selected, read_again)
        # Ask again behind the chain locks, as in ``_lock_deletion_target``.
        undeletable |= self.undeletable_reasons(request, [obj.pk for obj in objects])
        self._warn_skipped(request, skipped)
        if undeletable:
            self.report_undeletable(request, undeletable)
        return [obj for obj in objects if obj.pk not in undeletable]

    @transaction.atomic
    def delete_queryset(self, request, queryset):
        # The confirmed delete action took these locks before Django counted
        # and logged the rows, and reported the skipped ones (Refs #3258).
        objects = getattr(request, "_locked_bulk_deletion", None)
        if objects is None:
            objects = self._lock_bulk_deletion(request, queryset)
        for obj in objects:
            obj._admin_deletion_locked = True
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

    def visible_account_match(self, request, term, relations):
        """Match one search word in account names only where the facility may see them."""
        facility = getattr(request, "current_facility", None)
        condition = Q()
        for relation in relations:
            condition |= visible_account_q(relation + "__", facility) & Q(**{relation + "__username__icontains": term})
        return condition


def search_terms(search_term):
    """The words of an admin search, split and unquoted as Django's admin search does."""
    for term in smart_split(search_term):
        if term.startswith(('"', "'")) and term[0] == term[-1]:
            term = unescape_string_literal(term)
        yield term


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


class FixedFacilityAdminMixin(FacilityScopedAdminMixin):
    """The facility of a record is chosen when it is added and read-only afterwards (Refs #3359).

    A read-only field is no field of the form, so a submitted ``facility`` has
    no effect either.
    """

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        return fields if obj is None else (*fields, "facility")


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
