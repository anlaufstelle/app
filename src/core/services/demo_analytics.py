"""Share the demo's analytics scope between its context and CSP."""

import logging
import re
from urllib.parse import urlsplit

from django.conf import settings
from django.core.cache import cache

from core.demo import DEMO_ENTRY_CONVERSION, DEMO_ENTRY_CONVERSION_NONCE

logger = logging.getLogger(__name__)


def tracker_origin(source):
    try:
        url = urlsplit(source)
    except ValueError:
        return ""
    if url.scheme in {"http", "https"} and url.hostname and re.fullmatch(r"[A-Za-z0-9.\-\[\]:]+", url.netloc):
        return f"{url.scheme}://{url.netloc}"
    return ""


def demo_public_website_id(request):
    if (
        getattr(request, "suppress_demo_analytics", False)
        or request.COOKIES.get("umami_public_optout") == "1"
        or not tracker_origin(settings.UMAMI_SCRIPT_SRC)
    ):
        return None
    return settings.UMAMI_PUBLIC_WEBSITE_ID


def demo_application_page(request):
    match = getattr(request, "resolver_match", None)
    view = getattr(getattr(match, "func", None), "view_class", None)
    return bool(
        match is not None
        and not getattr(request, "suppress_demo_analytics", False)
        and getattr(getattr(request, "user", None), "is_authenticated", False)
        and not getattr(view, "suppress_demo_analytics", False)
    )


def demo_analytics(request, *, conversion=None):
    """Resolve the two channels without consuming any session state."""
    script = settings.UMAMI_SCRIPT_SRC
    recorder = settings.UMAMI_RECORDER_SRC
    app_id = settings.UMAMI_WEBSITE_ID if tracker_origin(script) and demo_application_page(request) else None
    public_id = demo_public_website_id(request)
    match = getattr(request, "resolver_match", None)
    public = bool(
        public_id
        and getattr(request, "user", None) is not None
        and not request.user.is_authenticated
        and getattr(match, "url_name", None) == "demo_scenario_select"
        and request.method in {"GET", "HEAD"}
    )
    return {
        "UMAMI_WEBSITE_ID": public_id if public else app_id,
        "UMAMI_PUBLIC_SELECTION": public,
        "UMAMI_PUBLIC_WEBSITE_ID": public_id if public or conversion else None,
        "UMAMI_ENTRY_CONVERSION": conversion,
        "UMAMI_SCRIPT_SRC": script if public or app_id or conversion else "",
        "UMAMI_RECORDER_SRC": recorder if app_id and tracker_origin(recorder) else "",
        "UMAMI_REQUIRE_CONSENT": bool(app_id),
    }


def consume_demo_entry(request):
    if request.method != "GET" or request.headers.get("HX-Request") == "true" or not demo_application_page(request):
        return None
    session = getattr(request, "session", {})
    conversion = session.pop(DEMO_ENTRY_CONVERSION, None)
    nonce = session.pop(DEMO_ENTRY_CONVERSION_NONCE, None)
    if conversion and nonce and demo_public_website_id(request):
        try:
            # Two renders may have read the same session before either saves it.
            if cache.add(f"demo-entry-conversion:{nonce}", True, timeout=3600):
                return conversion
        except Exception:
            logger.warning("Demo entry conversion skipped because the cache is unavailable.")
    return None
