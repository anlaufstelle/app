import hashlib
import html
from copy import deepcopy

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


def test_backup_download_writes_one_config_export_per_download(admin_user, client):
    DocumentType.objects.create(facility=admin_user.facility, slug="bestand", name="Bestand")
    client.force_login(admin_user)
    url = reverse("core:config_package_import")
    preview = _preview(client, url, _upload(client, url))
    exports = AuditLog.objects.filter(action=AuditLog.Action.CONFIG_EXPORT)
    assert not exports.exists()

    draft = preview.context["draft_token"]
    backup = client.post(url, {"action": "backup", "draft": draft})
    assert backup.status_code == 200
    entry = exports.get()
    assert entry.facility_id == admin_user.facility_id
    assert entry.user_id == admin_user.pk
    assert entry.detail["sha256"] == hashlib.sha256(backup.content).hexdigest()
    assert entry.detail["counts"]["objects"] > 0

    client.post(url, {"action": "backup", "draft": draft})
    client.post(url, {"action": "cancel", "draft": draft})
    assert exports.count() == 2
    assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_IMPORT).exists()


def test_preview_without_backup_download_writes_no_config_export(admin_user, client):
    client.force_login(admin_user)
    url = reverse("core:config_package_import")
    preview = _preview(client, url, _upload(client, url))
    client.post(url, {"action": "cancel", "draft": preview.context["draft_token"]})
    assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_EXPORT).exists()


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


def test_update_without_prefilled_values_keeps_existing_quick_template_values(admin_user, client, doc_type_contact):
    from core.models import QuickTemplate
    from core.services.packages.export import export_package, package_to_yaml

    facility = admin_user.facility
    preset = QuickTemplate.objects.create(
        facility=facility, document_type=doc_type_contact, name="Kurzkontakt", prefilled_data={"dauer": 15}
    )
    package = export_package(facility)
    package["quick_templates"][0]["prefilled_data"] = {"dauer": 30}
    client.force_login(admin_user)
    url = reverse("core:config_package_import")
    upload = _upload(client, url, package_to_yaml(package).encode("utf-8"))
    preview = _preview(client, url, upload, mode="update", include_quick_templates="on")
    assert preview.context["can_confirm"]
    result = client.post(url, {"action": "confirm", "draft": preview.context["draft_token"]})
    assert result.status_code == 200
    preset.refresh_from_db()
    assert preset.prefilled_data == {"dauer": 15}


def _task_package(facility):
    """A task type with one stored quick template and a package that sets fixed form values."""
    from core.models import QuickTemplate
    from core.services.packages.export import export_package

    kind = DocumentType.objects.create(facility=facility, slug="rueckruf", name="Rückruf", entity_type="workitem")
    preset = QuickTemplate.objects.create(facility=facility, document_type=kind, name="Rückruf")
    package = export_package(facility)
    package["quick_templates"][0]["core_values"] = {"title": "Rückruf vereinbaren", "priority": "urgent"}
    package["quick_templates"].append({**deepcopy(package["quick_templates"][0]), "name": "Neu"})
    return preset, package


@pytest.mark.parametrize("include_prefilled", [True, False])
def test_prefill_checkbox_covers_the_fixed_form_values(admin_user, client, include_prefilled):
    from core.services.packages.export import package_to_yaml

    preset, package = _task_package(admin_user.facility)
    client.force_login(admin_user)
    url = reverse("core:config_package_import")
    upload = _upload(client, url, package_to_yaml(package).encode("utf-8"))
    options = {"include_prefilled": "on"} if include_prefilled else {}
    preview = _preview(client, url, upload, mode="update", include_quick_templates="on", **options)
    result = client.post(url, {"action": "confirm", "draft": preview.context["draft_token"]})

    assert result.status_code == 200
    expected = {"__form__": {"title": "Rückruf vereinbaren", "priority": "urgent"}} if include_prefilled else {}
    preset.refresh_from_db()
    assert preset.prefilled_data == expected
    assert admin_user.facility.quick_templates.get(name="Neu").prefilled_data == expected


def test_applying_the_backup_removes_fixed_form_values_the_import_added(admin_user, client):
    from core.services.packages.export import package_to_yaml

    preset, package = _task_package(admin_user.facility)
    client.force_login(admin_user)
    url = reverse("core:config_package_import")
    options = {"include_quick_templates": "on", "include_prefilled": "on"}
    upload = _upload(client, url, package_to_yaml(package).encode("utf-8"))
    preview = _preview(client, url, upload, mode="update", **options)
    backup = client.post(url, {"action": "backup", "draft": preview.context["draft_token"]}).content
    client.post(url, {"action": "confirm", "draft": preview.context["draft_token"]})
    preset.refresh_from_db()
    assert preset.prefilled_data["__form__"]["priority"] == "urgent"

    restore = _preview(client, url, _upload(client, url, backup), mode="update", **options)
    client.post(url, {"action": "confirm", "draft": restore.context["draft_token"]})

    preset.refresh_from_db()
    assert preset.prefilled_data == {}


_ENGLISH = {
    "Erwartet wird ein Zeitstempel im Format ISO 8601.": "Expected an ISO 8601 timestamp.",
    "Doppelter Slug %(slug)s.": "Duplicate slug %(slug)s.",
    "Paket-YAML muss als UTF-8 kodiert sein.": "The package YAML must be UTF-8 encoded.",
    "Doppelter Schlüssel %(key)s in Zeile %(line)s, Spalte %(column)s.": (
        "Duplicate key %(key)s in line %(line)s, column %(column)s."
    ),
}


class _CatalogWithExtraEntries:
    """English translation that also knows the given entries, without touching the shipped catalog."""

    def __init__(self, translation, entries):
        self._translation = translation
        self._entries = entries

    def gettext(self, message):
        return self._entries.get(message) or self._translation.gettext(message)

    def __getattr__(self, name):
        return getattr(self._translation, name)


@pytest.mark.parametrize(
    ("source", "expected", "german"),
    [
        (
            b"schema_version: 2\npackage:\n  exported_at: gestern\n",
            "package.exported_at: Expected an ISO 8601 timestamp.",
            "Zeitstempel",
        ),
        (
            b"schema_version: 2\ndocument_types:\n  - {slug: a, name: A}\n  - {slug: a, name: B}\n",
            "document_types[1].slug: Duplicate slug 'a'.",
            "Doppelter Slug",
        ),
        (b"\xff", "The package YAML must be UTF-8 encoded.", "UTF-8 kodiert"),
        (b"schema_version: 2\nschema_version: 2\n", "Duplicate key 'schema_version' in line 2, column 1.", "Zeile"),
    ],
    ids=["schema", "schema-placeholder", "encoding", "yaml-placeholder"],
)
def test_upload_errors_follow_the_interface_language(admin_user, client, monkeypatch, source, expected, german):
    from django.utils.translation import trans_real

    english = _CatalogWithExtraEntries(trans_real.translation("en"), _ENGLISH)
    monkeypatch.setitem(trans_real._translations, "en", english)
    admin_user.preferred_language = "en"
    admin_user.save(update_fields=["preferred_language"])
    client.force_login(admin_user)
    response = _upload(client, reverse("core:config_package_import"), source)
    content = html.unescape(response.content.decode())
    assert expected in content
    assert german not in content


def test_knowledge_core_template_in_package_is_named_and_can_be_left_out(admin_user, client):
    from core.services.knowledge_schema import KNOWLEDGE_CATEGORY, ensure_knowledge_schema

    ensure_knowledge_schema(admin_user.facility)
    package = (
        "schema_version: 2\n"
        "field_templates:\n"
        f"  - {{slug: {KNOWLEDGE_CATEGORY}, name: Kategorie A, field_type: select}}\n"
        "  - {slug: thema, name: Thema, field_type: text}\n"
        "document_types:\n"
        "  - {slug: neuanlage, name: Neues Formular, field_refs: [{template_slug: thema}]}\n"
    ).encode()
    client.force_login(admin_user)
    url = reverse("core:config_package_import")

    rejected = _preview(client, url, _upload(client, url, package))
    assert not rejected.context["can_confirm"]
    assert rejected.context["report"].errors == [
        (
            KNOWLEDGE_CATEGORY,
            "Diese Kennung ist den Kernfeldern der Wissensdatenbank vorbehalten. "
            "Die Wissensdatenbank ist nicht Teil eines Konfigurationspakets. "
            "Entfernen Sie diese Feldvorlage aus der Paketdatei oder wählen Sie sie beim Import ab.",
        )
    ]

    upload = _upload(client, url, package)
    selected = client.post(
        url,
        {
            "action": "preview",
            "draft": upload.context["draft_token"],
            "scope": "selected",
            "document_types": ["neuanlage"],
            "on_existing": "keep",
        },
    )
    assert selected.context["can_confirm"]
    assert selected.context["report"].document_types.created == ["neuanlage"]
