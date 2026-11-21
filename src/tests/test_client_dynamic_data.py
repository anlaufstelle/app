"""Client-Dynamikdaten: ``document_type`` + ``data_json`` (M2 P4b, Refs #1058).

P4b gibt dem ``Client``-Aggregat dieselbe dynamische Feldmechanik, die das
``Event`` schon hat: einen ``DocumentType``-FK (``entity_type=client``) und ein
``data_json``-JSONField, dessen als ``is_encrypted`` markierte Slugs beim
``save()`` Fernet-verschluesselt werden (:class:`DynamicDataEncryptionMixin`,
P4a).

Abgedeckt:

* **Verschluesselung** — der encrypted-Slug liegt als Token in der DB-Zeile
  (Raw-Query, nicht ueber das ORM-Objekt), der normale Slug im Klartext;
  Roundtrip via ``safe_decrypt``.
* **Service-Guard** — Cross-Facility-Typ und ``entity_type=event``-Typ werden
  mit deutscher ``ValidationError`` abgewiesen (create + update).
* **Whitelist** — ``validate_data_json`` verwirft Slugs, die nicht am Typ
  haengen; der Service muss den *Rueckgabewert* verwenden.
* **Anonymisierung** — ``anonymize_client`` und ``k_anonymize_client`` leeren
  ``data_json`` und loesen den ``document_type``-PROTECT-Verweis.
* **Audit** — ``changed_fields`` nennt ``data_json``/``document_type``, das
  Detail traegt aber keine Werte.
* **PROTECT** — ein von einer Person referenzierter Typ ist nicht loeschbar.
"""

import json
import uuid

import pytest
from cryptography.fernet import Fernet
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models.deletion import ProtectedError
from django.test import override_settings

from core.models import AuditLog, Client, DocumentType
from core.services.client import anonymize_client, create_client, update_client
from core.services.compliance import k_anonymize_client
from core.services.file_vault import is_encrypted_value, safe_decrypt
from tests._standard_text import set_record_text


def raw_data_json(client) -> dict:
    """``core_client.data_json`` direkt aus der DB-Zeile (ohne ORM-Cache).

    Der Treiber liefert JSONB als rohen Text zurueck (kein automatisches
    Deserialisieren wie im ORM) — genau das ist hier gewuenscht: die Probe soll
    den *gespeicherten* Inhalt sehen, nicht die vom Modell aufbereitete Sicht.
    """
    with connection.cursor() as cur:
        cur.execute("SELECT data_json FROM core_client WHERE id = %s", [str(client.pk)])
        raw = cur.fetchone()[0]
    return json.loads(raw) if isinstance(raw, str) else raw


@pytest.fixture
def fernet_key():
    """Frischer Fernet-Key fuer die Verschluesselungs-Proben.

    Die Test-Settings erben ``ENCRYPTION_KEYS`` aus der Umgebung — die
    Krypto-Tests setzen ihn deshalb explizit (Muster P4a,
    ``test_encrypt_dynamic_data.py``).
    """
    return Fernet.generate_key().decode()


@pytest.mark.django_db
class TestClientDataJsonEncryption:
    """``Client.save()`` verschluesselt die als encrypted markierten Slugs."""

    def test_encrypted_slug_is_ciphertext_in_db(self, facility, doc_type_client_profile, staff_user, fernet_key):
        with override_settings(ENCRYPTION_KEYS=fernet_key):
            client = Client.objects.create(
                facility=facility,
                pseudonym="P4b-Krypto-01",
                created_by=staff_user,
                document_type=doc_type_client_profile,
                data_json={"wohnsituation": "WG", "diagnose": "Sehr sensibel"},
            )

            row = raw_data_json(client)
            assert is_encrypted_value(row["diagnose"]), "encrypted-Slug liegt im Klartext in der DB"
            assert "Sehr sensibel" not in str(row["diagnose"])
            assert safe_decrypt(row["diagnose"]) == "Sehr sensibel"

    def test_plain_slug_stays_plaintext(self, facility, doc_type_client_profile, staff_user, fernet_key):
        with override_settings(ENCRYPTION_KEYS=fernet_key):
            client = Client.objects.create(
                facility=facility,
                pseudonym="P4b-Krypto-02",
                created_by=staff_user,
                document_type=doc_type_client_profile,
                data_json={"wohnsituation": "WG", "diagnose": "Sehr sensibel"},
            )

            assert raw_data_json(client)["wohnsituation"] == "WG"

    def test_resave_does_not_double_encrypt(self, facility, doc_type_client_profile, staff_user, fernet_key):
        with override_settings(ENCRYPTION_KEYS=fernet_key):
            client = Client.objects.create(
                facility=facility,
                pseudonym="P4b-Krypto-03",
                created_by=staff_user,
                document_type=doc_type_client_profile,
                data_json={"diagnose": "Einmal"},
            )
            set_record_text(client, "geaendert")
            client.save()

            assert safe_decrypt(raw_data_json(client)["diagnose"]) == "Einmal"

    def test_type_switch_between_saves_encrypts_by_new_types_slugs(
        self, facility, doc_type_client_profile, staff_user, fernet_key
    ):
        """Mixin-Cache-Bug (Refs #1058): ``_cached_encrypted_slugs`` haengt am
        Python-Objekt, nicht am ``document_type``. Wechselt derselbe In-Memory-
        Client zwischen zwei ``save()``-Aufrufen den Typ, darf der zweite Save
        nicht mehr die encrypted-Slug-Menge des ALTEN Typs verwenden — sonst
        bleibt ein encrypted-Feld des NEUEN Typs im Klartext stehen.
        """
        from core.models import DocumentTypeField, FieldTemplate

        other_type = DocumentType.objects.create(
            facility=facility,
            entity_type=DocumentType.EntityType.CLIENT,
            name="Personenprofil (B)",
        )
        ft_b = FieldTemplate.objects.create(
            facility=facility,
            name="Vertraulich B",
            field_type=FieldTemplate.FieldType.TEXT,
            is_encrypted=True,
        )
        DocumentTypeField.objects.create(document_type=other_type, field_template=ft_b, sort_order=0)

        with override_settings(ENCRYPTION_KEYS=fernet_key):
            client = Client.objects.create(
                facility=facility,
                pseudonym="P4b-Krypto-TypSwitch",
                created_by=staff_user,
                document_type=doc_type_client_profile,
                data_json={"diagnose": "Typ A"},
            )

            # Dieselbe In-Memory-Instanz: Typ wechseln + Daten mit dem
            # encrypted-Slug des NEUEN Typs setzen, dann erneut speichern.
            client.document_type = other_type
            client.data_json = {"vertraulich-b": "Typ B"}
            client.save()

            row = raw_data_json(client)
            assert is_encrypted_value(row["vertraulich-b"]), (
                "Nach dem Typwechsel muss nach der Feldliste des NEUEN Typs "
                "verschluesselt werden, nicht nach der gecachten Liste des alten Typs"
            )
            assert safe_decrypt(row["vertraulich-b"]) == "Typ B"

    def test_create_client_service_encrypts_too(self, facility, doc_type_client_profile, staff_user, fernet_key):
        """Der Service-Pfad haengt am selben ``save()`` — kein zweiter Krypto-Ort."""
        with override_settings(ENCRYPTION_KEYS=fernet_key):
            client = create_client(
                facility,
                staff_user,
                pseudonym="P4b-Krypto-04",
                document_type=doc_type_client_profile,
                data_json={"diagnose": "Service-Pfad"},
            )

            assert is_encrypted_value(raw_data_json(client)["diagnose"])


@pytest.mark.django_db
class TestClientDocumentTypeGuard:
    """Der Service akzeptiert nur Typen der eigenen Einrichtung mit ``entity_type=client``."""

    def test_create_rejects_foreign_facility_type(self, facility, foreign_doc_type_client, staff_user):
        with pytest.raises(ValidationError, match="Einrichtung"):
            create_client(
                facility,
                staff_user,
                pseudonym="P4b-Guard-01",
                document_type=foreign_doc_type_client,
            )

    def test_create_rejects_event_entity_type(self, facility, doc_type_contact, staff_user):
        assert doc_type_contact.entity_type == DocumentType.EntityType.EVENT
        with pytest.raises(ValidationError, match="Personen"):
            create_client(
                facility,
                staff_user,
                pseudonym="P4b-Guard-02",
                document_type=doc_type_contact,
            )

    def test_update_rejects_foreign_facility_type(self, client_identified, foreign_doc_type_client, staff_user):
        with pytest.raises(ValidationError, match="Einrichtung"):
            update_client(client_identified, staff_user, document_type=foreign_doc_type_client)

    def test_update_rejects_event_entity_type(self, client_identified, doc_type_contact, staff_user):
        with pytest.raises(ValidationError, match="Personen"):
            update_client(client_identified, staff_user, document_type=doc_type_contact)

    def test_data_json_without_document_type_is_rejected(self, facility, staff_user):
        """Ohne Typ gibt es keine Whitelist — dann darf auch nichts gespeichert werden."""
        with pytest.raises(ValidationError, match="Dokumentationstyp"):
            create_client(
                facility,
                staff_user,
                pseudonym="P4b-Guard-03",
                data_json={"irgendwas": "Wert"},
            )

    def test_create_rejects_foreign_facility_type_via_raw_pk(self, facility, foreign_doc_type_client, staff_user):
        """``document_type_id=<pk>`` darf den Guard nicht umgehen.

        ``create_client`` reicht ``**data`` an ``Client(...)`` durch, und Django
        akzeptiert dort auch die ``*_id``-Schreibweise. Ein Guard, der nur
        ``data["document_type"]`` liest, waere damit blind — der fremde Typ
        landete an der Zeile und fiele erst spaeter (RLS/Encrypt/FK) auf.
        """
        with pytest.raises(ValidationError, match="Einrichtung"):
            create_client(
                facility,
                staff_user,
                pseudonym="P4b-Guard-05",
                document_type_id=foreign_doc_type_client.pk,
            )

    def test_create_rejects_event_entity_type_via_raw_pk(self, facility, doc_type_contact, staff_user):
        with pytest.raises(ValidationError, match="Personen"):
            create_client(
                facility,
                staff_user,
                pseudonym="P4b-Guard-06",
                document_type_id=doc_type_contact.pk,
            )

    def test_create_rejects_unknown_document_type_id(self, facility, staff_user):
        with pytest.raises(ValidationError, match="existiert nicht"):
            create_client(
                facility,
                staff_user,
                pseudonym="P4b-Guard-07",
                document_type_id=uuid.uuid4(),
            )

    def test_create_rejects_malformed_document_type_id(self, facility, staff_user):
        """Kein UUID — als fachlicher Fehler abweisen, nicht als ValueError durchschlagen."""
        with pytest.raises(ValidationError, match="existiert nicht"):
            create_client(
                facility,
                staff_user,
                pseudonym="P4b-Guard-08",
                document_type_id="kein-uuid",
            )

    def test_create_accepts_valid_document_type_id(self, facility, doc_type_client_profile, staff_user):
        """Positiv-Kontrolle: die ``*_id``-Schreibweise bleibt nutzbar."""
        client = create_client(
            facility,
            staff_user,
            pseudonym="P4b-Guard-09",
            document_type_id=doc_type_client_profile.pk,
            data_json={"wohnsituation": "WG", "nicht-am-typ": "Schmuggelware"},
        )

        client.refresh_from_db()
        assert client.document_type_id == doc_type_client_profile.pk
        assert client.data_json == {"wohnsituation": "WG"}

    def test_create_rejects_both_spellings_at_once(self, facility, doc_type_client_profile, staff_user):
        """Beide Schreibweisen gleichzeitig ist mehrdeutig — fail-closed."""
        with pytest.raises(ValidationError, match="nur einmal"):
            create_client(
                facility,
                staff_user,
                pseudonym="P4b-Guard-10",
                document_type=doc_type_client_profile,
                document_type_id=doc_type_client_profile.pk,
            )

    def test_update_rejects_raw_pk_spelling(self, client_identified, doc_type_client_profile, staff_user):
        """``update_client`` bleibt bei der strengen Allowlist (nur ``document_type``)."""
        with pytest.raises(ValueError, match="document_type_id"):
            update_client(client_identified, staff_user, document_type_id=doc_type_client_profile.pk)

    def test_valid_type_is_accepted(self, facility, doc_type_client_profile, staff_user):
        client = create_client(
            facility,
            staff_user,
            pseudonym="P4b-Guard-04",
            document_type=doc_type_client_profile,
        )
        assert client.document_type_id == doc_type_client_profile.pk

    def test_create_accepts_explicit_document_type_id_none(self, facility, staff_user):
        """Haertung (Refs #1058, Review-Punkt 9): ``document_type_id=None`` ist
        explizit zulaessig — ein bisher ungetesteter Zweig von
        ``_normalize_document_type_kwarg`` (``raw_pk is None``). Unterscheidet
        sich vom Weglassen des Schluessels nur im Code-Pfad, nicht im Ergebnis:
        kein Typ."""
        client = create_client(
            facility,
            staff_user,
            pseudonym="P4b-Guard-11",
            document_type_id=None,
        )
        assert client.document_type_id is None


@pytest.mark.django_db
class TestClientDataJsonWhitelist:
    """``validate_data_json`` filtert fremde Keys — der Service nutzt den Rueckgabewert."""

    def test_create_drops_unknown_keys(self, facility, doc_type_client_profile, staff_user):
        client = create_client(
            facility,
            staff_user,
            pseudonym="P4b-White-01",
            document_type=doc_type_client_profile,
            data_json={"wohnsituation": "WG", "nicht-am-typ": "Schmuggelware"},
        )

        assert "nicht-am-typ" not in client.data_json
        assert client.data_json["wohnsituation"] == "WG"
        assert "nicht-am-typ" not in raw_data_json(client)

    def test_update_drops_unknown_keys(self, client_identified, doc_type_client_profile, staff_user):
        update_client(
            client_identified,
            staff_user,
            document_type=doc_type_client_profile,
            data_json={"wohnsituation": "WG", "nicht-am-typ": "Schmuggelware"},
        )

        client_identified.refresh_from_db()
        assert client_identified.data_json == {"wohnsituation": "WG"}

    def test_update_keeps_stored_value_of_removed_field_assignment(
        self, facility, doc_type_client_profile, staff_user, fernet_key
    ):
        """Refs #3029: the token of a field no longer assigned survives an edit as stored."""
        from core.models import DocumentTypeField

        with override_settings(ENCRYPTION_KEYS=fernet_key):
            client = create_client(
                facility,
                staff_user,
                pseudonym="P4b-White-04",
                document_type=doc_type_client_profile,
                data_json={"wohnsituation": "WG", "diagnose": "F10.2"},
            )
            stored = raw_data_json(client)["diagnose"]
            DocumentTypeField.objects.filter(
                document_type=doc_type_client_profile, field_template__slug="diagnose"
            ).delete()
            update_client(
                client,
                staff_user,
                document_type=doc_type_client_profile,
                data_json={"wohnsituation": "Wohnung", "diagnose": "überschrieben"},
            )

        assert raw_data_json(client) == {"wohnsituation": "Wohnung", "diagnose": stored}

    def test_type_switch_drops_slugs_of_the_old_type(self, facility, doc_type_client_profile, staff_user, fernet_key):
        """E11-Merge-Policy: nach dem Typwechsel bleiben nur Slugs des NEUEN Typs."""
        from core.models import DocumentTypeField, FieldTemplate

        other_type = DocumentType.objects.create(
            facility=facility,
            entity_type=DocumentType.EntityType.CLIENT,
            name="Personenprofil (anderes)",
        )
        ft = FieldTemplate.objects.create(
            facility=facility,
            name="Zielvereinbarung",
            field_type=FieldTemplate.FieldType.TEXT,
        )
        DocumentTypeField.objects.create(document_type=other_type, field_template=ft, sort_order=0)

        with override_settings(ENCRYPTION_KEYS=fernet_key):
            client = create_client(
                facility,
                staff_user,
                pseudonym="P4b-White-03",
                document_type=doc_type_client_profile,
                data_json={"wohnsituation": "WG"},
            )
            update_client(client, staff_user, document_type=other_type)

        client.refresh_from_db()
        assert client.data_json == {}, "Slugs des alten Typs muessen beim Typwechsel wegfallen"


@pytest.mark.django_db
class TestClientDynamicDataAnonymization:
    """Anonymisierung loescht Dynamikdaten und loest den PROTECT-Verweis (E7)."""

    def test_anonymize_wipes_data_json_and_document_type(
        self, facility, doc_type_client_profile, staff_user, fernet_key
    ):
        with override_settings(ENCRYPTION_KEYS=fernet_key):
            client = create_client(
                facility,
                staff_user,
                pseudonym="P4b-Anon-01",
                document_type=doc_type_client_profile,
                data_json={"wohnsituation": "Bei Familie Musterfrau", "diagnose": "Sensibel"},
            )

            anonymize_client(client, user=staff_user)

        client.refresh_from_db()
        assert client.data_json == {}
        assert client.document_type_id is None
        assert raw_data_json(client) == {}

    def test_k_anonymize_wipes_data_json_and_document_type(
        self, facility, doc_type_client_profile, staff_user, fernet_key
    ):
        """``k_anonymize_client`` redigiert die Client-Zeile eigenstaendig — die
        Dynamikdaten muessen dort genauso fallen wie im Hard-Pfad."""
        with override_settings(ENCRYPTION_KEYS=fernet_key):
            client = create_client(
                facility,
                staff_user,
                pseudonym="P4b-Anon-02",
                document_type=doc_type_client_profile,
                data_json={"wohnsituation": "Bei Familie Musterfrau"},
            )

            k_anonymize_client(client)

        client.refresh_from_db()
        assert client.data_json == {}
        assert client.document_type_id is None

    def test_anonymized_client_no_longer_blocks_type_deletion(self, facility, doc_type_client_profile, staff_user):
        client = create_client(
            facility,
            staff_user,
            pseudonym="P4b-Anon-03",
            document_type=doc_type_client_profile,
        )
        anonymize_client(client, user=staff_user)

        doc_type_client_profile.delete()
        assert not DocumentType.objects.filter(pk=doc_type_client_profile.pk).exists()


@pytest.mark.django_db
class TestClientDynamicDataAudit:
    """``update_client`` meldet die Feldnamen, niemals die Werte."""

    def test_changed_fields_contain_dynamic_fields_without_values(
        self, client_identified, doc_type_client_profile, staff_user
    ):
        update_client(
            client_identified,
            staff_user,
            document_type=doc_type_client_profile,
            data_json={"wohnsituation": "Streng geheime Adresse"},
        )

        entry = AuditLog.objects.filter(
            action=AuditLog.Action.CLIENT_UPDATE,
            target_id=str(client_identified.pk),
        ).latest("timestamp")
        assert set(entry.detail["changed_fields"]) == {"document_type", "data_json"}
        assert "Streng geheime Adresse" not in str(entry.detail)
        assert set(entry.detail) == {"changed_fields"}


@pytest.mark.django_db
class TestClientOrphanFieldsDisplay:
    """Refs #1725(a): verwaiste ``data_json``-Keys (Slug nicht mehr am Typ)
    erscheinen in einer eigenen „Nicht mehr zugeordnet"-Sektion — statt still zu
    verschwinden (``build_dynamic_fields_display`` überspringt sie).

    Die Sensitivity kommt facility-weit aus dem ``FieldTemplate`` (unique je
    (facility, slug), am Leben durch den Löschschutz), nicht aus einem
    NORMAL-Fallback: die Waisen-Einträge durchlaufen dieselbe Gating-Logik wie
    zugeordnete Felder.
    """

    def _orphan_ft(self, facility, *, name, sensitivity="", is_encrypted=False):
        from core.models import FieldTemplate

        return FieldTemplate.objects.create(
            facility=facility,
            name=name,
            field_type=FieldTemplate.FieldType.TEXT,
            sensitivity=sensitivity,
            is_encrypted=is_encrypted,
        )

    def test_orphan_appears_separately_from_mapped(self, facility, doc_type_client_profile, staff_user):
        from core.services.dynamic_data import build_dynamic_data_context

        orphan_ft = self._orphan_ft(facility, name="Ehemals-Feld")
        client = Client.objects.create(
            facility=facility,
            pseudonym="Waise-01",
            created_by=staff_user,
            document_type=doc_type_client_profile,
            data_json={"wohnsituation": "WG", orphan_ft.slug: "Altwert"},
        )
        ctx = build_dynamic_data_context(client.document_type, client.data_json, staff_user)
        mapped_labels = [f["label"] for f in ctx["dynamic_fields"]]
        orphan_labels = [f["label"] for f in ctx["dynamic_orphan_fields"]]
        assert "Wohnsituation" in mapped_labels
        assert "Ehemals-Feld" not in mapped_labels
        assert orphan_labels == ["Ehemals-Feld"]
        assert ctx["dynamic_orphan_fields"][0]["orphaned"] is True
        assert ctx["dynamic_orphan_fields"][0]["value"] == "Altwert"

    def test_orphan_high_sensitivity_is_restricted_for_staff(
        self, facility, doc_type_client_profile, staff_user, lead_user
    ):
        from core.services.dynamic_data import build_orphan_fields_display

        orphan_ft = self._orphan_ft(
            facility, name="Ehemals-Hoch", sensitivity=DocumentType.Sensitivity.HIGH, is_encrypted=True
        )
        client = Client.objects.create(
            facility=facility,
            pseudonym="Waise-02",
            created_by=staff_user,
            document_type=doc_type_client_profile,
            data_json={orphan_ft.slug: "geheim"},
        )
        staff_entry = build_orphan_fields_display(client.document_type, client.data_json, staff_user)[0]
        assert staff_entry["restricted"] is True
        assert "geheim" not in str(staff_entry["value"])
        lead_entry = build_orphan_fields_display(client.document_type, client.data_json, lead_user)[0]
        assert lead_entry["restricted"] is False

    def test_orphan_without_template_is_conservatively_restricted(
        self, facility, doc_type_client_profile, staff_user, lead_user
    ):
        """Defensive: fehlt für einen Waisen-Slug jedes ``FieldTemplate`` (der
        Löschschutz sollte das verhindern), wird der Eintrag als restricted für
        Nicht-Leitung/Admin behandelt — Label = Slug."""
        from core.services.dynamic_data import build_orphan_fields_display

        client = Client.objects.create(
            facility=facility,
            pseudonym="Waise-03",
            created_by=staff_user,
            document_type=doc_type_client_profile,
            data_json={"verschollener-slug": "Rest"},
        )
        staff_entry = build_orphan_fields_display(client.document_type, client.data_json, staff_user)[0]
        assert staff_entry["restricted"] is True
        assert staff_entry["label"] == "verschollener-slug"
        lead_entry = build_orphan_fields_display(client.document_type, client.data_json, lead_user)[0]
        assert lead_entry["restricted"] is False
        assert lead_entry["value"] == "Rest"

    def test_no_orphans_yields_empty_list(self, facility, doc_type_client_profile, staff_user):
        from core.services.dynamic_data import build_orphan_fields_display

        client = Client.objects.create(
            facility=facility,
            pseudonym="Waise-04",
            created_by=staff_user,
            document_type=doc_type_client_profile,
            data_json={"wohnsituation": "WG"},
        )
        assert build_orphan_fields_display(client.document_type, client.data_json, staff_user) == []


@pytest.mark.django_db
class TestClientDocumentTypeProtect:
    """``on_delete=PROTECT``: ein benutzter Typ ist nicht loeschbar (UI-Block: P9)."""

    def test_type_with_client_reference_cannot_be_deleted(self, facility, doc_type_client_profile, staff_user):
        create_client(
            facility,
            staff_user,
            pseudonym="P4b-Protect-01",
            document_type=doc_type_client_profile,
        )

        with pytest.raises(ProtectedError):
            doc_type_client_profile.delete()

        assert DocumentType.objects.filter(pk=doc_type_client_profile.pk).exists()
