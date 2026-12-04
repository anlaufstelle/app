"""DSGVO-Regressionstests fuer beide Soft-Delete-Pfade (Refs #714).

Sowohl der manuelle ``soft_delete_event``-Pfad als auch der
automatische ``retention._soft_delete_events``-Pfad muessen identische
redaktierte EventHistory(DELETE)-Eintraege schreiben — kein Klartext
in JSONB persistieren, weil EventHistory append-only ist.
"""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from core.models import (
    Attachment,
    AuditLog,
    DocumentType,
    Event,
    EventHistory,
    FieldTemplate,
    RetentionProposal,
    Settings,
)
from core.retention import enforcement as enforcement_mod
from core.retention.enforcement import _soft_delete_events
from core.retention.legal_holds import create_hold_for_target
from core.retention.proposals import approve_proposal, create_proposals_for_facility
from core.services.events import build_redacted_delete_history, soft_delete_event
from core.services.file_vault import store_encrypted_file
from core.services.file_vault.storage import get_attachment_path
from tests._retention_approval_helpers import prime_first_approval

# Minimal gueltiges PDF, das die libmagic-Pruefung in ``store_encrypted_file`` passiert.
PDF_HEADER = (
    b"%PDF-1.4\n"
    b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Count 0/Kids[]>>endobj\n"
    b"xref\n0 3\n0000000000 65535 f\n"
    b"trailer<</Size 3/Root 1 0 R>>\n"
    b"startxref\n9\n%%EOF\n"
)


@pytest.fixture
def normal_doc_type(facility):
    return DocumentType.objects.create(
        facility=facility,
        name="Kontakt",
        sensitivity=DocumentType.Sensitivity.NORMAL,
    )


@pytest.fixture
def event_with_pii(facility, normal_doc_type, admin_user, client_identified):
    return Event.objects.create(
        facility=facility,
        document_type=normal_doc_type,
        client=client_identified,
        occurred_at=timezone.now() - timedelta(days=200),
        data_json={
            "freitext": "psychische Krise, hat konsumiert",
            "ort": "Cafe X",
            "intervention": "Krisengespraech 30 min",
        },
        created_by=admin_user,
    )


@pytest.mark.django_db
class TestBuildRedactedDeleteHistory:
    """Helper baut nur Slugs in {_redacted: True, fields: [...]}."""

    def test_redacted_payload_contains_no_values(self, event_with_pii):
        payload = build_redacted_delete_history(event_with_pii)
        assert payload["_redacted"] is True
        assert sorted(payload["fields"]) == sorted(["freitext", "ort", "intervention"])
        # Ein einziger zusaetzlicher Test, der explizit die Klartext-Werte
        # negativ pruefen koennte: alle dict-Repr-Strings duerfen die
        # Originalwerte nicht enthalten.
        repr_str = str(payload)
        assert "psychische Krise" not in repr_str
        assert "Cafe X" not in repr_str
        assert "Krisengespraech" not in repr_str

    def test_empty_data_json_yields_empty_fields(self, facility, normal_doc_type, admin_user):
        event = Event.objects.create(
            facility=facility,
            document_type=normal_doc_type,
            occurred_at=timezone.now(),
            data_json={},
            created_by=admin_user,
        )
        payload = build_redacted_delete_history(event)
        assert payload == {"_redacted": True, "fields": []}


@pytest.mark.django_db
class TestSoftDeleteEventRedacts:
    """Der manuelle Loesch-Pfad redaktiert (war schon so, Regression-Schutz)."""

    def test_manual_soft_delete_writes_redacted_history(self, event_with_pii, admin_user):
        # Refs #1935: Retention-Festschreibung — soft_delete_event() darf den
        # persistenten Idempotenz-Backstop nicht mit abraeumen.
        event_with_pii.idempotency_key = "residueprobe-softdelete-key"
        event_with_pii.idempotency_payload_hash = "a" * 64
        event_with_pii.save(update_fields=["idempotency_key", "idempotency_payload_hash"])

        soft_delete_event(event_with_pii, admin_user)
        history = EventHistory.objects.filter(event=event_with_pii, action=EventHistory.Action.DELETE).first()
        assert history is not None
        assert history.data_before == {
            "_redacted": True,
            "fields": ["freitext", "ort", "intervention"],
        } or (
            history.data_before["_redacted"] is True
            and sorted(history.data_before["fields"]) == sorted(["freitext", "ort", "intervention"])
        )
        # Klartext darf nirgends in der EventHistory landen.
        assert "psychische Krise" not in str(history.data_before)

        event_with_pii.refresh_from_db()
        assert event_with_pii.idempotency_key == "residueprobe-softdelete-key"
        assert event_with_pii.idempotency_payload_hash == "a" * 64


@pytest.mark.django_db
class TestRetentionSoftDeleteRedacts:
    """Der automatische Retention-Pfad redaktiert ebenfalls — fix Refs #714."""

    def test_retention_soft_delete_writes_redacted_history(self, event_with_pii, facility):
        qs = Event.objects.filter(pk=event_with_pii.pk)
        _soft_delete_events(qs, facility, category="anonymous", retention_days=90)

        history = EventHistory.objects.filter(event=event_with_pii, action=EventHistory.Action.DELETE).first()
        assert history is not None
        assert history.data_before["_redacted"] is True
        assert sorted(history.data_before["fields"]) == sorted(["freitext", "ort", "intervention"])

        # Klartext-Werte duerfen NICHT in der EventHistory landen.
        repr_str = str(history.data_before)
        assert "psychische Krise" not in repr_str
        assert "Cafe X" not in repr_str
        assert "Krisengespraech" not in repr_str

    def test_retention_soft_delete_clears_search_text(self, event_with_pii, facility):
        # Refs #1092: ``_soft_delete_events`` muss ``search_text`` in
        # ``update_fields`` aufnehmen, sonst persistiert Django den vom
        # ``pre_save``-Signal geleerten Wert nicht und der Klartext-PII bleibt
        # in der search_text-Spalte stehen (DSGVO-Residue).
        #
        # search_text deterministisch befuellen, ohne Slug-Mechanik: ``.update()``
        # umgeht das pre_save-Signal und schreibt echten Klartext in die Spalte —
        # genau die Residue, die der Soft-Delete tilgen muss (Stil analog
        # test_client_anonymize_characterization.py).
        Event.objects.filter(pk=event_with_pii.pk).update(search_text="Klartext-Krise")

        qs = Event.objects.filter(pk=event_with_pii.pk)
        _soft_delete_events(qs, facility, category="anonymous", retention_days=90)

        event_with_pii.refresh_from_db()
        assert event_with_pii.is_deleted is True
        assert event_with_pii.data_json == {}
        assert event_with_pii.search_text == ""

    def test_retention_soft_delete_includes_field_metadata(self, event_with_pii, facility):
        # Refs #714: bisheriger Retention-Pfad schrieb kein field_metadata,
        # was die Audit-Spur beim Restore unvollstaendig machte. Jetzt
        # konsistent mit soft_delete_event.
        qs = Event.objects.filter(pk=event_with_pii.pk)
        _soft_delete_events(qs, facility, category="anonymous", retention_days=90)
        history = EventHistory.objects.filter(event=event_with_pii, action=EventHistory.Action.DELETE).first()
        assert history is not None
        assert isinstance(history.field_metadata, dict)


@pytest.mark.django_db
class TestRetentionSoftDeleteAtomicOnCrash:
    """Refs #1344: Ein Crash mitten im Loesch-Loop darf keine
    DSGVO-Nachweisluecke hinterlassen.

    Frueher wurden Events einzeln geleert, die ``EventHistory``-Zeilen aber
    erst NACH der Schleife gesammelt per ``bulk_create`` geschrieben. Bricht
    der Lauf mitten drin ab, bleiben geleerte Events OHNE DELETE-Nachweis
    zurueck (und Re-Runs ueberspringen sie wegen ``is_deleted``-Filter).
    Der Fix macht jedes Event atomar: geleert genau dann, wenn seine
    ``EventHistory(DELETE)``-Zeile committet ist.
    """

    def _make_event(self, facility, doc_type, admin_user, client_identified, occurred_at):
        return Event.objects.create(
            facility=facility,
            document_type=doc_type,
            client=client_identified,
            occurred_at=occurred_at,
            data_json={"freitext": "sensibler Klartext", "ort": "Ort X"},
            created_by=admin_user,
        )

    def test_crash_mid_loop_leaves_no_evidence_gap(
        self, facility, normal_doc_type, admin_user, client_identified, django_capture_on_commit_callbacks
    ):
        ft = FieldTemplate.objects.create(facility=facility, name="Anhang", field_type="file")

        now = timezone.now()
        # Deterministische Reihenfolge ueber occurred_at (die qs ist danach sortiert).
        e1 = self._make_event(facility, normal_doc_type, admin_user, client_identified, now - timedelta(days=300))
        e2 = self._make_event(facility, normal_doc_type, admin_user, client_identified, now - timedelta(days=200))
        e3 = self._make_event(facility, normal_doc_type, admin_user, client_identified, now - timedelta(days=100))

        att1 = store_encrypted_file(
            facility, SimpleUploadedFile("a.pdf", PDF_HEADER, content_type="application/pdf"), ft, e1, admin_user
        )
        att2 = store_encrypted_file(
            facility, SimpleUploadedFile("b.pdf", PDF_HEADER, content_type="application/pdf"), ft, e2, admin_user
        )

        qs = Event.objects.filter(pk__in=[e1.pk, e2.pk, e3.pk]).order_by("occurred_at")

        # Crash beim 2. verarbeiteten Event (e2) simulieren — das erste Event
        # (e1) muss vollstaendig verarbeitet UND nachgewiesen sein.
        real_build = enforcement_mod.build_redacted_delete_history
        state = {"n": 0}

        def flaky(event):
            state["n"] += 1
            if state["n"] == 2:
                raise RuntimeError("simulierter Crash mitten im Retention-Loop")
            return real_build(event)

        with (
            django_capture_on_commit_callbacks(execute=True),
            patch.object(enforcement_mod, "build_redacted_delete_history", side_effect=flaky),
        ):
            with pytest.raises(RuntimeError):
                _soft_delete_events(qs, facility, category="identified", retention_days=365)

        e1.refresh_from_db()
        e2.refresh_from_db()
        e3.refresh_from_db()

        # e1: committet — geleert UND mit genau einer DELETE-Nachweiszeile.
        assert e1.is_deleted is True
        assert e1.data_json == {}
        assert EventHistory.objects.filter(event=e1, action=EventHistory.Action.DELETE).count() == 1
        # Attachment-Datei des committeten Events wird nach dem Commit entfernt.
        assert not get_attachment_path(att1).exists()

        # e2: Crash-Item — VOLLSTAENDIG unangetastet, kein Halb-Zustand.
        assert e2.is_deleted is False
        assert e2.data_json == {"freitext": "sensibler Klartext", "ort": "Ort X"}
        assert not EventHistory.objects.filter(event=e2, action=EventHistory.Action.DELETE).exists()
        assert get_attachment_path(att2).exists()

        # e3: nie erreicht.
        assert e3.is_deleted is False
        assert e3.data_json == {"freitext": "sensibler Klartext", "ort": "Ort X"}

        # DSGVO-Kern: Anzahl geleerter Events == Anzahl EventHistory(DELETE).
        pks = [e1.pk, e2.pk, e3.pk]
        emptied = Event.objects.filter(pk__in=pks, is_deleted=True).count()
        history_deletes = EventHistory.objects.filter(event__pk__in=pks, action=EventHistory.Action.DELETE).count()
        assert emptied == history_deletes == 1


@pytest.mark.django_db
class TestRetentionAttachmentCleanupSelfHeals:
    """Refs #1344: Ein Crash WAEHREND des Anhang-Cleanups darf keine dauerhafte
    DSGVO-Anhang-Residue hinterlassen.

    Der physische ``.enc``-Unlink ist nicht rollback-bar. Lag der Cleanup
    AUSSERHALB der Event/History-Transaktion, war das Event bei einem Crash
    mitten im Unlink bereits ``is_deleted=True`` committet: Re-Runs uebersprangen
    es (``is_deleted``-Filter), die ``.enc``-Datei blieb MIT ihrem
    ``Attachment``-Record liegen, und ``cleanup_orphan_storage_files``
    ueberspringt Dateien MIT Record -> PII bliebe dauerhaft auf Platte. Der Fix
    zieht den Cleanup in dieselbe Transaktion: ein Crash rollt das Event zurueck
    (``is_deleted=False``), der naechste Lauf raeumt selbstheilend auf
    (``delete_attachment_file`` ist ``unlink(missing_ok)`` -> idempotent).
    """

    def test_crash_during_attachment_cleanup_self_heals(
        self, facility, normal_doc_type, admin_user, client_identified, django_capture_on_commit_callbacks
    ):
        ft = FieldTemplate.objects.create(facility=facility, name="Anhang", field_type="file")
        event = Event.objects.create(
            facility=facility,
            document_type=normal_doc_type,
            client=client_identified,
            occurred_at=timezone.now() - timedelta(days=200),
            data_json={"freitext": "sensibler Klartext", "ort": "Ort X"},
            created_by=admin_user,
        )
        att = store_encrypted_file(
            facility, SimpleUploadedFile("a.pdf", PDF_HEADER, content_type="application/pdf"), ft, event, admin_user
        )
        path = get_attachment_path(att)
        assert path.exists()

        real_delete = enforcement_mod.delete_attachments_for
        calls = {"n": 0}

        def flaky_delete(ev, **kwargs):
            real_delete(ev, **kwargs)
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("simulierter Crash nach Anhang-Cleanup")

        # Produktions-Filter: die ``enforce_*``-Wrapper bauen die qs stets mit
        # ``is_deleted=False`` — ein Re-Run erreicht ein schon geleertes Event nicht.
        def prod_qs():
            return Event.objects.filter(pk=event.pk, is_deleted=False)

        with patch.object(enforcement_mod, "delete_attachments_for", side_effect=flaky_delete):
            with pytest.raises(RuntimeError):
                _soft_delete_events(prod_qs(), facility, category="identified", retention_days=365)

            # Crash-Zustand: KEIN committeter Halb-Zustand. Solange die Anhaenge
            # (mit Record) noch auf Platte liegen, darf das Event nicht als
            # geleert+geloescht committet sein — sonst dauerhafte PII-Residue.
            event.refresh_from_db()
            assert event.is_deleted is False
            assert event.data_json == {"freitext": "sensibler Klartext", "ort": "Ort X"}
            assert EventHistory.objects.filter(event=event, action=EventHistory.Action.DELETE).count() == 0
            assert Attachment.objects.filter(event=event).exists()
            assert path.exists()

            # Selbstheilung: der naechste Lauf (2. Aufruf ist real) raeumt vollstaendig auf.
            with django_capture_on_commit_callbacks(execute=True):
                _soft_delete_events(prod_qs(), facility, category="identified", retention_days=365)

        event.refresh_from_db()
        assert event.is_deleted is True
        assert event.data_json == {}
        assert not Attachment.objects.filter(event=event).exists()
        assert not path.exists()
        # Genau EIN DELETE-Nachweis trotz Crash + Re-Run.
        assert EventHistory.objects.filter(event=event, action=EventHistory.Action.DELETE).count() == 1


@pytest.mark.django_db
class TestRetentionSaveHistoryAtomic:
    """Refs #1344: ``event.save`` und die ``EventHistory(DELETE)``-Zeile bilden
    EIN atomares Paar — schlaegt der Nachweis fehl, wird die Event-Mutation
    zurueckgerollt (kein geleertes Event ohne Nachweis)."""

    def test_history_create_failure_rolls_back_event(self, event_with_pii, facility):
        original = {
            "freitext": "psychische Krise, hat konsumiert",
            "ort": "Cafe X",
            "intervention": "Krisengespraech 30 min",
        }
        with patch.object(enforcement_mod.EventHistory.objects, "create", side_effect=RuntimeError("boom")):
            with pytest.raises(RuntimeError):
                _soft_delete_events(
                    Event.objects.filter(pk=event_with_pii.pk, is_deleted=False),
                    facility,
                    category="anonymous",
                    retention_days=90,
                )

        event_with_pii.refresh_from_db()
        # Kern-Atomaritaet: der Nachweis-Fehler rollt die Event-Mutation zurueck.
        assert event_with_pii.is_deleted is False
        assert event_with_pii.data_json == original
        assert EventHistory.objects.filter(event=event_with_pii, action=EventHistory.Action.DELETE).count() == 0


@pytest.mark.django_db
class TestRetentionSoftDeleteHoldRace:
    """Refs #2107 (Review): Der Batch-Schreibloop muss den Legal Hold
    UNTER der Zeilensperre erneut lesen.

    Die sechs Sammelstellen lesen ``held_ids``/``held_client_ids`` genau einmal
    zu Strategiebeginn. Ein Hold, der WAEHREND des Laufs entsteht (Behoerden-
    anordnung mitten im naechtlichen Batch), erreichte die bereits
    eingesammelten Ereignisse nicht mehr — sie wurden trotz zum
    Loeschzeitpunkt aktivem Hold irreversibel redigiert (Spoliation).

    Der Anker existiert seit ADR-050 D2 zweimal im Repo
    (``create_hold_for_target`` sperrt die Ziel-Zeile,
    ``soft_delete_event`` sperrt Client -> Event und liest den Hold DANACH);
    diese Tests pinnen ihn fuer den Batch-Pfad.
    """

    @staticmethod
    def _approve_stale_qualified_event(event, user):
        """Keep the hold-race control deletable under the approval requirement."""
        settings_obj, _ = Settings.objects.get_or_create(facility=event.facility)
        settings_obj.retention_qualified_days = 30
        settings_obj.save(update_fields=["retention_qualified_days"])
        create_proposals_for_facility(event.facility, settings_obj, timezone.now(), qualified_only=True)
        proposal = RetentionProposal.objects.get(facility=event.facility, target_id=event.pk)
        prime_first_approval(proposal)
        approve_proposal(proposal, user)

    def _stale_event(self, facility, doc_type, admin_user, person, days=400):
        return Event.objects.create(
            facility=facility,
            document_type=doc_type,
            client=person,
            occurred_at=timezone.now() - timedelta(days=days),
            data_json={"freitext": "sensibler Klartext", "ort": "Ort X"},
            created_by=admin_user,
        )

    def test_client_hold_after_collection_defers_the_event(
        self, facility, normal_doc_type, admin_user, client_identified
    ):
        """PoC-Muster ``h9_b4_b5_retention_hold_race.py`` Teil B: Selektion zu t0,
        Hold danach, Schreibloop mit der stalen Selektion."""
        event = self._stale_event(facility, normal_doc_type, admin_user, client_identified)
        qs_t0 = Event.objects.filter(pk=event.pk)

        create_hold_for_target(
            facility,
            target_type="Client",
            target_id=client_identified.pk,
            user=admin_user,
            reason="Behoerdenanordnung mitten im Lauf",
        )

        count, deleted_ids = _soft_delete_events(qs_t0, facility, category="identified", retention_days=3650)

        event.refresh_from_db()
        assert event.is_deleted is False, "Event unter aktivem Personen-Hold wurde redigiert (Spoliation)"
        assert event.data_json == {"freitext": "sensibler Klartext", "ort": "Ort X"}
        assert count == 0
        assert deleted_ids == []
        assert EventHistory.objects.filter(event=event, action=EventHistory.Action.DELETE).count() == 0

    def test_event_hold_after_collection_defers_the_event(
        self, facility, normal_doc_type, admin_user, client_identified
    ):
        event = self._stale_event(facility, normal_doc_type, admin_user, client_identified)
        qs_t0 = Event.objects.filter(pk=event.pk)

        create_hold_for_target(
            facility,
            target_type="Event",
            target_id=event.pk,
            user=admin_user,
            reason="Direkter Ereignis-Hold mitten im Lauf",
        )

        count, deleted_ids = _soft_delete_events(qs_t0, facility, category="identified", retention_days=3650)

        event.refresh_from_db()
        assert event.is_deleted is False, "Event unter aktivem Ereignis-Hold wurde redigiert (Spoliation)"
        assert count == 0
        assert deleted_ids == []

    def test_hold_created_mid_loop_protects_the_still_unwritten_event(
        self, facility, normal_doc_type, admin_user, client_identified, client_qualified
    ):
        """Der Re-Check muss PRO Ereignis laufen, nicht einmal vor der Schleife.

        Der Hold entsteht hier waehrend der Verarbeitung des ERSTEN Ereignisses
        — exakt das Fenster, das ein einmaliger Vorab-Check offen laesst.
        """
        now = timezone.now()
        first = self._stale_event(facility, normal_doc_type, admin_user, client_identified, days=500)
        second = self._stale_event(facility, normal_doc_type, admin_user, client_qualified, days=400)
        self._approve_stale_qualified_event(second, admin_user)
        assert first.occurred_at < second.occurred_at < now

        qs = Event.objects.filter(pk__in=[first.pk, second.pk]).order_by("occurred_at")
        real_builder = enforcement_mod.build_redacted_delete_history
        state = {"first": True}

        def _hold_between(event):
            if state["first"]:
                state["first"] = False
                create_hold_for_target(
                    facility,
                    target_type="Client",
                    target_id=client_qualified.pk,
                    user=admin_user,
                    reason="Behoerdenanordnung zwischen zwei Ereignissen",
                )
            return real_builder(event)

        with patch.object(enforcement_mod, "build_redacted_delete_history", side_effect=_hold_between):
            count, deleted_ids = _soft_delete_events(qs, facility, category="identified", retention_days=3650)

        first.refresh_from_db()
        second.refresh_from_db()
        assert first.is_deleted is True, "Das erste, ungehaltene Ereignis muss regulaer geleert werden"
        assert second.is_deleted is False, "Der mitten im Lauf entstandene Hold wurde nicht gesehen"
        assert deleted_ids == [first.pk]
        assert count == 1

    def test_audit_count_excludes_deferred_events_and_reports_them(
        self, facility, normal_doc_type, admin_user, client_identified, client_qualified
    ):
        """Refs #1344 bleibt intakt: ``count`` zaehlt nur tatsaechlich Geleertes;
        die zurueckgestellten erscheinen als eigene Zahl im ``detail``."""
        held = self._stale_event(facility, normal_doc_type, admin_user, client_identified, days=500)
        free = self._stale_event(facility, normal_doc_type, admin_user, client_qualified, days=400)
        self._approve_stale_qualified_event(free, admin_user)
        qs_t0 = Event.objects.filter(pk__in=[held.pk, free.pk])

        create_hold_for_target(
            facility,
            target_type="Client",
            target_id=client_identified.pk,
            user=admin_user,
            reason="Behoerdenanordnung",
        )

        count, deleted_ids = _soft_delete_events(qs_t0, facility, category="identified", retention_days=3650)

        assert count == 1
        assert deleted_ids == [free.pk]
        entry = (
            AuditLog.objects.filter(
                facility=facility,
                target_type="Event",
                detail__category="identified",
            )
            .order_by("-timestamp")
            .first()
        )
        assert entry is not None
        assert entry.detail["count"] == 1
        assert entry.detail["deferred"] == 1

    def test_event_deleted_between_collection_and_write_is_skipped(
        self, facility, normal_doc_type, admin_user, client_identified
    ):
        """Der ``is_deleted``-Re-Check, den der Loop bisher gar nicht hatte."""
        event = self._stale_event(facility, normal_doc_type, admin_user, client_identified)
        qs_t0 = Event.objects.filter(pk=event.pk)

        Event.objects.filter(pk=event.pk).update(is_deleted=True)

        count, deleted_ids = _soft_delete_events(qs_t0, facility, category="identified", retention_days=3650)

        assert count == 0
        assert deleted_ids == []
        assert EventHistory.objects.filter(event=event, action=EventHistory.Action.DELETE).count() == 0
