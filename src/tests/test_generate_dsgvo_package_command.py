"""Tests für den management-command `generate_dsgvo_package`.

Minimale Coverage: Command erzeugt für eine Facility N Markdown-Dateien
im angegebenen Output-Verzeichnis. Fehlerpfad: ungültiger Facility-Name
→ CommandError.
"""

import re

import pytest
from django.core.management import CommandError, call_command
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext

from core.management.commands import generate_dsgvo_package as command_module
from core.models import Case, Client, Facility, Settings
from core.services.client import DOCUMENTS, dsgvo_package, render_document
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

FOOTER = re.compile(r"\n\n---\n\n<sub>Generiert: [^\n]*· Settings-Hash: (?P<hash>[0-9a-f]{8})</sub>\n\Z")


def _body_and_hash(content):
    match = FOOTER.search(content)
    assert match, content[-300:]
    return content[: match.start()], match["hash"]


@pytest.mark.django_db
class TestGenerateDsgvoPackageCommand:
    def test_writes_all_documents_to_output_dir(self, tmp_path, facility, settings_obj):
        """Command erzeugt für jedes slug in DOCUMENTS eine Datei im Output."""
        call_command(
            "generate_dsgvo_package",
            facility=facility.name,
            output_dir=str(tmp_path),
        )

        # Jedes Slug aus DOCUMENTS produziert genau eine Datei.
        files = sorted(p.name for p in tmp_path.iterdir())
        assert len(files) == len(DOCUMENTS), f"Erwartet: {len(DOCUMENTS)} Dateien, erhalten: {len(files)} ({files})"

        # Alle Dateien sind Markdown und nicht leer.
        for path in tmp_path.iterdir():
            assert path.suffix == ".md", f"Erwartet .md, erhalten: {path}"
            content = path.read_text(encoding="utf-8")
            assert content.strip(), f"{path.name} ist leer"

    def test_output_contains_facility_name(self, tmp_path, facility, settings_obj):
        """Rendered Dateien enthalten den Facility-Namen (Platzhalter-Ersatz)."""
        call_command(
            "generate_dsgvo_package",
            facility=facility.name,
            output_dir=str(tmp_path),
        )

        # Mindestens eine Datei muss den Facility-Namen enthalten.
        any_contains = any(facility.name in p.read_text(encoding="utf-8") for p in tmp_path.iterdir())
        assert any_contains, "Keine Datei enthält den Facility-Namen"

    def test_unknown_facility_raises_command_error(self, tmp_path):
        """Unbekannter Facility-Name → CommandError mit hilfreicher Meldung."""
        with pytest.raises(CommandError, match="nicht gefunden|not found"):
            call_command(
                "generate_dsgvo_package",
                facility="gibts-nicht-12345",
                output_dir=str(tmp_path),
            )

    def test_output_dir_is_created_if_missing(self, tmp_path, facility, settings_obj):
        """Der Command legt das Output-Verzeichnis an, wenn es noch nicht existiert."""
        target = tmp_path / "nested" / "deeper"
        assert not target.exists()

        call_command(
            "generate_dsgvo_package",
            facility=facility.name,
            output_dir=str(target),
        )

        assert target.exists()
        assert list(target.iterdir()), "Output-Dir wurde angelegt, aber keine Dateien erzeugt"

    def test_overwrites_existing_files(self, tmp_path, facility, settings_obj):
        """Beim zweiten Lauf werden bestehende Dateien überschrieben (nicht angehängt)."""
        call_command(
            "generate_dsgvo_package",
            facility=facility.name,
            output_dir=str(tmp_path),
        )
        first_files = sorted(p.name for p in tmp_path.iterdir())
        first_sizes = {p.name: p.stat().st_size for p in tmp_path.iterdir()}

        call_command(
            "generate_dsgvo_package",
            facility=facility.name,
            output_dir=str(tmp_path),
        )
        second_files = sorted(p.name for p in tmp_path.iterdir())
        second_sizes = {p.name: p.stat().st_size for p in tmp_path.iterdir()}

        assert first_files == second_files, "Datei-Menge unterscheidet sich zwischen Läufen"
        # Gleicher Inhalt → gleiche Größe (kein Append)
        assert first_sizes == second_sizes, "Dateigrößen weichen ab — Überschreiben oder Append?"


@pytest.mark.django_db(transaction=True)
class TestGenerateDsgvoPackageUnderRls:
    """Refs #3317: the command runs outside a request, so no middleware sets the facility.

    Under the regular app role (no RLS bypass) the settings and the time budget
    records of a facility are only visible with its facility context. Without
    it, the documents would describe the time budget as off and carry the hash
    of that wrong state. ``transaction=True``: ``SET ROLE`` needs a real session.
    """

    @pytest.fixture
    def two_facilities(self, facility, second_facility, staff_user):
        """Time budget on in the first facility; off with a stored case budget in the second."""
        Settings.objects.update_or_create(facility=facility, defaults={"feature_time_budget": True})
        Settings.objects.update_or_create(facility=second_facility, defaults={"feature_time_budget": False})
        person = Client.objects.create(
            facility=second_facility, contact_stage=Client.ContactStage.IDENTIFIED, pseudonym="Zweite-01"
        )
        Case.objects.create(
            facility=second_facility,
            client=person,
            title="Fall mit Budget",
            created_by=staff_user,
            time_budget_minutes=90,
        )
        return facility, second_facility

    @pytest.mark.parametrize("session_context", ["none", "other facility"])
    def test_each_facility_gets_the_documents_of_its_own_state(
        self,
        tmp_path,
        rls_test_role,  # noqa: F811
        two_facilities,
        session_context,
        midday_clock,
    ):
        first, second = two_facilities
        expected = {
            target.pk: {
                filename: _body_and_hash(content)
                for content, filename in (
                    render_document(slug, Facility.objects.get(pk=target.pk)) for slug in DOCUMENTS
                )
            }
            for target in (first, second)
        }
        assert "| Zeitbudget |" in expected[first.pk]["verarbeitungsverzeichnis.md"][0]
        assert "| Zeitbudget (Bestandsdaten) |" in expected[second.pk]["verarbeitungsverzeichnis.md"][0]

        for target, other in ((first, second), (second, first)):
            output_dir = tmp_path / str(target.pk)
            context = "" if session_context == "none" else other.pk
            with as_rls_role(rls_test_role, facility_id=context):
                call_command("generate_dsgvo_package", facility=target.name, output_dir=str(output_dir))

            written = {path.name: _body_and_hash(path.read_text(encoding="utf-8")) for path in output_dir.iterdir()}
            assert written == expected[target.pk], target.name

    @pytest.mark.parametrize("caller_context", ["none", "other facility"])
    def test_a_nested_run_reads_under_the_facility_of_the_run(
        self,
        tmp_path,
        rls_test_role,  # noqa: F811
        two_facilities,
        caller_context,
        midday_clock,
    ):
        """In a caller's transaction the run still reads its own facility and hands the context back."""
        first, second = two_facilities
        expected = {
            target.pk: {
                filename: _body_and_hash(content)
                for content, filename in (
                    render_document(slug, Facility.objects.get(pk=target.pk)) for slug in DOCUMENTS
                )
            }
            for target in (first, second)
        }
        assert "| Zeitbudget |" in expected[first.pk]["verarbeitungsverzeichnis.md"][0]
        assert "| Zeitbudget (Bestandsdaten) |" in expected[second.pk]["verarbeitungsverzeichnis.md"][0]

        for target, other in ((first, second), (second, first)):
            output_dir = tmp_path / str(target.pk)
            value = "" if caller_context == "none" else str(other.pk)
            with as_rls_role(rls_test_role), transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SELECT set_config('app.current_facility_id', %s, true)", [value])
                assert connection.in_atomic_block

                call_command("generate_dsgvo_package", facility=target.name, output_dir=str(output_dir))

                assert _facility_context() == value

            written = {path.name: _body_and_hash(path.read_text(encoding="utf-8")) for path in output_dir.iterdir()}
            assert written == expected[target.pk], target.name


@pytest.mark.django_db
class TestOnePackageState:
    """Refs #3317: the seven documents of one run describe one state of the facility."""

    def test_a_record_stored_while_the_package_renders_does_not_split_it(
        self, tmp_path, monkeypatch, facility, client_identified, staff_user
    ):
        Settings.objects.update_or_create(facility=facility, defaults={"feature_time_budget": False})
        render = command_module.render_document
        rendered = []

        def render_then_store_a_budget(slug, *args, **kwargs):
            result = render(slug, *args, **kwargs)
            if not rendered:
                # Stands for a case budget another session commits between two documents.
                Case.objects.create(
                    facility=facility,
                    client=client_identified,
                    title="Fall mit Budget",
                    created_by=staff_user,
                    time_budget_minutes=30,
                )
            rendered.append(slug)
            return result

        monkeypatch.setattr(command_module, "render_document", render_then_store_a_budget)
        call_command("generate_dsgvo_package", facility=facility.name, output_dir=str(tmp_path))

        written = {path.name: _body_and_hash(path.read_text(encoding="utf-8")) for path in tmp_path.iterdir()}
        assert rendered == list(DOCUMENTS)
        assert len({digest for _, digest in written.values()}) == 1, written
        for body, _ in written.values():
            assert "Bestandsdaten" not in body

    def test_the_state_is_read_once_per_package(self, tmp_path, monkeypatch, facility, settings_obj):
        read = dsgvo_package._read_package_row
        reads = []

        def counted(facility):
            reads.append(facility.pk)
            return read(facility)

        monkeypatch.setattr(dsgvo_package, "_read_package_row", counted)
        call_command("generate_dsgvo_package", facility=facility.name, output_dir=str(tmp_path))

        assert reads == [facility.pk]
        assert len(list(tmp_path.iterdir())) == len(DOCUMENTS)

    def test_the_settings_are_read_by_one_statement(self, tmp_path, facility, settings_obj):
        """Documents and hash take every settings value from the statement that reads the stored records."""
        with CaptureQueriesContext(connection) as queries:
            call_command("generate_dsgvo_package", facility=facility.name, output_dir=str(tmp_path))

        settings_reads = [query["sql"] for query in queries.captured_queries if "core_settings" in query["sql"]]
        assert len(settings_reads) == 1, settings_reads
        assert "EXISTS" in settings_reads[0]
        assert len(list(tmp_path.iterdir())) == len(DOCUMENTS)

    def test_a_state_renders_only_its_own_facility(self, facility, second_facility):
        state = dsgvo_package.package_state(Facility.objects.get(pk=second_facility.pk))

        with pytest.raises(ValueError, match="another facility"):
            render_document("dpia", Facility.objects.get(pk=facility.pk), state)


@pytest.mark.django_db(transaction=True)
def test_the_package_state_comes_from_one_snapshot(tmp_path, monkeypatch, facility):
    """Outside a transaction the command reads all records of the package from one snapshot (Refs #3317)."""
    read = dsgvo_package._read_package_row
    isolation = []

    def observed(facility):
        with connection.cursor() as cursor:
            cursor.execute("SHOW transaction_isolation")
            isolation.append(cursor.fetchone()[0])
        return read(facility)

    monkeypatch.setattr(dsgvo_package, "_read_package_row", observed)
    assert not connection.in_atomic_block
    call_command("generate_dsgvo_package", facility=facility.name, output_dir=str(tmp_path))

    assert isolation and set(isolation) == {"repeatable read"}


def _facility_context():
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('app.current_facility_id', true)")
        return cursor.fetchone()[0]


@pytest.mark.django_db
class TestFacilityContextOfANestedRun:
    """Refs #3317: a transaction-local setting outlives the savepoint of a nested run."""

    @pytest.mark.parametrize("caller_context", ["none", "other facility"])
    def test_the_caller_keeps_its_facility_context(
        self, tmp_path, facility, second_facility, settings_obj, caller_context
    ):
        value = "" if caller_context == "none" else str(second_facility.pk)
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.current_facility_id', %s, true)", [value])
            assert _facility_context() == value

            call_command("generate_dsgvo_package", facility=facility.name, output_dir=str(tmp_path))

            assert _facility_context() == value
        assert len(list(tmp_path.iterdir())) == len(DOCUMENTS)

    def test_the_documents_still_follow_the_facility_of_the_run(self, tmp_path, facility, second_facility):
        Settings.objects.update_or_create(facility=facility, defaults={"feature_time_budget": True})
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.current_facility_id', %s, true)", [str(second_facility.pk)])
            call_command("generate_dsgvo_package", facility=facility.name, output_dir=str(tmp_path))

        written = (tmp_path / "verarbeitungsverzeichnis.md").read_text(encoding="utf-8")
        assert "| Zeitbudget |" in written
