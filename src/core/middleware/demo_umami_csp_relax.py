"""Allow only the tracker origins required by the current demo HTML page."""

from django.conf import settings

from core.middleware._csp import extend_directive, rewrite_csp_headers
from core.services.demo_analytics import demo_analytics, tracker_origin


class DemoUmamiCSPRelaxMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def process_exception(self, request, exception):
        request.suppress_demo_analytics = True
        request._demo_analytics_context = None

    def __call__(self, request):
        response = self.get_response(request)
        if (
            not getattr(settings, "DEMO_MODE", False)
            or response.status_code != 200
            or not response.headers.get("Content-Type", "").lower().startswith("text/html")
        ):
            return response

        # Rendering may already have consumed the one-shot conversion from the session.
        context = getattr(request, "_demo_analytics_context", None) or demo_analytics(request)
        origins = dict.fromkeys(
            origin
            for setting in ("UMAMI_SCRIPT_SRC", "UMAMI_RECORDER_SRC")
            if (origin := tracker_origin(context[setting]))
        )
        if not origins:
            return response

        def relax(csp):
            for origin in origins:
                csp = extend_directive(csp, "script-src", origin)
                csp = extend_directive(csp, "connect-src", origin)
            return csp

        rewrite_csp_headers(response, relax)
        return response
