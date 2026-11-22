"""Delivered translations for offline feedback (Refs #1111)."""


def test_app_shells_deliver_translated_offline_feedback():
    """Both shells supply translated labels without a JavaScript catalogue."""
    from django.template.loader import render_to_string
    from django.utils.translation import override

    with override("en"):
        for template in ("base.html", "offline_base.html"):
            html = render_to_string(template, {})
            for label in (
                "Person is now available offline.",
                "Offline key is not active — please sign in again.",
                "Offline storage is unavailable.",
                "The server has changed again. Please review the conflict once more.",
            ):
                assert label in html


def test_maintenance_and_offline_home_explain_recovery_without_promising_a_save():
    from django.template.loader import render_to_string
    from django.utils.translation import override

    for language, recovery, replay in (
        ("de", "Sichern Sie noch sichtbare Eingaben", "überträgt die App wartende Änderungen"),
        ("en", "Save any entries you can still see", "the app sends pending changes"),
    ):
        with override(language):
            assert recovery in render_to_string("503.html")
            assert replay in render_to_string("offline.html")
