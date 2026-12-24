"""Aufgabendienste entscheiden am frischen, gesperrten Stand.

Eine Person, die nach dem Laden in den Papierkorb gelegt, deaktiviert oder
zusammengefuehrt wurde, nimmt keine neuen oder geaenderten Aufgabendaten mehr
an; eine inzwischen geloeschte Aufgabe wird nicht mehr geaendert. Der veraltete
Zustand wird dafuer in der Datenbank hergestellt (``update()`` bzw. eine zweite
Instanz), nie nur im Speicher. Beobachtet werden Meldung, geschriebene Zeilen,
Audit- und Zeitstrom-Eintraege und die Reihenfolge der gesperrten Tabellen
(Person vor Aufgabe).

Die Views bilden eine solche Absage des Dienstes ab, statt mit HTTP 500 zu
enden.
"""

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import Activity, AuditLog, Client, WorkItem
from core.services.client.main import CLIENT_WRITE_REVOKED_MESSAGE
from core.services.list_bulk_actions import ASSIGN_NOBODY
from tests._row_lock_helpers import mitschnitt

pytestmark = pytest.mark.django_db

WIDERRUFE = ["papierkorb", "inaktiv", "zusammengefuehrt"]


def _widerrufen(person, art):
    """Stellt den Widerruf in der Datenbank her — die geladene Instanz bleibt veraltet."""
    zeilen = Client.objects.filter(pk=person.pk)
    if art == "papierkorb":
        zeilen.update(is_deleted=True, deleted_at=timezone.now())
    elif art == "inaktiv":
        zeilen.update(is_active=False)
    else:
        ziel = Client.objects.create(facility_id=person.facility_id, pseudonym="Ziel der Zusammenführung")
        zeilen.update(merged_into=ziel, is_deleted=True, deleted_at=timezone.now())


def _zaehler():
    return WorkItem.objects.count(), AuditLog.objects.count(), Activity.objects.count()


def _assert_refused(aufruf, meldung):
    vorher = _zaehler()
    with mitschnitt() as m, pytest.raises(ValidationError) as excinfo:
        aufruf()
    assert excinfo.value.messages == [str(meldung)]
    assert _zaehler() == vorher
    return m


def _person_vor_aufgabe(m):
    folge = m.sperrfolge()
    if "core_workitem" in folge and "core_client" in folge:
        assert folge.index("core_client") < folge.index("core_workitem"), folge
    return folge


class TestAnlegen:
    @pytest.mark.parametrize("art", WIDERRUFE)
    def test_widerrufene_person(self, facility, client_identified, staff_user, art):
        from core.services.case import create_workitem

        _widerrufen(client_identified, art)
        _assert_refused(
            lambda: create_workitem(facility, staff_user, client=client_identified, title="Neu"),
            CLIENT_WRITE_REVOKED_MESSAGE,
        )
        assert not WorkItem.objects.filter(title="Neu").exists()


class TestAnlegenUeberDieView:
    """Die Person verschwindet zwischen Formularpruefung und Dienst."""

    def _post(self, client, person, **header):
        return client.post(
            reverse("core:workitem_create"),
            {"item_type": "task", "title": "Neu im Rennen", "priority": "normal", "client": str(person.pk)},
            **header,
        )

    def test_formular_zeigt_die_meldung(self, client, staff_user, client_identified):
        client.force_login(staff_user)
        vorher = AuditLog.objects.count()
        with mitschnitt() as m:
            m.nach_sperre("core_client", lambda: _widerrufen(client_identified, "papierkorb"))
            response = self._post(client, client_identified)
        assert m.offene_schranken() == [], "das Rennen wurde nicht ausgeloest"
        assert response.status_code == 200
        assert str(CLIENT_WRITE_REVOKED_MESSAGE) in response.content.decode()
        assert not WorkItem.objects.filter(title="Neu im Rennen").exists()
        assert AuditLog.objects.count() == vorher

    def test_offline_replay_bekommt_422(self, client, staff_user, client_identified):
        client.force_login(staff_user)
        with mitschnitt() as m:
            m.nach_sperre("core_client", lambda: _widerrufen(client_identified, "papierkorb"))
            response = self._post(client, client_identified, HTTP_ACCEPT="application/json")
        assert m.offene_schranken() == [], "das Rennen wurde nicht ausgeloest"
        assert response.status_code == 422
        assert response.json()["errors"]["__all__"][0]["message"] == str(CLIENT_WRITE_REVOKED_MESSAGE)
        assert not WorkItem.objects.filter(title="Neu im Rennen").exists()


SAMMELDIENSTE = ["status", "prioritaet", "zuweisung"]


def _sammelaufruf(dienst, items, user, zustaendig):
    from core.services.case import bulk_assign_workitems, bulk_update_workitem_priority, bulk_update_workitem_status

    if dienst == "status":
        return bulk_update_workitem_status(items, user, WorkItem.Status.DONE)
    if dienst == "prioritaet":
        return bulk_update_workitem_priority(items, user, WorkItem.Priority.URGENT)
    return bulk_assign_workitems(items, user, zustaendig)


def _stand(items):
    return list(
        WorkItem.objects.filter(pk__in=[w.pk for w in items])
        .order_by("pk")
        .values_list("pk", "status", "priority", "assigned_to_id", "updated_at")
    )


def _stapel(facility, person, user):
    return [
        WorkItem.objects.create(facility=facility, client=person, created_by=user, title="Mit Person"),
        WorkItem.objects.create(facility=facility, created_by=user, title="Ohne Person"),
    ]


class TestSammeldienste:
    """Ein widerrufener oder geloeschter Teil weist den ganzen Stapel ab — kein Teilerfolg."""

    @pytest.mark.parametrize("art", WIDERRUFE)
    @pytest.mark.parametrize("dienst", SAMMELDIENSTE)
    def test_widerrufene_person_im_stapel(self, facility, client_identified, staff_user, lead_user, dienst, art):
        items = _stapel(facility, client_identified, staff_user)
        vorher = _stand(items)
        _widerrufen(client_identified, art)
        m = _assert_refused(lambda: _sammelaufruf(dienst, items, staff_user, lead_user), CLIENT_WRITE_REVOKED_MESSAGE)
        assert _stand(items) == vorher
        assert _person_vor_aufgabe(m)[:1] == ["core_client"]

    @pytest.mark.parametrize("dienst", SAMMELDIENSTE)
    def test_geloeschte_aufgabe_im_stapel(self, facility, client_identified, staff_user, lead_user, dienst):
        from core.services.case.workitems import WORKITEM_DELETED_MESSAGE

        items = _stapel(facility, client_identified, staff_user)
        WorkItem.objects.filter(pk=items[1].pk).update(is_deleted=True, deleted_at=timezone.now())
        vorher = _stand(items)
        m = _assert_refused(lambda: _sammelaufruf(dienst, items, staff_user, lead_user), WORKITEM_DELETED_MESSAGE)
        assert _stand(items) == vorher
        assert _person_vor_aufgabe(m) == ["core_client", "core_workitem"]


class TestSammelaktionUeberDieView:
    """Die Sammel-Views melden die Absage des Dienstes in der Inbox statt mit HTTP 500."""

    @pytest.mark.parametrize("htmx", [False, True], ids=["formular", "htmx"])
    @pytest.mark.parametrize(
        ("url", "daten"),
        [
            ("core:workitem_bulk_status", {"status": "done"}),
            ("core:workitem_bulk_priority", {"priority": "urgent"}),
            ("core:workitem_bulk_assign", {"assigned_to": ASSIGN_NOBODY}),
        ],
        ids=["status", "prioritaet", "zuweisung"],
    )
    def test_geloeschte_aufgabe_in_der_auswahl(
        self, client, facility, client_identified, staff_user, lead_user, url, daten, htmx
    ):
        from django.contrib.messages import get_messages

        from core.services.case.workitems import WORKITEM_DELETED_MESSAGE

        items = _stapel(facility, client_identified, staff_user)
        WorkItem.objects.filter(pk__in=[w.pk for w in items]).update(assigned_to=lead_user)
        WorkItem.objects.filter(pk=items[1].pk).update(is_deleted=True, deleted_at=timezone.now())
        client.force_login(lead_user)
        vorher = _stand(items)
        audit_vorher = AuditLog.objects.count()
        header = {"HTTP_HX_REQUEST": "true"} if htmx else {}
        response = client.post(reverse(url), {"workitem_ids": [str(w.pk) for w in items], **daten}, **header)
        # htmx gets 200 + HX-Redirect (the XHR would follow a 302 itself), forms a 302.
        if htmx:
            assert response.status_code == 200
            assert response["HX-Redirect"].startswith(reverse("core:workitem_inbox"))
        else:
            assert response.status_code == 302
            assert response.url.startswith(reverse("core:workitem_inbox"))
        meldungen = [str(msg) for msg in get_messages(response.wsgi_request)]
        assert meldungen == [str(WORKITEM_DELETED_MESSAGE)]
        assert _stand(items) == vorher
        assert AuditLog.objects.count() == audit_vorher

    @pytest.mark.parametrize("htmx", [False, True], ids=["formular", "htmx"])
    def test_eingeschraenkte_person_in_der_auswahl(self, client, facility, client_identified, staff_user, htmx):
        """Art. 18: die Sammelaktion meldet die Einschraenkung, statt mit HTTP 500 zu enden."""
        from django.contrib.messages import get_messages

        from core.services.client.restriction import PROCESSING_RESTRICTED_MESSAGE, restrict_processing

        items = _stapel(facility, client_identified, staff_user)
        restrict_processing(client_identified, staff_user, reason=Client.RestrictionReason.ACCURACY_DISPUTED)
        client.force_login(staff_user)
        vorher = _stand(items)
        audit_vorher = AuditLog.objects.count()
        header = {"HTTP_HX_REQUEST": "true"} if htmx else {}
        response = client.post(
            reverse("core:workitem_bulk_priority"),
            {"workitem_ids": [str(w.pk) for w in items], "priority": "urgent"},
            **header,
        )
        if htmx:
            assert response.status_code == 200
            assert response["HX-Redirect"].startswith(reverse("core:workitem_inbox"))
        else:
            assert response.status_code == 302
        assert [str(msg) for msg in get_messages(response.wsgi_request)] == [str(PROCESSING_RESTRICTED_MESSAGE)]
        assert _stand(items) == vorher
        assert AuditLog.objects.count() == audit_vorher


def _geladen(facility, user, *, person=None, title="Alt", **extra):
    """Eine Aufgabe, wie ein Formular sie laedt — danach aendert sich die Datenbank."""
    workitem = WorkItem.objects.create(facility=facility, client=person, created_by=user, title=title, **extra)
    return WorkItem.objects.get(pk=workitem.pk)


class TestBearbeiten:
    @pytest.mark.parametrize("art", WIDERRUFE)
    def test_widerrufene_person(self, facility, client_identified, staff_user, art):
        from core.services.case import update_workitem

        workitem = _geladen(facility, staff_user, person=client_identified)
        _widerrufen(client_identified, art)
        m = _assert_refused(lambda: update_workitem(workitem, staff_user, title="Neu"), CLIENT_WRITE_REVOKED_MESSAGE)
        assert WorkItem.objects.get(pk=workitem.pk).title == "Alt"
        assert _person_vor_aufgabe(m)[:1] == ["core_client"]

    @pytest.mark.parametrize("art", WIDERRUFE)
    def test_zuordnung_zu_widerrufener_person(self, facility, client_identified, staff_user, art):
        from core.services.case import update_workitem

        workitem = _geladen(facility, staff_user)
        _widerrufen(client_identified, art)
        m = _assert_refused(
            lambda: update_workitem(workitem, staff_user, client=client_identified, title="Neu"),
            CLIENT_WRITE_REVOKED_MESSAGE,
        )
        zeile = WorkItem.objects.get(pk=workitem.pk)
        assert (zeile.client_id, zeile.title) == (None, "Alt")
        assert _person_vor_aufgabe(m)[:1] == ["core_client"]

    @pytest.mark.parametrize("mit_person", [True, False], ids=["mit_person", "ohne_person"])
    def test_geloeschte_aufgabe(self, facility, client_identified, staff_user, mit_person):
        from core.services.case import update_workitem
        from core.services.case.workitems import WORKITEM_DELETED_MESSAGE

        workitem = _geladen(facility, staff_user, person=client_identified if mit_person else None)
        WorkItem.objects.filter(pk=workitem.pk).update(is_deleted=True, deleted_at=timezone.now())
        m = _assert_refused(lambda: update_workitem(workitem, staff_user, title="Neu"), WORKITEM_DELETED_MESSAGE)
        assert WorkItem.objects.get(pk=workitem.pk).title == "Alt"
        erwartet = ["core_client", "core_workitem"] if mit_person else ["core_workitem"]
        assert _person_vor_aufgabe(m) == erwartet


class TestStatuswechsel:
    """Auch mit Wiederholung: keine Folgeaufgabe an einer widerrufenen Person oder geloeschten Aufgabe."""

    def _wiederkehrend(self, facility, user, person):
        return _geladen(
            facility,
            user,
            person=person,
            recurrence=WorkItem.Recurrence.WEEKLY,
            due_date=timezone.localdate(),
        )

    @pytest.mark.parametrize("art", WIDERRUFE)
    def test_widerrufene_person(self, facility, client_identified, staff_user, art):
        from core.services.case import update_workitem_status

        workitem = self._wiederkehrend(facility, staff_user, client_identified)
        _widerrufen(client_identified, art)
        m = _assert_refused(
            lambda: update_workitem_status(workitem, WorkItem.Status.DONE, staff_user), CLIENT_WRITE_REVOKED_MESSAGE
        )
        zeile = WorkItem.objects.get(pk=workitem.pk)
        assert (zeile.status, zeile.recurrence_duplicated_at) == (WorkItem.Status.OPEN, None)
        assert _person_vor_aufgabe(m)[:1] == ["core_client"]

    @pytest.mark.parametrize("mit_person", [True, False], ids=["mit_person", "ohne_person"])
    def test_geloeschte_aufgabe(self, facility, client_identified, staff_user, mit_person):
        from core.services.case import update_workitem_status
        from core.services.case.workitems import WORKITEM_DELETED_MESSAGE

        workitem = self._wiederkehrend(facility, staff_user, client_identified if mit_person else None)
        WorkItem.objects.filter(pk=workitem.pk).update(is_deleted=True, deleted_at=timezone.now())
        m = _assert_refused(
            lambda: update_workitem_status(workitem, WorkItem.Status.DONE, staff_user), WORKITEM_DELETED_MESSAGE
        )
        zeile = WorkItem.objects.get(pk=workitem.pk)
        assert (zeile.status, zeile.recurrence_duplicated_at) == (WorkItem.Status.OPEN, None)
        erwartet = ["core_client", "core_workitem"] if mit_person else ["core_workitem"]
        assert _person_vor_aufgabe(m) == erwartet


def _erledigt_wiederkehrend(facility, user, person):
    return _geladen(
        facility,
        user,
        person=person,
        status=WorkItem.Status.DONE,
        recurrence=WorkItem.Recurrence.WEEKLY,
        due_date=timezone.localdate(),
    )


class TestFolgeaufgabe:
    """Wiederholung und Marker werden an der gesperrten Quellzeile entschieden, nicht an der Instanz."""

    def test_veraltete_zweite_instanz_erzeugt_keine_zweite_folgeaufgabe(self, facility, client_identified, staff_user):
        from core.services.case import duplicate_recurring_workitem

        erste = _erledigt_wiederkehrend(facility, staff_user, client_identified)
        zweite = WorkItem.objects.get(pk=erste.pk)
        assert duplicate_recurring_workitem(erste, staff_user) is not None
        vorher = _zaehler()
        with mitschnitt() as m:
            assert duplicate_recurring_workitem(zweite, staff_user) is None
        assert _zaehler() == vorher
        assert _person_vor_aufgabe(m) == ["core_client", "core_workitem"]

    @pytest.mark.parametrize("art", WIDERRUFE)
    def test_widerrufene_person(self, facility, client_identified, staff_user, art):
        from core.services.case import duplicate_recurring_workitem

        quelle = _erledigt_wiederkehrend(facility, staff_user, client_identified)
        _widerrufen(client_identified, art)
        m = _assert_refused(lambda: duplicate_recurring_workitem(quelle, staff_user), CLIENT_WRITE_REVOKED_MESSAGE)
        assert WorkItem.objects.get(pk=quelle.pk).recurrence_duplicated_at is None
        assert _person_vor_aufgabe(m)[:1] == ["core_client"]

    def test_geloeschte_quelle(self, facility, client_identified, staff_user):
        from core.services.case import duplicate_recurring_workitem
        from core.services.case.workitems import WORKITEM_DELETED_MESSAGE

        quelle = _erledigt_wiederkehrend(facility, staff_user, client_identified)
        WorkItem.objects.filter(pk=quelle.pk).update(is_deleted=True, deleted_at=timezone.now())
        _assert_refused(lambda: duplicate_recurring_workitem(quelle, staff_user), WORKITEM_DELETED_MESSAGE)
        assert WorkItem.objects.get(pk=quelle.pk).recurrence_duplicated_at is None

    def test_umgehaengte_quelle(self, facility, client_identified, staff_user):
        """Die Instanz traegt noch die alte Person — die gesperrte Zeile eine andere."""
        from core.services.case import duplicate_recurring_workitem

        quelle = _erledigt_wiederkehrend(facility, staff_user, client_identified)
        andere = Client.objects.create(facility=facility, pseudonym="Andere Person", created_by=staff_user)
        WorkItem.objects.filter(pk=quelle.pk).update(client=andere)
        _assert_refused(
            lambda: duplicate_recurring_workitem(quelle, staff_user),
            "Die Personenzuordnung der Aufgabe wurde zwischenzeitlich geändert.",
        )
        assert WorkItem.objects.get(pk=quelle.pk).recurrence_duplicated_at is None

    def test_verfaelschte_einrichtung_der_instanz(self, facility, second_facility, staff_user):
        """Die Zeile liegt in einer anderen Einrichtung, die Instanz behauptet die eigene."""
        from core.services.case import duplicate_recurring_workitem

        quelle = _erledigt_wiederkehrend(second_facility, None, None)
        quelle.facility_id = facility.pk
        _assert_refused(
            lambda: duplicate_recurring_workitem(quelle, staff_user), "Aufgabe gehört zu einer anderen Einrichtung."
        )
        assert WorkItem.objects.get(pk=quelle.pk).recurrence_duplicated_at is None
