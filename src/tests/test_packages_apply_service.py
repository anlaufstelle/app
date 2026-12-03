"""Request service for configuration packages: object limit and RLS scope (Refs #2835)."""

import pytest
from django.db import DatabaseError
from django.test import RequestFactory

from core.models import AuditLog, DocumentType, FieldTemplate, User
from core.packages.loader import PackageLoadError
from core.packages.schema import parse_package
from core.services.packages import apply
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

_CHECKSUM = "a" * 64


def _request(user, facility):
    request = RequestFactory().post("/")
    request.user = user
    request.current_facility = facility
    return request


def _package(*slugs, field=False):
    raw = {"schema_version": 2, "document_types": [{"slug": slug, "name": slug.title()} for slug in slugs]}
    if field:
        raw["field_templates"] = [{"slug": "dauer", "name": "Dauer", "field_type": "number"}]
        raw["document_types"][0]["field_refs"] = [{"template_slug": "dauer"}]
    return parse_package(raw)


def _apply(request, package, *, dry_run=False):
    return apply.apply_package(
        request, package, dry_run=dry_run, on_existing="update", apply_retention=False, source_sha256=_CHECKSUM
    )


@pytest.mark.django_db
class TestObjectLimit:
    def test_browser_limit_is_500_objects(self):
        assert apply.MAX_REQUEST_PACKAGE_OBJECTS == 500

    def test_package_at_the_limit_is_applied(self, admin_user, facility, monkeypatch):
        monkeypatch.setattr(apply, "MAX_REQUEST_PACKAGE_OBJECTS", 3)

        report = _apply(_request(admin_user, facility), _package("a", "b", "c"))

        assert report.document_types.created == ["a", "b", "c"]
        assert AuditLog.objects.get(action=AuditLog.Action.CONFIG_IMPORT).detail["operation"] == "applied"

    def test_package_over_the_limit_is_rejected_readably_and_writes_nothing(self, admin_user, facility, monkeypatch):
        monkeypatch.setattr(apply, "MAX_REQUEST_PACKAGE_OBJECTS", 3)

        with pytest.raises(PackageLoadError) as raised:
            _apply(_request(admin_user, facility), _package("a", "b", "c", "d"))

        assert raised.value.report.errors == [
            ("package", "Im Browser sind höchstens 3 Konfigurationsobjekte je Paket erlaubt.")
        ]
        assert not DocumentType.objects.filter(facility=facility).exists()
        assert AuditLog.objects.get(action=AuditLog.Action.CONFIG_IMPORT).detail["operation"] == "rejected"

    def test_dry_run_over_the_limit_reports_without_an_audit_entry(self, admin_user, facility, monkeypatch):
        monkeypatch.setattr(apply, "MAX_REQUEST_PACKAGE_OBJECTS", 3)

        with pytest.raises(PackageLoadError):
            _apply(_request(admin_user, facility), _package("a", "b", "c", "d"), dry_run=True)

        assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_IMPORT).exists()


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
class TestAppRoleScope:
    """The service runs under the app role without BYPASSRLS (Refs #2827)."""

    def test_own_facility_is_written_and_a_foreign_one_is_refused(
        self,
        rls_test_role,  # noqa: F811
        admin_user,
        facility,
        second_facility,
    ):
        foreign_admin = User.objects.create_user(
            username="foreign-admin", role=User.Role.FACILITY_ADMIN, facility=second_facility
        )

        with as_rls_role(rls_test_role, facility.pk):
            report = _apply(_request(admin_user, facility), _package("kontakt", field=True))
            with pytest.raises(DatabaseError, match="row-level security"):
                _apply(_request(foreign_admin, second_facility), _package("fremd"))

        assert report.document_types.created == ["kontakt"]
        assert DocumentType.objects.filter(facility=facility, slug="kontakt").exists()
        assert not DocumentType.objects.filter(facility=second_facility).exists()
        imports = AuditLog.objects.filter(action=AuditLog.Action.CONFIG_IMPORT)
        assert list(imports.values_list("facility_id", flat=True)) == [facility.pk]

    def test_super_admin_bypass_still_touches_only_the_target_facility(
        self,
        rls_test_role,  # noqa: F811
        admin_user,
        facility,
        second_facility,
    ):
        foreign_kind = DocumentType.objects.create(facility=second_facility, slug="kontakt", name="Fremd")
        foreign_field = FieldTemplate.objects.create(
            facility=second_facility, slug="dauer", name="Dauer fremd", field_type="text"
        )

        with as_rls_role(rls_test_role) as cursor:
            cursor.execute("SELECT set_config('app.current_facility_id', '', false)")
            cursor.execute("SELECT set_config('app.is_super_admin', 'true', false)")
            try:
                report = _apply(_request(admin_user, facility), _package("kontakt", field=True))
            finally:
                cursor.execute("SELECT set_config('app.is_super_admin', '', false)")

        # A read of the foreign rows would report "unchanged" or a field type conflict.
        assert report.document_types.created == ["kontakt"]
        assert report.field_templates.created == ["dauer"]
        foreign_kind.refresh_from_db()
        foreign_field.refresh_from_db()
        assert (foreign_kind.name, foreign_field.name, foreign_field.field_type) == ("Fremd", "Dauer fremd", "text")
        assert DocumentType.objects.filter(facility=second_facility).count() == 1
        assert FieldTemplate.objects.filter(facility=second_facility).count() == 1
        assert DocumentType.objects.get(facility=facility, slug="kontakt").name == "Kontakt"


@pytest.mark.django_db
class TestAuditOfEveryAttempt:
    """Refs #2835: an unexpected failure inside the service still leaves one rejected entry."""

    def test_unexpected_error_rolls_back_and_records_a_rejection(self, admin_user, facility, monkeypatch):
        def broken(*args, **kwargs):
            DocumentType.objects.create(facility=facility, slug="halb", name="Halb")
            raise RuntimeError("boom")

        monkeypatch.setattr(apply, "load_package", broken)

        with pytest.raises(RuntimeError, match="boom"):
            _apply(_request(admin_user, facility), _package("kontakt"))

        assert not DocumentType.objects.filter(facility=facility).exists()
        entry = AuditLog.objects.get(action=AuditLog.Action.CONFIG_IMPORT)
        assert entry.detail["operation"] == "rejected"
        assert "command" not in entry.detail

    def test_command_run_records_a_rejection_on_an_unexpected_error(self, facility, monkeypatch):
        monkeypatch.setattr(apply, "load_package", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("x")))

        with pytest.raises(RuntimeError):
            apply.apply_package_from_command(
                facility, _package("kontakt"), dry_run=False, apply_retention=False, source_sha256=_CHECKSUM
            )

        entry = AuditLog.objects.get(action=AuditLog.Action.CONFIG_IMPORT)
        assert (entry.user_id, entry.detail["operation"], entry.detail["command"]) == (None, "rejected", "load_package")

    def test_dry_run_failure_writes_no_entry(self, admin_user, facility, monkeypatch):
        monkeypatch.setattr(apply, "load_package", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("x")))

        with pytest.raises(RuntimeError):
            _apply(_request(admin_user, facility), _package("kontakt"), dry_run=True)

        assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_IMPORT).exists()

    def test_failing_audit_write_never_hides_the_original_error(self, admin_user, facility, monkeypatch, caplog):
        def broken_load(*args, **kwargs):
            raise RuntimeError("original")

        def broken_audit(*args, **kwargs):
            raise ValueError("undeclared detail key")

        monkeypatch.setattr(apply, "load_package", broken_load)
        monkeypatch.setattr(apply, "log_audit_event", broken_audit)

        with caplog.at_level("ERROR", logger="core.services.packages.apply"):
            with pytest.raises(RuntimeError, match="original"):
                _apply(_request(admin_user, facility), _package("kontakt"))

        assert any("undeclared detail key" in str(record.exc_info[1]) for record in caplog.records if record.exc_info)
        assert not DocumentType.objects.filter(facility=facility).exists()

    def test_keyboard_interrupt_rolls_back_without_an_entry(self, facility, monkeypatch):
        """Documented behaviour: Ctrl-C on the command line leaves neither changes nor an entry."""

        def interrupted(*args, **kwargs):
            DocumentType.objects.create(facility=facility, slug="halb", name="Halb")
            raise KeyboardInterrupt

        monkeypatch.setattr(apply, "load_package", interrupted)

        with pytest.raises(KeyboardInterrupt):
            apply.apply_package_from_command(
                facility, _package("kontakt"), dry_run=False, apply_retention=False, source_sha256=_CHECKSUM
            )

        assert not DocumentType.objects.filter(facility=facility).exists()
        assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_IMPORT).exists()
