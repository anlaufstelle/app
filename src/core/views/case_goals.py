"""Views für Wirkungsziele und Meilensteine (Refs #605).

Aus :file:`views/cases.py` abgetrennt — alle HTMX-Endpoints, die den
`goals_section`-Partial neu rendern.
"""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View

from core.constants import RATELIMIT_FREQUENT
from core.forms.cases import TIME_BUDGET_PARTS, TimeBudgetForm
from core.models.outcome import Milestone, OutcomeGoal
from core.retention.legal_holds import case_has_active_hold
from core.services.case import (
    achieve_goal,
    cases_with_live_client,
    create_goal,
    create_milestone,
    delete_milestone,
    toggle_milestone,
    unachieve_goal,
    update_goal,
)
from core.services.case.cases import EventNotOnExpectedCaseError
from core.services.case.goals import goal_contact_context, set_event_goal, update_milestone
from core.services.compliance import get_visible_event_or_404
from core.services.scoping import get_scoped_object
from core.utils.ratelimit import ratelimit
from core.views.mixins import GoalsRequiredMixin, StaffRequiredMixin, htmx_absage


def case_is_read_only(case, *, active_legal_hold):
    """One template switch for "show the case file read-only": legal hold or closed case (Refs #3202).

    The services refuse the writes either way; the case file only hides what they refuse.
    """
    return active_legal_hold or case.status != case.Status.OPEN


# Refs #3203: the goals region after an HTMX action, with the region head's count
# and "reached" summary as an out-of-band swap.
GOALS_SWAP_TEMPLATE = "core/cases/partials/_goals_swap.html"


def goals_context(case, user, *, active_legal_hold=None):
    if active_legal_hold is None:
        active_legal_hold = case_has_active_hold(case)
    show_budget = "time_budget" in user.facility_features
    context = goal_contact_context(case, user, show_time_budget=show_budget)
    if active_legal_hold:
        context["can_change_goal_contacts"] = False
    read_only = case_is_read_only(case, active_legal_hold=active_legal_hold)
    if show_budget and not read_only:
        context["new_time_budget_form"] = TimeBudgetForm()
        for goal in context["goals"]:
            goal.time_budget_form = TimeBudgetForm(minutes=goal.time_budget_minutes)
            for milestone in goal.milestones.all():
                milestone.time_budget_form = TimeBudgetForm(minutes=milestone.time_budget_minutes)
    return {
        "case": case,
        "active_legal_hold": active_legal_hold,
        "case_read_only": read_only,
        "goals_reached": sum(1 for goal in context["goals"] if goal.is_achieved),
        **context,
    }


def _budget_fields(request):
    if "time_budget" not in request.user.facility_features or not any(key in request.POST for key in TIME_BUDGET_PARTS):
        return {}
    form = TimeBudgetForm(request.POST)
    if not form.is_valid():
        raise ValidationError([message for errors in form.errors.values() for message in errors])
    return {"time_budget_minutes": form.budget_minutes()}


def _abgelehnt(exc):
    """Die fachliche Absage einer HTMX-Aktion — 409 mit kurzem Klartext.

    Refs #2295: Der Zustandsvertrag (getilgte oder geloeschte Fallakte) und
    das aeltere Art.-18-Gate werfen eine deutsche ``ValidationError``. Fing
    sie niemand, wurde daraus ein HTTP 500.

    Refs #2358: Die Antwort baut :func:`core.views.mixins.htmx_absage` — mit
    ``HX-Reswap: none``, denn die globale 4xx-Swap-Regel wuerde den Klartext
    sonst an die Stelle des ganzen Kastens „Wirkungsziele“ setzen. So bleibt
    der Kasten stehen, und der globale Fehler-Toast zeigt die Meldung.
    """
    return htmx_absage(exc.messages[0] if exc.messages else str(exc))


class GoalCreateView(StaffRequiredMixin, GoalsRequiredMixin, View):
    """HTMX: create a new OutcomeGoal for a case."""

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_FREQUENT, method="POST", block=True))
    def post(self, request, case_pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        title = request.POST.get("title", "").strip()
        try:
            create_goal(case=case, user=request.user, title=title, **_budget_fields(request))
        except ValidationError as exc:
            # Refs #2329: restricted, deleted or purged case.
            return _abgelehnt(exc)
        return render(request, GOALS_SWAP_TEMPLATE, goals_context(case, request.user))


class GoalContactLinkView(StaffRequiredMixin, GoalsRequiredMixin, View):
    """Assign or remove a contact link and return to the case."""

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_FREQUENT, method="POST", block=True))
    def post(self, request, case_pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        event_id = request.POST.get("event_id")
        if not event_id:
            messages.error(request, _("Kein Ereignis ausgewählt."))
            return redirect("core:case_detail", pk=case.pk)
        goal_id = request.POST.get("goal_id")
        milestone_id = request.POST.get("milestone_id")
        try:
            contact = get_visible_event_or_404(request.user, request.current_facility, event_id)
            goal = get_object_or_404(OutcomeGoal, pk=goal_id, case=case) if goal_id else None
            milestone = get_object_or_404(Milestone, pk=milestone_id, goal=goal) if milestone_id else None
        except ValidationError:
            raise Http404 from None
        if contact.case_id != case.pk:
            raise Http404
        try:
            set_event_goal(case, contact, request.user, goal=goal, milestone=milestone)
        except EventNotOnExpectedCaseError:
            raise Http404 from None
        except ValidationError as exc:
            messages.error(request, exc.messages[0] if exc.messages else str(exc))
        else:
            messages.success(
                request,
                _("Kontakt wurde zugeordnet.") if goal is not None else _("Kontakt wurde vom Wirkungsziel gelöst."),
            )
        section = "goals-section" if goal is not None else "case-event-list"
        return redirect(f"{reverse('core:case_detail', kwargs={'pk': case.pk})}#{section}")


class GoalUpdateView(StaffRequiredMixin, GoalsRequiredMixin, View):
    """HTMX: update an OutcomeGoal title/description."""

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_FREQUENT, method="POST", block=True))
    def post(self, request, case_pk, pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        goal = get_object_or_404(OutcomeGoal, pk=pk, case=case)
        title = request.POST.get("title")
        description = request.POST.get("description")
        try:
            update_goal(goal, request.user, title=title, description=description, **_budget_fields(request))
        except ValidationError as exc:
            # Refs #2329: same rejection path as GoalCreateView.
            return _abgelehnt(exc)
        return render(request, GOALS_SWAP_TEMPLATE, goals_context(case, request.user))


class GoalToggleView(StaffRequiredMixin, GoalsRequiredMixin, View):
    """HTMX: apply the explicitly requested goal achievement state."""

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_FREQUENT, method="POST", block=True))
    def post(self, request, case_pk, pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        goal = get_object_or_404(OutcomeGoal, pk=pk, case=case)
        action = request.POST.get("action")
        if action not in {"achieve", "unachieve"}:
            return HttpResponseBadRequest(_("Ungültige Zielaktion."))
        try:
            if action == "achieve":
                achieve_goal(goal, request.user)
            else:
                unachieve_goal(goal, request.user)
        except ValidationError as exc:
            return _abgelehnt(exc)
        return render(request, GOALS_SWAP_TEMPLATE, goals_context(case, request.user))


class MilestoneCreateView(StaffRequiredMixin, GoalsRequiredMixin, View):
    """HTMX: create a new Milestone for a goal."""

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_FREQUENT, method="POST", block=True))
    def post(self, request, case_pk, goal_pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        goal = get_object_or_404(OutcomeGoal, pk=goal_pk, case=case)
        title = request.POST.get("title", "").strip()
        if title:
            try:
                create_milestone(goal=goal, user=request.user, title=title, **_budget_fields(request))
            except ValidationError as exc:
                # Refs #2358: Absage des Zustandsvertrags wie bei
                # ``MilestoneToggleView`` — 409 statt HTTP 500.
                return _abgelehnt(exc)
        return render(request, GOALS_SWAP_TEMPLATE, goals_context(case, request.user))


class MilestoneUpdateView(StaffRequiredMixin, GoalsRequiredMixin, View):
    @method_decorator(ratelimit(key="user", rate=RATELIMIT_FREQUENT, method="POST", block=True))
    def post(self, request, case_pk, pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        milestone = get_object_or_404(Milestone, pk=pk, goal__case=case)
        try:
            update_milestone(
                milestone,
                request.user,
                title=request.POST.get("title", ""),
                basis_token=request.POST.get("expected_form_state"),
                **_budget_fields(request),
            )
        except ValidationError as exc:
            return _abgelehnt(exc)
        return render(request, GOALS_SWAP_TEMPLATE, goals_context(case, request.user))


class MilestoneToggleView(StaffRequiredMixin, GoalsRequiredMixin, View):
    """HTMX: toggle milestone completion."""

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_FREQUENT, method="POST", block=True))
    def post(self, request, case_pk, pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        milestone = get_object_or_404(Milestone, pk=pk, goal__case=case)
        try:
            toggle_milestone(milestone, request.user)
        except ValidationError as exc:
            return _abgelehnt(exc)
        return render(request, GOALS_SWAP_TEMPLATE, goals_context(case, request.user))


class MilestoneDeleteView(StaffRequiredMixin, GoalsRequiredMixin, View):
    """HTMX: delete a milestone."""

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_FREQUENT, method="POST", block=True))
    def post(self, request, case_pk, pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        milestone = get_object_or_404(Milestone, pk=pk, goal__case=case)
        try:
            delete_milestone(milestone, request.user)
        except ValidationError as exc:
            # Refs #2358, Spiegel von ``MilestoneCreateView``.
            return _abgelehnt(exc)
        return render(request, GOALS_SWAP_TEMPLATE, goals_context(case, request.user))
