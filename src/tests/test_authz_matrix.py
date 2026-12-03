"""Vertikale AuthZ-Matrix + Vollständigkeits-Gate (Refs #1055).

Soll-Quelle: src/tests/_authz_expectations.py — jeder benannte URL-Pattern
MUSS dort deklariert sein. Das Gate failt in beide Richtungen (Pattern ohne
Eintrag / Eintrag ohne Pattern), damit neue Endpoints eine bewusste
AuthZ-Deklaration erzwingen.
"""

import uuid

import pytest
from django.conf import settings
from django.db import DatabaseError, connection
from django.urls import get_resolver, reverse
from django.urls.resolvers import URLPattern, URLResolver

from tests._authz_expectations import EXPECTATIONS, FREE_TEXT_REVIEW_FIELD_KEY, MUTATION_PROBE_DATA, ROLES
from tests._rbac_helpers import resolve_fixture_kwargs
from tests.e2e import _authz_audit_helpers as helpers

# Django-Admin-Site (obfuskierter Pfad, eigene Permission-Maschinerie,
# abgedeckt durch test_admin_site_permissions.py) und Debug-Toolbar sind
# bewusst nicht Teil der Matrix.
EXCLUDED_NAMESPACES = {"admin", "djdt"}
# Django-i18n-Include (URLResolver auf i18n/); der eigene set_language-Wrapper
# auf i18n/setlang/ ist ein benannter URLPattern und separat deklariert.
EXCLUDED_ROUTE_PREFIXES = ("i18n/",)
# Unbenannte Routen sind nicht vorgesehen; jede neue braucht hier eine Begruendung.
UNNAMED_ALLOWLIST: set[str] = set()

# Frueher stand hier ``LIVE_AUDIT_UNHARVESTED`` — eine benannte Allowlist mit
# den zehn Konfigurations-Fixture-Namen (Dokumentationstyp, Feldvorlage,
# Feldgruppe, Feldbedingung + foreign-Pendants), deren Endpoints der Live-Audit
# (``AUTHZ_AUDIT=1``) nie probte. Mit Refs #1783 sind sie erntbar
# (``_authz_audit_helpers``: ``_CONFIG_DOC_TYPE`` + die drei Kind-Queries,
# ``_ENSURE_CONFIG_CONDITION``), und die Allowlist ist ersatzlos entfallen:
# ``test_every_fixture_reference_is_live_harvestable`` kennt damit KEINE
# Ausnahme mehr. Ein neuer Fixture-Name in der Erwartungs-Tabelle braucht
# seither zwingend einen HARVEST_SQL- oder FOREIGN_ALIASES-Eintrag.


def _referenced_fixture_names():
    """Fixture-Namen aus ``url_kwargs``/``idor`` aller Erwartungen.

    Disambiguierung wie in ``_authz_expectations`` dokumentiert: ein Wert MIT
    Punkt ist ein Fixture-Attributpfad, ein Wert ohne Punkt ein URL-Literal.
    """
    return {
        ref.split(".", 1)[0]
        for exp in EXPECTATIONS
        for pairs in (exp.url_kwargs, exp.idor)
        for _kwarg, ref in pairs
        if "." in ref
    }


def _collect_patterns():
    """Alle URL-Patterns: benannte (Set + Liste, namespace-qualifiziert) + unbenannte Routen."""
    named, unnamed, named_list = set(), set(), []

    def walk(resolver, namespace, prefix):
        for p in resolver.url_patterns:
            route = prefix + str(p.pattern)
            if isinstance(p, URLPattern):
                if p.name:
                    qualified = f"{namespace}:{p.name}" if namespace else p.name
                    named.add(qualified)
                    named_list.append(qualified)
                else:
                    unnamed.add(route)
            elif isinstance(p, URLResolver):
                ns = p.namespace
                if ns in EXCLUDED_NAMESPACES:
                    continue
                if any(route.startswith(x) for x in EXCLUDED_ROUTE_PREFIXES):
                    continue
                child_ns = f"{namespace}:{ns}" if namespace and ns else (ns or namespace)
                walk(p, child_ns, route)

    walk(get_resolver(), None, "")
    return named, unnamed, named_list


class TestCompletenessGate:
    def test_every_named_pattern_is_declared(self):
        named, _, _ = _collect_patterns()
        declared = {e.url_name for e in EXPECTATIONS}
        undeclared = named - declared
        assert not undeclared, f"URL-Patterns ohne AuthZ-Deklaration in _authz_expectations.py: {sorted(undeclared)}"

    def test_every_declaration_has_a_pattern(self):
        named, _, _ = _collect_patterns()
        declared = {e.url_name for e in EXPECTATIONS}
        stale = declared - named
        assert not stale, f"Deklarationen ohne URL-Pattern (Drift): {sorted(stale)}"

    def test_unnamed_patterns_are_allowlisted(self):
        _, unnamed, _ = _collect_patterns()
        unexpected = unnamed - UNNAMED_ALLOWLIST
        assert not unexpected, f"Unbenannte URL-Patterns außerhalb der Allowlist: {sorted(unexpected)}"

    def test_no_duplicate_declarations(self):
        names = [e.url_name for e in EXPECTATIONS]
        dupes = {n for n in names if names.count(n) > 1}
        assert not dupes, f"Doppelte Deklarationen: {sorted(dupes)}"

    def test_gate_detects_missing_declaration(self):
        """Selbsttest: Ein fehlender Eintrag MUSS auffallen (Schutz vor Gate-Bugs)."""
        named, _, _ = _collect_patterns()
        declared = {e.url_name for e in EXPECTATIONS} - {"core:client_detail"}
        assert "core:client_detail" in named - declared, "Gate hat den künstlich entfernten Eintrag nicht bemerkt"

    def test_no_duplicate_url_names_in_urlconf(self):
        """Doppelte URL-Namen kollabieren im Set — reverse() träfe nur eines."""
        _, _, named_list = _collect_patterns()
        dupes = {n for n in named_list if named_list.count(n) > 1}
        assert not dupes, f"Doppelte URL-Namen im URLconf: {sorted(dupes)}"

    def test_every_pk_endpoint_has_idor_probe_or_exemption(self):
        """Jeder Endpoint mit URL-Kwargs braucht eine IDOR-Probe oder begründete Ausnahme."""
        missing = [e.url_name for e in EXPECTATIONS if e.url_kwargs and not e.idor and not e.idor_exempt]
        assert not missing, f"pk-Endpoints ohne IDOR-Probe und ohne begründete Ausnahme: {sorted(missing)}"

    def test_idor_declarations_are_consistent(self):
        """idor und idor_exempt schließen sich aus; idor setzt url_kwargs voraus."""
        both = [e.url_name for e in EXPECTATIONS if e.idor and e.idor_exempt]
        assert not both, f"Einträge mit idor UND idor_exempt (widersprüchlich): {sorted(both)}"
        no_kwargs = [e.url_name for e in EXPECTATIONS if e.idor and not e.url_kwargs]
        assert not no_kwargs, f"Einträge mit idor ohne url_kwargs: {sorted(no_kwargs)}"

    def test_every_fixture_reference_is_live_harvestable(self):
        """Kein Fixture-Name der Erwartungs-Tabelle darf im Live-Audit ins Leere zeigen.

        Refs #1738 (Integrations-Review): ``client_attachment_download`` und
        ``case_attachment_download`` kamen mit vier neuen Fixture-Namen, fuer die
        es in ``tests/e2e/_authz_audit_helpers.py`` weder eine ``HARVEST_SQL``-
        Query noch einen ``FOREIGN_ALIASES``-Eintrag gab. ``_path_for`` liefert
        fuer einen unbekannten Namen ``None``; der Live-Audit schreibt daraufhin
        still eine SETUP-ERROR-Zelle. Die bleibt unter der 10%-Schwelle des
        Struktur-Asserts — die Route war damit **ungeprueft**, ohne dass
        irgendetwas rot wurde.

        Dieser Guard schliesst die Blindstellen-Klasse: jeder Fixture-Name aus
        ``url_kwargs``/``idor`` (Literale ohne Punkt sind keine Fixture-Refs)
        muss entweder direkt geerntet werden oder ueber einen Foreign-Alias
        aufloesbar sein.

        Refs #1783: **ohne Ausnahmeliste.** Die frueher hier abgezogene
        Bestands-Allowlist (zehn Konfigurations-Namen) ist geschlossen; ein
        neuer Name kann sich seither nicht mehr an diesem Guard vorbeimelden.
        """
        referenced = _referenced_fixture_names()
        resolvable = set(helpers.HARVEST_SQL) | set(helpers.FOREIGN_ALIASES)
        missing = referenced - resolvable
        assert not missing, (
            "Fixture-Namen ohne HARVEST_SQL/FOREIGN_ALIASES-Eintrag — der Live-Audit "
            f"wuerde diese Endpoints still als SETUP-ERROR ueberspringen: {sorted(missing)}"
        )

    def test_no_stale_harvest_entries(self):
        """Gegenrichtung: geerntet wird nur, was die Erwartungs-Tabelle nutzt.

        Refs #1783 — an die Stelle der abgeschafften Allowlist tritt der
        Drift-Guard in die andere Richtung: eine ``HARVEST_SQL``-Query ohne
        Abnehmer laeuft in jedem Audit-Lauf mit und verrottet still, wenn ihr
        Endpoint aus der Tabelle faellt.
        """
        referenced = _referenced_fixture_names()
        harvested = set(helpers.HARVEST_SQL) | set(helpers.FOREIGN_ALIASES)
        stale = harvested - referenced
        assert not stale, f"HARVEST_SQL/FOREIGN_ALIASES-Eintraege ohne Abnehmer in EXPECTATIONS: {sorted(stale)}"


@pytest.mark.django_db
class TestLiveAuditHarvestQueriesRunAgainstTheSchema:
    """Die Harvest-Queries laufen sonst NUR im manuellen Live-Audit (Refs #1783).

    Ein Tippfehler in einem Tabellen-/Spaltennamen oder eine Schema-Drift
    (umbenannte Spalte, entfallenes Feld) faellt dort erst Monate spaeter auf —
    und dann als **stille** SETUP-ERROR-Zelle unter der 10%-Schwelle des
    Struktur-Asserts, also genau in der Blindstellen-Klasse, die
    ``test_every_fixture_reference_is_live_harvestable`` schliessen soll. Hier
    laufen sie gegen das echte Testschema; das Ergebnis interessiert nicht, nur
    dass Postgres sie annimmt.

    Die Eltern-Parameter stehen bewusst auf ``None`` (kein Fixture-Setup): eine
    ``= NULL``-Vergleichsklausel ist syntaktisch vollwertig und liefert leer.
    """

    _PARAMS = {"fac": uuid.UUID(int=0), **dict.fromkeys(helpers._CHAINED_PARENTS)}

    def test_every_harvest_query_is_valid_sql(self):
        for name, sql in helpers.HARVEST_SQL.items():
            with connection.cursor() as cursor:
                try:
                    cursor.execute(sql, self._PARAMS)
                    cursor.fetchall()
                except DatabaseError as exc:  # pragma: no cover - Fehlerpfad
                    # Fail-fast: die Transaktion ist nach dem ersten Fehler
                    # ohnehin vergiftet, weitere Queries saehen nur Folgefehler.
                    pytest.fail(f"HARVEST_SQL[{name!r}] laeuft nicht gegen das Schema: {exc}")

    def test_ensure_config_condition_is_valid_sql(self):
        """Der einzige INSERT in ``prepare_audit_objects`` (Refs #1783)."""
        with connection.cursor() as cursor:
            cursor.execute(helpers._ENSURE_CONFIG_CONDITION, self._PARAMS)
            assert cursor.rowcount == 0, "Platzhalter-Facility duerfte keine Bedingung erzeugen"

    def test_ensure_group_and_import_job_are_valid_sql(self):
        """The two remaining INSERTs of ``prepare_audit_objects``."""
        for name in ("_ENSURE_CONFIG_FIELD_GROUP", "_ENSURE_IMPORT_JOB"):
            with connection.cursor() as cursor:
                cursor.execute(getattr(helpers, name), self._PARAMS)
                assert cursor.rowcount == 0, f"{name}: the placeholder facility must not create anything"


@pytest.mark.django_db
class TestPrepareAuditObjectsEnsuresTheAnchors:
    """The live audit only measures import and config cells when objects exist.

    The second facility of the ``medium`` seed uses a package without field
    groups and creates no import job; without these steps ``core:import_*`` and
    the ``config_*`` IDOR cells would stay unmeasured.
    """

    def _prepare(self, facility):
        helpers.prepare_audit_objects(connection, facility.pk)
        return helpers.harvest_ids(connection, facility.pk)

    @staticmethod
    def _trash_anchor(facility, user):
        """Person with the smallest id: preparation step 1 trashes it, not the sample's person."""
        from core.models import Client

        return Client.objects.create(
            id=uuid.UUID(int=0),
            facility=facility,
            contact_stage=Client.ContactStage.IDENTIFIED,
            pseudonym="Trash-01",
            created_by=user,
        )

    def test_creates_one_open_import_job_for_the_facility(self, facility, admin_user):
        from core.models import ImportJob

        ids = self._prepare(facility)
        self._prepare(facility)

        jobs = list(ImportJob.objects.for_facility(facility))
        assert [job.pk for job in jobs] == [ids["import_job"]]
        assert jobs[0].status == ImportJob.Status.UPLOADED
        assert jobs[0].storage_filename == ""
        assert jobs[0].created_by_id == admin_user.pk

    def test_adds_a_field_group_when_the_anchor_has_none(self, facility, sample_event, doc_type_field):
        from core.models import FieldGroup

        assert not FieldGroup.objects.filter(document_type=doc_type_field.document_type).exists()
        ids = self._prepare(facility)
        self._prepare(facility)

        groups = FieldGroup.objects.filter(document_type=doc_type_field.document_type)
        assert [group.pk for group in groups] == [ids["field_group"]]
        assert ids["doc_type_contact"] == doc_type_field.document_type_id
        assert ids["field_condition"] is not None

    def test_case_event_hangs_on_the_harvested_open_case(self, facility, lead_user, case_open, sample_event):
        """``case_remove_event`` binds case AND event in the URL (404 otherwise)."""
        from core.models import Case, Event

        # The event starts on another open case; preparation must re-bind it.
        # The maximal id sorts that case after ``case_open``, so the harvest
        # picks ``case_open`` regardless of the random primary keys.
        other = Case.objects.create(
            id=uuid.UUID(int=2**128 - 1),
            facility=facility,
            client=case_open.client,
            title="Other case",
            status=Case.Status.OPEN,
        )
        Event.objects.filter(pk=sample_event.pk).update(case=other)

        ids = self._prepare(facility)

        assert ids["case_open"] == case_open.pk
        assert ids["case_event"] is not None
        bound = Event.objects.get(pk=ids["case_event"])
        assert bound.case_id == ids["case_open"]
        assert bound.created_by_id == lead_user.pk

    def test_sample_event_carries_the_reviewed_free_text(
        self, facility, admin_user, lead_user, sample_event, authz_attachment
    ):
        """``free_text_review_target`` reads one field of ``sample_event`` (Refs #3121).

        The review view answers 404 when that field is blank. The seed fills it
        on only part of the events, so the old pick (attachment first, then the
        random primary key) produced four false findings in about four runs of
        ten. Here an event without the text sorts first and holds the
        attachment, which is exactly what the old pick preferred.
        """
        from core.models import Attachment, Client, Event
        from core.services.free_text_review import get_entry

        # The review hides events of trashed persons, so an event with text of
        # the person trashed in preparation step 1 must lose too.
        trashed = self._trash_anchor(facility, lead_user)
        Event.objects.create(
            id=uuid.UUID(int=2),
            facility=facility,
            client=trashed,
            document_type=sample_event.document_type,
            occurred_at=sample_event.occurred_at,
            data_json={"dauer": 5, FREE_TEXT_REVIEW_FIELD_KEY: "Text of a trashed person"},
            created_by=lead_user,
        )
        bare = Event.objects.create(
            id=uuid.UUID(int=1),
            facility=facility,
            document_type=sample_event.document_type,
            occurred_at=sample_event.occurred_at,
            data_json={"dauer": 5},
            created_by=lead_user,
        )
        Attachment.objects.filter(pk=authz_attachment.pk).update(event=bare)

        ids = self._prepare(facility)
        self._prepare(facility)

        assert Client.objects.get(pk=trashed.pk).is_deleted
        assert ids["sample_event"] == sample_event.pk
        # attachment_download combines both ids; they must stay on one event.
        assert Attachment.objects.get(pk=ids["authz_attachment"]).event_id == sample_event.pk
        assert Event.objects.get(pk=sample_event.pk).created_by_id == lead_user.pk
        for user in (admin_user, lead_user):
            entry = get_entry(facility, user, "Event", ids["sample_event"], FREE_TEXT_REVIEW_FIELD_KEY)
            assert entry.text == "Testnotiz"

    def test_missing_review_text_stops_the_harvest_with_a_clear_message(self, facility, lead_user, sample_event):
        """Without a fitting event the audit stops instead of reporting false 404 findings."""
        from core.models import Event

        self._trash_anchor(facility, lead_user)
        Event.objects.filter(pk=sample_event.pk).update(data_json={"dauer": 15, FREE_TEXT_REVIEW_FIELD_KEY: "  "})

        ids = self._prepare(facility)

        assert ids["sample_event"] is None
        with pytest.raises(RuntimeError, match=f"sample_event.*{FREE_TEXT_REVIEW_FIELD_KEY}"):
            helpers.require_audit_samples(ids, facility.pk)

    def test_harvested_samples_pass_the_check(self, facility, lead_user, sample_event, sample_workitem):
        self._trash_anchor(facility, lead_user)
        ids = self._prepare(facility)

        assert helpers.require_audit_samples(ids, facility.pk) is None

    def test_unreadable_work_items_stop_the_harvest_with_a_clear_message(self, facility, lead_user, sample_workitem):
        from core.models import Client

        Client.objects.filter(pk=sample_workitem.client_id).update(is_active=False)

        ids = self._prepare(facility)

        assert ids["sample_workitem"] is None
        with pytest.raises(RuntimeError, match="sample_workitem.*workitem_update"):
            helpers.require_audit_samples(ids, facility.pk)

    def test_sample_workitem_hangs_on_a_readable_person(self, facility, lead_user, client_identified, sample_workitem):
        """The work item views read through ``workitems_for_read``; a pick on an unreadable person means 404s."""
        from core.models import Client, WorkItem
        from core.services.workitem_visibility import workitems_for_read

        trashed = self._trash_anchor(facility, lead_user)
        inactive = Client.objects.create(
            id=uuid.UUID(int=5),
            facility=facility,
            contact_stage=Client.ContactStage.IDENTIFIED,
            pseudonym="Inactive-01",
            is_active=False,
            created_by=lead_user,
        )
        unreadable = []
        for number, owner in ((1, trashed), (2, inactive)):
            unreadable.append(
                WorkItem.objects.create(
                    id=uuid.UUID(int=number),
                    facility=facility,
                    client=owner,
                    created_by=sample_workitem.created_by,
                    item_type=WorkItem.ItemType.TASK,
                    status=WorkItem.Status.OPEN,
                    title=f"Unreadable {number}",
                )
            )

        ids = self._prepare(facility)
        self._prepare(facility)

        assert Client.objects.get(pk=trashed.pk).is_deleted
        assert ids["sample_workitem"] == sample_workitem.pk
        assert workitems_for_read(facility).filter(pk=ids["sample_workitem"]).exists()
        picked = WorkItem.objects.get(pk=sample_workitem.pk)
        assert picked.created_by_id == lead_user.pk
        assert picked.assigned_to_id is None
        # Step 5 must not rewrite a work item the audit will not use.
        for item in unreadable:
            assert WorkItem.objects.get(pk=item.pk).created_by_id == sample_workitem.created_by_id

    def test_keeps_an_existing_field_group(self, facility, sample_event, doc_type_field, field_group):
        from core.models import FieldGroup

        ids = self._prepare(facility)

        assert list(FieldGroup.objects.filter(document_type=field_group.document_type)) == [field_group]
        assert ids["field_group"] == field_group.pk


class TestAuditReportPath:
    """Report-name selection of the live audit (the writer is covered below)."""

    def test_default_is_dated_next_to_the_archived_audits(self, monkeypatch, tmp_path):
        import datetime

        monkeypatch.delenv(helpers.REPORT_PATH_ENV, raising=False)
        monkeypatch.setattr(helpers, "REPORT_DIR", tmp_path)

        path = helpers.report_path(datetime.date(2026, 10, 10))

        assert path == tmp_path / "2026-10-10-live-authz-matrix.md"

    def test_existing_report_is_never_reused(self, monkeypatch, tmp_path):
        import datetime

        monkeypatch.delenv(helpers.REPORT_PATH_ENV, raising=False)
        monkeypatch.setattr(helpers, "REPORT_DIR", tmp_path)
        day = datetime.date(2026, 10, 10)
        (tmp_path / "2026-10-10-live-authz-matrix.md").write_text("kept", encoding="utf-8")

        first = helpers.report_path(day)
        first.write_text("also kept", encoding="utf-8")
        second = helpers.report_path(day)

        assert first == tmp_path / "2026-10-10-live-authz-matrix-2.md"
        assert second == tmp_path / "2026-10-10-live-authz-matrix-3.md"

    def test_environment_variable_sets_the_target(self, monkeypatch, tmp_path):
        target = tmp_path / "custom.md"
        monkeypatch.setenv(helpers.REPORT_PATH_ENV, str(target))

        assert helpers.report_path() == target


_META = {"date": "2026-10-10", "commit": "abc1234"}


class TestAuditReportWriterNeverOverwrites:
    """``write_report`` keeps every existing file byte for byte (default, env, direct)."""

    def test_default_name_skips_existing_dated_reports(self, monkeypatch, tmp_path):
        import datetime

        monkeypatch.delenv(helpers.REPORT_PATH_ENV, raising=False)
        monkeypatch.setattr(helpers, "REPORT_DIR", tmp_path)
        day = datetime.date.today().isoformat()
        first = tmp_path / f"{day}-live-authz-matrix.md"
        second = tmp_path / f"{day}-live-authz-matrix-2.md"
        first.write_text("evidence one", encoding="utf-8")
        second.write_text("evidence two", encoding="utf-8")

        written = helpers.write_report([], [], _META)

        assert written == tmp_path / f"{day}-live-authz-matrix-3.md"
        assert written.read_text(encoding="utf-8").startswith("# ")
        assert first.read_text(encoding="utf-8") == "evidence one"
        assert second.read_text(encoding="utf-8") == "evidence two"

    def test_default_name_retries_when_the_target_appears_after_selection(self, monkeypatch, tmp_path):
        import datetime

        monkeypatch.delenv(helpers.REPORT_PATH_ENV, raising=False)
        monkeypatch.setattr(helpers, "REPORT_DIR", tmp_path)
        day = datetime.date.today().isoformat()
        raced = tmp_path / f"{day}-live-authz-matrix.md"
        select = helpers.report_path
        selections = []

        def racing_select(*args, **kwargs):
            candidate = select(*args, **kwargs)
            if not selections:
                # Another run claims the name between selection and writing.
                raced.write_text("concurrent evidence", encoding="utf-8")
            selections.append(candidate)
            return candidate

        monkeypatch.setattr(helpers, "report_path", racing_select)

        written = helpers.write_report([], [], _META)

        assert selections[0] == raced
        assert written == tmp_path / f"{day}-live-authz-matrix-2.md"
        assert raced.read_text(encoding="utf-8") == "concurrent evidence"

    def test_existing_environment_target_is_refused(self, monkeypatch, tmp_path):
        target = tmp_path / "pinned.md"
        target.write_text("pinned evidence", encoding="utf-8")
        monkeypatch.setenv(helpers.REPORT_PATH_ENV, str(target))

        with pytest.raises(FileExistsError, match="pinned.md"):
            helpers.write_report([], [], _META)

        assert target.read_text(encoding="utf-8") == "pinned evidence"

    def test_existing_direct_target_is_refused(self, monkeypatch, tmp_path):
        monkeypatch.delenv(helpers.REPORT_PATH_ENV, raising=False)
        target = tmp_path / "direct.md"
        target.write_text("direct evidence", encoding="utf-8")

        with pytest.raises(FileExistsError, match="direct.md"):
            helpers.write_report([], [], _META, path=target)

        assert target.read_text(encoding="utf-8") == "direct evidence"

    def test_missing_environment_target_is_created_with_its_parents(self, monkeypatch, tmp_path):
        target = tmp_path / "nested" / "fresh.md"
        monkeypatch.setenv(helpers.REPORT_PATH_ENV, str(target))

        written = helpers.write_report([], [], _META)

        assert written == target
        assert target.read_text(encoding="utf-8").startswith("# ")


# ---- Vertikale Matrix: Endpoint × Methode × Akteur (Test-Client) ----------

LOGIN_PATH = settings.LOGIN_URL
ACTORS = (*ROLES, "anonymous")

# Bekannte, als Issue dokumentierte Lücken: Zelle → Begründung mit Issue-Ref.
# Format: ("core:foo", "POST", "assistant"): "200 statt 403 — Issue #XXXX"
KNOWN_GAPS: dict[tuple[str, str, str], str] = {}


def test_known_gaps_reference_existing_cells():
    """Tippfehler in KNOWN_GAPS-Keys dürfen nicht lautlos ins Leere zeigen."""
    valid = {(exp.url_name, method, actor) for exp in EXPECTATIONS for method, _ in exp.methods for actor in ACTORS}
    stray = set(KNOWN_GAPS) - valid
    assert not stray, f"KNOWN_GAPS-Einträge ohne Matrix-Zelle: {sorted(stray)}"


def _cells():
    """Generiert je Tabellen-Zeile × Methode × Akteur einen Test-Parameter."""
    for exp in EXPECTATIONS:
        for method, allowed in exp.methods:
            for actor in ACTORS:
                marks = []
                if (exp.url_name, method, actor) in KNOWN_GAPS:
                    marks.append(pytest.mark.xfail(reason=KNOWN_GAPS[(exp.url_name, method, actor)], strict=True))
                yield pytest.param(
                    exp,
                    method,
                    allowed,
                    actor,
                    id=f"{exp.url_name}-{method}-{actor}",
                    marks=marks,
                )


@pytest.mark.django_db
@pytest.mark.parametrize("exp,method,allowed,actor", list(_cells()))
def test_authz_cell(client, exp, method, allowed, actor, request):
    """Eine Matrix-Zelle: erlaubt = kein 403/404/Login-Redirect, verboten = 403/404."""
    kwargs = resolve_fixture_kwargs(exp.url_kwargs, request)
    url = reverse(exp.url_name, kwargs=kwargs or None)
    if actor != "anonymous":
        # Lazy: anonyme Zellen brauchen keine fünf User-Objekte.
        users = request.getfixturevalue("matrix_users")
        client.force_login(users[actor])

    data = MUTATION_PROBE_DATA.get(exp.url_name, {}) if method == "POST" else {}
    response = getattr(client, method.lower())(url, data)
    status = response.status_code
    location = getattr(response, "url", "")

    if actor == "anonymous":
        if exp.anonymous_ok:
            assert status < 500, f"{url}: anonym (anonymous_ok) erwartet <500, bekam {status}"
        else:
            assert status == 302 and location.startswith(LOGIN_PATH), (
                f"{url}: anonym erwartet Login-Redirect, bekam {status} {location}"
            )
        return

    if actor in allowed:
        allowed_here = (status not in (403, 404)) or (status in exp.extra_ok)
        assert allowed_here, f"{url}: {actor} erwartet Zugriff, bekam {status}"
        assert status < 500, f"{url}: {actor} erhielt Serverfehler {status}"
        if status == 302:
            # Ein echter Auth-Bounce (redirect_to_login) trägt immer ?next=…;
            # ein nacktes /login/ ist z. B. der legitime Logout-Redirect
            # (LOGOUT_REDIRECT_URL) und kein Berechtigungsproblem.
            assert not location.startswith(f"{LOGIN_PATH}?next="), f"{url}: {actor} wurde zum Login umgeleitet"
    else:
        assert status in (403, 404), f"{url}: {actor} erwartet 403/404, bekam {status} {location}"


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["facility_admin", "lead", "staff", "assistant"])
@pytest.mark.parametrize("route", ["detail", "edit", "load"])
def test_personal_filter_owner_access_for_each_facility_role(client, facility, matrix_users, role, route):
    from core.services.saved_list_filters import mutate_saved_filter

    user = matrix_users[role]
    saved = mutate_saved_filter(
        facility, user, "events", "create", name="Owned filter", definition={"version": 1, "params": {}, "fields": []}
    )
    client.force_login(user)
    url = reverse("core:saved_filter_" + route, kwargs={"list_kind": "events", "pk": saved.pk})
    assert client.get(url).status_code == (302 if route == "load" else 200)
    if route != "load":
        operation = "rename" if route == "detail" else "overwrite"
        assert client.post(url, {"operation": operation}).status_code == 200
        saved.refresh_from_db()
        assert saved.revision == 1


@pytest.mark.django_db
def test_live_audit_saved_filter_anchor_is_owned_and_idempotent(facility, admin_user):
    from core.models import SavedListFilter
    from tests.e2e._authz_audit_owner_files import ensure_saved_filters

    assert ensure_saved_filters() == 1
    assert ensure_saved_filters() == 0
    saved = SavedListFilter.objects.get(facility=facility, owner=admin_user)
    assert saved.list_kind == "events"
    with connection.cursor() as cursor:
        cursor.execute(helpers.HARVEST_SQL["authz_saved_filter"], {"fac": facility.pk})
        assert cursor.fetchone()[0] == saved.pk


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["facility_admin", "lead", "staff", "assistant"])
@pytest.mark.parametrize("kind", ["events", "clients", "cases"])
@pytest.mark.parametrize("route", ["list_columns", "saved_filter_manage", "saved_filter_create"])
def test_personal_list_role_scope_depends_on_list_kind(client, matrix_users, role, kind, route):
    client.force_login(matrix_users[role])
    response = client.get(reverse("core:" + route, kwargs={"list_kind": kind}))
    assert response.status_code == (403 if role == "assistant" and kind == "cases" else 200)
