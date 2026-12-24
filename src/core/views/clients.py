"""Views for client management."""

import json
import logging
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Case, F, IntegerField, Max, Q, Value, When
from django.db.models.functions import Collate
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.decorators.http import require_http_methods

from core.constants import PERSON_LIST_COLLATION, RATELIMIT_MUTATION
from core.forms.clients import (
    PSEUDONYM_TAKEN_MESSAGE,
    ClientForm,
    ClientInlineCreateForm,
    DynamicClientDataForm,
    is_pseudonym_conflict,
)
from core.models import AuditLog, Client, DocumentType, Event, RectificationRequest, WorkItem
from core.models import Case as CaseModel
from core.retention.legal_holds import (
    active_hold_client_ids,
    client_has_active_hold,
    has_active_hold,
    legal_hold_entry_visible,
    page_hold_context,
)
from core.services.attachments import (
    build_attachment_context,
    finalize_staged_files,
    quota_backstop_audit_boundary,
    stage_uploads,
)
from core.services.audit import log_audit_event
from core.services.case import cases_with_live_client
from core.services.client import (
    create_client,
    export_client_data,
    export_client_data_pdf,
    get_pending_deletion_request,
    lift_processing_restriction,
    pending_deletion_client_ids,
    pending_merge_client_ids,
    restrict_processing,
    track_client_visit,
    update_client,
)
from core.services.client.history_status import pending_history_count
from core.services.compliance import user_can_see_document_type
from core.services.dashboard.quick_templates import apply_template, get_template_for_user
from core.services.dynamic_data import (
    build_dynamic_data_context,
    decrypt_dynamic_text_data,
    file_marker_slugs,
    merge_dynamic_data,
    remove_restricted_fields,
)
from core.services.dynamic_protection import lock_dynamic_protection
from core.services.entity_list_filters import (
    apply_entity_list_filters,
    audit_entity_list_filters,
    entity_empty_list_reasons,
    entity_list_active_filters,
    resolve_entity_list_filters,
)
from core.services.events import split_file_and_text_data
from core.services.events.feed import last_contact_time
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
from core.services.security import RequireSudoModeMixin
from core.services.submitted_values import ValuesNotStoredError
from core.services.system import active_ban_client_ids, get_active_bans_for_client
from core.services.workitem_visibility import workitems_for_read
from core.utils.downloads import safe_download_response
from core.utils.ratelimit import ratelimit
from core.views._edit_errors import file_reselection_context
from core.views._json_contracts import submitted_values
from core.views._owner_update import OwnerUpdateView
from core.views._quick_template_choices import quick_template_initial, render_quick_template_form
from core.views._removed_fields import ask_about_removed_fields
from core.views.mixins import (
    AssistantOrAboveRequiredMixin,
    ClientsOrLeadRequiredMixin,
    ClientsRequiredMixin,
    FilteredPaginatedListMixin,
    HTMXPartialMixin,
    LeadOrAdminRequiredMixin,
    StaffRequiredMixin,
)
from core.views.utils import client_record_route

logger = logging.getLogger(__name__)

# --- Dynamische Personen-Felder (M2 P7, Refs #1058) ------------------------
#
# Person-specific forms retain their own validation boundaries.
# Owner-level file and type-switch helpers live in _owner_dynamic_fields.


def _client_data_form(request, document_type, *, data=None, files=None, initial_data=None, existing_file_slugs=None):
    """``DynamicClientDataForm`` bauen und beschraenkte Felder entfernen.

    Liefert ``(data_form, restricted_slugs)``. ``remove_restricted_fields``
    laeuft unmittelbar nach der Konstruktion und VOR jeder Validierung — genau
    wie im Event-Pfad. Das ist der Vertrag von ``conditions_payload()``
    (lazy, ADR-035 § 8): so fliessen Vergleichswerte sensibilitaets-
    beschraenkter Quellfelder nie ins Frontend-JSON.

    ``document_type=None`` (Person ohne Typ) ergibt ein feldloses Formular;
    gebunden (``data`` gesetzt) ist es dann trivial gueltig.

    ``files`` (M24/AP4, Refs #1738): ``request.FILES`` im POST-Pfad — Personen
    koennen seit ADR-039 Datei-Felder tragen. **Nur im POST setzen**: auf GET
    und im HTMX-Partial gibt es keine Uploads, ein gesetztes ``files`` wuerde
    das Formular dort faelschlich als gebunden markieren.

    ``existing_file_slugs`` (E17, Refs #1057): FILE-Slugs mit bestehendem
    Anhang zaehlen im Update-Pfad als „gefuellt" — die Marker erreichen die
    Form nicht ueber ``initial_data`` (``decrypt_dynamic_text_data`` strippt
    sie).
    """
    data_form = DynamicClientDataForm(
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

    Refs #774 (Spiegel aus ``EventCreateView.post``): ohne den Sensitivity-Check
    koennte eine niedrige Rolle per manipuliertem POST mit
    ``document_type=<HIGH-id>`` die Feldlabels/Hilfetexte dieses Typs in der
    Re-Render-Antwort sichtbar machen. Unbekannter, facility-fremder,
    inaktiver, ereignis-/fall-gebundener oder nicht sichtbarer Typ ⇒ leeres
    Formular (kein Leak, kein Fehler).

    ``allow_inactive_pk`` (P7): der AKTUELL zugewiesene Typ der
    bearbeiteten Person darf inaktiv sein und bleibt trotzdem waehlbar
    (``ClientForm``-Queryset). Damit der Re-Render eines ungueltigen Formulars
    dessen Eingaben nicht verschluckt, ist genau diese eine PK von der
    ``is_active``-Bedingung ausgenommen — Sensitivity-, Facility- und
    ``entity_type``-Grenze bleiben unveraendert hart.

    ``initial_data`` (Final-Review C, Refs #1058): der Bestand der bearbeiteten
    Person (entschluesselt). Nur damit haelt ``_select_choices`` eine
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
    data_form = DynamicClientDataForm()
    if not doc_type_id:
        return data_form
    try:
        doc_type = DocumentType.objects.get(
            pk=doc_type_id,
            facility=request.current_facility,
            entity_type=DocumentType.EntityType.CLIENT,
        )
    except (DocumentType.DoesNotExist, ValidationError, ValueError):
        # Invalid UUIDs raise ValidationError, not ValueError, as in
        # ``resolve_writable_client``.
        return data_form
    if not doc_type.is_active and str(doc_type.pk) != str(allow_inactive_pk):
        return data_form
    if not user_can_see_document_type(request.user, doc_type):
        return data_form
    data_form, _restricted = _client_data_form(
        request,
        doc_type,
        data=request.POST,
        files=files,
        initial_data=initial_data,
        existing_file_slugs=existing_file_slugs,
    )
    return data_form


class ClientListView(
    AssistantOrAboveRequiredMixin, ClientsRequiredMixin, FilteredPaginatedListMixin, HTMXPartialMixin, View
):
    """Client list with search, filtering and pagination."""

    template_name = "core/clients/list.html"
    partial_template_name = "core/clients/partials/table.html"
    search_fields = ["pseudonym"]
    filter_fields = {"stage": "contact_stage", "age": "age_cluster"}

    def get(self, request):
        if response := saved_filter_guard(request, "clients", load_default=True):
            return response
        facility = request.current_facility
        column_config = column_configuration(request, "clients")
        qs = Client.objects.for_facility(facility).filter(is_active=True, is_deleted=False)

        qs = search_label_or_index(qs, self.get_search_term(request), label=self.search_fields[0])
        qs = self.apply_filters(qs, request)
        field_context = resolve_entity_list_filters(request.GET, facility, request.user, DocumentType.EntityType.CLIENT)
        qs = apply_entity_list_filters(qs, facility, request.user, field_context)

        qs = qs.annotate(last_contact=last_contact_time(facility, request.user)).order_by(
            Collate("pseudonym", PERSON_LIST_COLLATION), "pk"
        )

        qs = apply_list_ordering(qs, request, "clients")
        request.list_ordering_params = preserve_ordering(
            request, preserve_saved_selection(request, field_context["filters"])
        )
        if column_config["customized"]:
            qs = qs.select_related(None).only("id")
        clients = self.paginate(qs, request)
        audit_entity_list_filters(request, field_context, clients.paginator.count)
        active_filters = preserve_saved_filter_chips(request, entity_list_active_filters(field_context))
        preserve_ordering_links(request, active_filters)
        ban_ids = field_context.get("active_ban_client_ids")
        if ban_ids is None:
            ban_ids = active_ban_client_ids(facility, clients)

        context = {
            **list_column_context(request, "clients", clients, configuration=column_config),
            **saved_filter_context(request, "clients", field_context["filters"], configuration=column_config),
            "clients": clients,
            # Refs #1736 (A): Badge „Löschung beantragt" in der Liste — eine
            # Query fuer die gerade sichtbare Seite, nicht je Zeile.
            "pending_deletion_client_ids": pending_deletion_client_ids(facility, clients),
            # Refs #1876: Merge-Antraege sind eine Teilmenge davon — die
            # Liste nennt sie beim Namen („Zusammenführung beantragt").
            "pending_merge_client_ids": pending_merge_client_ids(facility, clients),
            # One query for the page, same visibility as the Zeitstrom banner.
            "banned_client_ids": ban_ids,
            # Refs #3169: effective legal holds of the page, fixed number of queries.
            "active_legal_hold_client_ids": active_hold_client_ids(facility, clients),
            "q": self.get_search_term(request),
            "selected_stage": request.GET.get("stage"),
            "selected_age": request.GET.get("age"),
            "contact_stages": Client.ContactStage.choices,
            "age_clusters": Client.AgeCluster.choices,
            "pagination_params": urlencode(
                preserve_ordering(request, preserve_saved_selection(request, field_context["filters"])), doseq=True
            ),
            "field_filter_context": field_context,
            "empty_list_reasons": entity_empty_list_reasons(field_context),
            "active_filters": active_filters,
            "active_filter_count": len(active_filters),
            "filter_form_oob": self.is_htmx(),
        }

        return self.render_htmx_or_full(context)


def _client_hold_context(client, user):
    """Hold flags of the person record (Refs #3123).

    ``active_legal_hold`` is the effective hold (the person, one of its cases
    or one of its events) and hides edits. ``active_client_hold`` is the direct
    person hold; it also hides new cases and tasks, while a new standalone
    contact stays allowed. The overflow menu needs at least two entries
    (Refs #1864), which a direct hold leaves only to the lead role.
    """
    active_legal_hold = client_has_active_hold(client)
    active_client_hold = active_legal_hold and has_active_hold(client.facility_id, "Client", client.pk)
    return {
        "active_legal_hold": active_legal_hold,
        "active_client_hold": active_client_hold,
        "show_client_action_overflow": user.is_staff_or_above and (user.is_lead_or_admin or not active_client_hold),
    }


class ClientDetailView(AssistantOrAboveRequiredMixin, ClientsRequiredMixin, View):
    """Client detail view with event timeline."""

    def get(self, request, pk):
        facility = request.current_facility
        # Soft-deletete Personen werden in der Detail-View nicht ausgespielt;
        # Admins kommen ueber die Papierkorb-Ansicht (#626) an den Datensatz.
        # ``select_related("document_type")``: die Zusatzfelder-Sektion greift
        # auf Name und Sensitivitaet des Typs zu (M2 P7, Refs #1058).
        client = get_scoped_object(
            Client.objects.select_related("document_type"), request, pk=pk, is_deleted=False, is_active=True
        )
        # Refs #2789: module switches as in the case detail.
        features = request.user.facility_features
        track_client_visit(request.user, client, facility)

        events = (
            Event.objects.visible_to(request.user)
            .filter(client=client, is_deleted=False)
            .select_related("document_type", "created_by")
            .order_by("-occurred_at")
        )

        workitems = (
            workitems_for_read(facility)
            .filter(
                client=client,
                status__in=[WorkItem.Status.OPEN, WorkItem.Status.IN_PROGRESS],
            )
            .select_related("client", "assigned_to", "created_by")
            .annotate(
                priority_order=Case(
                    When(priority=WorkItem.Priority.URGENT, then=Value(0)),
                    When(priority=WorkItem.Priority.IMPORTANT, then=Value(1)),
                    When(priority=WorkItem.Priority.NORMAL, then=Value(2)),
                    output_field=IntegerField(),
                )
            )
            .order_by("priority_order", "-created_at")
        )

        # AuditLog for qualified client
        if client.contact_stage == Client.ContactStage.QUALIFIED:
            log_audit_event(request, AuditLog.Action.VIEW_QUALIFIED, target_obj=client)

        active_bans = get_active_bans_for_client(client, user=request.user)

        # Refs #2585: use the same live-person boundary as the owner loader.
        open_cases = (
            (
                cases_with_live_client()
                .filter(
                    facility=facility,
                    client=client,
                    status=CaseModel.Status.OPEN,
                )
                .select_related("lead_user")
                .order_by("-created_at")
            )
            if request.user.is_staff_or_above and "cases" in features
            else ()
        )

        context = {
            "client": client,
            "events": events,
            **_client_hold_context(client, request.user),
            "show_legal_hold_entry": legal_hold_entry_visible(request.user, facility, "Client", client.pk),
            "workitems": workitems,
            "active_bans": active_bans,
            "history_deferred": pending_history_count(client),
            "open_cases": open_cases,
            "hide_qualified_details": not request.user.is_staff_or_above,
            # Refs #1736 (A): ein laufender Vier-Augen-Löschantrag war am
            # Datensatz bisher unsichtbar — Banner, Badge und die
            # umbeschriftete Aktion haengen an diesem einen Objekt.
            "pending_deletion_request": get_pending_deletion_request(client),
            # Refs #2045: Wertliste des Art.-18-Grundes fuer das Setzen-Formular.
            # Im Template wird nicht gerechnet — die Choices kommen aus dem Modell.
            "restriction_reasons": Client.RestrictionReason.choices,
            # M4 (Refs #1060, ADR-041): laufende Art.-16-Antraege am Datensatz
            # sichtbar machen. Nur die Anzahl — Feldwerte liegen verschluesselt
            # am Antrag und gehoeren in die Pruef-Ansicht, nicht auf die
            # Personenseite.
            "open_rectification_count": RectificationRequest.objects.for_facility(facility)
            .filter(target_client=client, status=RectificationRequest.Status.PENDING)
            .count(),
            # Refs #3169: each contact, task and case row carries its own effective hold.
            **page_hold_context(facility, events=events, workitems=workitems, cases=open_cases),
        }
        # M2 P7 (Refs #1058, E18): Sektion „Zusatzfelder". Die Aufbereitung
        # (entschluesseln, Labels, ``[Eingeschraenkt]``, Sensitivity-Gate auf
        # Typ- UND Feldebene) macht der Service — im Template wird nicht
        # gerechnet.
        context.update(build_dynamic_data_context(client.document_type, client.data_json, request.user, owner=client))
        return render(request, "core/clients/detail.html", context)


@method_decorator(
    ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True),
    name="post",
)
class ClientCreateView(StaffRequiredMixin, ClientsRequiredMixin, View):
    """Create a new client."""

    def get(self, request):
        facility = request.current_facility
        entity = DocumentType.EntityType.CLIENT
        template = get_template_for_user(request.user, facility, request.GET.get("template"), entity_type=entity)
        form = ClientForm(
            facility=facility,
            user=request.user,
            initial=quick_template_initial(template),
        )
        data_form = (
            _client_data_form(request, template.document_type, initial_data=apply_template(template))[0]
            if template
            else _rerender_data_form(request, form["document_type"].value())
        )
        context = {
            "form": form,
            "data_form": data_form,
            "is_edit": False,
        }
        return render_quick_template_form(request, "core/clients/form.html", context, entity, applied=template)

    def post(self, request):
        facility = request.current_facility
        form = ClientForm(request.POST, facility=facility, user=request.user)

        if not form.is_valid():
            data_form = _rerender_data_form(request, form["document_type"].value(), files=request.FILES)
            submitted = submitted_values(request, data_form, controls=form.fields)
            ask_about_removed_fields(request, data_form, submitted)
            context = {
                "form": form,
                "data_form": data_form,
                "is_edit": False,
                **file_reselection_context(data_form),
            }
            return render_quick_template_form(
                request, "core/clients/form.html", context, DocumentType.EntityType.CLIENT
            )

        doc_type = form.cleaned_data.get("document_type")
        data_form, restricted = _client_data_form(request, doc_type, data=request.POST, files=request.FILES)
        submitted = submitted_values(request, data_form, controls=form.fields)
        restricted += ask_about_removed_fields(request, data_form, submitted)
        if not data_form.is_valid():
            return render_quick_template_form(
                request,
                "core/clients/form.html",
                {"form": form, "data_form": data_form, "is_edit": False, **file_reselection_context(data_form)},
                DocumentType.EntityType.CLIENT,
            )

        # M24/AP4 (Refs #1738): Uploads vom Textteil trennen — Muster
        # ``EventCreateView.post``.
        file_fields, text_data = split_file_and_text_data(data_form.cleaned_data)

        # E11 (Refs #1058): ``merge_dynamic_data`` ist der einzige Punkt der
        # Merge-Policy. ``create_client`` validiert anschliessend erneut gegen
        # die Slug-Whitelist — bewusste Doppellinie (die View ist nicht der
        # einzige Schreibpfad).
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
                    client = create_client(
                        facility=facility,
                        user=request.user,
                        pseudonym=form.cleaned_data["pseudonym"],
                        contact_stage=form.cleaned_data["contact_stage"],
                        age_cluster=form.cleaned_data["age_cluster"],
                        document_type=doc_type,
                        data_json=data_json,
                        submitted=submitted,
                    )
                    finalize_staged_files(client, request.user, staged.by_slug, doc_type)
                staged.commit()
        except ValuesNotStoredError as exc:
            ask_about_removed_fields(request, data_form, submitted, refused=exc.names)
            return render_quick_template_form(
                request,
                "core/clients/form.html",
                {"form": form, "data_form": data_form, "is_edit": False, **file_reselection_context(data_form)},
                DocumentType.EntityType.CLIENT,
            )
        except ValidationError as e:
            # Policy-/Virus-Reject VOR der Transaktion: der zugehoerige
            # SECURITY_VIOLATION-Audit ist bereits durable geschrieben und
            # ueberlebt bewusst; die gestagten ``.enc`` hat stage_uploads entfernt.
            # Service-Fehler koennen als message_dict kommen (Randfall-Entscheid
            # am Ticket): e.messages flacht feldfrei ab — kein dict-repr, kein
            # add_error-Feld-Mapping auf Nicht-Formularfelder.
            for message in e.messages:
                form.add_error(None, message)
            return render_quick_template_form(
                request,
                "core/clients/form.html",
                {"form": form, "data_form": data_form, "is_edit": False, **file_reselection_context(data_form)},
                DocumentType.EntityType.CLIENT,
            )
        except IntegrityError as exc:
            # A concurrent request took the pseudonym between the form check and
            # the write; the transaction is rolled back, the staged files are gone.
            if not is_pseudonym_conflict(exc):
                raise
            form.add_error("pseudonym", PSEUDONYM_TAKEN_MESSAGE)
            return render_quick_template_form(
                request,
                "core/clients/form.html",
                {"form": form, "data_form": data_form, "is_edit": False, **file_reselection_context(data_form)},
                DocumentType.EntityType.CLIENT,
            )

        messages.success(request, _("Person wurde angelegt."))
        # The person module was on for the view and, under the settings gate,
        # for ``create_client``; the record route is the detail page (Refs #2796).
        return redirect("core:client_detail", pk=client.pk)


@method_decorator(
    ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True),
    name="post",
)
class ClientInlineCreateView(StaffRequiredMixin, ClientsRequiredMixin, View):
    """Create and select a minimal client without leaving the event form."""

    template_name = "core/clients/partials/_inline_create_modal.html"

    def get(self, request):
        if request.GET.get("close") == "1":
            return HttpResponse("")
        form = ClientInlineCreateForm(
            facility=request.current_facility,
            min_stage=request.GET.get("min_stage", "").strip(),
            user=request.user,
        )
        return render(request, self.template_name, {"form": form})

    @transaction.atomic
    def post(self, request):
        facility = request.current_facility
        # Keep type visibility and required fields stable through creation.
        lock_dynamic_protection(facility.pk)
        form = ClientInlineCreateForm(
            request.POST,
            facility=facility,
            min_stage=request.POST.get("min_stage"),
            user=request.user,
        )
        if not form.is_valid():
            return render(request, self.template_name, {"form": form})

        document_type = form.cleaned_data["document_type"]
        if (
            document_type is None
            and DocumentType.objects.for_facility(facility)
            .filter(entity_type=DocumentType.EntityType.CLIENT, is_active=True)
            .exists()
        ):
            form.add_error(None, _("Für Ihre Rolle ist kein Dokumentationstyp für Personen verfügbar."))
            return render(request, self.template_name, {"form": form})
        if document_type is not None:
            data_form, _restricted = _client_data_form(request, document_type, data={})
            if not data_form.is_valid():
                form.add_error(None, _("Dieser Personentyp erfordert zusätzliche Pflichtangaben."))
                return render(request, self.template_name, {"form": form, "full_create_required": True})

        try:
            client = create_client(
                facility=facility,
                user=request.user,
                pseudonym=form.cleaned_data["pseudonym"],
                contact_stage=form.cleaned_data["contact_stage"],
                document_type=document_type,
            )
        except ValidationError as e:
            for message in e.messages:
                form.add_error(None, message)
            return render(request, self.template_name, {"form": form})
        except IntegrityError as exc:
            # A concurrent request took the pseudonym between the form check and the write.
            if not is_pseudonym_conflict(exc):
                raise
            form.add_error("pseudonym", PSEUDONYM_TAKEN_MESSAGE)
            return render(request, self.template_name, {"form": form})
        response = HttpResponse("")
        response["HX-Trigger-After-Swap"] = json.dumps(
            {
                "client-inline-created": {
                    "id": str(client.pk),
                    "pseudonym": client.pseudonym,
                }
            }
        )
        return response


class ClientRenameWarningView(StaffRequiredMixin, ClientsRequiredMixin, View):
    """Read-only HTMX probe for a pending pseudonym rename (Refs #2044)."""

    template_name = "core/clients/partials/_rename_warning.html"

    def post(self, request):
        pseudonym_changed = False
        client_id = request.POST.get("rename_warning")
        if client_id:
            try:
                client = get_scoped_object(
                    Client,
                    request,
                    pk=client_id,
                    is_deleted=False,
                    is_active=True,
                )
            except (Http404, ValidationError):
                pass
            else:
                probe_form = ClientForm(
                    instance=client,
                    facility=request.current_facility,
                    user=request.user,
                )
                try:
                    submitted_pseudonym = probe_form.fields["pseudonym"].clean(request.POST.get("pseudonym"))
                except ValidationError:
                    pass
                else:
                    pseudonym_changed = submitted_pseudonym != client.pseudonym

        return render(
            request,
            self.template_name,
            {"pseudonym_changed": pseudonym_changed},
        )


@method_decorator(
    ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True),
    name="post",
)
class ClientUpdateView(StaffRequiredMixin, ClientsRequiredMixin, OwnerUpdateView):
    template_name = "core/clients/form.html"
    owner_context_key = "client"
    detail_url_name = "core:client_detail"
    update_url_name = "core:client_update"
    success_message = _("Person wurde aktualisiert.")
    empty_dynamic_form = DynamicClientDataForm
    dynamic_form = staticmethod(_client_data_form)
    rerender_dynamic_form = staticmethod(_rerender_data_form)

    def get_owner(self, request, pk):
        return get_scoped_object(Client, request, pk=pk, is_deleted=False, is_active=True)

    def owner_form(self, request, client, *, data=None):
        return ClientForm(data, instance=client, facility=request.current_facility, user=request.user)

    def owner_context(self, request, client, form, *, submitted):
        return {"pseudonym_changed": form.is_bound and "pseudonym" in form.changed_data}

    def update_options(self, request, client):
        return {**super().update_options(request, client), "old_stage": client.contact_stage}

    def update_owner(self, client, user, **fields):
        try:
            return update_client(client, user, **fields)
        except IntegrityError as error:
            if not is_pseudonym_conflict(error):
                raise
            raise ValidationError(PSEUDONYM_TAKEN_MESSAGE) from error

    def processing_restricted(self, client):
        return client.processing_restricted


@method_decorator(
    ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True),
    name="post",
)
class ClientRestrictProcessingView(StaffRequiredMixin, ClientsOrLeadRequiredMixin, View):
    """Art.-18-Sperrvermerk setzen (Refs #2045).

    POST-only: die Einschraenkung wird aus dem Banner bzw. der Aktionsleiste der
    Personenakte gesetzt, es gibt keine eigene Seite. Der Scope
    (``is_deleted=False, is_active=True``) spiegelt ``ClientUpdateView`` — eine
    widerrufene Person zu "einschraenken" waere ohne Gegenstand.

    Rollen-Guard doppelt (Mixin an der HTTP-Grenze, Guard im Service als SSOT);
    der Grund kommt als Werteliste aus ``Client.RestrictionReason`` und wird
    ausschliesslich im Service validiert.
    """

    def post(self, request, pk):
        client = get_scoped_object(Client, request, pk=pk, is_deleted=False, is_active=True)
        try:
            restrict_processing(client, request.user, reason=request.POST.get("reason") or "")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        else:
            messages.success(
                request,
                _("Die Verarbeitung dieser Person ist jetzt eingeschränkt (Art. 18 DSGVO)."),
            )
        return redirect(client_record_route(request.user), pk=client.pk)


@method_decorator(
    ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True),
    name="post",
)
class ClientLiftProcessingRestrictionView(StaffRequiredMixin, ClientsOrLeadRequiredMixin, View):
    """Sperrvermerk aufheben — vier-aeugig ODER durch die Leitung (Refs #2045).

    Das Gate selbst sitzt im Service; die View faengt seinen ``ValidationError``
    als Meldung ab, statt 403 zu liefern: „Sie haben die Einschraenkung selbst
    gesetzt" ist ein Fachhinweis mit einem Weg (Leitung hinzuziehen), keine
    Berechtigungsgrenze der Rolle.
    """

    def post(self, request, pk):
        client = get_scoped_object(Client, request, pk=pk, is_deleted=False, is_active=True)
        try:
            lift_processing_restriction(client, request.user)
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        else:
            messages.success(request, _("Die Einschränkung der Verarbeitung wurde aufgehoben."))
        return redirect(client_record_route(request.user), pk=client.pk)


class ClientFieldsPartialView(StaffRequiredMixin, ClientsRequiredMixin, View):
    """HTMX-Partial: dynamische Felder eines Personen-Dokumentationstyps.

    M2 P7 (Refs #1058), Muster :class:`~core.views.events.EventFieldsPartialView`.
    Drei Grenzen, alle serverseitig:

    * **Facility-Scope** (``get_scoped_object``) — ein fremder Typ ist von
      „existiert nicht" ununterscheidbar (404).
    * **Entitaets-Scope** (``entity_type=client``) — ein Ereignis-/Fall-Typ
      gehoert nicht in die Personen-Maske (ebenfalls 404).
    * **Sensitivity** (``user_can_see_document_type``) — 403 wie im Event-Pfad;
      sonst koennte eine niedrige Rolle die Feldlabels eines HIGH-Typs lesen.

    Rollen-Gate ist ``StaffRequiredMixin``: die Personen-Anlage/-Bearbeitung ist
    STAFF_PLUS (das Event-Partial ist ASSISTANT_PLUS, weil die Kontakterfassung
    Assistenzen offensteht).

    **Optionaler ``client``-Parameter** (P7, Refs #1058): Beim
    Bearbeiten einer Person haengt das Select die PK der bearbeiteten Person an
    (``?document_type=…&client=…``). Ist der angefragte Typ genau der **bereits
    zugewiesene**, darf er auch inaktiv sein — exakt die Queryset-Ausnahme aus
    :class:`~core.forms.clients.ClientForm` gespiegelt. Ohne diese Symmetrie
    entsteht ein stiller Datenverlust: Wechsel im Select weg vom inaktiven
    Ist-Typ und wieder zurueck ergaebe 404, HTMX swapt bei 4xx **nicht**, im DOM
    blieben die Felder des anderen Typs stehen — der anschliessende Submit
    faende die Ist-Slugs nicht im POST und ``merge_dynamic_data`` leerte die
    Bestandswerte. Alle uebrigen Grenzen bleiben unveraendert hart; ein
    unsichtbarer Ist-Typ bleibt 403 (dort existiert das Select ohnehin nicht,
    ``_lock_invisible_document_type``).

    **Vorbefuellung beim Rueckweg** (Refs #1758): Ist der angefragte Typ genau
    der am Objekt gespeicherte, ist das *kein* Typwechsel — das Feldset kommt
    mit ``initial_data`` (entschluesselt, Muster ``ClientUpdateView.get``)
    zurueck. Ohne das lieferte der Weg-und-zurueck-Wechsel leere Felder, und
    der anschliessende, voellig plausible Submit ueberschrieb die
    Bestandswerte mit Leerstrings. Bei einem ECHTEN Typwechsel bleibt das
    Feldset leer — die E11-Policy „Typwechsel verwirft" ist unberuehrt. Der
    Confirm aus #1733 haengt am erfolgten Nachladen und bleibt ebenfalls
    unveraendert; er warnt, behob die Ursache aber nicht. Die
    Sensitivity-Grenze bleibt hart: ``remove_restricted_fields`` laeuft nach
    wie vor unmittelbar nach der Konstruktion, ein Wert zu einem entfernten
    Feld wird also nie gerendert.
    """

    def _assigned_client(self, request):
        """Die bearbeitete Person aus ``?client=<pk>`` — oder ``None``.

        ``None``, wenn kein ``client``-Parameter mitkam (Anlage-Formular oder
        Konfigurations-Vorschau). Der Lookup ist facility-gescoped wie ueberall:
        eine fremde oder unbekannte Personen-PK ergibt 404, ist also kein
        IDOR-Fenster — und STAFF_PLUS darf Personen der eigenen Einrichtung
        ohnehin lesen.

        ``is_deleted=False`` (Refs #1758): der ``FacilityScopedManager``
        filtert Papierkorb-Zeilen ausdruecklich NICHT (``models/managers.py``) —
        der Scope muss hier explizit stehen, genau wie in Detail
        (``ClientDetailView``) und Bearbeiten (``ClientUpdateView.get/post``,
        letztere durch #1737 nachgezogen). Ohne ihn waere das vorbefuellte
        Feldset ein Lesepfad auf die ENTSCHLUESSELTEN ``data_json``-Werte einer
        soft-geloeschten Person: 200 mit Klartext, obwohl Detail und Bearbeiten
        404 liefern. Solange das Partial nur ``document_type_id`` las, war die
        Luecke folgenlos — mit dem Prefill ist sie es nicht mehr. Einen
        legitimen Aufrufer verliert der Scope nicht: das Bearbeiten-Formular,
        das ``?client=`` ueberhaupt erst anhaengt, ist fuer Papierkorb-Personen
        unerreichbar.

        ``is_active=True`` (Refs #1771) zieht denselben Schluss fuer den zweiten
        Widerrufs-Zustand nach: eine anonymisierte Person muss nicht im
        Papierkorb liegen (K-Anon-Bridge), und ihr Bearbeiten-Formular ist seit
        #1771 ebenfalls 404 — das Partial darf nicht die letzte 200-Antwort auf
        derselben Person bleiben.
        """
        client_id = request.GET.get("client")
        if not client_id:
            return None
        try:
            return get_scoped_object(Client, request, pk=client_id, is_deleted=False, is_active=True)
        except ValidationError as exc:
            raise Http404(_("Person nicht gefunden.")) from exc

    def get(self, request):
        doc_type_id = request.GET.get("document_type")
        if not doc_type_id:
            return render(request, "core/partials/dynamic_fields.html", {"data_form": None})

        assigned_client = self._assigned_client(request)
        assigned_pk = assigned_client.document_type_id if assigned_client else None

        try:
            doc_type = get_scoped_object(
                DocumentType,
                request,
                pk=doc_type_id,
                entity_type=DocumentType.EntityType.CLIENT,
            )
        except ValidationError as exc:
            # Syntaktisch ungueltige UUID: Django wirft ValidationError statt
            # DoesNotExist — fail-closed als 404 behandeln, kein 500.
            raise Http404(_("Dokumentationstyp nicht gefunden.")) from exc

        # Inaktive Typen bleiben 404 — ausser es ist der Ist-Typ der
        # bearbeiteten Person (s. Klassen-Docstring).
        if not doc_type.is_active and (assigned_pk is None or doc_type.pk != assigned_pk):
            raise Http404(_("Dokumentationstyp nicht gefunden."))

        if not user_can_see_document_type(request.user, doc_type):
            raise PermissionDenied

        # Refs #1758: nur der Rueckweg auf den GESPEICHERTEN Typ ist vorbefuellt
        # (s. Klassen-Docstring) — jeder andere Typ bleibt leer.
        initial_data = None
        existing_attachments = {}
        existing_file_slugs = None
        if assigned_client is not None and doc_type.pk == assigned_pk:
            initial_data = decrypt_dynamic_text_data(assigned_client.data_json)
            # M24/AP4 (Refs #1738): Anhang-Kontext NUR auf dem Rueckweg zum
            # gespeicherten Typ. Bei einem echten Typwechsel verwirft die
            # E11-Policy das ``data_json`` ohnehin — die Anhang-Steuerung eines
            # anderen Feldsets duerfte dort gar nicht erscheinen.
            existing_attachments = build_attachment_context(assigned_client)
            existing_file_slugs = file_marker_slugs(assigned_client.data_json)

        data_form, _restricted = _client_data_form(
            request, doc_type, initial_data=initial_data, existing_file_slugs=existing_file_slugs
        )
        return render(
            request,
            "core/partials/dynamic_fields.html",
            {"data_form": data_form, "existing_attachments": existing_attachments},
        )


class ClientAutocompleteView(AssistantOrAboveRequiredMixin, ClientsRequiredMixin, View):
    """JSON endpoint for client autocomplete."""

    # Refs #737: block=True wirft Ratelimited bei Limit-Verstoss (sonst 200
    # trotz Ueberschreitung — der Limit waere effektiv unwirksam); der
    # handler403 (core/views/errors.py) liefert dafuer 429 (Refs #1354).
    @method_decorator(ratelimit(key="user", rate="30/m", method="GET", block=True))
    def get(self, request):
        from core.services.events import CONTACT_STAGE_ORDER, stage_index

        q = request.GET.get("q", "").strip()
        if "\x00" in q:
            # Refs #3343: PostgreSQL text holds no NUL and refuses it as a parameter.
            return JsonResponse([], safe=False)

        # Refs #819: FacilityScopedManager statt Inline-Facility-Filter.
        #
        # Refs #1803: ``is_deleted=False`` — identisch zu ``ClientListView`` und
        # zur Suche. ``soft_delete()`` setzt ``is_active`` nicht mit; ohne den
        # Filter war eine Person aus dem Papierkorb in den Personenfeldern von
        # Ereignis-, Fall- und Aufgabenformular weiter auffindbar UND
        # auswaehlbar — Pseudonym-Leak plus neue Dokumentation an einer
        # geloeschten Person.
        qs = Client.objects.for_facility(request.current_facility).filter(is_active=True, is_deleted=False)
        if q:
            qs = qs.filter(pseudonym__ilike=q)

        # Issue #507: filter by min_contact_stage from the selected DocumentType.
        # Frontend passes data-min-stage from the DocumentType <option>; we drop
        # all clients whose contact_stage is below the requirement.
        min_stage = request.GET.get("min_stage", "").strip()
        if min_stage:
            required = stage_index(min_stage)
            if required >= 0:
                allowed = [s for s in CONTACT_STAGE_ORDER if stage_index(s) >= required]
                qs = qs.filter(contact_stage__in=allowed)

        clients = qs.annotate(
            last_contact=Max(
                "events__occurred_at",
                filter=Q(
                    events__in=Event.objects.for_facility(request.current_facility)
                    .visible_to(request.user)
                    .filter(is_deleted=False)
                ),
            ),
        ).order_by(F("last_contact").desc(nulls_last=True), Collate("pseudonym", PERSON_LIST_COLLATION))[:30]

        data = [
            {
                "id": str(c.pk),
                "pseudonym": c.pseudonym,
                "stage": c.get_contact_stage_display(),
            }
            for c in clients
        ]
        return JsonResponse(data, safe=False)


@method_decorator(require_http_methods(["GET", "HEAD", "OPTIONS"]), name="dispatch")
class ClientDataExportJSONView(LeadOrAdminRequiredMixin, RequireSudoModeMixin, View):
    """JSON export of all client data (Art. 20 DSGVO).

    Refs #683: SudoMode erzwingt Re-Auth — gestohlene Session reicht
    nicht fuer Daten-Export.
    """

    @method_decorator(ratelimit(key="user", rate="10/h", method="GET", block=True))
    def get(self, request, pk):
        facility = request.current_facility
        client = get_scoped_object(Client, request, pk=pk)

        data = export_client_data(client, facility, request.user)

        log_audit_event(
            request,
            AuditLog.Action.EXPORT,
            target_obj=client,
            target_type="Client-JSON",
            # Refs #1751 (Punkt 5): kein Pseudonym ins detail — reine
            # target_id-Dublette im append-only Log (Muster aus Refs #1093).
            detail={"format": "JSON"},
        )

        return safe_download_response(
            f"datenauskunft_{timezone.localdate().isoformat()}.json",
            "application/json; charset=utf-8",
            json.dumps(data, ensure_ascii=False, indent=2, default=str),
        )


@method_decorator(require_http_methods(["GET", "HEAD", "OPTIONS"]), name="dispatch")
class ClientDataExportPDFView(LeadOrAdminRequiredMixin, RequireSudoModeMixin, View):
    """PDF export of all client data (Art. 15 DSGVO).

    Refs #683: SudoMode erzwingt Re-Auth.
    """

    @method_decorator(ratelimit(key="user", rate="10/h", method="GET", block=True))
    def get(self, request, pk):
        facility = request.current_facility
        client = get_scoped_object(Client, request, pk=pk)

        pdf_bytes = export_client_data_pdf(client, facility, request.user)

        log_audit_event(
            request,
            AuditLog.Action.EXPORT,
            target_obj=client,
            target_type="Client-PDF",
            # Refs #1751 (Punkt 5): kein Pseudonym ins detail — reine
            # target_id-Dublette im append-only Log (Muster aus Refs #1093).
            detail={"format": "PDF"},
        )

        return safe_download_response(
            f"datenauskunft_{timezone.localdate().isoformat()}.pdf",
            "application/pdf",
            pdf_bytes,
        )
