"""Config-CRUD-Views für DocumentType (M0 P5a, Refs #1056).

Dünne ``View``-CBVs: Suche/Filter/HTMX-Partial in der Liste, alle Mutationen
über :mod:`core.services.config` (Audit im Service). Zugriff nur für die
Anwendungsbetreuung; jeder Objekt-Lookup ist über
``get_object_or_404(..., facility=request.current_facility)`` mandantengescoped
(IDOR → 404 vor jeder Payload-Validierung).
"""

import logging
import uuid
from copy import copy

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count, IntegerField, OuterRef, ProtectedError, Subquery, Value
from django.db.models.functions import Coalesce
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.decorators.vary import vary_on_headers

from core.constants import RATELIMIT_MUTATION
from core.forms.config import DocumentTypeFieldAddForm, DocumentTypeForm
from core.forms.dynamic import DynamicDataForm
from core.forms.knowledge import KnowledgeArticleForm
from core.models import (
    Case,
    Client,
    DocumentType,
    DocumentTypeField,
    Episode,
    Event,
    FieldCondition,
    FieldGroup,
    KnowledgeArticle,
    QuickTemplate,
    User,
    WorkItem,
)
from core.modules import DOCUMENT_TYPE_MODULES
from core.reporting.registry import describe_type_bindings, diagnose_type_bindings
from core.services import config as config_service
from core.services.compliance import user_can_see_document_type
from core.services.config import ConfigDeleteBlocked
from core.services.config.block_order import configurable_assignments
from core.services.dynamic_data import remove_restricted_fields
from core.services.dynamic_protection import ConfigurationRewriteTimeoutError, interactive_configuration_rewrite
from core.services.events import evaluate_tally_eligibility
from core.services.knowledge_schema import FIELD_TYPES
from core.services.security import RequireSudoModeMixin
from core.utils.ratelimit import ratelimit
from core.views.config._context import board_context, condition_board_context, field_usage_context
from core.views.config._sudo import SudoFieldBoardView
from core.views.mixins import (
    FacilityAdminRequiredMixin,
    HTMXPartialMixin,
    htmx_absage,
)
from core.views.standard_table import StandardTableMixin

logger = logging.getLogger(__name__)

FORM_TEMPLATE = "core/config/document_types/form.html"
BOARD_TEMPLATE = "core/config/document_types/partials/field_board.html"
PREVIEW_TEMPLATE = "core/config/document_types/partials/role_preview.html"
PREVIEW_ROLES = (User.Role.ASSISTANT, User.Role.STAFF, User.Role.LEAD, User.Role.FACILITY_ADMIN)


def board_response(request, doc_type, *, add_form=None, group_form=None, retarget=False, message=None, error=None):
    """HX-Request → frisch gerendertes ``field_board.html``, sonst Redirect zum Detail.

    ``retarget=True`` setzt ``HX-Retarget``/``HX-Reswap`` auf ``#field-board`` —
    genutzt vom Inline-Editier-Formular einer Gruppe, das per ``hx-target="this"``
    postet: bei Erfolg soll trotzdem das ganze Board (nicht nur das Formular)
    ersetzt werden.

    ``message``/``error`` werden **nur** im Nicht-HX-Zweig (vor dem Redirect) als
    Flash-Meldung gesetzt. Bei ``HX-Request`` rendert der Helper nur
    ``field_board.html`` (ohne Messages-Region) — eine hier gesetzte Meldung
    stünde im Store und poppte verspätet beim nächsten Vollseiten-Load auf.
    Konvention: ``workitem_actions.py`` (Messages nur im Redirect-Zweig).
    """
    if request.headers.get("HX-Request") == "true":
        context = board_context(doc_type, add_form=add_form, group_form=group_form)
        response = render(request, BOARD_TEMPLATE, context)
        if retarget:
            response["HX-Retarget"] = "#field-board"
            response["HX-Reswap"] = "outerHTML"
        # P11 (Refs #1056): Jede Board-Mutation stößt die Live-Formularvorschau an.
        # Der Header feuert clientseitig ``refresh-preview`` am auslösenden Element;
        # das Event bubbelt zum Body, wo die Vorschau (``hx-trigger="load,
        # refresh-preview from:body"``) es aufnimmt und sich CSP-konform ohne
        # Inline-JS neu lädt. #1718: zusätzlich ``refresh-conditions`` (Komma-Liste,
        # HTMX-Standard) — das Bedingungs-Board lauscht darauf am Body und lädt sich
        # nach Feld-Mutationen (neues Zielfeld, Feld-Anzahl-Schwelle) ohne Reload
        # neu. Rein additiv — Body/Status/übrige Header unverändert.
        response["HX-Trigger"] = "refresh-preview, refresh-conditions"
        return response
    if message is not None:
        messages.success(request, message)
    if error is not None:
        messages.error(request, error)
    return redirect("core:config_doctype_detail", pk=doc_type.pk)


def _field_add_error_response(request, doc_type, message):
    """Refuse the raw-payload checks of ``ConfigDocTypeFieldAddView`` in place.

    These run before ``DocumentTypeFieldAddForm`` exists (payload sanity, not
    a form field), so they cannot ride ``board_response``'s ``add_form`` path
    the way the sibling ``ValidationError`` branch does; ``board_response``
    only surfaces ``error`` on its redirect branch, never inside the
    re-rendered HX partial (see its docstring).
    """
    if request.headers.get("HX-Request") == "true":
        return htmx_absage(message, status=400)
    messages.error(request, message)
    return redirect("core:config_doctype_detail", pk=doc_type.pk)


def report_bindings_context(doc_type, facility):
    """Describe local report contributions and incomplete event-type requirements."""
    if doc_type.entity_type != DocumentType.EntityType.EVENT:
        return {}
    return {
        "report_bindings": describe_type_bindings(doc_type, facility),
        "report_binding_warnings": diagnose_type_bindings(doc_type, facility),
    }


def _count_sub(qs, group_field="document_type"):
    """Korrelierte Aggregat-Subquery: Anzahl der Zeilen von ``qs`` je Gruppe.

    §F.2 (Refs #1813), Muster
    ``core.services.compliance.sensitivity._chain_version_counts``. Ein
    Statement statt eines Joins pro Annotation —
    drei gleichzeitige ``Count(..., distinct=True)``-Joins (Feldgruppen ×
    Felder × Bedingungen) würden ein Kreuzprodukt aufspannen, das den
    bestehenden ``event_count`` mitverzerrt und auf großen Katalogen teuer
    wird.

    ``.order_by()`` löscht das ``Meta.ordering`` der übergebenen Queryset —
    sonst landet das Sortierfeld (z. B. ``FieldGroup.sort_order``) im
    GROUP BY und die Subquery liefert je Sortierwert eine eigene Zeile statt
    einer einzigen Summe je Gruppe.
    """
    return Coalesce(
        Subquery(
            qs.order_by().values(group_field).annotate(n=Count("pk")).values("n"),
            output_field=IntegerField(),
        ),
        Value(0),
    )


class ConfigDocumentTypeListView(FacilityAdminRequiredMixin, StandardTableMixin, HTMXPartialMixin, View):
    """Liste der Dokumentationstypen mit Suche (Name) + Filter (aktiv)."""

    template_name = "core/config/document_types/list.html"
    partial_template_name = "core/config/document_types/partials/table.html"

    table_kind = "doctype"
    search_fields = ["name", "slug"]

    def get(self, request):
        qs = DocumentType.objects.for_facility(request.current_facility)

        active = request.GET.get("is_active", "")
        if active == "true":
            qs = qs.filter(is_active=True)
        elif active == "false":
            qs = qs.filter(is_active=False)

        qs = qs.annotate(
            event_count=_count_sub(
                Event.objects.for_facility(request.current_facility).filter(document_type=OuterRef("pk"))
            ),
            block_count=_count_sub(FieldGroup.objects.filter(document_type=OuterRef("pk"))),
            field_count=_count_sub(DocumentTypeField.objects.filter(document_type=OuterRef("pk"))),
            condition_count=_count_sub(
                FieldCondition.objects.filter(target_field__document_type=OuterRef("pk")),
                group_field="target_field__document_type",
            ),
        ).order_by("sort_order", "name")
        entity_type = request.GET.get("entity_type", "")
        if entity_type in DocumentType.EntityType.values:
            qs = qs.filter(entity_type=entity_type)
        else:
            entity_type = ""
        doc_types = self.paginate(self.table_queryset(qs), request)

        context = {
            **self.table_context(
                doc_types, {"is_active": active if active in ("true", "false") else "", "entity_type": entity_type}
            ),
            "doc_types": doc_types,
            "selected_active": active,
        }
        return self.render_htmx_or_full(context)


class ConfigDocumentTypeCreateView(FacilityAdminRequiredMixin, RequireSudoModeMixin, View):
    """Neuen Dokumentationstyp anlegen (system_type nur hier editierbar)."""

    def get(self, request):
        form = DocumentTypeForm(facility=request.current_facility)
        return render(request, FORM_TEMPLATE, {"form": form, "is_edit": False})

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request):
        form = DocumentTypeForm(request.POST, facility=request.current_facility)
        if form.is_valid():
            try:
                obj = config_service.save_document_type(request, form, creating=True)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(request, _("Dokumentationstyp „%(name)s“ wurde angelegt.") % {"name": obj.name})
                return redirect("core:config_doctype_detail", pk=obj.pk)
        return render(request, FORM_TEMPLATE, {"form": form, "is_edit": False})


class ConfigDocumentTypeDetailView(FacilityAdminRequiredMixin, View):
    """Stammdaten + interaktives Feld-Board (Feld-Zuordnung + FieldGroup-Verwaltung)."""

    @method_decorator(vary_on_headers("HX-Request"))
    def get(self, request, pk):
        doc_type = get_object_or_404(DocumentType, pk=pk, facility=request.current_facility)
        role = request.GET.get("preview_role", User.Role.FACILITY_ADMIN)
        if role not in PREVIEW_ROLES:
            return HttpResponseBadRequest(_("Ungültige Vorschau-Rolle."))
        preview = self._role_preview_context(doc_type, User.Role(role))
        if "preview_role" in request.GET and request.headers.get("HX-Request") == "true":
            return render(request, PREVIEW_TEMPLATE, preview)

        # #1728: Nutzungszähler folgt der entity_type-Weiche (Muster
        # ConfigDocumentTypeDeleteView) statt fest auf Event zu zählen — sonst
        # zeigt ein Client-/Case-Typ hier immer „Ereignisse: 0".
        if doc_type.entity_type == DocumentType.EntityType.CLIENT:
            usage_count = Client.objects.filter(document_type=doc_type).count()
        elif doc_type.entity_type == DocumentType.EntityType.CASE:
            usage_count = Case.objects.filter(document_type=doc_type).count()
        elif doc_type.entity_type == DocumentType.EntityType.EPISODE:
            usage_count = Episode.objects.filter(
                document_type=doc_type, case__facility=request.current_facility
            ).count()
        elif doc_type.entity_type == DocumentType.EntityType.WORKITEM:
            usage_count = WorkItem.objects.for_facility(request.current_facility).filter(document_type=doc_type).count()
        elif doc_type.entity_type == DocumentType.EntityType.KNOWLEDGE:
            usage_count = (
                KnowledgeArticle.objects.for_facility(request.current_facility).filter(document_type=doc_type).count()
            )
        else:
            usage_count = Event.objects.filter(document_type=doc_type).count()
        context = {
            **board_context(doc_type),
            **condition_board_context(doc_type),
            **preview,
            "preview_roles": PREVIEW_ROLES,
            "usage_count": usage_count,
            "entity_module_disabled": (module := DOCUMENT_TYPE_MODULES.get(doc_type.entity_type)) is not None
            and module not in request.user.facility_features,
            "tally_eligibility": evaluate_tally_eligibility(doc_type),
            **report_bindings_context(doc_type, request.current_facility),
        }
        if doc_type.entity_type == DocumentType.EntityType.KNOWLEDGE:
            context["knowledge_core_fields"] = (
                doc_type.fields.filter(field_template__slug__in=FIELD_TYPES)
                .select_related("field_template")
                .order_by("sort_order", "pk")
            )
        return render(request, "core/config/document_types/detail.html", context)

    def _role_preview_context(self, doc_type, role):
        # The role is for a blank form only; the request retains the real administrator.
        simulated_user = User(role=role)
        context = {"doc_type": doc_type, "preview_role": role}
        if not doc_type.is_active or not user_can_see_document_type(simulated_user, doc_type):
            return context
        if doc_type.entity_type == DocumentType.EntityType.KNOWLEDGE:
            if not simulated_user.is_lead_or_admin:
                return context
            form = KnowledgeArticleForm(document_type=doc_type, facility=doc_type.facility, apply_defaults=False)
            return {**context, "data_form": form}
        # The other editor types require at least staff; events also allow assistants.
        if doc_type.entity_type != DocumentType.EntityType.EVENT and not simulated_user.is_staff_or_above:
            return context
        data_form = DynamicDataForm(document_type=doc_type, facility=doc_type.facility, apply_defaults=False)
        all_fields = data_form.fields.copy()
        restricted = remove_restricted_fields(simulated_user, doc_type, data_form)
        return {**context, "data_form": data_form, "hidden_fields": [all_fields[name] for name in restricted]}


class ConfigDocumentTypeUpdateView(FacilityAdminRequiredMixin, RequireSudoModeMixin, View):
    """Dokumentationstyp bearbeiten (system_type serverseitig unveränderbar)."""

    def get(self, request, pk):
        doc_type = get_object_or_404(DocumentType, pk=pk, facility=request.current_facility)
        form = DocumentTypeForm(instance=doc_type, facility=request.current_facility)
        context = {
            "form": form,
            "doc_type": doc_type,
            "is_edit": True,
            **report_bindings_context(doc_type, request.current_facility),
        }
        return render(request, FORM_TEMPLATE, context)

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, pk):
        doc_type = get_object_or_404(DocumentType, pk=pk, facility=request.current_facility)
        form = DocumentTypeForm(request.POST, instance=copy(doc_type), facility=request.current_facility)
        if form.is_valid():
            try:
                with interactive_configuration_rewrite():
                    config_service.save_document_type(request, form, creating=False)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(
                    request, _("Dokumentationstyp „%(name)s“ wurde aktualisiert.") % {"name": form.instance.name}
                )
                return redirect("core:config_doctype_detail", pk=doc_type.pk)
        context = {
            "form": form,
            "doc_type": doc_type,
            "is_edit": True,
            **report_bindings_context(doc_type, request.current_facility),
        }
        return render(request, FORM_TEMPLATE, context)


class ConfigDocumentTypeDeleteView(FacilityAdminRequiredMixin, RequireSudoModeMixin, View):
    """Löschen mit Referenz-Zähler-Vorschau; Blockade → Meldung + Redirect."""

    def get(self, request, pk):
        doc_type = get_object_or_404(DocumentType, pk=pk, facility=request.current_facility)
        if doc_type.entity_type == DocumentType.EntityType.KNOWLEDGE:
            return redirect("core:config_doctype_detail", pk=doc_type.pk)
        event_count = Event.objects.filter(document_type=doc_type).count()
        # P9 (V-2, Refs #1058): Client.document_type/Case.document_type
        # sind seit M2 ebenfalls PROTECT (wie Event.document_type) — die
        # Vorab-Warnung muss dieselben Blocker zeigen wie der eigentliche
        # Löschversuch (config_service.delete_document_type), sonst sieht der
        # Dialog einen aktivierten „Endgültig löschen“-Button, obwohl der POST
        # danach mit ConfigDeleteBlocked scheitert (kein 500, aber irreführende UX).
        client_count = Client.objects.filter(document_type=doc_type).count()
        case_count = Case.objects.filter(document_type=doc_type).count()
        episode_count = Episode.objects.filter(document_type=doc_type, case__facility=request.current_facility).count()
        workitem_count = WorkItem.objects.for_facility(request.current_facility).filter(document_type=doc_type).count()
        # Refs #1737 (A): Wieviel der Blockade steckt im Papierkorb? Ohne diese
        # Zahl verlangt der Dialog einen Schritt, den man im Fach-UI gar nicht
        # gehen kann — der Datensatz ist dort nicht mehr erreichbar.
        client_trashed_count = Client.objects.filter(document_type=doc_type, is_deleted=True).count()
        # Refs #1818: seit dem Fall-Loeschpfad blockiert auch ein Fall im
        # Papierkorb — mit demselben Sackgassen-Effekt (die Fallliste zeigt ihn
        # nicht mehr, das Detail antwortet 404).
        case_trashed_count = Case.objects.filter(document_type=doc_type, is_deleted=True).count()
        # Refs #2068 (b): QuickTemplate.document_type ist jetzt PROTECT (vorher
        # CASCADE — die Schnellvorlagen fielen samt prefilled_data still mit).
        # Der Zähler ist damit ein echter Blocker wie die drei darüber und
        # deaktiviert im Dialog den „Endgültig löschen"-Knopf.
        quick_template_count = QuickTemplate.objects.filter(document_type=doc_type).count()
        return render(
            request,
            "core/config/document_types/confirm_delete.html",
            {
                "doc_type": doc_type,
                "event_count": event_count,
                "client_count": client_count,
                "case_count": case_count,
                "episode_count": episode_count,
                "workitem_count": workitem_count,
                "client_trashed_count": client_trashed_count,
                "case_trashed_count": case_trashed_count,
                "quick_template_count": quick_template_count,
            },
        )

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, pk):
        doc_type = get_object_or_404(DocumentType, pk=pk, facility=request.current_facility)
        name = doc_type.name
        try:
            config_service.delete_document_type(request, doc_type)
        except ConfigDeleteBlocked as exc:
            for reason in exc.reasons:
                messages.error(request, reason)
            return redirect("core:config_doctype_detail", pk=doc_type.pk)
        messages.success(request, _("Dokumentationstyp „%(name)s“ wurde gelöscht.") % {"name": name})
        return redirect("core:config_doctype_list")


# ---------------------------------------------------------------------------
# DocumentTypeField — Zuordnung/Entfernung (P6, HTMX-Board)
# ---------------------------------------------------------------------------


class ConfigDocTypeFieldAddView(SudoFieldBoardView):
    """Ordnet eine Feldvorlage dem Dokumentationstyp zu (Board-Mutation)."""

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, pk):
        doc_type = get_object_or_404(DocumentType, pk=pk, facility=request.current_facility)

        # Eine Feldgruppe aus einem ANDEREN Dokumentationstyp (derselben
        # Einrichtung) ist ein bewusster 400 — konsistent zur Service-Semantik
        # (add_field_to_doctype/move_field: ValueError → HTTP 400). Das doc-type-
        # gescopte Formularfeld würde sie zwar als „ungültige Auswahl" ablehnen,
        # der Plan verlangt hier aber den harten 400-Pfad.
        group_pk = request.POST.get("field_group")
        if group_pk:
            # Roh in den UUID-pk-Filter gefüttert würde ein Nicht-UUID-String
            # Djangos UUIDField beim Query-Ausführen eine ``ValidationError``
            # werfen (NICHT ValueError) → ungefangen → 500. Vorab kanonisieren
            # See the shared parse_uuid_list helper in core.views.utils.
            try:
                group_uuid = uuid.UUID(group_pk)
            except (ValueError, TypeError):
                return _field_add_error_response(request, doc_type, str(_("Ungültige Feldgruppen-ID.")))
            foreign_group = (
                FieldGroup.objects.filter(pk=group_uuid, document_type__facility=request.current_facility)
                .exclude(document_type=doc_type)
                .first()
            )
            if foreign_group is not None:
                return _field_add_error_response(
                    request, doc_type, str(_("Die Feldgruppe gehört nicht zu diesem Dokumentationstyp."))
                )

        form = DocumentTypeFieldAddForm(request.POST, doc_type=doc_type)
        if not form.is_valid():
            return board_response(
                request, doc_type, add_form=form, error=_("Die Feldvorlage konnte nicht zugeordnet werden.")
            )

        field_template = form.cleaned_data["field_template"]
        field_group = form.cleaned_data.get("field_group")
        try:
            with interactive_configuration_rewrite():
                config_service.add_field_to_doctype(request, doc_type, field_template, field_group=field_group)
        except ValueError as exc:
            return _field_add_error_response(request, doc_type, str(exc))
        except ValidationError as exc:
            form.add_error("field_template", exc)
            return board_response(
                request, doc_type, add_form=form, error=_("Die Feldvorlage konnte nicht zugeordnet werden.")
            )

        return board_response(
            request, doc_type, message=_("Feld „%(name)s“ wurde zugeordnet.") % {"name": field_template.name}
        )


class ConfigDocTypeFieldRemoveView(FacilityAdminRequiredMixin, RequireSudoModeMixin, View):
    """Zeigt die Auswirkungen und entfernt anschließend die Feldzuordnung."""

    def get(self, request, pk, dtf_pk):
        doc_type = get_object_or_404(DocumentType, pk=pk, facility=request.current_facility)
        assignment = get_object_or_404(configurable_assignments(doc_type), pk=dtf_pk)
        field_template = assignment.field_template
        removal_impact = config_service.count_field_removal_impact(assignment)
        return render(
            request,
            "core/config/field_templates/confirm_change.html",
            {
                "doc_type": doc_type,
                "field_template": field_template,
                "removal_impact": removal_impact,
                # Article values block the removal (protect_knowledge_assignment).
                "removal_blocked": doc_type.entity_type == DocumentType.EntityType.KNOWLEDGE and removal_impact > 0,
                **field_usage_context(field_template, assignment=assignment),
            },
        )

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, pk, dtf_pk):
        doc_type = get_object_or_404(DocumentType, pk=pk, facility=request.current_facility)
        dtf = get_object_or_404(DocumentTypeField, pk=dtf_pk, document_type=doc_type)
        name = dtf.field_template.name
        try:
            with interactive_configuration_rewrite():
                config_service.remove_field_from_doctype(request, dtf)
        except ConfigurationRewriteTimeoutError as error:
            return board_response(request, doc_type, error=error.messages[0])
        except ProtectedError as error:
            return board_response(request, doc_type, error=error.args[0])
        return board_response(request, doc_type, message=_("Feld „%(name)s“ wurde entfernt.") % {"name": name})
