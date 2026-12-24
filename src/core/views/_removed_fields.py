"""Ask before a page is saved without a value whose field is gone (Refs #3386).

A field can be deactivated, taken from its type, deleted or restricted while a page
is open. The page then comes back with everything the person entered and asks about
each of these fields. It is saved once the person agrees to go without the value.

The value travels under its own name, so a field that returns takes it without an
agreement. What the person may not read any more is not shown again: the page only
repeats the submitted name and states that a question is still open.

The names come from the request, so they can be invented. A field that no type of the
page has is therefore only recognised if the person may read it. Otherwise the page
answers as for a name the facility does not know and repeats what the request sent.
"""

from contextlib import suppress
from uuid import UUID

from django.utils.translation import gettext_lazy as _

from core.models import DocumentType, DocumentTypeField, FieldTemplate
from core.services.compliance import user_can_see_field
from core.services.dynamic_data import option_label_map
from core.services.entity_details import detail_slug
from core.services.submitted_values import BILLABLE_INPUT, CHECKED, lost_values
from core.services.system.field_types import BOOLEAN
from core.views._edit_errors import refresh_edit_visibility
from core.views._json_contracts import WITHHELD_FIELDS_INPUT, _wants_raw_json_response, discarded_fields


def ask_about_removed_fields(request, data_form, submitted, *, record=None, refused=()) -> list[str]:
    """Put the question into ``data_form``, which stays invalid while it is open.

    ``submitted`` are the values of this request. ``record`` is the edited record as it
    is stored, without the changes of a bound form. ``refused`` are the names the service
    refused under its lock; the rights are then read again, and the cause may already be
    gone. Returns the fields this removes from the form; their stored values have to stay.
    A device gets its answer from the caller and is never asked here.
    """
    if _wants_raw_json_response(request):
        return []
    withheld = refresh_edit_visibility(request.user, data_form) if refused else []
    lost = lost_values(submitted, data_form.document_type, request.user, stored_record=record)
    is_open = {item.field for item in lost} | {item.field for item in submitted if item.name in refused}
    agreed = discarded_fields(request) - is_open
    stored = data_form.stored_values or {}
    for slug, field in list(data_form.fields.items()):
        name = data_form.add_prefix(slug)
        if name in agreed and field.required and slug not in stored:
            # The field is back and cannot stay empty: the person sees the value in its place again.
            agreed.discard(name)
            data_form.required_again.add(slug)
        elif name in is_open | agreed:
            del data_form.fields[slug]
            withheld.append(slug)
    data_form.removed_fields = RemovedFields(request, data_form, record, is_open, agreed) if is_open | agreed else None
    return withheld


def withdraw_restricted_details(request, form, submitted, *, record=None) -> None:
    """Read the rights again after the service refused a task or an episode.

    A field can be restricted between the form and the service. The page that comes back may
    show neither the field nor its value, so it asks about the value as for any removed field.
    """
    form.details_restricted += refresh_edit_visibility(request.user, form.data_form)
    form.details_restricted += ask_about_removed_fields(request, form.data_form, submitted, record=record)


class RemovedFields:
    """The question of one page; ``items`` is read while the page is rendered."""

    def __init__(self, request, data_form, record, is_open, agreed):
        self._request, self._data_form, self._record = request, data_form, record
        self.is_open = bool(is_open)
        self._agreed = agreed
        self.names = sorted(is_open | agreed)

    def items(self) -> list[dict]:
        """Describe each field with the rights of this moment."""
        types = self._document_types()
        slugs = {name: detail_slug(name) for name in self.names}
        facility = self._request.current_facility
        templates = {
            template.slug: template
            for template in FieldTemplate.objects.for_facility(facility).filter(slug__in=slugs.values())
        }
        return [self._describe(name, templates.get(slug), types) for name, slug in slugs.items()]

    def _document_types(self):
        """The types this page is about: of the form, of the record and the submitted one."""
        form_type = self._data_form.document_type
        pks = {form_type.pk if form_type else None, self._record.document_type_id if self._record else None}
        with suppress(ValueError):
            pks.add(UUID(self._request.POST.get("document_type", "")))
        return list(DocumentType.objects.for_facility(self._request.current_facility).filter(pk__in=pks - {None}))

    def _describe(self, name, template, types):
        if name == BILLABLE_INPUT:
            return self._describe_billable()
        user = self._request.user
        if template is not None and not self._may_recognise(template, types):
            template = None
        own_level = template.sensitivity if template else ""
        levels = [document_type.sensitivity for document_type in types] or [DocumentType.Sensitivity.NORMAL]
        item = {"name": name, "label": name, "agreed": name in self._agreed, "inputs": [], "texts": []}
        if not all(user_can_see_field(user, level, own_level) for level in levels):
            return item | {"withheld": True}
        if template is not None:
            item["label"] = template.name
        for key, values in self._request.POST.lists():
            filled = [value for value in values if value.strip()]
            if key == name:
                item["inputs"] += [(key, value) for value in filled]
                item["texts"] += [_shown(value, template) for value in filled]
            elif filled and key in (f"{name}__remove", f"__remove_checkbox__{name}"):
                item["inputs"] += [(key, value) for value in filled]
                item["texts"] = [_("Datei entfernen")]
        for key in self._request.FILES:
            if key == name or key.startswith(f"{name}__replace__"):
                # A browser cannot fill in a file again. Its name keeps the question open.
                files = [upload.name for upload in self._request.FILES.getlist(key)]
                item["inputs"] += [(name, filename) for filename in files]
                item["texts"] += files
        # Not shown on the page before, so there is nothing to repeat although it may be read by now.
        item["withheld"] = not item["inputs"] and name in self._request.POST.getlist(WITHHELD_FIELDS_INPUT)
        return item

    def _describe_billable(self):
        """The page sends a hidden "false" as well; the last input is what the person chose."""
        chosen = "".join(self._request.POST.getlist(BILLABLE_INPUT)[-1:])
        return {
            "name": BILLABLE_INPUT,
            "label": _("Abrechenbar"),
            "agreed": BILLABLE_INPUT in self._agreed,
            "inputs": [(BILLABLE_INPUT, chosen)] if chosen else [],
            "texts": [_("Ja")] if chosen == "true" else [],
            "withheld": False,
        }

    def _may_recognise(self, template, types):
        """Whether the answer may depend on this field: a type of the page has it, or the person may read it.

        A field that left the type can still belong to one the person may not read.
        """
        user = self._request.user
        own = {document_type.pk for document_type in types}
        assigned = dict(
            DocumentTypeField.objects.filter(field_template=template).values_list(
                "document_type_id", "document_type__sensitivity"
            )
        )
        levels = [DocumentType.Sensitivity.NORMAL, *assigned.values()]
        return not own.isdisjoint(assigned) or all(
            user_can_see_field(user, level, template.sensitivity) for level in levels
        )


def _shown(value, template):
    if template is None:
        return value
    if template.field_type == BOOLEAN and value.strip().lower() in CHECKED:
        return _("Ja")
    return option_label_map(template.options_json).get(value, value)
