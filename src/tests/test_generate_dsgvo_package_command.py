"""Tests für den management-command `generate_dsgvo_package`.

Every run writes its documents into a new package directory below the output
directory (Refs #3366). An unknown facility name raises ``CommandError``.
"""

import errno
import re
from pathlib import Path
from unittest.mock import Mock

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


def _packages(output_dir):
    """The visible package directories, oldest first for one facility."""
    return sorted(path for path in output_dir.iterdir() if path.name.startswith("gdpr-package-"))


def _only_package(output_dir):
    """The one package a single run leaves behind, with nothing next to it."""
    (package,) = output_dir.iterdir()
    assert _packages(output_dir) == [package]
    return package


def _generate(facility, output_dir):
    call_command("generate_dsgvo_package", facility=facility.name, output_dir=str(output_dir))


def _tree(directory):
    """Every path below ``directory``, hidden ones included, with the bytes of the files."""
    return {
        str(path.relative_to(directory)): path.read_bytes() if path.is_file() else None for path in directory.rglob("*")
    }


@pytest.mark.django_db
class TestGenerateDsgvoPackageCommand:
    def test_writes_all_documents_to_output_dir(self, tmp_path, facility, settings_obj):
        """Command erzeugt für jedes slug in DOCUMENTS eine Datei im Paket."""
        call_command(
            "generate_dsgvo_package",
            facility=facility.name,
            output_dir=str(tmp_path),
        )

        # Jedes Slug aus DOCUMENTS produziert genau eine Datei.
        package = _only_package(tmp_path)
        files = sorted(p.name for p in package.iterdir())
        assert len(files) == len(DOCUMENTS), f"Erwartet: {len(DOCUMENTS)} Dateien, erhalten: {len(files)} ({files})"

        # Alle Dateien sind Markdown und nicht leer.
        for path in package.iterdir():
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
        any_contains = any(facility.name in p.read_text(encoding="utf-8") for p in _only_package(tmp_path).iterdir())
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
        assert list(_only_package(target).iterdir()), "Output-Dir wurde angelegt, aber keine Dateien erzeugt"

    def test_a_second_run_adds_its_own_package(self, tmp_path, facility, settings_obj):
        """Refs #3366: a run no longer overwrites the files of an earlier one; the newer package sorts last."""
        _generate(facility, tmp_path)
        first = _only_package(tmp_path)
        before = _tree(first)
        Settings.objects.filter(facility=facility).update(retention_anonymous_days=33)

        _generate(facility, tmp_path)

        packages = _packages(tmp_path)
        assert len(packages) == 2
        assert packages[0] == first
        assert _tree(first) == before
        assert _tree(packages[1]).keys() == before.keys()
        assert (packages[1] / "dsfa.md").read_bytes() != before["dsfa.md"]

    def test_the_output_names_the_package_directory(self, tmp_path, capsys, facility, settings_obj):
        _generate(facility, tmp_path)

        assert f"{len(DOCUMENTS)} documents generated in {_only_package(tmp_path)}\n" in capsys.readouterr().out


@pytest.mark.django_db
class TestPackageAppearsAsAWhole:
    """Refs #3366: a package becomes visible with its last document or not at all."""

    @pytest.fixture
    def fail_at(self, monkeypatch):
        """Break off the write of the n-th document after half of its text."""
        write_text = Path.write_text

        def install(position, error):
            writes = []

            def failing(path, data, *args, **kwargs):
                writes.append(path.name)
                if len(writes) == position:
                    write_text(path, data[: len(data) // 2], *args, **kwargs)
                    raise error
                return write_text(path, data, *args, **kwargs)

            monkeypatch.setattr(Path, "write_text", failing)
            return writes

        return install

    @pytest.mark.parametrize("position", range(1, len(DOCUMENTS) + 1))
    def test_a_failed_write_leaves_the_existing_package_and_no_rest(
        self, tmp_path, facility, settings_obj, fail_at, position
    ):
        _generate(facility, tmp_path)
        before = _tree(tmp_path)
        Settings.objects.filter(facility=facility).update(retention_anonymous_days=33)
        writes = fail_at(position, OSError(errno.ENOSPC, "No space left on device"))

        with pytest.raises(CommandError, match="No package written to .*No space left on device"):
            _generate(facility, tmp_path)

        assert len(writes) == position
        assert _tree(tmp_path) == before

    def test_an_interrupted_run_leaves_no_rest(self, tmp_path, facility, settings_obj, fail_at):
        fail_at(3, KeyboardInterrupt())

        with pytest.raises(KeyboardInterrupt):
            _generate(facility, tmp_path)

        assert _tree(tmp_path) == {}

    def test_a_failed_rename_leaves_no_rest(self, tmp_path, monkeypatch, facility, settings_obj):
        def failing(path, target):
            raise OSError(errno.EIO, "Input/output error")

        monkeypatch.setattr(Path, "rename", failing)

        with pytest.raises(CommandError, match="Input/output error"):
            _generate(facility, tmp_path)

        assert _tree(tmp_path) == {}

    def test_nothing_is_visible_while_the_documents_are_written(self, tmp_path, monkeypatch, facility, settings_obj):
        write_text = Path.write_text
        visible = []

        def observed(path, *args, **kwargs):
            result = write_text(path, *args, **kwargs)
            visible.append([entry.name for entry in tmp_path.iterdir() if not entry.name.startswith(".")])
            return result

        monkeypatch.setattr(Path, "write_text", observed)
        _generate(facility, tmp_path)

        assert visible == [[]] * len(DOCUMENTS)
        assert len(list(_only_package(tmp_path).iterdir())) == len(DOCUMENTS)


@pytest.mark.django_db
class TestRunsInOneOutputDirectory:
    """Refs #3366: runs that share an output directory never share a package."""

    @staticmethod
    def _run_inside(monkeypatch, position, action):
        """Call ``action`` once, after the n-th document of the outer run is written."""
        write_text = Path.write_text
        writes = []

        def interleaved(path, *args, **kwargs):
            result = write_text(path, *args, **kwargs)
            writes.append(path.name)
            if len(writes) == position:
                action()
            return result

        monkeypatch.setattr(Path, "write_text", interleaved)

    @pytest.mark.parametrize("position", [1, 4, len(DOCUMENTS)])
    @pytest.mark.parametrize(
        "names",
        [
            ("Café Süd", "Cafe Sud"),
            ("../Haus: Nord/Ost", "Haus Nord Ost"),
            ("Приют", "避难所"),
            ("a" * 199 + "b", "a" * 199 + "c"),
        ],
        ids=["accents", "separators", "no latin letters", "long names"],
    )
    def test_overlapping_runs_of_two_facilities_do_not_mix(
        self, tmp_path, monkeypatch, midday_clock, facility, second_facility, names, position
    ):
        for target, name, days in zip((facility, second_facility), names, (31, 62), strict=True):
            target.name = name
            target.save()
            Settings.objects.update_or_create(facility=target, defaults={"retention_anonymous_days": days})
        expected = {
            target.pk: {
                filename: _body_and_hash(content)
                for content, filename in (render_document(slug, target) for slug in DOCUMENTS)
            }
            for target in (facility, second_facility)
        }

        self._run_inside(monkeypatch, position, lambda: _generate(second_facility, tmp_path))
        _generate(facility, tmp_path)

        packages = _packages(tmp_path)
        assert sorted(tmp_path.iterdir()) == packages
        assert len(packages) == 2
        for target in (facility, second_facility):
            (package,) = [path for path in packages if str(target.pk) in path.name]
            written = {path.name: _body_and_hash(path.read_text(encoding="utf-8")) for path in package.iterdir()}
            assert written == expected[target.pk]

    def test_overlapping_runs_of_one_facility_give_two_whole_packages(
        self, tmp_path, monkeypatch, facility, settings_obj
    ):
        def change_and_run():
            Settings.objects.filter(facility=facility).update(retention_anonymous_days=33)
            _generate(facility, tmp_path)

        self._run_inside(monkeypatch, 4, change_and_run)
        _generate(facility, tmp_path)

        packages = _packages(tmp_path)
        assert sorted(tmp_path.iterdir()) == packages
        hashes = [
            {_body_and_hash(path.read_text(encoding="utf-8"))[1] for path in package.iterdir()} for package in packages
        ]
        assert [len(list(package.iterdir())) for package in packages] == [len(DOCUMENTS)] * 2
        assert [len(found) for found in hashes] == [1, 1]
        assert hashes[0] != hashes[1]


@pytest.mark.django_db
class TestForeignFilesStay:
    """Refs #3366: the command neither overwrites nor deletes what it did not create in this run."""

    def test_loose_documents_and_other_entries_stay(self, tmp_path, facility, settings_obj):
        # Earlier versions wrote the documents directly here; operators complete them by hand.
        (tmp_path / "dsfa.md").write_text("Von Hand ergänzt", encoding="utf-8")
        (tmp_path / "gdpr-package-notes").mkdir()
        (tmp_path / "gdpr-package-notes" / "toms.md").write_text("Notiz", encoding="utf-8")
        before = _tree(tmp_path)

        _generate(facility, tmp_path)

        after = _tree(tmp_path)
        assert {path: after.get(path) for path in before} == before
        assert len(_packages(tmp_path)) == 2

    @pytest.mark.parametrize("taken", ["package", "package file", "partial directory"])
    def test_a_taken_name_aborts_the_run(self, tmp_path, midday_clock, facility, settings_obj, taken):
        """With the clock pinned, the second run asks for the names of the first one."""
        _generate(facility, tmp_path)
        package = _only_package(tmp_path)
        if taken == "package":
            (package / "notes.txt").write_text("Notiz", encoding="utf-8")
        else:
            for path in package.iterdir():
                path.unlink()
            package.rmdir()
            if taken == "package file":
                package.write_text("Notiz", encoding="utf-8")
            else:
                partial = tmp_path / f".{package.name}.partial"
                partial.mkdir()
                (partial / "notes.txt").write_text("Notiz", encoding="utf-8")
        before = _tree(tmp_path)

        with pytest.raises(CommandError, match="No package written to"):
            _generate(facility, tmp_path)

        assert _tree(tmp_path) == before

    def test_an_empty_directory_of_the_package_name_is_replaced(self, tmp_path, midday_clock, facility, settings_obj):
        """Nothing gets lost: the empty directory becomes the package."""
        _generate(facility, tmp_path)
        package = _only_package(tmp_path)
        for path in package.iterdir():
            path.unlink()

        _generate(facility, tmp_path)

        assert _only_package(tmp_path) == package
        assert len(list(package.iterdir())) == len(DOCUMENTS)

    def test_leftovers_of_a_run_without_cleanup_stay(self, tmp_path, monkeypatch, facility, settings_obj):
        """A killed process cannot clean up: its partial directory and new parents stay, also after later runs."""
        output_dir = tmp_path / "new" / "packages"
        with monkeypatch.context() as patched:
            patched.setattr(command_module.shutil, "rmtree", lambda *args, **kwargs: None)
            patched.setattr(Path, "rename", Mock(side_effect=OSError(errno.EIO, "Input/output error")))
            with pytest.raises(CommandError, match="Input/output error"):
                _generate(facility, output_dir)
        (partial,) = output_dir.iterdir()
        assert partial.name.startswith(".gdpr-package-") and partial.name.endswith(".partial")
        before = _tree(output_dir)

        _generate(facility, output_dir)

        after = _tree(output_dir)
        assert {path: after.get(path) for path in before} == before
        assert len(_packages(output_dir)) == 1

    def test_a_failed_run_leaves_the_output_directory_it_created(self, tmp_path, monkeypatch, facility, settings_obj):
        output_dir = tmp_path / "new" / "packages"
        monkeypatch.setattr(Path, "rename", Mock(side_effect=OSError(errno.EIO, "Input/output error")))

        with pytest.raises(CommandError, match="Input/output error"):
            _generate(facility, output_dir)

        assert _tree(tmp_path) == {"new": None, "new/packages": None}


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

            written = {
                path.name: _body_and_hash(path.read_text(encoding="utf-8"))
                for path in _only_package(output_dir).iterdir()
            }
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

            written = {
                path.name: _body_and_hash(path.read_text(encoding="utf-8"))
                for path in _only_package(output_dir).iterdir()
            }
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

        written = {
            path.name: _body_and_hash(path.read_text(encoding="utf-8")) for path in _only_package(tmp_path).iterdir()
        }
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
        assert len(list(_only_package(tmp_path).iterdir())) == len(DOCUMENTS)

    def test_the_settings_are_read_by_one_statement(self, tmp_path, facility, settings_obj):
        """Documents and hash take every settings value from the statement that reads the stored records."""
        with CaptureQueriesContext(connection) as queries:
            call_command("generate_dsgvo_package", facility=facility.name, output_dir=str(tmp_path))

        settings_reads = [query["sql"] for query in queries.captured_queries if "core_settings" in query["sql"]]
        assert len(settings_reads) == 1, settings_reads
        assert "EXISTS" in settings_reads[0]
        assert len(list(_only_package(tmp_path).iterdir())) == len(DOCUMENTS)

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
        assert len(list(_only_package(tmp_path).iterdir())) == len(DOCUMENTS)

    def test_the_documents_still_follow_the_facility_of_the_run(self, tmp_path, facility, second_facility):
        Settings.objects.update_or_create(facility=facility, defaults={"feature_time_budget": True})
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.current_facility_id', %s, true)", [str(second_facility.pk)])
            call_command("generate_dsgvo_package", facility=facility.name, output_dir=str(tmp_path))

        written = (_only_package(tmp_path) / "verarbeitungsverzeichnis.md").read_text(encoding="utf-8")
        assert "| Zeitbudget |" in written
