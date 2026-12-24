"""Shared edit workflow for cases and people."""

from copy import copy

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import redirect, render
from django.views import View

from core.modules import FILE_VAULT_DISABLED, module_enabled
from core.retention.legal_holds import ActiveLegalHoldError, assert_record_unheld
from core.services.attachments import (
    apply_attachment_changes,
    build_attachment_context,
    discard_type_switch_file_chains,
    lock_attachment_batch_before_audit,
    preserve_file_markers,
    quota_backstop_audit_boundary,
    stage_attachment_uploads,
)
from core.services.client.restriction import PROCESSING_RESTRICTED_MESSAGE
from core.services.dynamic_data import decrypt_dynamic_text_data, file_marker_slugs, merge_dynamic_data
from core.services.entity_details import HIDDEN_SOURCE_VALUES_CODE
from core.services.events import split_file_and_text_data
from core.services.submitted_values import ValuesNotStoredError
from core.views._dynamic_errors import add_dynamic_service_errors
from core.views._edit_errors import (
    edit_error_context,
    file_reselection_context,
    is_version_conflict,
    refresh_edit_visibility,
)
from core.views._json_contracts import submitted_values
from core.views._owner_dynamic_fields import _file_field_slugs, _lock_invisible_document_type, _values_at_risk
from core.views._removed_fields import ask_about_removed_fields
from core.views.mixins import htmx_absage
from core.views.utils import refuse_held_form, refuse_read_only_form


class OwnerUpdateView(View):
    def get(self, request, pk):
        owner = self.get_owner(request, pk)
        try:
            assert_record_unheld(owner)
        except ActiveLegalHoldError:
            return refuse_held_form(request, self.detail_url_name, pk=owner.pk)
        read_only = self.read_only_message(owner)
        if read_only is not None:
            return refuse_read_only_form(request, read_only, self.detail_url_name, pk=owner.pk)
        form = self.owner_form(request, owner)
        type_locked = _lock_invisible_document_type(request, owner, form)
        doc_type = (
            None
            if type_locked
            else form.fields["document_type"].queryset.filter(pk=form["document_type"].value()).first()
        )
        data_form, _ = self.dynamic_form(
            request,
            doc_type,
            initial_data=decrypt_dynamic_text_data(owner.data_json),
            existing_file_slugs=file_marker_slugs(owner.data_json),
        )
        return self.render_edit(request, owner, form, data_form, type_locked=type_locked)

    def render_edit(self, request, owner, form, data_form, *, type_locked, submitted_data=None, errors=None):
        if submitted_data is None:
            data_json, original_document_type_id = owner.data_json, owner.document_type_id
        else:
            data_json, original_document_type_id = submitted_data
        context = {
            self.owner_context_key: owner,
            "form": form,
            "data_form": data_form,
            "is_edit": True,
            "expected_updated_at": (
                request.POST.get("expected_updated_at", "") if form.is_bound else owner.updated_at.isoformat()
            ),
            "dynamic_values_at_risk": _values_at_risk(owner, data_json, type_locked=type_locked),
            "original_document_type_id": original_document_type_id,
            "existing_attachments": build_attachment_context(owner),
        }
        context.update(self.owner_context(request, owner, form, submitted=submitted_data is not None))
        if errors is not None:
            context.update(errors)
        elif form.is_bound:
            context.update(file_reselection_context(data_form))
        return render(request, self.template_name, context)

    def update_options(self, request, owner):
        return {"expected_updated_at": request.POST.get("expected_updated_at") or None}

    def lock_before_discard(self, owner, fields):
        """Lock further rows :meth:`update_owner` needs; discarding files writes the first audit entry."""

    def read_only_message(self, owner):
        """Why the form must not open although no legal hold applies, or ``None``."""
        return None

    def unavailable_redirect(self, owner):
        return None

    def current_redirect(self, request, current):
        if self.processing_restricted(current):
            messages.error(request, PROCESSING_RESTRICTED_MESSAGE)
            return redirect(self.detail_url_name, pk=current.pk)
        return None

    def version_context(self, owner_form, current_form):
        return {}

    def post(self, request, pk):
        owner = self.get_owner(request, pk)
        # ModelForm validation mutates its instance. Snapshot the stored values first.
        old_data = dict(owner.data_json or {})
        old_type_id = owner.document_type_id
        stored_owner = copy(owner)
        update_options = self.update_options(request, owner)
        form = self.owner_form(request, owner, data=request.POST)
        type_locked = _lock_invisible_document_type(request, owner, form)
        submitted_data = (old_data, old_type_id)
        file_vault_enabled = module_enabled(owner.facility, "file_vault")
        if type_locked and not file_vault_enabled and request.FILES:
            form.add_error(None, FILE_VAULT_DISABLED)

        if not form.is_valid():
            data_form = (
                self.empty_dynamic_form()
                if type_locked
                else self.rerender_dynamic_form(
                    request,
                    request.POST.get("document_type"),
                    allow_inactive_pk=old_type_id,
                    initial_data=decrypt_dynamic_text_data(old_data),
                    files=request.FILES,
                    existing_file_slugs=file_marker_slugs(old_data),
                )
            )
            submitted = submitted_values(request, data_form, controls=form.fields)
            ask_about_removed_fields(request, data_form, submitted, record=stored_owner)
            return self.render_edit(
                request, owner, form, data_form, type_locked=type_locked, submitted_data=submitted_data
            )

        fields = dict(form.cleaned_data)
        doc_type = None if type_locked else fields.get("document_type")
        type_switched = not type_locked and (doc_type.pk if doc_type is not None else None) != old_type_id
        discard_files = file_vault_enabled and type_switched
        # Without the type the form has no field, but it still asks about what the page sent.
        data_form, restricted = self.dynamic_form(
            request,
            doc_type,
            data=request.POST,
            files=request.FILES,
            initial_data=decrypt_dynamic_text_data(old_data),
            existing_file_slugs=file_marker_slugs(old_data),
        )
        submitted = submitted_values(request, data_form, controls=form.fields)
        restricted += ask_about_removed_fields(request, data_form, submitted, record=stored_owner)
        if not data_form.is_valid():
            return self.render_edit(
                request, owner, form, data_form, type_locked=type_locked, submitted_data=submitted_data
            )
        file_fields, text_data = split_file_and_text_data(data_form.cleaned_data)

        committed = False
        staged_all = []
        try:
            if not type_locked:
                # A type removal must send the type and empty data together.
                merged = (
                    merge_dynamic_data(doc_type, text_data, old_data=old_data, restricted_slugs=restricted)
                    if doc_type is not None
                    else {}
                )
                # Type switches discard attachment chains, including slugs shared by both types.
                if not type_switched:
                    preserve_file_markers(owner, merged, old_data, _file_field_slugs(doc_type))
                fields["data_json"] = merged

            # Scan and encrypt before taking the transaction's audit-chain lock (#1956).
            staged_by_key = {}
            if doc_type is not None:
                staged_by_key, staged_all = stage_attachment_uploads(
                    owner, request.user, request.FILES, file_fields, doc_type, data_json=fields.get("data_json")
                )

            # A quota rejection must be audited after rollback (#2178).
            with quota_backstop_audit_boundary(), transaction.atomic():
                # Keep the attachment-row locks ahead of the facility audit-chain lock (#2260).
                lock_attachment_batch_before_audit(
                    owner,
                    request.user,
                    request.POST,
                    staged_by_key,
                    doc_type,
                    data_json=fields.get("data_json"),
                    discards_existing_chains=discard_files,
                )
                if discard_files:
                    self.lock_before_discard(owner, fields)
                    discard_type_switch_file_chains(owner, request.user)
                owner = self.update_owner(owner, request.user, submitted=submitted, **update_options, **fields)
                if doc_type is not None:
                    apply_attachment_changes(
                        owner,
                        request.user,
                        request.POST,
                        request.FILES,
                        file_fields,
                        doc_type,
                        staged_by_key=staged_by_key,
                    )
            committed = True
        except ValuesNotStoredError as refusal:
            return self.values_not_stored(request, form, data_form, submitted, stored_owner, refusal)
        except ValidationError as error:
            return self.rejected_edit(request, owner, form, data_form, restricted, error)
        finally:
            if not committed:
                for staged in staged_all:
                    staged.output_path.unlink(missing_ok=True)

        messages.success(request, self.success_message)
        return redirect(self.detail_url_name, pk=owner.pk)

    def values_not_stored(self, request, form, data_form, submitted, stored_owner, refusal):
        """Ask about fields that went away while the edit was saved (Refs #3386)."""
        current = self.get_owner(request, stored_owner.pk)
        type_locked = _lock_invisible_document_type(request, current, self.owner_form(request, current))
        if type_locked:
            form.fields.pop("document_type", None)
        ask_about_removed_fields(request, data_form, submitted, record=stored_owner, refused=refusal.names)
        return self.render_edit(
            request,
            current,
            form,
            data_form,
            type_locked=type_locked,
            submitted_data=(stored_owner.data_json or {}, stored_owner.document_type_id),
        )

    def rejected_edit(self, request, owner, form, data_form, restricted, error):
        response = self.unavailable_redirect(owner)
        if response is None and request.headers.get("HX-Request"):
            if any(getattr(item, "code", None) == "case_closed" for item in getattr(error, "error_list", [])):
                # Refs #3202: the read-only refusal swaps nothing; the form stays as it was.
                return htmx_absage("; ".join(error.messages))
            response = redirect(self.update_url_name, pk=owner.pk)
        if response is not None:
            safe_messages = add_dynamic_service_errors(data_form, error, restricted)
            messages.error(request, "; ".join(safe_messages))
            return response

        # Re-authorize the current record and fields before showing a comparison.
        current = self.get_owner(request, owner.pk)
        response = self.current_redirect(request, current)
        if response is not None:
            return response
        current_form = self.owner_form(request, current)
        current_locked = _lock_invisible_document_type(request, current, current_form)
        if current_locked:
            form.fields.pop("document_type", None)
            if data_form is not None:
                data_form.fields.clear()
        restricted = [*restricted, *refresh_edit_visibility(request.user, data_form)]
        comparison = {}
        if is_version_conflict(error):
            current_data_form, _ = self.dynamic_form(
                request,
                None if current_locked else current.document_type,
                initial_data=decrypt_dynamic_text_data(current.data_json),
                existing_file_slugs=file_marker_slugs(current.data_json),
            )
            current_data_form._edit_attachments = build_attachment_context(current)
            comparison = {
                "current_forms": [(form, current_form), (data_form, current_data_form)],
                "current_version": current.updated_at.isoformat(),
            }
            comparison.update(self.version_context(form, current_form))
        refused_type = getattr(error, "error_dict", {}).get("document_type", [])
        if "document_type" in form.fields and any(item.code == HIDDEN_SOURCE_VALUES_CODE for item in refused_type):
            # The service refused the change of the type as the form does; the answer stays at its field (Refs #3386).
            form.add_error("document_type", refused_type)
        # The form was valid before the service refused it: an error on it is that refusal, shown at
        # its field, and needs no notice above the form (Refs #3356).
        errors = None if form.errors else edit_error_context(error, data_form, restricted, **comparison)
        return self.render_edit(
            request,
            current,
            form,
            data_form,
            type_locked=current_locked,
            errors=errors,
        )
