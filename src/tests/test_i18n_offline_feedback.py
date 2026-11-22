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


def test_password_change_warns_in_action_order():
    from django.contrib.auth.forms import PasswordChangeForm
    from django.template.loader import render_to_string
    from django.test import RequestFactory
    from django.utils.translation import override

    from core.models import User

    for language, steps in (
        ("de", ("Abbrechen", "synchronisieren", "Passwortwechsel erneut", "unwiederbringlich verloren")),
        ("en", ("Cancel", "sync", "start the password change again", "permanently lost")),
    ):
        with override(language):
            html = render_to_string(
                "auth/password_change.html", {"form": PasswordChangeForm(User())}, request=RequestFactory().get("/")
            )
        warning = html.split('data-unsynced-confirm-text="', 1)[1].split('"', 1)[0]
        assert "{count}" in warning
        offsets = [warning.index(step) for step in steps]
        assert offsets == sorted(offsets)


def test_offline_workflows_deliver_english_status_labels(client, staff_user, client_identified):
    from django.urls import reverse

    for route, label in (
        ("offline_conflict_shell", 'data-i18n-revocation-pending="Synchronization waiting for revocation check"'),
        (
            "offline_conflict_shell",
            'data-i18n-conflict-network="No network connection. The conflict was saved locally."',
        ),
        ("offline_conflict_shell", 'data-i18n-conflict-missing="The local record is no longer available.'),
        ("offline_event_shell", 'data-i18n-create-unavailable="Offline entry is unavailable."'),
        ("offline_workitem_shell", 'data-i18n-create-unavailable="Offline entry is unavailable."'),
        ("offline_client_shell", 'data-i18n-editor-unavailable="Offline editing is unavailable."'),
    ):
        assert label in client.get(reverse("core:" + route), {"shell_language": "en"}).content.decode()

    client.force_login(staff_user)
    for url in (reverse("core:client_list"), reverse("core:client_detail", args=[client_identified.pk])):
        assert 'data-i18n-take-quota="Storage is full.' in client.get(url, {"lang": "en"}).content.decode()
