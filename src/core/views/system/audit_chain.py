"""Audit chain breaks and their acknowledgement for super_admin (Refs #3035).

The page verifies one chain at a time and lists its breaks. Acknowledging a
break needs a fresh password confirmation (sudo mode) and writes an
authenticated audit row into the chain. The external anchor is only read
here; the nightly ``verify_audit_chain`` run writes it.
"""

from uuid import UUID

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views import View
from django.views.decorators.http import require_http_methods
from django.views.generic import TemplateView
from django_ratelimit import UNSAFE

from core.constants import RATELIMIT_MUTATION
from core.models import AuditLog, Facility
from core.services.audit.acknowledgement import JUSTIFICATION_MAX_LENGTH, acknowledge_chain_break
from core.services.audit.chain import (
    REASON_ANCHOR_UNVERIFIED,
    REASON_LINKAGE,
    REASON_MISMATCH,
    unhashed_reason,
    verify_chain,
)
from core.services.audit.hwm import HighWaterMarkStore, HwmIntegrityError
from core.services.security import RequireSudoModeMixin
from core.signals.audit import _set_session_vars, get_client_ip
from core.utils.ratelimit import ratelimit
from core.views.system.mixins import SystemAuditMixin

SYSTEM_CHAIN = "system"


def _resolve_chain(key):
    """``Facility`` or ``None`` (system chain) for a chain key; 404 otherwise."""
    if key == SYSTEM_CHAIN:
        return None
    try:
        pk = UUID(str(key))
    except ValueError as exc:
        raise Http404 from exc
    facility = Facility.objects.filter(pk=pk).first()
    if facility is None:
        raise Http404
    return facility


def _page_url(key):
    return f"{reverse('core:system_audit_chain')}?chain={key}" if key else reverse("core:system_audit_chain")


def _read_anchor():
    """Load the external anchor read-only; ``(store, error)``."""
    path = getattr(settings, "AUDIT_HWM_PATH", "") or ""
    if not path:
        return None, ""
    try:
        return HighWaterMarkStore.load(path), ""
    except HwmIntegrityError:
        return None, _("Der externe Anker ist nicht lesbar oder seine Signatur ist ungültig.")


def _anchor_configured() -> bool:
    return bool(getattr(settings, "AUDIT_HWM_PATH", "") or "")


def _anchor_state(anchor, anchor_error, facility) -> str:
    """How the selected chain relates to the external anchor.

    ``unconfigured`` (no anchor path), ``unverifiable`` (unreadable or
    invalid signature), ``missing`` (no anchored state for this chain yet),
    ``retired`` (anchored as retired, but rows are back) or ``anchored``.
    Only ``anchored`` lets an intact chain be shown as intact.
    """
    if not _anchor_configured():
        return "unconfigured"
    if anchor_error or anchor is None:
        return "unverifiable"
    entry = anchor.get(facility.pk if facility is not None else None)
    if not isinstance(entry, dict):
        return "missing"
    if entry.get("retired"):
        return "retired"
    return "anchored"


def _reason_label(reason: str) -> str:
    """The break reason in the interface language; the stored reason stays as data."""
    labels = {
        REASON_LINKAGE: _("Verkettung unterbrochen (Zeile gelöscht oder eingefügt)"),
        REASON_MISMATCH: _("Hash stimmt nicht (Zeile nachträglich verändert)"),
        REASON_ANCHOR_UNVERIFIED: _("Verankertes Kettenende ist eine Zeile mit abweichendem Hash"),
        unhashed_reason(False): _("Zeile ohne Hash vor dem Kettenanfang"),
        unhashed_reason(True): _("Zeile ohne Hash (am Kettenhash vorbei eingefügt)"),
        "prune checkpoint missing from the checked rows (deleted during verification)": _(
            "Bereinigungsnachweis fehlt (während der Prüfung gelöscht)"
        ),
        "break acknowledgement missing from the checked rows (deleted during verification)": _(
            "Anerkennung fehlt (während der Prüfung gelöscht)"
        ),
    }
    if reason.startswith("break acknowledgement ") and "conflicts with the anchor" in reason:
        return _("Anerkennung widerspricht dem externen Anker")
    return labels.get(reason, reason)


@method_decorator(require_http_methods(["GET", "HEAD", "OPTIONS"]), name="dispatch")
class SystemAuditChainView(SystemAuditMixin, TemplateView):
    """List the breaks of one audit chain, open and acknowledged."""

    template_name = "core/system/audit_chain.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        key = self.request.GET.get("chain", "")
        chains = [(SYSTEM_CHAIN, _("System (ohne Einrichtung)"))] + [
            (str(pk), name) for pk, name in Facility.objects.order_by("name").values_list("pk", "name")
        ]
        context.update({"chains": chains, "selected": key, "justification_max_length": JUSTIFICATION_MAX_LENGTH})
        if not key:
            return context
        facility = _resolve_chain(key)
        anchor, anchor_error = _read_anchor()
        result = verify_chain(facility, hwm=anchor)
        acks = AuditLog.objects.filter(pk__in=[item.ack_id for item in result.acknowledged]).select_related("user")
        acks_by_id = {str(ack.pk): ack for ack in acks}
        context.update(
            {
                "result": result,
                "anchor_error": anchor_error,
                "anchor_state": _anchor_state(anchor, anchor_error, facility),
                "open_breaks": [
                    {
                        "row_id": row_id,
                        "reason": reason,
                        "label": _reason_label(reason),
                        "fingerprint": result.fingerprints.get((row_id, reason)),
                        "predecessor_hash": result.predecessors.get((row_id, reason), ""),
                    }
                    for row_id, reason in result.breaks
                ],
                "acknowledged_breaks": [
                    {"item": item, "label": _reason_label(item.reason), "ack": acks_by_id.get(item.ack_id)}
                    for item in result.acknowledged
                ],
                "unlisted_breaks": result.break_count - len(result.breaks),
            }
        )
        return context


@method_decorator(
    ratelimit(
        key="user",
        rate=RATELIMIT_MUTATION,
        method=UNSAFE,
        block=True,
        group="core.views.system.audit_chain.SystemAuditChainAcknowledgeView.post",
    ),
    name="dispatch",
)
class SystemAuditChainAcknowledgeView(SystemAuditMixin, RequireSudoModeMixin, View):
    """Acknowledge one open break after a fresh password confirmation."""

    sudo_return_url = reverse_lazy("core:system_audit_chain")
    http_method_names = ["post"]

    def post(self, request):
        key = request.POST.get("chain", "")
        try:
            facility = _resolve_chain(key)
        except Http404:
            messages.error(request, _("Dieser Bruch ist in der Kette nicht oder nicht mehr offen."))
            return redirect("core:system_audit_chain")
        # The row goes into the chain it concerns; the WITH CHECK policy needs
        # the facility of that chain (or NULL) in the session variables.
        _set_session_vars(facility, is_super_admin=True)
        anchor, _anchor_error = _read_anchor()
        try:
            acknowledge_chain_break(
                facility,
                row_id=request.POST.get("row_id", ""),
                fingerprint=request.POST.get("fingerprint", ""),
                predecessor_hash=request.POST.get("predecessor_hash", ""),
                justification=request.POST.get("justification", ""),
                user=request.user,
                ip_address=get_client_ip(request),
                hwm=anchor,
            )
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
            return redirect(_page_url(key))
        if _anchor_configured():
            text = _(
                "Der Bruch ist anerkannt. In den externen Anker kommt die Anerkennung erst mit dem nächsten "
                "nächtlichen Prüflauf (verify_audit_chain), in dem alle Ketten ohne offenen Bruch sind."
            )
        else:
            text = _(
                "Der Bruch ist anerkannt. Kein externer Anker eingerichtet: Die Anerkennung steht nur im Audit-Log."
            )
        messages.success(request, text)
        return redirect(_page_url(key))
