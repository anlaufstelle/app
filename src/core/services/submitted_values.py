"""Refuse a transfer whose filled values would not all be stored (Refs #3352).

A device deletes its entry as soon as the server confirms it. Between filling a
form offline and its transfer a field can be deactivated, removed from its type,
deleted, restricted or recreated with another type. The services skip input
without a matching field, so the confirmation would hide the loss.

The view lists what the request carries and what its form reads
(``core.views._json_contracts.submitted_values``). The decision is made here,
inside the write transaction: the caller already holds the facility's gate from
``lock_dynamic_protection``, which field changes take exclusively. No field can
disappear between this check and the commit.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from core.services.compliance import user_can_see_field
from core.services.dynamic_data import decrypt_dynamic_text_data, file_marker_slugs
from core.services.entity_details import detail_input_name, visible_stored_details

#: What a set checkbox sends: "on" from the online form, "true" from a device.
CHECKED = frozenset({"on", "true"})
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


class ValuesNotStoredError(Exception):
    """Filled inputs without a field that takes them; carries names, never values."""

    def __init__(self, names: Iterable[str]):
        self.names = tuple(names)
        super().__init__("Submitted values without a matching field")


def refuse_lost_values(submitted: Iterable[SubmittedValue], document_type, user, *, stored_record=None) -> None:
    """Raise :class:`ValuesNotStoredError` if saving would drop a filled input.

    ``stored_record`` is the locked record of an edit that keeps its type. An
    edit sends every field of its form; a value that equals what the record
    holds stays stored and is no loss. Only values the person may read are
    compared, otherwise the answer would confirm a guess at a hidden one.
    """
    submitted = tuple(submitted)
    if not submitted:
        return
    available = _available_inputs(document_type, user)
    lost = [item for item in submitted if not item.read or item.field not in available]
    if lost and stored_record is not None:
        stored = _readable_inputs(stored_record, user)
        lost = [item for item in lost if not item.values or not _is_unchanged(stored.get(item.name), item.values)]
    if lost:
        raise ValuesNotStoredError(item.name for item in lost)


def _available_inputs(document_type, user) -> set[str]:
    if document_type is None:
        return set()
    assignments = document_type.fields.filter(field_template__is_active=True).select_related("field_template")
    return {
        detail_input_name(document_type.entity_type, assignment.field_template.slug)
        for assignment in assignments
        if user_can_see_field(user, document_type.sensitivity, assignment.field_template.sensitivity)
    }


def _readable_inputs(record, user) -> dict[str, Any]:
    # A task can have no type; its inputs keep the names of a task form.
    source = record.document_type
    entity_type = source.entity_type if source is not None else record.dynamic_entity_type
    visible = visible_stored_details(record, user)
    readable = decrypt_dynamic_text_data(visible) | dict.fromkeys(file_marker_slugs(visible), _FILE_AS_TEXT)
    return {detail_input_name(entity_type, slug): value for slug, value in readable.items()}


def _is_unchanged(stored: Any, values: Iterable[str]) -> bool:
    """Whether a form sends these texts for a stored value that nobody changed."""
    if stored is None:
        return False
    sent = {_plain(value) for value in values}
    if isinstance(stored, bool):
        return stored and {value.lower() for value in sent} <= CHECKED
    if isinstance(stored, list):
        # A form sends the selection in the order of its options.
        return sent == {_plain(str(item)) for item in stored}
    if isinstance(stored, (int, float)):
        try:
            return {float(value) for value in sent} == {float(stored)}
        except ValueError:
            return False
    return sent == {_plain(str(stored))}


def _plain(text: str) -> str:
    # Browsers change line breaks, form fields strip surrounding blanks, and a
    # time that was typed without seconds is stored with them.
    text = text.replace("\r\n", "\n").strip()
    return text[:5] if _FULL_MINUTE.fullmatch(text) else text
