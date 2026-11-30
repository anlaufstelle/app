"""Views für Wirkungsziele und Meilensteine (Refs #605).

Aus :file:`views/cases.py` abgetrennt — alle HTMX-Endpoints, die den
`goals_section`-Partial neu rendern.
"""

from django.core.exceptions import ValidationError
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, render
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View

from core.constants import RATELIMIT_FREQUENT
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
from core.services.scoping import get_scoped_object
from core.utils.ratelimit import ratelimit
from core.views.mixins import GoalsRequiredMixin, StaffRequiredMixin, htmx_absage


def _goals_context(case):
    """Return goals with prefetched milestones for a case."""
    goals = case.goals.prefetch_related("milestones").all()
    return {"case": case, "goals": goals, "active_legal_hold": case_has_active_hold(case)}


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
            create_goal(case=case, user=request.user, title=title)
        except ValidationError as exc:
            # Refs #2329: restricted, deleted or purged case.
            return _abgelehnt(exc)
        return render(request, "core/cases/partials/goals_section.html", _goals_context(case))


class GoalUpdateView(StaffRequiredMixin, GoalsRequiredMixin, View):
    """HTMX: update an OutcomeGoal title/description."""

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_FREQUENT, method="POST", block=True))
    def post(self, request, case_pk, pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        goal = get_object_or_404(OutcomeGoal, pk=pk, case=case)
        title = request.POST.get("title")
        description = request.POST.get("description")
        try:
            update_goal(goal, request.user, title=title, description=description)
        except ValidationError as exc:
            # Refs #2329: same rejection path as GoalCreateView.
            return _abgelehnt(exc)
        return render(request, "core/cases/partials/goals_section.html", _goals_context(case))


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
        return render(request, "core/cases/partials/goals_section.html", _goals_context(case))


class MilestoneCreateView(StaffRequiredMixin, GoalsRequiredMixin, View):
    """HTMX: create a new Milestone for a goal."""

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_FREQUENT, method="POST", block=True))
    def post(self, request, case_pk, goal_pk):
        case = get_scoped_object(cases_with_live_client(), request, pk=case_pk)
        goal = get_object_or_404(OutcomeGoal, pk=goal_pk, case=case)
        title = request.POST.get("title", "").strip()
        if title:
            try:
                create_milestone(goal=goal, user=request.user, title=title)
            except ValidationError as exc:
                # Refs #2358: Absage des Zustandsvertrags wie bei
                # ``MilestoneToggleView`` — 409 statt HTTP 500.
                return _abgelehnt(exc)
        return render(request, "core/cases/partials/goals_section.html", _goals_context(case))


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
        return render(request, "core/cases/partials/goals_section.html", _goals_context(case))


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
        return render(request, "core/cases/partials/goals_section.html", _goals_context(case))
