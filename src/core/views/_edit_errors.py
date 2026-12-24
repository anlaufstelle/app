"""Shared presentation of failed HTML edit submissions."""

from contextlib import suppress

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from core.models import DocumentType
from core.services.attachments import replace_upload_key
from core.services.conditions import is_empty
from core.services.dynamic_data import format_dynamic_display_value, remove_restricted_fields
from core.views._dynamic_errors import add_dynamic_service_errors


def is_version_conflict(error):
    """Classify the explicit optimistic locking error codes."""
    return getattr(error, "code", None) in {"version_conflict", "invalid_token", "missing_token"}


def refresh_edit_visibility(user, data_form):
    """Recheck field policy after a service rejection, before reflecting POST."""
    if data_form is None or data_form.document_type is None:
        return []
    try:
        data_form.document_type.refresh_from_db(fields=["sensitivity"])
    except DocumentType.DoesNotExist:
        # The type was deleted while a new record was being saved, and its fields with it (Refs #3386).
        restricted = list(data_form.fields)
        data_form.fields.clear()
    else:
        restricted = remove_restricted_fields(user, data_form.document_type, data_form)
    # Validation may have cached conditions before the policy changed (Refs #2539).
    data_form.__dict__.pop("_conditions_payload_cache", None)
    return restricted


def _attachments(bound_field):
    """Stored files of a field, as listed by :func:`build_attachment_context`."""
    return getattr(bound_field.form, "_edit_attachments", {}).get(bound_field.name, ())


def _display_value(bound_field):
    """Render permitted values as text, without editable widgets or hidden data."""
    value = bound_field.value()
    if isinstance(bound_field.field, forms.FileField):
        if attachments := _attachments(bound_field):
            return "; ".join(f"{entry['filename']} ({entry['size']})" for entry in attachments)
        existing = getattr(bound_field.form, "_existing_file_slugs", ())
        return str(_("Datei vorhanden")) if value or bound_field.name in existing else "—"
    if isinstance(bound_field.field, forms.BooleanField) and value not in (None, ""):
        template = getattr(bound_field.form, "_field_templates", {}).get(bound_field.name)
        return str(format_dynamic_display_value(value, template))
    values = value if isinstance(value, (list, tuple)) else [value]
    choices = dict(bound_field.field.choices) if hasattr(bound_field.field, "choices") else {}
    labels = {str(key): str(label) for key, label in choices.items()}
    return ", ".join(labels.get(str(item), str(item)) for item in values if item not in (None, "")) or "—"


def _comparison_value(bound_field):
    """Compare field values rather than potentially ambiguous display labels."""
    value = bound_field.value()
    with suppress(ValidationError):
        value = bound_field.field.prepare_value(bound_field.field.to_python(value))
    values = value if isinstance(value, (list, tuple)) else [value]
    return [str(item) if item is not None else "" for item in values]


def _keeps_unoffered_values(own, current):
    """Whether saving again keeps the stored values of fields that *own* does not have (Refs #3374).

    A form states which fields it offered, and the others stay as they are. Only a form of
    another document type drops them. Main forms have no type of their own.
    """
    return own is None or getattr(own, "document_type", None) == getattr(current, "document_type", None)


def _files_differ(own_field, server_field, *, type_changed):
    """Whether saving again changes the stored files.

    A change of the document type discards them. Otherwise they stay, also those another
    person added, except for what the own edit does; an action on a file that is not there
    any more has no effect.
    """
    stored, has_files = (), False
    if server_field is not None:
        stored = _attachments(server_field)
        has_files = bool(stored) or server_field.name in getattr(server_field.form, "_existing_file_slugs", ())
    if type_changed and has_files:
        return True
    if own_field is None:
        return False
    form, name = own_field.form, own_field.name
    removed = {entry_id.strip() for entry_id in form.data.get(f"{name}__remove", "").split(",")}
    return bool(form.files.getlist(name)) or any(
        entry["entry_id"] in removed or form.files.getlist(replace_upload_key(name, entry["entry_id"]))
        for entry in stored
    )


def _differs(own_field, server_field, *, type_changed):
    """Whether saving the own form again changes what is stored for a field (Refs #3374)."""
    if isinstance((server_field or own_field).field, forms.FileField):
        return _files_differ(own_field, server_field, type_changed=type_changed)
    if own_field is None:
        return type_changed and not is_empty(server_field.value())
    if server_field is None:
        # An unset checkbox is no entry of the person.
        return own_field.value() is not False and any(_comparison_value(own_field))
    return _comparison_value(server_field) != _comparison_value(own_field)


def file_reselection_context(data_form):
    """Name the file fields whose uploads a failed submit could not keep.

    Browsers never refill file inputs, so a re-rendered form silently drops any
    chosen file. Used by the service-error path and by the plain form-invalid
    re-render of the edit views alike (Refs #2539).
    """
    files = getattr(data_form, "files", None)
    if files is None:
        return {"file_reselection_fields": []}
    return {
        "file_reselection_fields": [
            field.label
            for name, field in getattr(data_form, "fields", {}).items()
            if isinstance(field, forms.FileField)
            and any(files.getlist(key) for key in files if key == name or key.startswith(f"{name}__replace__"))
        ]
    }


def edit_error_context(
    error,
    data_form,
    restricted_keys=(),
    *,
    current_forms=(),
    current_version=None,
    current_form_state=None,
):
    """Keep bound forms; refresh guards only alongside an authorized comparison.

    Callers reload and authorize the owner and filter both forms before passing
    them here. This helper never queries owner data or copies raw POST fields.
    """
    display_error = error
    if is_version_conflict(error):
        display_error = ValidationError(
            _(
                "Der Datensatz wurde zwischenzeitlich bearbeitet oder der Versionsnachweis ist ungültig. "
                "Es wurde nichts gespeichert."
            ),
            code=error.code,
        )
    context = {
        "edit_notices": add_dynamic_service_errors(data_form, display_error, restricted_keys),
        **file_reselection_context(data_form),
        "has_edit_conflict": False,
    }
    if not is_version_conflict(error) or current_version is None or not current_forms:
        return context

    rows = []
    for own, current in current_forms:
        type_changed = not _keeps_unoffered_values(own, current)
        # Both field sets have already passed the role's visibility filter.
        for name in dict.fromkeys([*current.fields, *getattr(own, "fields", {})]):
            server_field = current[name] if name in current.fields else None
            own_field = own[name] if own is not None and name in own.fields else None
            field = server_field or own_field
            if field.is_hidden:
                continue
            server_value = _display_value(server_field) if server_field is not None else "—"
            rows.append(
                {
                    "label": field.label,
                    "value": server_value,
                    "differs": _differs(own_field, server_field, type_changed=type_changed),
                }
            )
    context.update(
        has_edit_conflict=True,
        edit_conflict_rows=rows,
        expected_updated_at=current_version,
        form_state_token=current_form_state,
    )
    return context
