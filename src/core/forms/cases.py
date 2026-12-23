"""Forms for case management."""

from typing import cast

from django import forms
from django.core.exceptions import ValidationError
from django.urls import reverse, reverse_lazy
from django.utils.translation import gettext_lazy as _

from core.forms.dynamic import DynamicDataForm, configure_entity_document_type
from core.forms.fields import StoredAccountChoiceField
from core.forms.mixins import PinnedClientMixin, TailwindFormMixin, stored_account
from core.models import Case, DocumentType
from core.modules import module_enabled
from core.services.account_labels import account_text
from core.services.case.cases import CLOSED_CASE_BUDGET_LOCKED, assignable_case_leads, case_form_state_token
from core.services.entity_details import changes_hidden_source_values, visible_stored_details


class DynamicCaseDataForm(DynamicDataForm):
    """Fall-Auspraegung der dynamischen ``data_json``-Form (M2 P8, Refs #1058).

    Bewusst ohne eigenen Body — der komplette Feldaufbau liegt in
    :class:`~core.forms.dynamic.DynamicDataForm`.

    M24/AP4 (Refs #1738, ADR-039 §9): Der Skip ``exclude_file_fields = True``
    ist **ersatzlos entfallen** (Spiegel aus
    :class:`~core.forms.clients.DynamicClientDataForm`). Die Klasse bleibt
    (leer) bestehen — stabiler Importpfad und stabiler Logname.
    """


# A plausibility cap for the input; the column itself allows more (Refs #2800).
MAX_TIME_BUDGET_MINUTES = 10_000 * 60
TIME_BUDGET_PARTS = ("time_budget_hours", "time_budget_remainder")


def time_budget_from_parts(hours, minutes):
    if hours is None and minutes is None:
        return None
    return (hours or 0) * 60 + (minutes or 0)


def time_budget_limit_error(budget):
    """The range shared by case, goal and milestone budgets; ``None`` (no budget) is always valid."""
    if budget == 0:
        return _("Das Zeitbudget muss mindestens eine Minute betragen.")
    if budget is not None and budget > MAX_TIME_BUDGET_MINUTES:
        return _("Das Zeitbudget darf höchstens 10.000 Stunden betragen.")
    return None


class TimeBudgetForm(TailwindFormMixin, forms.Form):
    time_budget_hours = forms.IntegerField(label=_("Stunden"), min_value=0, required=False)
    time_budget_remainder = forms.IntegerField(label=_("Minuten"), min_value=0, max_value=59, required=False)

    def __init__(self, *args, minutes=None, **kwargs):
        super().__init__(*args, auto_id=False, **kwargs)
        if minutes is not None:
            self.initial.update(zip(TIME_BUDGET_PARTS, divmod(minutes, 60), strict=True))

    def clean(self):
        data = super().clean() or self.cleaned_data
        if not any(key in self.errors for key in TIME_BUDGET_PARTS):
            error = time_budget_limit_error(time_budget_from_parts(*(data.get(key) for key in TIME_BUDGET_PARTS)))
            if error is not None:
                self.add_error("time_budget_hours", error)
        return data

    def budget_minutes(self):
        return time_budget_from_parts(*(self.cleaned_data.get(field) for field in TIME_BUDGET_PARTS))


class CaseForm(TailwindFormMixin, PinnedClientMixin, forms.ModelForm):
    """Form for creating and editing cases."""

    client = forms.UUIDField(
        required=True,
        widget=forms.HiddenInput(),
        label=_("Person"),  # pragma: no mutate
        error_messages={
            "required": _("Bitte eine Person auswählen — Fälle müssen einer Person zugeordnet sein."),
        },
    )
    time_budget_hours = TimeBudgetForm.base_fields["time_budget_hours"]
    time_budget_remainder = TimeBudgetForm.base_fields["time_budget_remainder"]

    class Meta:
        model = Case
        fields = ["title", "lead_user", "document_type"]
        field_classes = {"lead_user": StoredAccountChoiceField}
        help_texts = {
            "title": _(
                "Kurz halten: keine Klarnamen und keine Angaben nach Art. 9 DSGVO. "
                "Dieses Feld wird unverschlüsselt gespeichert."
            )
        }
        widgets = {
            # M2 P8 (Refs #1058): HTMX-Attribute exakt wie am Personen-/Event-
            # Select (``forms/clients.py`` / ``core/events/create.html``) —
            # CSP-strikt, also KEIN Inline-Handler; das Nachladen der
            # Zusatzfelder macht htmx selbst. ``reverse_lazy``: die URLconf ist
            # zur Import-Zeit des Formulars noch nicht aufgeloest.
            "document_type": forms.Select(
                attrs={
                    "hx-get": reverse_lazy("core:case_fields_partial"),
                    "hx-target": "#dynamic-fields",
                    "hx-trigger": "change",
                    "hx-include": "[name='document_type']",
                }
            ),
        }

    def __init__(self, *args, facility=None, user=None, pinned_client=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Refs #2807: without the module the form neither shows nor reads the budget.
        self.time_budget_enabled = module_enabled(facility, "time_budget")
        self.time_budget_locked = False
        self.time_budget_locked_message = CLOSED_CASE_BUDGET_LOCKED
        if not self.time_budget_enabled:
            del self.fields["time_budget_hours"], self.fields["time_budget_remainder"]
        else:
            if self.instance.time_budget_minutes is not None:
                hours, minutes = divmod(self.instance.time_budget_minutes, 60)
                self.initial.setdefault("time_budget_hours", hours)
                self.initial.setdefault("time_budget_remainder", minutes)
            # #2799: a closed case keeps its budget until it is reopened. The browser
            # omits disabled inputs; a submitted change is rejected by ``update_case``.
            self.time_budget_locked = not self.instance._state.adding and self.instance.status == Case.Status.CLOSED
            if self.time_budget_locked:
                self.fields["time_budget_hours"].widget.attrs["disabled"] = True
                self.fields["time_budget_remainder"].widget.attrs["disabled"] = True
        self.facility = facility
        self.user = user
        # Ursprungs-Pinning (Refs #1786): Beim Bearbeiten reicht die View die
        # gespeicherte Person durch. Das Formular bietet sie dann nicht mehr
        # als Auswahl an (Template rendert read-only, also ohne
        # ``<input name="client">``) — deshalb darf sie hier nicht mehr
        # ``required`` sein.
        self.pinned_client = pinned_client
        if pinned_client is not None:
            self.fields["client"].required = False
        if facility:
            field = cast(forms.ModelChoiceField, self.fields["lead_user"])
            # Refs #3356: an edit keeps the stored lead, also after a deactivation, a role change or a move.
            field.queryset = assignable_case_leads(facility) | stored_account(self.instance, "lead_user", facility)
            # A system account and an account of another facility are not named here (Refs #3316, #3356).
            field.label_from_instance = lambda obj: account_text(obj, facility.pk)  # type: ignore[method-assign]
        self.fields["lead_user"].required = False
        # Refs #2381: Django 6.1 faellt ohne eigenes ``empty_label`` auf den
        # unuebersetzten Blank-Choice-Text ("- Select an option -") zurueck.
        self.fields["lead_user"].empty_label = _("— Niemand —")  # type: ignore[attr-defined]

        # M2 P8 (Refs #1058): Typ-Auswahl 1:1 nach dem Personen-Muster
        # (``ClientForm``, P7) — facility-scoped, nur aktive Typen, nur
        # ``entity_type=case`` und nur Sensitivitaeten, die die Rolle sehen darf.
        # Ohne Facility bleibt die Auswahl leer (fail-closed): ein ungescoptes
        # Queryset waere ein Cross-Tenant-Leck der Konfigurationsnamen.
        # ACHTUNG (Refs #1056): ``Case.id`` ist ein
        # ``UUIDField`` mit ``default=uuid.uuid4`` — eine FRISCHE, ungespeicherte
        # Instanz hat bereits eine ``pk``. ``self.instance.pk`` allein
        # unterscheidet Anlage und Bearbeitung also NICHT; dafuer ist
        # ``_state.adding`` zustaendig.
        is_editing = bool(self.instance and self.instance.pk and not self.instance._state.adding)
        # Refs #2359: Fingerabdruck der Formularfelder zum Renderzeitpunkt, als
        # verstecktes ``expected_form_state`` im Template. Beim ersten Laden aus
        # der unveraenderten Instanz; bei der Neu-Anzeige nach ungueltiger
        # Eingabe der mitgeschickte Wert — ``_post_clean`` hat die Instanz dann
        # bereits mutiert, ein Neuberechnen saehe die neue Eingabe.
        self.form_state_token = ""
        if is_editing:
            if self.is_bound:
                self.form_state_token = str(self.data.get("expected_form_state", ""))
            else:
                self.form_state_token = case_form_state_token(self.instance)

        configure_entity_document_type(self, facility, DocumentType.EntityType.CASE, user=user)
        doc_type_field = self.fields["document_type"]

        # Refs #1058 (P7, Entscheid E-12): Beim BEARBEITEN traegt das
        # HTMX-Nachladen die PK des Falls mit. Nur damit kann die Partial-View
        # den inaktiven Ist-Typ genauso durchlassen wie das Queryset oben —
        # sonst antwortet sie 404, HTMX swapt bei 4xx nicht, und im DOM bleiben
        # die Felder eines anderen Typs stehen (stiller Datenverlust beim
        # Speichern). Widgets sind pro Formularinstanz deep-copied
        # (``BaseForm.__init__``), die Mutation ist also nicht
        # instanzuebergreifend.
        if is_editing:
            partial_url = reverse("core:case_fields_partial")
            doc_type_field.widget.attrs["hx-get"] = f"{partial_url}?case={self.instance.pk}"

    def clean(self):
        data = super().clean() or self.cleaned_data
        if "time_budget_hours" not in self.fields:
            return data
        hours = data.pop("time_budget_hours", None)
        minutes = data.pop("time_budget_remainder", None)
        keys = TIME_BUDGET_PARTS
        if any(self.add_prefix(key) in self.data for key in keys) and not any(key in self.errors for key in keys):
            budget = time_budget_from_parts(hours, minutes)
            error = time_budget_limit_error(budget)
            if error is not None:
                self.add_error("time_budget_hours", error)
            else:
                try:
                    data["time_budget_minutes"] = Case._meta.get_field("time_budget_minutes").clean(
                        budget, self.instance
                    )
                except ValidationError as exc:
                    self.add_error("time_budget_hours", exc)
        return data

    def clean_client(self):
        # Pin-Guard und Widerrufs-Gate teilt sich der Fall mit Aufgabe und
        # Ereignis (:class:`~core.forms.mixins.PinnedClientMixin`); eigen ist
        # hier nur die Pflicht: ein Fall OHNE Person existiert nicht.
        client_id = self.apply_client_pin(self.cleaned_data.get("client"))
        if not client_id:
            raise ValidationError(_("Bitte eine Person auswählen — Fälle müssen einer Person zugeordnet sein."))
        return self.resolve_client(client_id, missing_error=_("Person existiert nicht."))

    def clean_document_type(self):
        document_type = self.cleaned_data["document_type"]
        if not self.instance._state.adding and changes_hidden_source_values(
            old_type_id=self.instance.document_type_id,
            selected_type_id=document_type.pk if document_type else None,
            old_data=self.instance.data_json or {},
            visible_old_data=visible_stored_details(self.instance, self.user),
        ):
            raise ValidationError(_("Keine Berechtigung für diesen Dokumentationstyp."))
        return document_type
