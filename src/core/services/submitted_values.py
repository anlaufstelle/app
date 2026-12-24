"""Refuse to save filled values that would not all be stored (Refs #3352, #3386).

A device deletes its entry as soon as the server confirms it, and a page shows a
success message. Between opening a form and saving it a field can be deactivated,
removed from its type, deleted, restricted or recreated with another type. The
services skip input without a matching field, so the confirmation would hide the
loss.

The view lists what the request carries and what its form reads
(``core.views._json_contracts.submitted_values``). The decision is made here. A
page asks for it before saving, to name the fields. It is made again inside the
write transaction: the caller already holds the facility's gate from
``lock_dynamic_protection``, which field changes take exclusively. No field can
disappear between this second check and the commit.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from typing import Any

from core.models import DocumentType, DocumentTypeField, FieldTemplate, Settings
from core.modules import active_modules
from core.services.compliance import user_can_see_field
from core.services.dynamic_data import decrypt_dynamic_text_data, file_marker_slugs
from core.services.entity_details import detail_input_name, detail_slug, visible_stored_details

#: What a set checkbox sends: "on" from the online form, "true" from a device.
CHECKED = frozenset({"on", "true"})
#: The mark of a contact that belongs to the module for time budgets, not to a field.
#: It cannot be the key of a field, because a slug holds no underscore.
BILLABLE_INPUT = "_is_billable"
#: What scripts from before this check send for a stored file nobody changed.
_FILE_AS_TEXT = "[object Object]"
_FULL_MINUTE = re.compile(r"(\d\d:\d\d):00")


@dataclass(frozen=True)
class SubmittedValue:
    """One filled input of a request."""

    #: The submitted name; the only part that may appear in an answer.
    name: str
    #: The input name of the field it belongs to.
    field: str
    #: The submitted text; empty for an upload.
    values: tuple[str, ...]
    #: Whether the form of this request reads the input completely.
    read: bool
    #: Whether the field was offered and nothing is filled in.
    emptied: bool = False
    #: Whether this is what a device sends for an unset checkbox; in a text field
    #: the same word is what the person typed.
    unset: bool = False


class ValuesNotStoredError(Exception):
    """Filled inputs without a field that takes them; carries names, never values."""

    def __init__(self, names: Iterable[str]):
        self.names = tuple(names)
        super().__init__("Submitted values without a matching field")


def refuse_lost_values(submitted: Iterable[SubmittedValue], document_type, user, *, stored_record=None) -> None:
    """Raise :class:`ValuesNotStoredError` if saving would drop what the person entered."""
    lost = lost_values(submitted, document_type, user, stored_record=stored_record)
    if lost:
        raise ValuesNotStoredError(item.name for item in lost)


def lost_values(
    submitted: Iterable[SubmittedValue], document_type, user, *, stored_record=None
) -> list[SubmittedValue]:
    """The inputs that saving would drop.

    ``stored_record`` is the record of an edit. The form sends every field, so a
    value that equals what the record holds stays stored and is no loss; a change
    of the type discards it. An emptied field is a loss as long as the stored
    value would stay. Only values the person may read are compared, otherwise the
    answer would confirm a guess at a hidden one or tell that there is one.
    """
    submitted = tuple(submitted)
    if not submitted:
        return []
    available, inactive = _type_inputs(document_type, user)
    if any(item.field == BILLABLE_INPUT for item in submitted):
        # The switch is written under the same gate; a cached relation can be older.
        settings = Settings.objects.filter(facility_id=user.facility_id).first()
        available |= {BILLABLE_INPUT} if "time_budget" in active_modules(settings) else set()
    lost = [item for item in submitted if not item.read or item.field not in available]
    if not lost:
        return []
    types = _field_types(lost, user)
    lost = [
        replace(item, values=(), emptied=True)
        if item.unset and types.get(item.field) == FieldTemplate.FieldType.BOOLEAN
        else item
        for item in lost
    ]
    if stored_record is None:
        return [item for item in lost if not item.emptied]
    stored = _readable_inputs(stored_record, user)
    keeps_type = stored_record.document_type_id == (document_type.pk if document_type is not None else None)

    def is_lost(item):
        if item.emptied:
            return (keeps_type or item.field in inactive) and _is_filled(stored.get(item.name))
        return not (keeps_type and _is_unchanged(stored.get(item.name), item.values, types.get(item.field)))

    return [item for item in lost if is_lost(item)]


def _type_inputs(document_type, user) -> tuple[set[str], set[str]]:
    """The inputs of the type the person can fill in, and those of its inactive fields."""
    available: set[str] = set()
    inactive: set[str] = set()
    if document_type is None:
        return available, inactive
    # The instance of the caller can be older than the gate; the protection of its type is read again.
    assignments = DocumentTypeField.objects.filter(document_type=document_type.pk)
    for assignment in assignments.select_related("document_type", "field_template"):
        template = assignment.field_template
        name = detail_input_name(document_type.entity_type, template.slug)
        if not template.is_active:
            inactive.add(name)
        elif user_can_see_field(user, assignment.document_type.sensitivity, template.sensitivity):
            available.add(name)
    return available, inactive


def _field_types(items, user) -> dict[str, str]:
    """The types of the given inputs, as far as their fields still exist."""
    slugs = {item.field: detail_slug(item.field) for item in items}
    templates = FieldTemplate.objects.for_facility(user.facility_id).filter(slug__in=set(slugs.values()))
    types = dict(templates.values_list("slug", "field_type"))
    return {name: types[slug] for name, slug in slugs.items() if slug in types}


def _readable_inputs(record, user) -> dict[str, Any]:
    # A task can have no type; its inputs keep the names of a task form.
    source = record.document_type
    entity_type = source.entity_type if source is not None else record.dynamic_entity_type
    visible = visible_stored_details(record, user)
    readable = decrypt_dynamic_text_data(visible) | dict.fromkeys(file_marker_slugs(visible), _FILE_AS_TEXT)
    stored = {detail_input_name(entity_type, slug): value for slug, value in readable.items()}
    if entity_type == DocumentType.EntityType.EVENT:
        stored[BILLABLE_INPUT] = record.is_billable
    return stored


def _is_filled(stored: Any) -> bool:
    # Zero is a value. A page never sends a stored file again, so its missing input says nothing.
    return stored is not None and stored is not False and stored not in ("", [], _FILE_AS_TEXT)


def _is_unchanged(stored: Any, values: tuple[str, ...], field_type: str | None) -> bool:
    """Whether a form sends these texts for a stored value that nobody changed."""
    if stored is None or not values:
        return False
    sent = {_plain(value) for value in values}
    if isinstance(stored, bool):
        return stored and {value.lower() for value in sent} <= CHECKED
    if isinstance(stored, list):
        # A form sends the selection in the order of its options.
        return sent == {_plain(str(item)) for item in stored}
    if isinstance(stored, (int, float)):
        try:
            # Exact: two large numbers can be the same floating point value.
            return all(Decimal(value) == Decimal(str(stored)) for value in sent)
        except InvalidOperation:
            return False
    held = _plain(str(stored))
    if field_type == FieldTemplate.FieldType.TIME:
        # A time that was typed without seconds is stored with them.
        return {_without_full_minute(value) for value in sent} == {_without_full_minute(held)}
    return sent == {held}


def _plain(text: str) -> str:
    # Browsers change line breaks, and form fields strip surrounding blanks.
    return text.replace("\r\n", "\n").strip()


def _without_full_minute(text: str) -> str:
    return text[:5] if _FULL_MINUTE.fullmatch(text) else text
