from typing import cast

from django import forms
from django.core.validators import FileExtensionValidator
from django.utils.translation import gettext_lazy as _

from core.forms.mixins import TailwindFormMixin
from core.models import DocumentType, FieldTemplate


class PackageSelectionForm(forms.Form):
    scope = forms.ChoiceField(
        label=_("Umfang"),
        choices=(("all", _("Ganze Konfiguration")), ("selected", _("Einzelne Typen und Feldvorlagen"))),
        widget=forms.RadioSelect,
        initial="all",
    )
    document_types = forms.MultipleChoiceField(
        label=_("Dokumentationstypen"), required=False, widget=forms.CheckboxSelectMultiple
    )
    field_templates = forms.MultipleChoiceField(
        label=_("Feldvorlagen"), required=False, widget=forms.CheckboxSelectMultiple
    )
    include_time_filters = forms.BooleanField(label=_("Zeitfenster mitnehmen"), required=False, initial=True)
    include_quick_templates = forms.BooleanField(label=_("Schnellvorlagen mitnehmen"), required=False, initial=True)
    include_prefilled = forms.BooleanField(label=_("Vorbelegte Werte mitnehmen"), required=False, initial=True)

    def clean(self):
        values = super().clean() or self.cleaned_data
        if values.get("scope") == "selected" and not (values.get("document_types") or values.get("field_templates")):
            raise forms.ValidationError(_("Wählen Sie mindestens einen Typ oder eine Feldvorlage aus."))
        return values


class PackageExportForm(PackageSelectionForm):
    def __init__(self, *args, facility, **kwargs):
        super().__init__(*args, **kwargs)
        kinds = (
            DocumentType.objects.for_facility(facility)
            .exclude(entity_type=DocumentType.EntityType.KNOWLEDGE)
            .order_by("sort_order", "slug")
            .prefetch_related("fields__field_template")
        )
        choices = []
        for kind in kinds:
            name = _entry_name(kind)
            fields = sorted(assignment.field_template.name for assignment in kind.fields.all())
            if fields:
                name = _("%(type)s mit %(fields)s") % {"type": name, "fields": ", ".join(fields)}
            choices.append((kind.slug, name))
        cast("forms.MultipleChoiceField", self.fields["document_types"]).choices = choices
        from core.services.knowledge_schema import without_knowledge_core_templates

        cast("forms.MultipleChoiceField", self.fields["field_templates"]).choices = [
            (field.slug, _entry_name(field))
            for field in without_knowledge_core_templates(FieldTemplate.objects.for_facility(facility)).order_by(
                "name", "slug"
            )
        ]


def _entry_name(entry):
    return entry.name if entry.is_active is not False else _("%(name)s (inaktiv)") % {"name": entry.name}


def _catalog_entry_name(name, slug, existing):
    if existing is None:
        return name
    label = _("%(name)s – bereits vorhanden") if slug in existing else _("%(name)s – neu")
    return label % {"name": name}


DEFAULT_PACKAGE_IMPORT_MODE = "keep"


class PackageUploadForm(forms.Form):
    file = forms.FileField(label=_("Paketdatei"), validators=[FileExtensionValidator(["yaml", "yml"])])


class PackageImportSelectionForm(PackageSelectionForm):
    on_existing = forms.ChoiceField(
        label=_("Vorhandene Konfiguration"),
        choices=(("keep", _("Behalten")), ("update", _("Angleichen")), ("copy", _("Als Kopie importieren"))),
        widget=forms.RadioSelect,
        initial=DEFAULT_PACKAGE_IMPORT_MODE,
    )
    apply_retention = forms.BooleanField(label=_("Aufbewahrungsfrist übernehmen"), required=False)

    def __init__(self, *args, package, existing_types=None, existing_fields=None, **kwargs):
        super().__init__(*args, **kwargs)
        fields = {field.slug: _entry_name(field) for field in package.field_templates}
        choices = []
        for kind in package.document_types:
            name = _entry_name(kind)
            if existing_types is not None and kind.slug.startswith("standard-"):
                name = _("%(name)s (Standardtyp)") % {"name": name}
            names = [fields[ref.template_slug] for ref in kind.field_refs]
            if names:
                name = _("%(type)s mit %(fields)s") % {"type": name, "fields": ", ".join(names)}
            choices.append((kind.slug, _catalog_entry_name(name, kind.slug, existing_types)))
        cast("forms.MultipleChoiceField", self.fields["document_types"]).choices = choices
        cast("forms.MultipleChoiceField", self.fields["field_templates"]).choices = [
            (slug, _catalog_entry_name(name, slug, existing_fields)) for slug, name in fields.items()
        ]


class DocumentTypeCopyForm(TailwindFormMixin, forms.Form):
    name = forms.CharField(label=_("Name"), max_length=DocumentType._meta.get_field("name").max_length)
    include_fields = forms.BooleanField(label=_("Feldgruppen und Zuordnungen"), required=False, initial=True)
    include_conditions = forms.BooleanField(label=_("Bedingungen"), required=False, initial=True)
    include_quick_templates = forms.BooleanField(label=_("Schnellvorlagen"), required=False)
    clone_fields = forms.BooleanField(
        label=_("Feldvorlagen als eigene Kopien"),
        required=False,
        help_text=_("Geteilte Vorlagen wirken bei Änderungen auf beide Typen. Kopien behalten den Berichtsschlüssel."),
    )

    def clean(self):
        values = super().clean() or self.cleaned_data
        if not values.get("include_fields") and (values.get("include_conditions") or values.get("clone_fields")):
            raise forms.ValidationError(_("Bedingungen und eigene Feldvorlagen benötigen Feldzuordnungen."))
        return values
