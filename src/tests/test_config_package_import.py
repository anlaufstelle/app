import hashlib

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import AuditLog, DocumentType, DocumentTypeField, FieldTemplate, User
from core.packages.yaml_io import MAX_PACKAGE_BYTES

pytestmark = pytest.mark.django_db
_PACKAGE = b"schema_version: 2\ndocument_types:\n  - slug: neuanlage\n    name: Neues Formular\n"


def _upload(client, url, content=_PACKAGE):
    return client.post(url, {"action": "upload", "file": SimpleUploadedFile("config.yaml", content)})


def _preview(client, url, upload, *, mode="keep", **options):
    return client.post(
        url,
        {"action": "preview", "draft": upload.context["draft_token"], "scope": "all", "on_existing": mode, **options},
    )


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        (b"x" * (MAX_PACKAGE_BYTES + 1), "512 KiB"),
        (b"schema_version: 3", "schema_version"),
        (b"schema_version: 2\nlist: [", "YAML"),
        (b"schema_version: 2\nshared: &a {}\ncopy: *a", "YAML-Alias"),
        (b"\xff", "UTF-8"),
    ],
    ids=["too-large", "version", "syntax", "alias", "encoding"],
)
def test_invalid_upload_stops_before_preview(admin_user, client, source, reason):
    client.force_login(admin_user)
    response = _upload(client, reverse("core:config_package_import"), source)
    assert reason in response.content.decode()
    assert not admin_user.facility.document_types.exists()
    assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_IMPORT).exists()


def test_preview_is_required_and_backup_checksum_matches_download(admin_user, client):
    client.force_login(admin_user)
    url = reverse("core:config_package_import")
    uploaded = _upload(client, url)
    token = uploaded.context["draft_token"]
    preview = client.post(
        url,
        {
            "action": "preview",
            "draft": token,
            "scope": "all",
            "on_existing": "keep",
        },
    )
    assert preview.context["report"].document_types.created == ["neuanlage"]
    assert not admin_user.facility.document_types.exists()
    assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_IMPORT).exists()

    confirm = {"action": "confirm", "draft": preview.context["draft_token"]}
    assert client.post(url, {**confirm, "draft": confirm["draft"] + "x"}).status_code == 400
    backup = client.post(url, {**confirm, "action": "backup"})
    result = client.post(url, confirm)
    assert result.context["report"].document_types.created == ["neuanlage"]
    imports = AuditLog.objects.filter(action=AuditLog.Action.CONFIG_IMPORT)
    assert imports.count() == 1
    assert imports.get().detail["backup_sha256"] == hashlib.sha256(backup.content).hexdigest()
    assert imports.get().detail["sha256"] == hashlib.sha256(_PACKAGE).hexdigest()


def test_changed_configuration_replaces_preview_without_applying(admin_user, client):
    client.force_login(admin_user)
    url = reverse("core:config_package_import")
    initial = _upload(client, url)
    preview = client.post(
        url,
        {
            "action": "preview",
            "draft": initial.context["draft_token"],
            "scope": "all",
            "on_existing": "keep",
        },
    )
    DocumentType.objects.create(facility=admin_user.facility, slug="andere", name="Andere Konfiguration")
    response = client.post(url, {"action": "confirm", "draft": preview.context["draft_token"]})
    assert response.context["report"].document_types.created == ["neuanlage"]
    assert "Konfiguration hat sich geändert" in response.content.decode()
    assert client.post(url, {"action": "confirm", "draft": preview.context["draft_token"]}).status_code == 400
    assert not DocumentType.objects.filter(facility=admin_user.facility, slug="neuanlage").exists()
    assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_IMPORT).exists()


def test_sudo_reauthentication_resumes_existing_preview_without_applying(admin_user, client, settings):
    import time

    from core.services.security.sudo_mode import SUDO_SESSION_KEY

    settings.SUDO_MODE_ENABLED = True
    client.force_login(admin_user)
    url = reverse("core:config_package_import")
    assert client.get(url).status_code == 302

    session = client.session
    session[SUDO_SESSION_KEY] = int(time.time()) + 300
    session.save()
    uploaded = _upload(client, url)
    preview = client.post(
        url,
        {
            "action": "preview",
            "draft": uploaded.context["draft_token"],
            "scope": "all",
            "on_existing": "keep",
        },
    )
    session = client.session
    del session[SUDO_SESSION_KEY]
    session.save()
    confirm = {"action": "confirm", "draft": preview.context["draft_token"]}
    assert client.post(url, confirm).status_code == 302
    assert not admin_user.facility.document_types.exists()

    session = client.session
    session[SUDO_SESSION_KEY] = int(time.time()) + 300
    session.save()
    resumed = client.get(url)
    assert resumed.context["report"].document_types.created == ["neuanlage"]
    assert not admin_user.facility.document_types.exists()
    assert client.post(url, {**confirm, "draft": resumed.context["draft_token"]}).status_code == 200


def test_expired_draft_signature_cannot_open_preview(admin_user, client, monkeypatch):
    from core.views.config import package_import

    client.force_login(admin_user)
    url = reverse("core:config_package_import")
    token = _upload(client, url).context["draft_token"]
    monkeypatch.setattr(package_import, "_DRAFT_AGE", -1)
    response = client.post(url, {"action": "preview", "draft": token, "scope": "all", "on_existing": "keep"})
    assert response.status_code == 400
    assert not admin_user.facility.document_types.exists()


def test_existing_configuration_can_be_kept_changed_and_restored(admin_user, client):
    kind = DocumentType.objects.create(facility=admin_user.facility, slug="neuanlage", name="Vorher")
    client.force_login(admin_user)
    url = reverse("core:config_package_import")
    upload = _upload(client, url)
    kept = _preview(client, url, upload)
    assert kept.context["report"].document_types.kept == [kind.slug]
    confirm = client.post(url, {"action": "confirm", "draft": kept.context["draft_token"]})
    assert confirm.context["report"].document_types.kept == [kind.slug]
    kind.refresh_from_db()
    assert kind.name == "Vorher"

    changed = _preview(client, url, _upload(client, url), mode="update")
    content = changed.content.decode()
    assert "0 neu · 1 geändert · 0 behalten · 0 unverändert" in content
    assert "Vorher → Neues Formular" in content
    kind.refresh_from_db()
    assert kind.name == "Vorher"
    state = {"draft": changed.context["draft_token"]}
    backup = client.post(url, {**state, "action": "backup"})
    client.post(url, {**state, "action": "confirm"})
    kind.refresh_from_db()
    assert kind.name == "Neues Formular"

    restored = _preview(client, url, _upload(client, url, backup.content), mode="update", apply_retention="on")
    client.post(url, {"action": "confirm", "draft": restored.context["draft_token"]})
    kind.refresh_from_db()
    assert kind.name == "Vorher"


def test_opening_another_facility_draft_requires_a_new_upload(admin_user, client):
    from core.views.config.package_import import _DRAFT_KEY

    client.force_login(admin_user)
    url = reverse("core:config_package_import")
    token = _upload(client, url).context["draft_token"]
    session = client.session
    session[_DRAFT_KEY]["facility"] = "a-different-facility"
    session.save()

    assert "form" in client.get(url).context
    response = client.post(url, {"action": "preview", "draft": token, "scope": "all", "on_existing": "keep"})
    assert response.status_code == 400


def test_preview_explains_immutable_field_type_and_keeps_configuration(admin_user, client):
    facility = admin_user.facility
    field = FieldTemplate.objects.create(facility=facility, slug="notiz", name="Notiz", field_type="text")
    client.force_login(admin_user)
    url = reverse("core:config_package_import")
    upload = _upload(
        client,
        url,
        b"schema_version: 2\nfield_templates:\n  - slug: notiz\n    name: Notiz\n    field_type: number\n",
    )
    preview = _preview(client, url, upload, mode="update")
    content = preview.content.decode()
    assert 'role="alert"' in content
    assert "notiz · Feldtyp ist nach dem Anlegen unveränderlich" in content
    assert 'value="confirm"' not in content
    field.refresh_from_db()
    assert field.field_type == "text"
    assert FieldTemplate.objects.for_facility(facility).count() == 1
    assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_IMPORT).exists()


def test_preview_reports_held_back_retention_and_blocks_large_sensitivity_change(
    admin_user, client, client_identified, monkeypatch
):
    from django.utils import timezone

    from core.models import Event
    from core.services.packages import apply

    monkeypatch.setattr(apply, "MAX_REQUEST_REWRITE_RECORDS", 1)
    facility = admin_user.facility
    kind = DocumentType.objects.create(facility=facility, slug="kontakt", name="Kontakt", retention_days=180)
    for _ in range(2):
        Event.objects.create(
            facility=facility, document_type=kind, client=client_identified, occurred_at=timezone.now()
        )
    client.force_login(admin_user)
    url = reverse("core:config_package_import")
    upload = _upload(
        client,
        url,
        b"schema_version: 2\ndocument_types:\n  - slug: kontakt\n    name: Kontakt\n    sensitivity: elevated\n"
        b"    retention_days: 90\n",
    )
    preview = _preview(client, url, upload, mode="update")
    assert preview.context["report"].held_back == {kind.slug: (180, 90)}
    assert preview.context["report"].rewrite_record_count == 2
    content = preview.content.decode()
    assert "Zurückgehaltene Aufbewahrungsfristen" in content
    assert "kontakt · 180 → 90" in content
    assert "Betroffene Datensätze · 2" in content
    assert "Verwenden Sie load_package." in content
    assert not preview.context["can_confirm"]
    client.post(url, {"action": "confirm", "draft": preview.context["draft_token"]})
    kind.refresh_from_db()
    assert kind.sensitivity == DocumentType.Sensitivity.NORMAL
    assert kind.retention_days == 180
    assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_IMPORT).exists()


def test_yaml_export_transfers_selected_configuration_between_facilities(admin_user, client, second_facility):
    source = admin_user.facility
    kind = DocumentType.objects.create(facility=source, slug="beratung", name="Beratung")
    duration = FieldTemplate.objects.create(facility=source, slug="dauer", name="Dauer", field_type="number")
    DocumentTypeField.objects.create(document_type=kind, field_template=duration, sort_order=3)
    client.force_login(admin_user)
    downloaded = client.post(
        reverse("core:config_package_export"), {"scope": "selected", "document_types": [kind.slug]}
    )
    assert downloaded.status_code == 200

    other_admin = User.objects.create_user(username="package-target", role="facility_admin", facility=second_facility)
    client.force_login(other_admin)
    url = reverse("core:config_package_import")
    preview = _preview(client, url, _upload(client, url, downloaded.content))
    assert preview.context["report"].field_templates.created == [duration.slug]
    assert preview.context["report"].document_types.created == [kind.slug]
    assert not second_facility.document_types.exists()
    assert client.post(url, {"action": "confirm", "draft": preview.context["draft_token"]}).status_code == 200

    imported = second_facility.document_types.get(slug=kind.slug)
    assignment = imported.fields.select_related("field_template").get()
    assert imported.name == kind.name
    assert imported.pk != kind.pk
    assert (assignment.sort_order, assignment.field_template.slug) == (3, duration.slug)
    assert assignment.field_template.facility_id == second_facility.pk
    assert AuditLog.objects.for_facility(source).filter(action=AuditLog.Action.CONFIG_EXPORT).count() == 1
    assert AuditLog.objects.for_facility(second_facility).filter(action=AuditLog.Action.CONFIG_IMPORT).count() == 1


def test_unexpected_error_on_confirm_keeps_the_rejection_and_answers_with_the_page(
    admin_user, client, monkeypatch, caplog
):
    """Refs #2835: the page records the failed attempt like the command and shows no internals."""
    from core.services.packages import apply

    original = apply.load_package

    def broken(*args, **kwargs):
        if kwargs.get("dry_run"):
            return original(*args, **kwargs)
        DocumentType.objects.create(facility=admin_user.facility, slug="halb", name="Halb")
        raise RuntimeError("geheimer Paketinhalt")

    client.force_login(admin_user)
    url = reverse("core:config_package_import")
    preview = _preview(client, url, _upload(client, url))
    monkeypatch.setattr(apply, "load_package", broken)

    with caplog.at_level("ERROR", logger="core.views.config.package_import"):
        response = client.post(url, {"action": "confirm", "draft": preview.context["draft_token"]})

    assert response.status_code == 200
    page = response.content.decode()
    assert "Die Übernahme ist fehlgeschlagen. Es wurde nichts geändert." in page
    assert "geheimer Paketinhalt" not in page
    assert not admin_user.facility.document_types.exists()
    entry = AuditLog.objects.get(action=AuditLog.Action.CONFIG_IMPORT)
    assert entry.detail["operation"] == "rejected"
    assert any(record.exc_info for record in caplog.records)
