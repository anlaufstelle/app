"""Views for Episoden — Phasen innerhalb eines Falls (Refs #605).

Aus :file:`views/cases.py` abgetrennt, damit Case-CRUD schlank bleibt.
"""

from copy import copy
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View

from core.constants import RATELIMIT_MUTATION
from core.forms.episodes import EpisodeForm
from core.models import Case, DocumentType
from core.models.episode import Episode
from core.retention.legal_holds import case_has_active_hold
from core.services.case import cases_with_live_client, update_episode
from core.services.case.cases import EventNotOnExpectedCaseError
from core.services.case.episodes import close_episode, create_episode, episode_cards_context, set_event_episode
from core.services.case.state_contract import CASE_CLOSED_MESSAGE
from core.services.compliance import get_visible_event_or_404
from core.services.dashboard.quick_templates import (
    apply_template,
    get_template_for_user,
    template_url,
)
from core.services.entity_details import entity_details_context
from core.services.events.case_assignment import assignable_cases
from core.services.form_state import FormStateConflictError
from core.services.scoping import get_scoped_object
from core.services.submitted_values import ValuesNotStoredError
from core.utils.ratelimit import ratelimit
from core.views._dynamic_errors import add_dynamic_service_errors
from core.views._json_contracts import submitted_values
from core.views._quick_template_choices import quick_template_initial, render_quick_template_form
from core.views._removed_fields import ask_about_removed_fields, withdraw_restricted_details
from core.views.cases import _get_case_event_context
from core.views.mixins import EpisodesRequiredMixin, PaginatedListMixin, StaffRequiredMixin, htmx_absage
from core.views.utils import object_back_link, refuse_held_form, refuse_read_only_form


def _episode_context(case, form, *, is_edit: bool, episode=None) -> dict:
    """Kontext des Episoden-Formulars — inklusive Objekt-Ruecklink (Refs #1802).

    Die Episode liegt unter einem Fall (``cases/<pk>/episodes/…``); ihre Heimat
    ist deshalb der Fall, nicht die Fallliste (Konzept #1802 §3.4). Bisher stand
    dasselbe Ziel als Kontextzeile „Fall: <Link>" unter der H1.
    """
    context = {
        "form": form,
        "case": case,
        "is_edit": is_edit,
        "back_link": object_back_link("core:case_detail", case.title, pk=case.pk),
    }
    if episode is not None:
        context["episode"] = episode
    context.update(entity_details_context(form))
    return context


def _abgesagt(request, case, meldung):
    """Die Absage des Dienstes — als Meldung, nicht als HTTP 500.

    Die View prueft den Fall vorab; entschieden wird aber erst im Dienst, unter
    Sperre und am frischen Stand (Art.-18-Gate, Zustandsvertrag der Fallakte,
    beim Anlegen die Statuspruefung). Was die Vorpruefung nicht kennt oder was
    sich seither geaendert hat, endet dort mit einer Absage.

    HTMX-Aufruf: :func:`~core.views.mixins.htmx_absage` (409, ``HX-Reswap:
    none``) wie die Aktionen an Wirkungszielen und Meilensteinen. Formular-POST:
    Flash-Meldung und Redirect auf die Fallseite wie beim Schliessen eines
    Falls — liegt die Akte inzwischen im Papierkorb oder ist ihre Person
    widerrufen, auf die Fallliste, denn die Fallseite antwortete dann mit 404
    und die Meldung ginge verloren (Muster ``CaseUpdateView``).
    """
    if request.headers.get("HX-Request") == "true":
        return htmx_absage(meldung)
    messages.error(request, meldung)
    if not cases_with_live_client().filter(pk=case.pk).exists():
        return redirect("core:case_list")
    return redirect("core:case_detail", pk=case.pk)


def _meldung(exc):
    return exc.messages[0] if exc.messages else str(exc)


def _closed_case_form(request, exc):
    """Whether a normal form submit meets the closed case (Refs #3202).

    Such a refusal shows the form again with the input and the reason; an
    HTMX submit and every other refusal keep :func:`_abgesagt`.
    """
    codes = {getattr(error, "code", None) for error in getattr(exc, "error_list", [])}
    return "case_closed" in codes and request.headers.get("HX-Request") != "true"


def _render_episode_action(request, case, status, *, changed_contact_id=None):
    events = _get_case_event_context(case, request.current_facility, request.user)
    return render(
        request,
        "core/cases/partials/_episodes_swap.html",
        {
            "case": case,
            **events,
            **episode_cards_context(
                case, request.user, events["events"], include_candidates=events["can_change_case_events"]
            ),
            "episodes_status": status,
            "changed_contact_id": changed_contact_id,
        },
    )


class EpisodeTemplateCaseView(StaffRequiredMixin, EpisodesRequiredMixin, PaginatedListMixin, View):
    """Pick an open case for an episode template from the dashboard."""

    def get(self, request):
        facility = request.current_facility
        template = get_template_for_user(
            request.user, facility, request.GET.get("template"), entity_type=DocumentType.EntityType.EPISODE
        )
        if template is None:
            raise Http404

        # Refs #3123: like the event form, the picker offers no case under hold.
        cases = assignable_cases(facility, request.user, for_choices=True).filter(
            client__processing_restricted_at__isnull=True
        )
        query = request.GET.get("q", "").strip()[:200]
        if query:
            cases = cases.filter(Q(title__icontains=query) | Q(client__pseudonym__icontains=query))
        page = self.paginate(cases.select_related("client").order_by("title", "pk"), request)
        return render(
            request,
            "core/cases/episode_template_case.html",
            {
                "template": template,
                "page": page,
                "case_links": [(case, template_url(template, case=case.pk)) for case in page],
                "query": query,
                "extra_params": urlencode({"template": template.pk, "q": query}),
                # The picker is entered from the start-page block "Schnellvorlagen Episoden".
                "back_link": object_back_link("core:home", _("Startseite")),
            },
        )


class EpisodeContactLinkView(StaffRequiredMixin, EpisodesRequiredMixin, View):
    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, case_pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        event_id = request.POST.get("event_id")
        htmx = request.headers.get("HX-Request") == "true"
        if not event_id:
            message = _("Kein Ereignis ausgewählt.")
            if htmx:
                return htmx_absage(message)
            messages.error(request, message)
            return redirect("core:case_detail", pk=case.pk)

        episode_id = request.POST.get("episode_id")
        try:
            contact = get_visible_event_or_404(request.user, request.current_facility, event_id)
            episode = get_object_or_404(Episode, pk=episode_id, case=case, is_deleted=False) if episode_id else None
        except ValidationError:
            raise Http404 from None
        if contact.case_id != case.pk:
            raise Http404
        try:
            set_event_episode(case, contact, request.user, episode=episode)
        except EventNotOnExpectedCaseError:
            raise Http404 from None
        except ValidationError as exc:
            if htmx:
                return htmx_absage(_meldung(exc))
            messages.error(request, _meldung(exc))
        else:
            message = (
                _("Kontakt wurde zugeordnet.") if episode is not None else _("Kontakt wurde von der Episode gelöst.")
            )
            if htmx:
                return _render_episode_action(request, case, message, changed_contact_id=contact.pk)
            messages.success(request, message)
        return redirect(f"{reverse('core:case_detail', kwargs={'pk': case.pk})}#case-episodes")


class EpisodeCreateView(StaffRequiredMixin, EpisodesRequiredMixin, View):
    """Create a new episode for a case."""

    def _render(self, request, case, form, *, template=None):
        return render_quick_template_form(
            request,
            "core/cases/episode_form.html",
            _episode_context(case, form, is_edit=False),
            DocumentType.EntityType.EPISODE,
            applied=template,
            case=case.pk,
        )

    def get(self, request, case_pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        # The legal hold comes before the closed case (Refs #3202).
        if case_has_active_hold(case):
            return refuse_held_form(request, "core:case_detail", pk=case.pk)
        if case.status != Case.Status.OPEN:
            messages.error(request, _("Episoden können nur für offene Fälle erstellt werden."))
            return redirect("core:case_detail", pk=case.pk)

        facility = request.current_facility
        entity = DocumentType.EntityType.EPISODE
        template = get_template_for_user(request.user, facility, request.GET.get("template"), entity_type=entity)
        if (
            template
            and not assignable_cases(facility, request.user)
            .filter(pk=case.pk, client__processing_restricted_at__isnull=True)
            .exists()
        ):
            raise Http404
        form = EpisodeForm(
            facility=facility,
            user=request.user,
            initial=quick_template_initial(template),
            initial_data=apply_template(template) if template else None,
        )
        return self._render(request, case, form, template=template)

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, case_pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        # The service refuses a closed case on the locked row (Refs #3202).
        form = EpisodeForm(request.POST, facility=request.current_facility, user=request.user)
        submitted = submitted_values(request, form.data_form, controls=form.fields)
        ask_about_removed_fields(request, form.data_form, submitted)
        if form.is_valid():
            try:
                create_episode(
                    case,
                    request.user,
                    title=form.cleaned_data["title"],
                    document_type=form.cleaned_data["document_type"],
                    **form.dynamic_payload(),
                    started_at=form.cleaned_data["started_at"],
                    ended_at=form.cleaned_data["ended_at"],
                    submitted=submitted,
                )
            except ValuesNotStoredError as exc:
                ask_about_removed_fields(request, form.data_form, submitted, refused=exc.names)
                return self._render(request, case, form)
            except ValidationError as exc:
                withdraw_restricted_details(request, form, submitted)
                if hasattr(exc, "error_dict") and set(exc.error_dict) == {"ended_at"}:
                    form.add_error(None, exc)
                    return self._render(request, case, form)
                if hasattr(exc, "error_dict"):
                    add_dynamic_service_errors(form, exc, form.details_restricted)
                    return self._render(request, case, form)
                if _closed_case_form(request, exc):
                    form.add_error(None, exc)
                    return self._render(request, case, form)
                # The service rejected the freshly locked state; do not recheck the case here.
                return _abgesagt(request, case, _meldung(exc))
            messages.success(request, _("Episode wurde erstellt."))
            return redirect("core:case_detail", pk=case.pk)
        return self._render(request, case, form)


@method_decorator(
    ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True),
    name="post",
)
class EpisodeUpdateView(StaffRequiredMixin, EpisodesRequiredMixin, View):
    """Edit an existing episode."""

    def get(self, request, case_pk, pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        episode = get_object_or_404(Episode, pk=pk, case=case)
        if case_has_active_hold(case):
            return refuse_held_form(request, "core:case_detail", pk=case.pk)
        if case.status != Case.Status.OPEN:
            # Refs #3202: the closed case file is read-only; the service refuses the save.
            return refuse_read_only_form(request, CASE_CLOSED_MESSAGE, "core:case_detail", pk=case.pk)
        form = EpisodeForm(instance=episode, facility=request.current_facility, user=request.user)
        context = _episode_context(case, form, is_edit=True, episode=episode)
        return render(request, "core/cases/episode_form.html", context)

    def post(self, request, case_pk, pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        episode = get_object_or_404(Episode, pk=pk, case=case)
        # ModelForm validation mutates its instance; the values are compared with the stored ones.
        stored_episode = copy(episode)
        form = EpisodeForm(request.POST, instance=episode, facility=request.current_facility, user=request.user)
        submitted = submitted_values(request, form.data_form, controls=form.fields)
        form.details_restricted += ask_about_removed_fields(request, form.data_form, submitted, record=stored_episode)
        if form.is_valid():
            # ModelForm mutates its instance; the service compares and writes the locked row.
            try:
                update_episode(
                    episode,
                    request.user,
                    basis_token=form.cleaned_data["basis_token"],
                    **{field: form.cleaned_data[field] for field in EpisodeForm.Meta.fields},
                    **form.dynamic_payload(),
                    confirm_data_loss=form.cleaned_data.get("confirm_data_loss", False),
                    submitted=submitted,
                )
            except ValuesNotStoredError as exc:
                ask_about_removed_fields(request, form.data_form, submitted, record=stored_episode, refused=exc.names)
                context = _episode_context(case, form, is_edit=True, episode=episode)
                return render(request, "core/cases/episode_form.html", context)
            except FormStateConflictError as exc:
                current_form = EpisodeForm(instance=exc.current, facility=request.current_facility, user=request.user)
                data = request.POST.copy()
                data["basis_token"] = current_form.initial["basis_token"]
                form = EpisodeForm(data, instance=episode, facility=request.current_facility, user=request.user)
                submitted = submitted_values(request, form.data_form, controls=form.fields)
                ask_about_removed_fields(request, form.data_form, submitted, record=exc.current)
                form.is_valid()
                form.add_error(None, exc)
                context = _episode_context(case, form, is_edit=True, episode=episode)
                context["current_episode_form"] = current_form
                return render(request, "core/cases/episode_form.html", context)
            except ValidationError as exc:
                withdraw_restricted_details(request, form, submitted, record=stored_episode)
                if hasattr(exc, "error_dict") and set(exc.error_dict) == {"ended_at"}:
                    form.add_error(None, exc)
                    context = _episode_context(case, form, is_edit=True, episode=episode)
                    return render(request, "core/cases/episode_form.html", context)
                if hasattr(exc, "error_dict"):
                    add_dynamic_service_errors(form, exc, form.details_restricted)
                    context = _episode_context(case, form, is_edit=True, episode=episode)
                    return render(request, "core/cases/episode_form.html", context)
                if _closed_case_form(request, exc):
                    form.add_error(None, exc)
                    context = _episode_context(case, form, is_edit=True, episode=episode)
                    return render(request, "core/cases/episode_form.html", context)
                # The service rejected the freshly locked state; do not recheck the case here.
                return _abgesagt(request, case, _meldung(exc))
            messages.success(request, _("Episode wurde aktualisiert."))
            return redirect("core:case_detail", pk=case.pk)
        context = _episode_context(case, form, is_edit=True, episode=episode)
        return render(request, "core/cases/episode_form.html", context)


@method_decorator(
    ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True),
    name="post",
)
class EpisodeCloseView(StaffRequiredMixin, EpisodesRequiredMixin, View):
    """Close an episode (POST only)."""

    def post(self, request, case_pk, pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        episode = get_object_or_404(Episode, pk=pk, case=case)
        try:
            close_episode(episode, request.user)
        except ValidationError as exc:
            return _abgesagt(request, case, _meldung(exc))
        status = _("Episode wurde abgeschlossen.")
        if request.headers.get("HX-Request") == "true":
            return _render_episode_action(request, case, status)
        messages.success(request, status)
        return redirect("core:case_detail", pk=case.pk)
