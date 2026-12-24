"""Views for case management — Case-CRUD + Event-Zuordnung.

Episoden liegen in :file:`views/case_episodes.py`, Wirkungsziele und
Meilensteine in :file:`views/case_goals.py` (Refs #605).
"""

import logging
import uuid
from contextlib import suppress
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View

from core.constants import RATELIMIT_MUTATION
from core.forms.cases import CaseForm, DynamicCaseDataForm
from core.models import Case, DocumentType, Episode, Event, Milestone, OutcomeGoal
from core.retention.legal_holds import (
    active_hold_case_ids,
    case_has_active_hold,
    get_active_hold_target_ids,
    has_active_hold,
    legal_hold_entry_visible,
)
from core.services.attachments import (
    build_attachment_context,
    finalize_staged_files,
    quota_backstop_audit_boundary,
    stage_uploads,
)
from core.services.case import (
    assign_event_to_case,
    cases_with_live_client,
    close_case,
    create_case,
    get_pending_case_deletion_request,
    pending_deletion_case_ids,
    remove_event_from_case,
    reopen_case,
    update_case,
)
from core.services.case.cases import EventNotOnExpectedCaseError, lock_new_case_lead
from core.services.case.episodes import episode_cards_context, set_event_episode
from core.services.case.goals import set_event_goal
from core.services.case.state_contract import CASE_CLOSED_MESSAGE
from core.services.case.time_budget import (
    case_time_budgets,
    contact_duration,
    summarize_contact_time,
    visible_duration_slugs,
)
from core.services.client import resolve_writable_client
from core.services.compliance import get_visible_event_or_404, user_can_see_document_type
from core.services.dashboard.quick_templates import apply_template, get_template_for_user
from core.services.dynamic_data import (
    build_dynamic_data_context,
    decrypt_dynamic_text_data,
    file_marker_slugs,
    merge_dynamic_data,
    remove_restricted_fields,
)
from core.services.entity_list_filters import (
    apply_entity_list_filters,
    audit_entity_list_filters,
    entity_empty_list_reasons,
    entity_list_active_filters,
    resolve_entity_list_filters,
)
from core.services.events import split_file_and_text_data
from core.services.events.case_assignment import assignable_cases
from core.services.list_columns import column_configuration, list_column_context
from core.services.list_ordering import apply_list_ordering, preserve_ordering, preserve_ordering_links
from core.services.saved_list_filters import (
    preserve_saved_filter_chips,
    preserve_saved_selection,
    saved_filter_context,
    saved_filter_guard,
)
from core.services.scoping import get_scoped_object
from core.services.search_index import search_label_or_index
from core.services.submitted_values import ValuesNotStoredError
from core.utils.ratelimit import ratelimit
from core.views._edit_errors import (
    file_reselection_context,
)
from core.views._json_contracts import submitted_values
from core.views._owner_update import OwnerUpdateView
from core.views._quick_template_choices import quick_template_initial, render_quick_template_form
from core.views._removed_fields import ask_about_removed_fields
from core.views.case_goals import _abgelehnt as case_goals_abgelehnt
from core.views.case_goals import case_is_read_only, goals_context
from core.views.mixins import (
    CasesRequiredMixin,
    FilteredPaginatedListMixin,
    HTMXPartialMixin,
    LeadOrAdminRequiredMixin,
    StaffRequiredMixin,
)
from core.views.utils import refuse_held_form, submitted_client_context

logger = logging.getLogger(__name__)

# Keep the type-specific facility, entity-type and sensitivity checks explicit.
# Identical owner-level helpers live in _owner_dynamic_fields.


def _case_data_form(request, document_type, *, data=None, files=None, initial_data=None, existing_file_slugs=None):
    """``DynamicCaseDataForm`` bauen und beschraenkte Felder entfernen.

    Liefert ``(data_form, restricted_slugs)``. ``remove_restricted_fields``
    laeuft unmittelbar nach der Konstruktion und VOR jeder Validierung — genau
    wie im Event-/Personen-Pfad. Das ist der Vertrag von ``conditions_payload()``
    (lazy, ADR-035 § 8): so fliessen Vergleichswerte sensibilitaets-
    beschraenkter Quellfelder nie ins Frontend-JSON.

    ``document_type=None`` (Fall ohne Typ) ergibt ein feldloses Formular;
    gebunden (``data`` gesetzt) ist es dann trivial gueltig.

    ``files``/``existing_file_slugs`` (M24/AP4, Refs #1738): Spiegel aus
    :func:`core.views.clients._client_data_form` — ``files`` NUR im POST-Pfad
    setzen (auf GET/Partial gibt es keine Uploads).
    """
    data_form = DynamicCaseDataForm(
        data,
        files,
        document_type=document_type,
        initial_data=initial_data,
        facility=request.current_facility,
        existing_file_slugs=existing_file_slugs,
    )
    if document_type is None:
        return data_form, []
    return data_form, remove_restricted_fields(request.user, document_type, data_form)


def _rerender_data_form(
    request, doc_type_id, *, allow_inactive_pk=None, initial_data=None, files=None, existing_file_slugs=None
):
    """Dynamik-Formular fuer den POST-Re-Render eines ungueltigen Formulars.

    Refs #774 (Spiegel aus ``EventCreateView.post``/``ClientCreateView.post``):
    ohne den Sensitivity-Check koennte eine niedrige Rolle per manipuliertem POST
    mit ``document_type=<HIGH-id>`` die Feldlabels/Hilfetexte dieses Typs in der
    Re-Render-Antwort sichtbar machen. Unbekannter, facility-fremder, inaktiver,
    personen-/ereignis-gebundener oder nicht sichtbarer Typ ⇒ leeres Formular
    (kein Leak, kein Fehler).

    ``allow_inactive_pk`` (P7, E-10): der AKTUELL zugewiesene Typ des
    bearbeiteten Falls darf inaktiv sein und bleibt trotzdem waehlbar
    (``CaseForm``-Queryset). Damit der Re-Render eines ungueltigen Formulars
    dessen Eingaben nicht verschluckt, ist genau diese eine PK von der
    ``is_active``-Bedingung ausgenommen — Sensitivity-, Facility- und
    ``entity_type``-Grenze bleiben unveraendert hart.

    ``initial_data`` (Final-Review C, Refs #1058): der Bestand des bearbeiteten
    Falls (entschluesselt). Nur damit haelt ``_select_choices`` eine
    DEAKTIVIERTE Option in den Choices, die der Datensatz noch traegt (#1160).
    Ohne sie erzeugte der Re-Render einen Scheinfehler „Waehlen Sie eine
    gueltige Option" an einem unberuehrten Feld — und der naechste Submit
    leerte den Bestandswert still. Beim Anlegen gibt es keinen Bestand
    (``None``).

    ``existing_file_slugs`` (E17, Integrations-Review Refs #1738): dasselbe
    Argument fuer FILE-Felder. Der Re-Render ist ein GEBUNDENES Formular und
    validiert mit; ohne die Marker-Slugs bekaeme ein sichtbares, pflichtiges
    FILE-Ziel einer Feldbedingung einen Pflichtfehler, obwohl die Datei
    laengst hochgeladen ist (der Valid-Zweig reicht sie seit #1057 durch).
    """
    data_form = DynamicCaseDataForm()
    if not doc_type_id:
        return data_form
    try:
        doc_type = DocumentType.objects.get(
            pk=doc_type_id,
            facility=request.current_facility,
            entity_type=DocumentType.EntityType.CASE,
        )
    except (DocumentType.DoesNotExist, ValidationError, ValueError):
        # Invalid UUIDs raise ValidationError, not ValueError, as in
        # ``resolve_writable_client``.
        return data_form
    if not doc_type.is_active and str(doc_type.pk) != str(allow_inactive_pk):
        return data_form
    if not user_can_see_document_type(request.user, doc_type):
        return data_form
    data_form, _restricted = _case_data_form(
        request,
        doc_type,
        data=request.POST,
        files=files,
        initial_data=initial_data,
        existing_file_slugs=existing_file_slugs,
    )
    return data_form


# Refs #3203: the contact list after an HTMX action, with the region head's count
# and sum as an out-of-band swap so the head matches the list again.
CONTACTS_SWAP_TEMPLATE = "core/cases/partials/_contacts_swap.html"


def _get_case_event_context(case, facility, user):
    """Return events and unassigned events for a case (shared by detail/assign/remove views).

    Both querysets are filtered through ``Event.objects.visible_to(user)`` so
    that lower roles do not see the existence of higher-sensitivity events
    they have no business knowing about (#522).
    """
    events = (
        Event.objects.visible_to(user)
        .filter(facility_id=case.facility_id, case=case, is_deleted=False)
        .select_related("document_type", "created_by", "goal", "milestone", "episode")
        .order_by("-occurred_at")
    )
    features = user.facility_features
    duration_fields = visible_duration_slugs(case.facility_id, user)
    for event in events:
        slug = duration_fields.get(event.document_type_id)
        event.has_duration_field = bool(slug)
        event.duration_minutes = contact_duration(event.data_json, slug)
        event.show_episode = "episodes" in features and event.episode_id is not None and not event.episode.is_deleted
        event.show_goal = "goals" in features and event.goal_id is not None
    active_legal_hold = case_has_active_hold(case)
    can_change_case_events = not active_legal_hold and assignable_cases(facility, user).filter(pk=case.pk).exists()
    unassigned_events = []
    if case.client and can_change_case_events:
        unassigned_events = (
            Event.objects.visible_to(user)
            .filter(
                client=case.client,
                case__isnull=True,
                is_deleted=False,
                facility=facility,
            )
            .exclude(pk__in=get_active_hold_target_ids(facility))
            .select_related("document_type")
            .order_by("-occurred_at")
        )
    return {
        "active_legal_hold": active_legal_hold,
        "case_read_only": case_is_read_only(case, active_legal_hold=active_legal_hold),
        # Refs #3123: a direct person hold also blocks new tasks for the person.
        "active_client_hold": active_legal_hold
        and case.client_id is not None
        and has_active_hold(facility, "Client", case.client_id),
        "events": events,
        "unassigned_events": unassigned_events,
        "can_change_case_events": can_change_case_events,
        "can_link_contacts": can_change_case_events and ("episodes" in features or "goals" in features),
        # Refs #3203: the sum in the contact head, from the same visible contacts.
        "contact_time": summarize_contact_time(
            case.time_budget_minutes,
            ((event.duration_minutes, event.is_billable) for event in events),
            has_duration_field=any(duration_fields.values()),
        )
        if "time_budget" in features
        else None,
    }


def _render_case_contacts(request, case, facility):
    user = request.user
    context = {"case": case, **_get_case_event_context(case, facility, user)}
    if request.headers.get("HX-Request") == "true":
        if "episodes" in user.facility_features:
            context.update(
                episode_cards_context(
                    case, user, context["events"], include_candidates=context["can_change_case_events"]
                )
            )
            context["episode_cards_oob"] = True
        if "goals" in user.facility_features:
            context.update(goals_context(case, user, active_legal_hold=context["active_legal_hold"]))
            context["goal_cards_oob"] = True
    return render(request, CONTACTS_SWAP_TEMPLATE, context)


class CaseListView(StaffRequiredMixin, CasesRequiredMixin, FilteredPaginatedListMixin, HTMXPartialMixin, View):
    """Case list with search, filter by status and pagination."""

    template_name = "core/cases/list.html"
    partial_template_name = "core/cases/partials/table.html"
    search_fields = ["title"]
    filter_fields = {"status": "status"}

    def get(self, request):
        if response := saved_filter_guard(request, "cases", load_default=True):
            return response
        facility = request.current_facility
        column_config = column_configuration(request, "cases")
        # Refs #1777: Faelle widerrufener Personen (Papierkorb/anonymisiert)
        # gehoeren nicht in die Liste — sonst verlinkt sie auf 404-Detailseiten.
        qs = cases_with_live_client().for_facility(facility)

        show_budgets = (
            "time_budget" in request.user.facility_features and qs.filter(time_budget_minutes__isnull=False).exists()
        )
        budget_level = request.GET.get("budget") if show_budgets else None
        budget_order = request.GET.get("budget_order") if show_budgets else None
        if budget_level not in {"planned", "near", "over"}:
            budget_level = None
        if budget_order not in {"asc", "desc"}:
            budget_order = None
        if budget_level == "planned":
            qs = qs.filter(time_budget_minutes__isnull=False)

        qs = search_label_or_index(qs, self.get_search_term(request), label=self.search_fields[0])
        qs = self.apply_filters(qs, request)

        field_context = resolve_entity_list_filters(request.GET, facility, request.user, DocumentType.EntityType.CASE)
        qs = apply_entity_list_filters(qs, facility, request.user, field_context)
        qs = qs.select_related("client", "lead_user").order_by("-created_at", "-pk")

        qs = apply_list_ordering(qs, request, "cases")
        params = preserve_ordering(request, preserve_saved_selection(request, field_context["filters"]))
        if budget_level:
            params["budget"] = budget_level
        if budget_order:
            params["budget_order"] = budget_order
        request.list_ordering_params = {key: value for key, value in params.items() if key != "budget_order"}
        if column_config["customized"]:
            fields = ("id", "time_budget_minutes") if show_budgets else ("id",)
            qs = qs.select_related(None).only(*fields)

        budgets = None
        rows = qs
        if budget_order or budget_level in {"near", "over"}:
            plans = dict(qs.filter(time_budget_minutes__isnull=False).values_list("pk", "time_budget_minutes"))
            budgets = case_time_budgets(facility.pk, request.user, plans)
            if budget_level in {"near", "over"}:
                rows = qs.filter(pk__in=[pk for pk, budget in budgets.items() if budget.level == budget_level])
            if budget_order:
                # Sort the keys only; the page loads its own cases below. ``sorted`` is
                # stable, so ties keep the list order.
                direction = 1 if budget_order == "asc" else -1
                rows = sorted(
                    rows.values_list("pk", flat=True),
                    key=lambda pk: direction * budgets[pk].utilization if pk in budgets else float("inf"),
                )
        cases = self.paginate(rows, request)
        if show_budgets:
            if budget_order:
                # A case deleted or no longer listed since the keys were sorted is left out.
                page_cases = qs.in_bulk(cases.object_list)
                cases.object_list = [page_cases[pk] for pk in cases.object_list if pk in page_cases]
            if budgets is None:
                budgets = case_time_budgets(
                    facility.pk,
                    request.user,
                    {case.pk: case.time_budget_minutes for case in cases if case.time_budget_minutes is not None},
                )
            for case in cases:
                case.list_time_budget = budgets.get(case.pk)
            field_context["metadata_controls"].extend(
                [
                    {
                        "name": "budget",
                        "label": _("Zeitbudget"),
                        "empty_label": _("Alle Zeitbudgets"),
                        "value": budget_level,
                        "choices": [
                            ("planned", _("Mit Zeitbudget")),
                            ("near", _("Fast aufgebraucht")),
                            ("over", _("Zeitbudget überschritten")),
                        ],
                    },
                    {
                        "name": "budget_order",
                        "label": _("Nach Auslastung sortieren"),
                        "empty_label": _("Nach Auslastung sortieren"),
                        "value": budget_order,
                        "choices": [
                            ("asc", _("Niedrigste Auslastung zuerst")),
                            ("desc", _("Höchste Auslastung zuerst")),
                        ],
                    },
                ]
            )
        audit_entity_list_filters(request, field_context, cases.paginator.count)
        active_filters = preserve_saved_filter_chips(request, entity_list_active_filters(field_context))
        if budget_level:
            budget_control = next(
                control for control in field_context["metadata_controls"] if control["name"] == "budget"
            )
            other_params = {key: value for key, value in params.items() if key != "budget"}
            query = urlencode(other_params, doseq=True)
            active_filters.append(
                {
                    "key": "budget",
                    "label": dict(budget_control["choices"])[budget_level],
                    "remove_url": field_context["list_url"] + (f"?{query}" if query else ""),
                }
            )

        preserve_ordering_links(request, active_filters)
        context = {
            **list_column_context(request, "cases", cases, configuration=column_config),
            **saved_filter_context(request, "cases", field_context["filters"], configuration=column_config),
            "cases": cases,
            "q": self.get_search_term(request),
            "selected_status": request.GET.get("status"),
            "status_choices": Case.Status.choices,
            "pagination_params": urlencode(params, doseq=True),
            "show_case_budgets": show_budgets,
            "field_filter_context": field_context,
            "empty_list_reasons": entity_empty_list_reasons(field_context),
            "active_filters": active_filters,
            "active_filter_count": len(active_filters),
            "filter_form_oob": self.is_htmx(),
            # Refs #1818: Badge „Löschung beantragt" in der Zeile — eine Query
            # je Seite, nicht eine je Zeile (Muster ``pending_deletion_client_ids``).
            "pending_deletion_case_ids": pending_deletion_case_ids(facility, cases),
            "active_legal_hold_case_ids": active_hold_case_ids(facility, cases),
        }

        if budgets is not None:
            for row in context["list_columns"].get("rows", []):
                row["case_time_budget"] = budgets.get(row["object"].pk)

        return self.render_htmx_or_full(context)


def _add_lead_error(form, error):
    """Show the refusal of the chosen case lead at its field; return whether *error* is one (Refs #3356)."""
    refusal = getattr(error, "error_dict", {}).get("lead_user")
    if refusal:
        form.add_error("lead_user", refusal)
    return bool(refusal)


class CaseCreateView(StaffRequiredMixin, CasesRequiredMixin, View):
    """Create a new case."""

    def get(self, request):
        facility = request.current_facility
        entity = DocumentType.EntityType.CASE
        template = get_template_for_user(request.user, facility, request.GET.get("template"), entity_type=entity)
        form = CaseForm(
            facility=facility,
            user=request.user,
            initial=quick_template_initial(template),
        )

        client_id = request.GET.get("client")
        client_pseudonym = ""
        if client_id:
            client_obj = None
            with suppress(ValidationError):
                client_obj = resolve_writable_client(
                    facility,
                    client_id,
                    missing_error=_("Person existiert nicht."),
                )
            if client_obj and has_active_hold(facility, "Client", client_obj.pk):
                # Refs #3123: a direct person hold refuses new cases for the person.
                return refuse_held_form(request, "core:client_detail", pk=client_obj.pk)
            if client_obj:
                client_id = str(client_obj.pk)
                form.fields["client"].initial = client_id
                client_pseudonym = client_obj.pseudonym
            else:
                client_id = ""

        data_form = (
            _case_data_form(request, template.document_type, initial_data=apply_template(template))[0]
            if template
            else _rerender_data_form(request, form["document_type"].value())
        )
        context = {
            "form": form,
            "data_form": data_form,
            "is_edit": False,
            "client_id": client_id or "",
            "client_pseudonym": client_pseudonym,
        }
        return render_quick_template_form(request, "core/cases/form.html", context, entity, applied=template)

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request):
        facility = request.current_facility
        form = CaseForm(request.POST, facility=facility, user=request.user)

        if not form.is_valid():
            data_form = _rerender_data_form(request, form["document_type"].value(), files=request.FILES)
            submitted = submitted_values(request, data_form, controls=form.fields)
            ask_about_removed_fields(request, data_form, submitted)
            context = {
                "form": form,
                "data_form": data_form,
                "is_edit": False,
                **submitted_client_context(request, form),
                **file_reselection_context(data_form),
            }
            return render_quick_template_form(request, "core/cases/form.html", context, DocumentType.EntityType.CASE)

        doc_type = form.cleaned_data.get("document_type")
        data_form, restricted = _case_data_form(request, doc_type, data=request.POST, files=request.FILES)
        submitted = submitted_values(request, data_form, controls=form.fields)
        restricted += ask_about_removed_fields(request, data_form, submitted)
        if not data_form.is_valid():
            context = {
                "form": form,
                "data_form": data_form,
                "is_edit": False,
                **submitted_client_context(request, form),
                **file_reselection_context(data_form),
            }
            return render_quick_template_form(request, "core/cases/form.html", context, DocumentType.EntityType.CASE)

        # M24/AP4 (Refs #1738): Uploads vom Textteil trennen — Muster
        # ``EventCreateView.post``/``ClientCreateView.post``.
        file_fields, text_data = split_file_and_text_data(data_form.cleaned_data)

        # E11 (Refs #1058): ``merge_dynamic_data`` ist der einzige Punkt der
        # Merge-Policy. ``create_case`` validiert anschliessend erneut gegen die
        # Slug-Whitelist — bewusste Doppellinie (die View ist nicht der einzige
        # Schreibpfad).
        data_json = (
            merge_dynamic_data(doc_type, text_data, old_data=None, restricted_slugs=restricted)
            if doc_type is not None
            else {}
        )

        # Staging VOR der Transaktion + Cleanup-Garantie bei jedem
        # Nicht-Commit-Ausgang: stage_uploads (Refs #1345/#1831; Muster
        # ``EventCreateView.post``). Policy-/Virus-Reject (ValidationError aus
        # dem Staging) landet als Non-Field-Error am Formular.
        try:
            # Refs #2178: Der Rand fuer die Kontingent-Rechenschaft liegt UM die
            # Transaktion, aber INNERHALB des ValidationError-Zweigs der View.
            # Reisst das Speicherkontingent erst im Commit, rollt der
            # ValidationError den ganzen Vorgang zurueck — die
            # ATTACHMENT_QUOTA_EXCEEDED-Zeile entsteht deshalb erst hier, nach dem
            # Rollback, statt mit ihm zu verschwinden.
            with stage_uploads(facility, request.user, file_fields) as staged, quota_backstop_audit_boundary():
                with transaction.atomic():
                    case = create_case(
                        facility=facility,
                        user=request.user,
                        client=form.cleaned_data.get("client"),
                        title=form.cleaned_data["title"],
                        lead_user=form.cleaned_data.get("lead_user"),
                        document_type=doc_type,
                        data_json=data_json,
                        time_budget_minutes=form.cleaned_data.get("time_budget_minutes"),
                        submitted=submitted,
                    )
                    finalize_staged_files(case, request.user, staged.by_slug, doc_type)
                staged.commit()
        except ValuesNotStoredError as exc:
            ask_about_removed_fields(request, data_form, submitted, refused=exc.names)
            context = {
                "form": form,
                "data_form": data_form,
                "is_edit": False,
                **submitted_client_context(request, form),
                **file_reselection_context(data_form),
            }
            return render_quick_template_form(request, "core/cases/form.html", context, DocumentType.EntityType.CASE)
        except ValidationError as e:
            # Service-Fehler koennen als message_dict kommen (Randfall-Entscheid
            # am Ticket): e.messages flacht feldfrei ab — kein dict-repr, kein
            # add_error-Feld-Mapping auf Nicht-Formularfelder.
            if not _add_lead_error(form, e):
                for message in e.messages:
                    form.add_error(None, message)
            context = {
                "form": form,
                "data_form": data_form,
                "is_edit": False,
                **submitted_client_context(request, form),
                **file_reselection_context(data_form),
            }
            return render_quick_template_form(request, "core/cases/form.html", context, DocumentType.EntityType.CASE)

        messages.success(request, _("Fall wurde erstellt."))
        return redirect("core:case_detail", pk=case.pk)


class CaseDetailView(StaffRequiredMixin, CasesRequiredMixin, View):
    """Case detail with events list and placeholder sections."""

    def get(self, request, pk):
        facility = request.current_facility
        # ``select_related("document_type")``: die Zusatzfelder-Sektion greift
        # auf Name und Sensitivitaet des Typs zu (M2 P8, Refs #1058).
        case = get_scoped_object(
            cases_with_live_client().select_related("client", "lead_user", "created_by", "document_type"),
            request,
            pk=pk,
        )

        features = request.user.facility_features
        events = _get_case_event_context(case, facility, request.user)
        edit_id = request.GET.get("edit_contact")
        editing = None
        if edit_id is not None:
            editing = next((event for event in events["events"] if str(event.pk) == edit_id), None)
            if editing is None or not events["can_link_contacts"]:
                raise Http404
        episodes = (
            episode_cards_context(
                case,
                request.user,
                events["events"],
                edit_id or request.GET.get("episode_contact"),
                include_candidates=events["can_change_case_events"],
            )
            if "episodes" in features
            else {}
        )
        goals = (
            goals_context(case, request.user, active_legal_hold=events["active_legal_hold"])
            if "goals" in features
            else {}
        )
        contact_time = events["contact_time"]
        context = {
            "case": case,
            **episodes,
            "editing_contact": editing,
            "time_budget": contact_time if contact_time is not None and contact_time.planned is not None else None,
            **goals,
            # Refs #1818: laufender Vier-Augen-Löschantrag am Datensatz selbst —
            # sonst wäre der Wartezustand nur in der entscheidenden Rolle sichtbar.
            "pending_deletion_request": get_pending_case_deletion_request(case),
            **events,
            # Refs #3169: the condition of the "Legal Hold verwalten" link.
            "show_legal_hold_entry": legal_hold_entry_visible(request.user, facility, "Case", case.pk),
        }
        if editing is not None and request.headers.get("HX-Request") == "true":
            return render(request, "core/cases/partials/_contact_links.html", context)
        # M2 P8 (Refs #1058, E18): Sektion „Zusatzfelder" — gemeinsames
        # Read-only-Partial mit dem Personen-Detail. Die Aufbereitung
        # (entschluesseln, Labels, ``[Eingeschraenkt]``, Sensitivity-Gate auf
        # Typ- UND Feldebene) macht der Service; im Template wird nicht
        # gerechnet.
        context.update(build_dynamic_data_context(case.document_type, case.data_json, request.user, owner=case))
        return render(request, "core/cases/detail.html", context)


@method_decorator(
    ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True),
    name="post",
)
class CaseUpdateView(StaffRequiredMixin, CasesRequiredMixin, OwnerUpdateView):
    template_name = "core/cases/form.html"
    owner_context_key = "case"
    detail_url_name = "core:case_detail"
    update_url_name = "core:case_update"
    success_message = _("Fall wurde aktualisiert.")
    empty_dynamic_form = DynamicCaseDataForm
    dynamic_form = staticmethod(_case_data_form)
    rerender_dynamic_form = staticmethod(_rerender_data_form)

    def get_owner(self, request, pk):
        return get_scoped_object(cases_with_live_client().select_related("document_type"), request, pk=pk)

    def owner_form(self, request, case, *, data=None):
        form = CaseForm(
            data, instance=case, facility=request.current_facility, user=request.user, pinned_client=case.client
        )
        if request.method in {"GET", "HEAD"} and case.client:
            form.fields["client"].initial = case.client.pk
        return form

    def owner_context(self, request, case, form, *, submitted):
        return {
            "client_locked": bool(case.client),
            "client_id": request.POST.get("client", "") if submitted else str(case.client_id) if case.client_id else "",
            "client_pseudonym": case.client.pseudonym if case.client and not submitted else "",
        }

    def update_options(self, request, owner):
        return {
            **super().update_options(request, owner),
            "expected_form_state": request.POST.get("expected_form_state") or None,
        }

    def update_owner(self, case, user, **fields):
        # The client is pinned by creation, although the shared form still includes it.
        fields.pop("client", None)
        update_case(case, user, **fields)
        return case

    def lock_before_discard(self, case, fields):
        lock_new_case_lead(case, fields.get("lead_user"))

    def rejected_edit(self, request, case, form, data_form, restricted, error):
        if _add_lead_error(form, error):
            # The dynamic form does not know this field and would hide the message.
            error = ValidationError(error.messages)
        return super().rejected_edit(request, case, form, data_form, restricted, error)

    def unavailable_redirect(self, case):
        if not cases_with_live_client().filter(pk=case.pk).exists():
            return redirect("core:case_list")
        return None

    def current_redirect(self, request, current):
        if current.anonymized_at is not None:
            return redirect("core:case_list")
        return super().current_redirect(request, current)

    def processing_restricted(self, case):
        return case.client.processing_restricted

    def read_only_message(self, case):
        # Refs #3202: the service refuses every edit of a closed case; the form says so on opening.
        return CASE_CLOSED_MESSAGE if case.status != Case.Status.OPEN else None

    def version_context(self, form, current_form):
        form.form_state_token = current_form.form_state_token
        return {"current_form_state": current_form.form_state_token}


@method_decorator(
    ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True),
    name="post",
)
class CaseCloseView(LeadOrAdminRequiredMixin, CasesRequiredMixin, View):
    """Close a case (Lead or Admin only)."""

    def post(self, request, pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=pk)
        try:
            close_case(case, request.user)
        except ValidationError as exc:
            # Refs #2288: Der Zustandsvertrag und das aeltere Art.-18-Gate
            # lehnen mit einer deutschen Meldung ab — ungefangen wurde daraus
            # eine Fehlerseite ohne Grund (500). Die Absage gehoert an die
            # Stelle, an der der Knopf gedrueckt wurde.
            messages.error(request, exc.messages[0] if exc.messages else str(exc))
            return redirect("core:case_detail", pk=case.pk)
        messages.success(request, _("Fall wurde geschlossen."))
        return redirect("core:case_detail", pk=case.pk)


@method_decorator(
    ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True),
    name="post",
)
class CaseReopenView(LeadOrAdminRequiredMixin, CasesRequiredMixin, View):
    """Reopen a case (Lead or Admin only)."""

    def post(self, request, pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=pk)
        try:
            reopen_case(case, request.user)
        except ValidationError as exc:
            # Refs #2288, Spiegel von ``CaseCloseView``.
            messages.error(request, exc.messages[0] if exc.messages else str(exc))
            return redirect("core:case_detail", pk=case.pk)
        messages.success(request, _("Fall wurde wiedereröffnet."))
        return redirect("core:case_detail", pk=case.pk)


@method_decorator(
    ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True),
    name="post",
)
class CaseContactLinkView(StaffRequiredMixin, CasesRequiredMixin, View):
    """Apply the submitted links together, including both audit records."""

    def post(self, request, case_pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        features = request.user.facility_features
        data = request.POST
        change_episode = "episode_id" in data
        change_goal = "goal_id" in data
        if (change_episode and "episodes" not in features) or (change_goal and "goals" not in features):
            raise Http404
        if "milestone_id" in data and not change_goal:
            raise Http404
        event_id = data.get("event_id")
        if not event_id:
            messages.error(request, _("Kein Ereignis ausgewählt."))
            return redirect("core:case_detail", pk=case.pk)
        if not change_episode and not change_goal:
            raise Http404

        episode_id = data.get("episode_id")
        goal_id = data.get("goal_id")
        milestone_id = data.get("milestone_id")
        try:
            contact = get_visible_event_or_404(request.user, request.current_facility, event_id)
            if contact.case_id != case.pk:
                raise Http404
            episode = get_object_or_404(Episode, pk=episode_id, case=case, is_deleted=False) if episode_id else None
            goal = get_object_or_404(OutcomeGoal, pk=goal_id, case=case) if goal_id else None
            milestone = get_object_or_404(Milestone, pk=milestone_id, goal=goal) if milestone_id else None
        except ValidationError:
            raise Http404 from None

        # Omitted fields leave a disabled module's existing link untouched.
        # An empty selection explicitly removes a link.
        try:
            with transaction.atomic():
                if change_episode:
                    set_event_episode(case, contact, request.user, episode=episode)
                if change_goal:
                    set_event_goal(case, contact, request.user, goal=goal, milestone=milestone)
        except EventNotOnExpectedCaseError:
            raise Http404 from None
        except ValidationError as exc:
            if request.headers.get("HX-Request") == "true":
                return case_goals_abgelehnt(exc)
            messages.error(request, exc.messages[0] if exc.messages else str(exc))
        else:
            messages.success(request, _("Kontakt wurde zugeordnet."))
        return redirect(f"{reverse('core:case_detail', kwargs={'pk': case.pk})}#case-event-list")


@method_decorator(
    ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True),
    name="post",
)
class CaseAssignEventView(StaffRequiredMixin, CasesRequiredMixin, View):
    """Assign an event to a case (HTMX)."""

    def post(self, request, pk):
        facility = request.current_facility
        case = get_scoped_object(cases_with_live_client(), request, pk=pk)
        event_id = request.POST.get("event_id")
        if not event_id:
            messages.error(request, _("Kein Ereignis ausgewählt."))
            return redirect("core:case_detail", pk=case.pk)

        try:
            event = get_visible_event_or_404(request.user, facility, event_id)
        except ValidationError:
            raise Http404 from None
        try:
            assign_event_to_case(case, event, request.user)
        except ValidationError as exc:
            # Refs #2329: Der Zustandsvertrag (gesperrte, geloeschte oder
            # getilgte Akte bzw. Ereignis) lehnt ab — ungefangen ein HTTP 500.
            # Antwort wie ``case_goals._abgelehnt``: 409 mit kurzem Klartext,
            # htmx laesst die Liste stehen, der Fehler-Toast zeigt den Grund.
            return case_goals_abgelehnt(exc)

        return _render_case_contacts(request, case, facility)


@method_decorator(
    ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True),
    name="post",
)
class CaseRemoveEventView(StaffRequiredMixin, CasesRequiredMixin, View):
    """Remove an event from a case (HTMX)."""

    def post(self, request, pk, event_pk):
        facility = request.current_facility
        case = get_scoped_object(cases_with_live_client(), request, pk=pk)
        event = get_visible_event_or_404(request.user, facility, event_pk)
        # Refs #2364: geloest wird nur vom Fall, den die URL benennt. Haengt
        # das Ereignis an einem anderen Fall (oder an keinem), ist die Aktion
        # fuer diesen Fall gegenstandslos — 404 statt Loesen vom tatsaechlich
        # zugeordneten Fall.
        if event.case_id != case.pk:
            raise Http404
        features = request.user.facility_features
        htmx = request.headers.get("HX-Request") == "true"
        reload_case = not htmx and (
            ("goals" in features and event.goal_id is not None)
            or ("episodes" in features and event.episode_id is not None)
        )
        try:
            remove_event_from_case(event, request.user, expected_case=case)
        except EventNotOnExpectedCaseError:
            # Refs #2364: dieselbe Bindung unter der Sperre — ein Umhaengen
            # zwischen der Pruefung oben und der Sperre im Service endet wie
            # die Vorpruefung, ohne Loesen und ohne Audit-Zeile.
            raise Http404 from None
        except ValidationError as exc:
            # Refs #2329, Spiegel von ``CaseAssignEventView``.
            return case_goals_abgelehnt(exc)

        if reload_case:
            return redirect(f"{reverse('core:case_detail', kwargs={'pk': case.pk})}#case-event-list")

        return _render_case_contacts(request, case, facility)


class CaseFieldsPartialView(StaffRequiredMixin, CasesRequiredMixin, View):
    """HTMX-Partial: dynamische Felder eines Fall-Dokumentationstyps.

    M2 P8 (Refs #1058), Muster :class:`~core.views.clients.ClientFieldsPartialView`.
    Drei Grenzen, alle serverseitig:

    * **Facility-Scope** (``get_scoped_object``) — ein fremder Typ ist von
      „existiert nicht" ununterscheidbar (404).
    * **Entitaets-Scope** (``entity_type=case``) — ein Personen-/Ereignis-Typ
      gehoert nicht in die Fall-Maske (ebenfalls 404).
    * **Sensitivity** (``user_can_see_document_type``) — 403 wie im Event-/
      Personen-Pfad (Entscheid E-9); sonst koennte eine niedrige Rolle die
      Feldlabels eines HIGH-Typs lesen.

    Rollen-Gate ist ``StaffRequiredMixin``: die Fall-Anlage/-Bearbeitung ist
    STAFF_PLUS (das Event-Partial ist ASSISTANT_PLUS, weil die Kontakterfassung
    Assistenzen offensteht).

    **Optionaler ``case``-Parameter** (P7, Entscheid E-12): Beim
    Bearbeiten eines Falls haengt das Select die PK des bearbeiteten Falls an
    (``?document_type=…&case=…``). Ist der angefragte Typ genau der **bereits
    zugewiesene**, darf er auch inaktiv sein — exakt die Queryset-Ausnahme aus
    :class:`~core.forms.cases.CaseForm` gespiegelt. Ohne diese Symmetrie
    entsteht ein stiller Datenverlust: Wechsel im Select weg vom inaktiven
    Ist-Typ und wieder zurueck ergaebe 404, HTMX swapt bei 4xx **nicht**, im DOM
    blieben die Felder des anderen Typs stehen — der anschliessende Submit
    faende die Ist-Slugs nicht im POST und ``merge_dynamic_data`` leerte die
    Bestandswerte. Alle uebrigen Grenzen bleiben unveraendert hart; ein
    unsichtbarer Ist-Typ bleibt 403 (dort existiert das Select ohnehin nicht,
    ``_lock_invisible_document_type``).

    **Vorbefuellung beim Rueckweg** (Refs #1758, Spiegel aus
    :class:`~core.views.clients.ClientFieldsPartialView`): Ist der angefragte
    Typ genau der am Fall gespeicherte, ist das *kein* Typwechsel — das Feldset
    kommt mit ``initial_data`` (entschluesselt) zurueck, sonst leer. Damit
    ueberschreibt der Submit nach einem Weg-und-zurueck-Wechsel die
    Bestandswerte nicht mehr mit Leerstrings. E11 („Typwechsel verwirft") und
    der #1733-Confirm bleiben unveraendert.
    """

    def _assigned_case(self, request):
        """Der bearbeitete Fall aus ``?case=<pk>`` — oder ``None``.

        ``None``, wenn kein ``case``-Parameter mitkam (Anlage-Formular oder
        Konfigurations-Vorschau). Der Lookup ist facility-gescoped wie ueberall:
        eine fremde oder unbekannte Fall-PK ergibt 404, ist also kein
        IDOR-Fenster — und STAFF_PLUS darf Faelle der eigenen Einrichtung
        ohnehin lesen.
        """
        case_id = request.GET.get("case")
        if not case_id:
            return None
        try:
            return get_scoped_object(cases_with_live_client(), request, pk=case_id)
        except ValidationError as exc:
            raise Http404(_("Fall nicht gefunden.")) from exc

    def get(self, request):
        doc_type_id = request.GET.get("document_type")
        if not doc_type_id:
            return render(request, "core/partials/dynamic_fields.html", {"data_form": None})

        assigned_case = self._assigned_case(request)
        assigned_pk = assigned_case.document_type_id if assigned_case else None

        try:
            doc_type = get_scoped_object(
                DocumentType,
                request,
                pk=doc_type_id,
                entity_type=DocumentType.EntityType.CASE,
            )
        except ValidationError as exc:
            # Syntaktisch ungueltige UUID: Django wirft ValidationError statt
            # DoesNotExist — fail-closed als 404 behandeln, kein 500.
            raise Http404(_("Dokumentationstyp nicht gefunden.")) from exc

        # Inaktive Typen bleiben 404 — ausser es ist der Ist-Typ des
        # bearbeiteten Falls (s. Klassen-Docstring).
        if not doc_type.is_active and (assigned_pk is None or doc_type.pk != assigned_pk):
            raise Http404(_("Dokumentationstyp nicht gefunden."))

        if not user_can_see_document_type(request.user, doc_type):
            raise PermissionDenied

        # Refs #1758: nur der Rueckweg auf den GESPEICHERTEN Typ ist vorbefuellt
        # (s. Klassen-Docstring) — jeder andere Typ bleibt leer.
        initial_data = None
        existing_attachments = {}
        existing_file_slugs = None
        if assigned_case is not None and doc_type.pk == assigned_pk:
            initial_data = decrypt_dynamic_text_data(assigned_case.data_json)
            # M24/AP4 (Refs #1738): Anhang-Kontext NUR auf dem Rueckweg zum
            # gespeicherten Typ (Spiegel aus ``ClientFieldsPartialView``).
            existing_attachments = build_attachment_context(assigned_case)
            existing_file_slugs = file_marker_slugs(assigned_case.data_json)

        data_form, _restricted = _case_data_form(
            request, doc_type, initial_data=initial_data, existing_file_slugs=existing_file_slugs
        )
        return render(
            request,
            "core/partials/dynamic_fields.html",
            {"data_form": data_form, "existing_attachments": existing_attachments},
        )


class CasesForClientView(StaffRequiredMixin, CasesRequiredMixin, View):
    """JSON endpoint: returns open cases for a given client UUID."""

    @method_decorator(ratelimit(key="user", rate="30/m", method="GET", block=True))
    def get(self, request):
        try:
            client_id = uuid.UUID(request.GET.get("client", ""))
        except ValueError:
            # Missing or malformed id: nothing to look up, same empty answer.
            return JsonResponse([], safe=False)

        facility = request.current_facility
        from core.services.events.case_assignment import assignable_cases

        # Refs #2533: only cases that event creation may actually assign.
        cases = (
            assignable_cases(facility, request.user, for_choices=True).filter(client_id=client_id).values("id", "title")
        )

        data = [{"id": str(c["id"]), "title": c["title"]} for c in cases]
        return JsonResponse(data, safe=False)
