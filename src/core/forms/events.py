"""Forms for event recording.

M2 (Refs #1058): Die dynamische ``data_json``-Form ist nach
:mod:`core.forms.dynamic` gezogen — sie war nie event-spezifisch und wird ab M2
auch von Client/Case genutzt. :class:`DynamicEventDataForm` ist nur noch die
event-seitige Auspraegung, damit alle
Bestands-Importpfade und das Verhalten des Event-Pfads unveraendert bleiben.
Ein Teil der Modul-Helfer wird hier ebenfalls re-exportiert — ausschliesslich
diejenigen mit einem echten Verbraucher ausserhalb dieses Moduls
(``core.services.system.field_types`` importiert ``MultipleFileField``/
``MultipleFileInput`` weiterhin von hier, ebenso einzelne
``test_mutation_followup_event_form.py``-Tests die uebrigen internen Helfer —
Refs #1827: dieses Test-File bleibt gemaess mutmut-Vertrag unangetastet, daher
bleiben ``_build_dynamic_field``/``_file_upload_errors``/
``_resolve_upload_constraints``/``_select_choices`` re-exportiert). Der reine
Test-only-Re-Export ``_coerce_condition_number`` (einziger Verbraucher:
``test_event_form_conditions.py``) importiert seitdem direkt von
:mod:`core.forms.dynamic`; ``_PAYLOAD_UNSET`` hatte ueberhaupt keinen
Verbraucher ausserhalb dieses Moduls und ist ersatzlos entfallen.
"""

from django import forms
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from core.forms.dynamic import (  # noqa: F401 — Re-Export, Importpfad-Stabilitaet (Refs #1058)
    DynamicDataForm,
    MultipleFileField,
    MultipleFileInput,
    _build_dynamic_field,
    _file_upload_errors,
    _resolve_upload_constraints,
    _select_choices,
)
from core.forms.fields import AmbiguousWallClock, DstAwareDateTimeField
from core.forms.mixins import PinnedClientMixin, TailwindFormMixin
from core.models import Case, DocumentType, FieldTemplate
from core.modules import module_enabled
from core.utils.contact_date import (
    CONTACT_DATE_OUT_OF_RANGE,
    CONTACT_DATE_OUT_OF_RANGE_MESSAGE,
    is_supported_contact_date,
)
from core.utils.date_input import AppDateTimeInput


def _case_label(case: Case) -> str:
    """Dropdown label: title plus client pseudonym so users can distinguish cases."""
    pseudonym = case.client.pseudonym if case.client_id else None
    return f"{case.title} – {pseudonym}" if pseudonym else case.title


# Refs #2127: Die beiden Lesarten der doppelten Stunde am Rueckfalltag. Die
# Werte sind die ``fold``-Werte aus PEP 495 als String (Formulardaten sind
# Strings); der Leerwert ist der Normalfall — er steht fuer "noch nicht
# gefragt" UND fuer "gibt es hier nicht zu entscheiden".
OCCURRENCE_FOLD_SUMMER = "0"
OCCURRENCE_FOLD_WINTER = "1"
OCCURRENCE_FOLD_CHOICES = (
    # Bestands-msgid (``offline_create.html``/``offline_detail.html``) — bewusst wiederverwendet.
    ("", _("– bitte wählen –")),  # pragma: no mutate
    (OCCURRENCE_FOLD_SUMMER, _("Sommerzeit — erste Stunde (MESZ)")),  # pragma: no mutate
    (OCCURRENCE_FOLD_WINTER, _("Winterzeit — zweite Stunde (MEZ)")),  # pragma: no mutate
)


class EventMetaForm(TailwindFormMixin, PinnedClientMixin, forms.Form):
    """Event metadata (document type, client, timestamp)."""

    document_type = forms.ModelChoiceField(
        queryset=DocumentType.objects.none(),
        label=_("Dokumentationstyp"),  # pragma: no mutate
        # Refs #2381: Django 6.1 faellt ohne eigenes ``empty_label`` auf den
        # unuebersetzten Blank-Choice-Text ("- Select an option -") zurueck.
        empty_label=_("— Bitte auswählen —"),
        widget=forms.Select(
            attrs={
                "hx-get": "",  # wird im View gesetzt
                "hx-target": "#dynamic-fields",
                "hx-trigger": "change",
            }
        ),
    )
    client = forms.UUIDField(
        required=False,
        label=_("Person"),  # pragma: no mutate
        widget=forms.HiddenInput(),
    )
    occurred_at = DstAwareDateTimeField(
        label=_("Zeitpunkt"),  # pragma: no mutate
        # Refs #2127: Die doppelte Stunde des Rueckfalltags kommt als
        # ``AmbiguousWallClock`` hier an statt als Feldfehler — aufgeloest wird
        # sie unten in ``clean()`` mit der Antwort auf ``occurred_at_fold``.
        resolve_ambiguous=True,
        widget=AppDateTimeInput(
            attrs={
                "type": "datetime-local",
                "step": "60",
            },
        ),
    )
    occurred_at_fold = forms.ChoiceField(
        required=False,
        label=_("Welche der beiden Stunden?"),  # pragma: no mutate
        choices=OCCURRENCE_FOLD_CHOICES,
        help_text=_(
            "In der Nacht der Umstellung auf die Winterzeit läuft die Stunde von 02:00 bis 03:00 zweimal. "
            "Die erste Stunde ist noch Sommerzeit, die zweite bereits Winterzeit."
        ),
        widget=forms.Select(),
    )
    case = forms.ModelChoiceField(
        queryset=Case.objects.none(),
        required=False,
        label=_("Fall"),  # pragma: no mutate
        empty_label=_("– Keinem Fall zuordnen –"),
    )

    def __init__(self, *args, facility=None, user=None, **kwargs):
        initial = kwargs.get("initial", {})
        if "occurred_at" not in initial:
            initial["occurred_at"] = timezone.localtime(timezone.now()).strftime("%Y-%m-%dT%H:%M")
            kwargs["initial"] = initial
        super().__init__(*args, **kwargs)
        # Refs #2127: Sichtbarkeits-Zustand der Okkurrenz-Auswahl, gesetzt in
        # ``clean()``. Ein ungebundenes Formular kennt keinen Grenzfall.
        self._show_occurred_at_fold = False
        self._facility = facility
        if facility:
            # M2 (Refs #1058): nur event-Typen anbieten — client-/case-Typen
            # gehoeren nicht in den Event-Pfad (Entscheid E21).
            qs = DocumentType.objects.for_facility(facility).filter(
                is_active=True, entity_type=DocumentType.EntityType.EVENT
            )
            if user is not None:
                from core.services.compliance import allowed_sensitivities_for_user

                qs = qs.filter(sensitivity__in=allowed_sensitivities_for_user(user))
            if not module_enabled(facility, "clients"):
                self.fields.pop("client")
                qs = qs.filter(Q(min_contact_stage__isnull=True) | Q(min_contact_stage="")).exclude(
                    system_type=DocumentType.SystemType.BAN
                )
            self.fields["document_type"].queryset = qs  # type: ignore[attr-defined]
            # Refs #2533: the picker whitelist is also the assignment boundary.
            from core.services.events.case_assignment import assignable_cases

            if module_enabled(facility, "cases"):
                case_qs = assignable_cases(facility, user, for_choices=not self.is_bound).select_related("client")
                self.fields["case"].queryset = case_qs  # type: ignore[attr-defined]
                self.fields["case"].label_from_instance = _case_label  # type: ignore[attr-defined]
            else:
                self.fields.pop("case")

    @property
    def show_occurred_at_fold(self) -> bool:
        """Refs #2127: Rendert das Template die Okkurrenz-Auswahl?

        Der Zustand kommt aus :meth:`clean` — ausdruecklich **nicht** aus
        ``BoundField.value()``. Letzteres liefert bei einem gebundenen Formular
        den ROH uebermittelten POST-Wert und nicht ``cleaned_data``: eine
        mitgeschickte Auswahl haette das Feld deshalb auch ausserhalb des
        Doppelfensters wieder sichtbar gemacht, sobald ein anderes Feld
        scheitert und das Formular neu gerendert wird — genau der Fall, den
        ``clean()`` laengst auf ``""`` normalisiert hat.

        ``self.errors`` ist Djangos uebliche Lazy-Kante: der Zugriff erzwingt
        ``full_clean()``, falls ein Template das gebundene Formular rendert,
        ohne dass der View vorher ``is_valid()`` gerufen hat.
        """
        if not self.is_bound:
            return False
        _ = self.errors
        return self._show_occurred_at_fold

    def get_client_facility(self):
        """Hook aus :class:`~core.forms.mixins.PinnedClientMixin`.

        Das Ereignis-Formular haelt die Facility unter ``_facility`` (kein
        ModelForm, die Attribute sind bewusst privat) — der Hook ueberbrueckt
        genau diese Namens-Asymmetrie, statt sie mit einem Rename quer durch
        Views und Tests einzuebnen.
        """
        return self._facility

    def clean_client(self):
        """Refs #1423 (N11): Client-UUID facility-scoped gegen die DB aufloesen.

        Kein Pinning: ``EventMetaForm`` kennt kein ``pinned_client``, das
        Zuordnungs-Gate sitzt view-seitig (``views/events.py``). Geteilt ist
        nur der Resolver aus :class:`~core.forms.mixins.PinnedClientMixin`.

        Muster analog ``CaseForm.clean_client`` (``core/forms/cases.py``):
        kein Wert ist legitim (anonyme Events bleiben erlaubt, ``client``
        ist ``required=False``) -> ``None``. Ein Wert, der sich nicht auf
        eine Person der eigenen Facility aufloesen laesst (fremde Facility
        ODER unbekannte/geloeschte UUID), war vorher ein stiller
        Anonym-Fallback im View (Datenintegritaetsverlust) — jetzt ein
        harter Formularfehler, der ueber den bestehenden 422-Replay-
        Contract sauber als ``invalid`` klassifiziert wird.

        Refs #1771: Die Aufloesung laeuft seither ueber
        :func:`~core.services.client.resolve_writable_client` — der Scope allein
        liess widerrufene Personen (Papierkorb ``is_deleted``, anonymisiert
        ``is_active=False``) durch, und ein Offline-Replay schrieb frischen
        Klartext an den redigierten Datensatz.
        """
        client_id = self.cleaned_data.get("client")
        if not client_id:
            return None
        return self.resolve_client(
            client_id,
            missing_error=_("Person existiert nicht."),  # pragma: no mutate
        )

    def clean_occurred_at(self):
        """Refuse a date outside the calendar range before anything calculates with it (Refs #3463)."""
        occurred_at = self.cleaned_data["occurred_at"]
        moment = occurred_at.naive if isinstance(occurred_at, AmbiguousWallClock) else occurred_at
        if not is_supported_contact_date(moment):
            raise forms.ValidationError(CONTACT_DATE_OUT_OF_RANGE_MESSAGE, code=CONTACT_DATE_OUT_OF_RANGE)
        return occurred_at

    def clean(self):
        """Refs #2127: die doppelte Stunde des Rueckfalltags aufloesen — oder nachfragen.

        ``occurred_at`` traegt hier einen :class:`~core.forms.fields.AmbiguousWallClock`,
        wenn die eingegebene Wanduhrzeit am Rueckfalltag zweimal existiert.
        Genau dann — und nur dann — ist ``occurred_at_fold`` eine Pflichtangabe:

        * mit Auswahl wird daraus ein aware ``datetime`` mit dem gewaehlten
          ``fold``; die beiden Lesarten liegen in UTC eine Stunde auseinander;
        * ohne Auswahl bekommt **das Auswahlfeld** den Fehler (nicht die
          Uhrzeit — die ist nicht falsch, sondern nur noch nicht entschieden),
          und der unaufgeloeste Zwischenwert wird aus ``cleaned_data``
          entfernt, damit kein Verbraucher ihn je zu sehen bekommt. Das
          Template rendert das Feld daraufhin sichtbar (serverseitiger
          Sichtbarkeitswechsel, kein JavaScript).

        Ausserhalb des Doppelfensters ist die Auswahl bedeutungslos und wird
        auf den Leerwert normalisiert — ein mitgeschickter Wert darf einen
        eindeutigen Zeitpunkt nicht verschieben.
        """
        # ``Form.clean`` ist laut Stub ``dict | None`` (eine Unterklasse darf
        # nichts zurueckgeben — Django faellt dann auf ``self.cleaned_data``
        # zurueck). Der Fallback macht genau das explizit, statt sich auf die
        # heutige Basisimplementierung zu verlassen.
        cleaned = super().clean() or self.cleaned_data
        occurred_at = cleaned.get("occurred_at")
        if not isinstance(occurred_at, AmbiguousWallClock):
            cleaned["occurred_at_fold"] = ""
            self._reject_expired_occurred_at(cleaned)
            return cleaned
        # Ab hier ist der Grenzfall sicher: das Template darf (und muss) das
        # Auswahlfeld zeigen — auch dann, wenn die Auswahl bereits getroffen
        # wurde und nur ein ANDERES Feld den Redisplay ausloest.
        self._show_occurred_at_fold = True
        fold = cleaned.get("occurred_at_fold")
        if fold in (OCCURRENCE_FOLD_SUMMER, OCCURRENCE_FOLD_WINTER):
            cleaned["occurred_at"] = occurred_at.resolve(int(fold))
            self._reject_expired_occurred_at(cleaned)
            return cleaned
        # Ein bereits vom ChoiceField abgelehnter Wert (manipuliertes Select)
        # traegt seinen eigenen Fehler — keine zweite Meldung am selben Feld.
        if not self.has_error("occurred_at_fold"):
            self.add_error(
                "occurred_at_fold",
                forms.ValidationError(
                    _("Diese Uhrzeit gibt es am Rückfalltag zweimal — bitte Sommer- oder Winterzeit wählen."),
                    code="fold_required",
                ),
            )
        cleaned.pop("occurred_at", None)
        return cleaned

    def _reject_expired_occurred_at(self, cleaned):
        """Refuse a date the nightly retention run would wipe without approval (Refs #3029).

        Only the contact-stage period is checked: a shorter type cap is not
        evaluated here, and contacts of qualified persons are deleted only
        after an approved proposal.
        """
        from core.models import Client, Settings
        from core.retention.legal_holds import get_active_hold_target_ids
        from core.retention.strategies import iter_strategies

        occurred_at = cleaned.get("occurred_at")
        if occurred_at is None or self._facility is None or self.has_error("client"):
            return
        client = cleaned.get("client")
        if client is None:
            # A type that requires a person refuses this contact anyway, with its own message.
            if getattr(cleaned.get("document_type"), "min_contact_stage", ""):
                return
            category = "anonymous"
        elif client.contact_stage == Client.ContactStage.IDENTIFIED:
            category = "identified"
        else:
            return
        try:
            settings_obj = self._facility.settings
        except Settings.DoesNotExist:
            # The retention run skips a facility without settings.
            return
        strategies = iter_strategies(self._facility, settings_obj, timezone.now())
        cutoff = next((strategy.cutoff for strategy in strategies if strategy.category == category), None)
        if cutoff is None or occurred_at >= cutoff:
            return
        # A legal hold on the person or the case keeps the contact.
        case = cleaned.get("case")
        if (client is not None and client.pk in get_active_hold_target_ids(self._facility, "Client")) or (
            case is not None and case.pk in get_active_hold_target_ids(self._facility, "Case")
        ):
            return
        self.add_error(
            "occurred_at",
            forms.ValidationError(
                _(
                    "Dieser Zeitpunkt liegt außerhalb der Aufbewahrungsfrist; der Kontakt würde beim "
                    "nächsten Löschlauf entfernt. Bitte das Datum prüfen."
                ),
                code="retention_expired",
            ),
        )


def stopwatch_attributes(slug=None):
    """Marker and labels read by ``stopwatch.js`` (Refs #2783).

    The slug keys the measurement and switches the stopwatch on. The offline
    form shares one input for all fields and binds the slug itself.
    """
    return {
        "x-stopwatch": "",
        **({"data-stopwatch-slug": slug} if slug else {}),
        "data-stopwatch-label": gettext("Stoppuhr"),
        "data-stopwatch-start": gettext("Start"),
        "data-stopwatch-pause": gettext("Pause"),
        "data-stopwatch-resume": gettext("Fortsetzen"),
        "data-stopwatch-stop": gettext("Stopp"),
        "data-stopwatch-reset": gettext("Zurücksetzen"),
        "data-stopwatch-running": gettext("läuft seit {time}"),
        "data-stopwatch-paused": gettext("pausiert"),
        "data-stopwatch-msg-started": gettext("Stoppuhr läuft."),
        "data-stopwatch-msg-paused": gettext("Stoppuhr pausiert."),
        "data-stopwatch-msg-stopped-singular": gettext("Stoppuhr gestoppt, {minutes} Minute eingetragen."),
        "data-stopwatch-msg-stopped": gettext("Stoppuhr gestoppt, {minutes} Minuten eingetragen."),
        "data-stopwatch-msg-reset": gettext("Stoppuhr zurückgesetzt."),
    }


class DynamicEventDataForm(DynamicDataForm):
    """Dynamische Felder für Ereignisse und ihre Bearbeitung."""

    @property
    def billable_selection(self) -> bool | None:
        value = self.data.get("_is_billable")
        return {"true": True, "false": False}.get(value) if isinstance(value, str) else None

    def __init__(self, *args, allow_tally_answers=False, **kwargs):
        super().__init__(*args, **kwargs)
        # Only while capturing a new contact: saving stops a running measurement,
        # which must never overwrite the stored duration of an older contact.
        if kwargs.get("apply_defaults", True):
            for slug, template in self._field_templates.items():
                if template.stopwatch_enabled and template.field_type == FieldTemplate.FieldType.NUMBER:
                    self.fields[slug].widget.attrs.update(stopwatch_attributes(slug))
        if allow_tally_answers:
            for field in self.fields.values():
                # An existing tally answer may be No when the checkbox is unchecked.
                if isinstance(field, forms.BooleanField) and isinstance(field.initial, bool):
                    field.required = False
