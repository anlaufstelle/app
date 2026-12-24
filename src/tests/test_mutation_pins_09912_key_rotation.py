"""Pins for the key rotation paths of ``core.services.file_vault.rotation``.

Source: historical survivors of the 0.99.12 checkpoint (Refs #3100). The existing
rotation tests use one valid entry per path and leave personal notes and saved
views out of the contention count. These pins add:

* a skipped entry (plaintext, unreadable token, nothing to rotate) placed
  before valid entries: the run goes on and counts every valid entry;
* a concurrent write between read and swap for a personal note and a saved
  view: the newer text stays, both count as contention;
* a saved view in a dry run of ``rotate_all``: counted, not written;
* an article revision without protected values and one without an object
  payload, each placed first by a fixed primary key, are neither written nor
  counted and do not stop the run: every write statement on the revision table
  is recorded and names exactly one rotated revision; a held article counts as
  contention;
* a saved view and an article removed while the run is under way do not stop it;
* a complete list view keeps its type, its columns and its readable definition;
* a legacy plaintext value in the stored search index disappears when the
  rotation encrypts it.
"""

from contextlib import contextmanager
from datetime import timedelta
from uuid import UUID

import pytest
from django.db import connection
from django.db.models import F, QuerySet
from django.test import override_settings
from django.utils import timezone

from core.models import (
    Client,
    DocumentType,
    DocumentTypeField,
    FieldTemplate,
    KnowledgeArticle,
    KnowledgeArticleRevision,
    PersonalNote,
    SavedListFilter,
    Settings,
)
from core.retention.legal_holds import create_hold_for_target
from core.services.file_vault import encrypt_field, generate_key, is_encrypted_value, safe_decrypt
from core.services.file_vault import rotation as rotation_module
from core.services.file_vault.rotation import rotate_all
from core.services.knowledge import save_article
from core.services.knowledge_schema import assign_knowledge_core_fields
from core.services.saved_list_filters import (
    decode_definition,
    make_definition,
    make_view_definition,
    mutate_saved_filter,
    restore_saved_definition,
    saved_filter_name,
)
from core.services.search_index import compute_record_search_text

pytestmark = pytest.mark.django_db

ARTICLE_VALUES = {"artikel-titel": "Fachhandbuch", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Dienstplan"}


@pytest.fixture
def keys():
    return generate_key(), generate_key(), generate_key()


def _rotation_keys(old, new):
    return override_settings(ENCRYPTION_KEYS=f"{new},{old}")


def _saved_view(facility, user, name, *, minute):
    saved = mutate_saved_filter(
        facility,
        user,
        "events",
        "create",
        name=name,
        definition=make_definition("events", {"mine": "1"}, facility, user),
    )
    created_at = timezone.now().replace(microsecond=0) - timedelta(hours=1) + timedelta(minutes=minute)
    SavedListFilter.objects.filter(pk=saved.pk).update(created_at=created_at)
    return SavedListFilter.objects.get(pk=saved.pk)


def _read_notes_in_pk_order(monkeypatch):
    """Read the personal notes in ``pk`` order.

    The note model has no default ordering, so the service lists the primary
    keys without ``ORDER BY``; without a fixed order the skipped notes could
    come last and an early stop would go unseen. Only the test sets the
    ordering, the service code stays unchanged. Saved views need no such step:
    their model already orders by ``created_at`` and ``pk``.
    """
    monkeypatch.setattr(PersonalNote._meta, "ordering", ["pk"])


def _raw_view(saved):
    return SavedListFilter.objects.filter(pk=saved.pk).values(
        "name_encrypted", "definition_encrypted", "revision", "updated_at"
    )[0]


class TestPersonalNotes:
    """``_reencrypt_personal_notes`` 13, 17, 21 and 36."""

    def test_skipped_notes_before_readable_ones_do_not_stop_the_run(
        self, facility, assistant_user, lead_user, staff_user, admin_user, keys, monkeypatch
    ):
        """13 rewrites the plaintext note, 17 and 21 stop at the skipped notes,
        36 counts two rotated notes as one. The run reads the notes in ``pk``
        order: plaintext, unreadable, then the two readable ones."""
        old, new, foreign = keys
        _read_notes_in_pk_order(monkeypatch)
        plain = PersonalNote.objects.create(
            id=UUID(int=1), facility=facility, owner=assistant_user, body="Klartext-Notiz"
        )
        with override_settings(ENCRYPTION_KEYS=foreign):
            unreadable = PersonalNote.objects.create(
                id=UUID(int=2), facility=facility, owner=lead_user, body=encrypt_field("Fremder Schlüssel")
            )
        with override_settings(ENCRYPTION_KEYS=old):
            first = PersonalNote.objects.create(
                id=UUID(int=3), facility=facility, owner=staff_user, body=encrypt_field("Erste")
            )
            second = PersonalNote.objects.create(
                id=UUID(int=4), facility=facility, owner=admin_user, body=encrypt_field("Zweite")
            )
        before = {note.pk: note.body for note in (unreadable, first, second)}
        assert list(PersonalNote.objects.values_list("pk", flat=True)) == [plain.pk, unreadable.pk, first.pk, second.pk]

        with _rotation_keys(old, new):
            counts = rotate_all(dry_run=False)

        assert (counts["personal_notes"], counts["contended"]) == (2, 0)
        for note in (plain, unreadable, first, second):
            note.refresh_from_db()
            assert note.revision == 1
        assert plain.body == "Klartext-Notiz"
        assert unreadable.body == before[unreadable.pk]
        with override_settings(ENCRYPTION_KEYS=new):
            for note, text in ((first, "Erste"), (second, "Zweite")):
                assert note.body != before[note.pk]
                assert is_encrypted_value(note.body)
                assert safe_decrypt(note.body) == text


class TestSavedViews:
    """``_reencrypt_saved_list_filters`` 27, 35 and 45, ``rotate_all`` 47."""

    def test_views_without_a_rotatable_column_do_not_stop_the_run(self, facility, staff_user, keys):
        """27 skips the second column after a plaintext first column, 35 stops at
        a view without a readable column, 45 counts two views as one. The view
        model orders by ``created_at`` and ``pk``, so the run reads the views in
        their staggered creation order: plaintext name, unreadable, valid."""
        old, new, foreign = keys
        with override_settings(ENCRYPTION_KEYS=old):
            plain_name = _saved_view(facility, staff_user, "Klarname", minute=0)
            unreadable = _saved_view(facility, staff_user, "Fremd", minute=1)
            valid = _saved_view(facility, staff_user, "Gültig", minute=2)
        SavedListFilter.objects.filter(pk=plain_name.pk).update(name_encrypted="Klarname")
        with override_settings(ENCRYPTION_KEYS=foreign):
            SavedListFilter.objects.filter(pk=unreadable.pk).update(
                name_encrypted=encrypt_field("Fremd"), definition_encrypted=encrypt_field("{}")
            )
        before = {saved.pk: _raw_view(saved) for saved in (plain_name, unreadable, valid)}
        assert list(SavedListFilter.objects.values_list("pk", flat=True)) == [plain_name.pk, unreadable.pk, valid.pk]

        with _rotation_keys(old, new):
            counts = rotate_all(dry_run=False)

        assert (counts["saved_list_filters"], counts["contended"]) == (2, 0)
        after = {saved.pk: _raw_view(saved) for saved in (plain_name, unreadable, valid)}
        assert after[unreadable.pk] == before[unreadable.pk]
        assert after[plain_name.pk]["name_encrypted"] == "Klarname"
        assert after[plain_name.pk]["definition_encrypted"] != before[plain_name.pk]["definition_encrypted"]
        assert after[valid.pk]["name_encrypted"] != before[valid.pk]["name_encrypted"]
        assert after[valid.pk]["definition_encrypted"] != before[valid.pk]["definition_encrypted"]
        # The plaintext name stays as it is on purpose; every rotated column is ciphertext.
        assert is_encrypted_value(after[plain_name.pk]["definition_encrypted"])
        assert is_encrypted_value(after[valid.pk]["name_encrypted"])
        assert is_encrypted_value(after[valid.pk]["definition_encrypted"])
        with override_settings(ENCRYPTION_KEYS=new):
            for saved in (plain_name, valid):
                saved.refresh_from_db()
                assert decode_definition(saved)["params"] == {"mine": "1"}
                assert (saved.revision, saved.updated_at) == (1, before[saved.pk]["updated_at"])
            assert saved_filter_name(valid) == "Gültig"

    def test_dry_run_of_the_whole_rotation_counts_without_writing(self, facility, staff_user, keys):
        """``rotate_all`` 47 passes ``None`` instead of the dry-run flag and writes."""
        old, new, _foreign = keys
        with override_settings(ENCRYPTION_KEYS=old):
            saved = _saved_view(facility, staff_user, "Trockenlauf", minute=0)
        before = _raw_view(saved)

        with _rotation_keys(old, new):
            assert rotate_all(dry_run=True)["saved_list_filters"] == 1

        assert _raw_view(saved) == before

    def test_view_deleted_during_the_run_does_not_stop_it(self, facility, staff_user, keys, monkeypatch):
        """14 stops at a view that disappeared after the keys were listed."""
        old, new, _foreign = keys
        with override_settings(ENCRYPTION_KEYS=old):
            first, second, third = (
                _saved_view(facility, staff_user, name, minute=minute)
                for minute, name in enumerate(("Erste", "Zweite", "Dritte"))
            )
        before = _raw_view(third)
        real_swap = rotation_module._locked_compare_and_swap

        def swap_then_delete_the_next(model, pk, *, expected, updates):
            swapped = real_swap(model, pk, expected=expected, updates=updates)
            if pk == first.pk:
                SavedListFilter.objects.filter(pk=second.pk).delete()
            return swapped

        monkeypatch.setattr(rotation_module, "_locked_compare_and_swap", swap_then_delete_the_next)
        with _rotation_keys(old, new):
            counts = rotate_all(dry_run=False)

        assert not SavedListFilter.objects.filter(pk=second.pk).exists()
        assert (counts["saved_list_filters"], counts["contended"]) == (2, 0)
        assert _raw_view(third)["definition_encrypted"] != before["definition_encrypted"]
        third.refresh_from_db()
        with override_settings(ENCRYPTION_KEYS=new):
            assert saved_filter_name(third) == "Dritte"

    def test_complete_view_keeps_its_type_and_readable_definition(self, facility, staff_user, keys):
        """No archived variant: a view differs from a filter by its type flag and the
        columns, sort and schema in its definition (Refs #3345). A default view stays
        the default and loads after the old key is gone."""
        old, new, _foreign = keys
        definition = make_view_definition(
            "clients",
            {"stage": "identified", "sort": "-own:base:pseudonym"},
            facility,
            staff_user,
            ["own:base:pseudonym", "own:base:stage"],
        )
        with override_settings(ENCRYPTION_KEYS=old):
            view = mutate_saved_filter(
                facility, staff_user, "clients", "create", name="Übersicht", definition=definition
            )
            view = mutate_saved_filter(
                facility, staff_user, "clients", "set_default", pk=view.pk, revision=view.revision
            )
            plain_filter = _saved_view(facility, staff_user, "Nur Filter", minute=1)
        before = _raw_view(view)

        with _rotation_keys(old, new):
            counts = rotate_all(dry_run=False)

        assert (counts["saved_list_filters"], counts["contended"]) == (2, 0)
        after = _raw_view(view)
        for column in ("name_encrypted", "definition_encrypted"):
            assert is_encrypted_value(after[column])
            assert after[column] != before[column]
        assert (after["revision"], after["updated_at"]) == (before["revision"], before["updated_at"])
        view.refresh_from_db()
        plain_filter.refresh_from_db()
        assert (view.list_kind, view.is_view, view.is_default) == ("clients", True, True)
        assert (plain_filter.list_kind, plain_filter.is_view, plain_filter.is_default) == ("events", False, False)
        with override_settings(ENCRYPTION_KEYS=new):
            assert saved_filter_name(view) == "Übersicht"
            assert decode_definition(view) == definition
            assert restore_saved_definition(view, "clients", facility, staff_user) == ({"stage": "identified"}, True)
        with override_settings(ENCRYPTION_KEYS=old):
            assert decode_definition(view) is None


def test_concurrent_writes_to_note_and_view_win_and_count_as_contention(facility, staff_user, keys, monkeypatch):
    """``_reencrypt_personal_notes`` 39, ``_reencrypt_saved_list_filters`` 48 and
    ``rotate_all`` 48, 50, 53, 55: a lost callback drops the contention."""
    old, new, _foreign = keys
    with override_settings(ENCRYPTION_KEYS=old):
        note = PersonalNote.objects.create(facility=facility, owner=staff_user, body=encrypt_field("Alte Notiz"))
        saved = _saved_view(facility, staff_user, "Alte Ansicht", minute=0)
    definition_before = saved.definition_encrypted
    real_swap = rotation_module._locked_compare_and_swap

    def concurrent_write_then_swap(model, pk, *, expected, updates):
        if model is PersonalNote:
            PersonalNote.objects.filter(pk=pk).update(body=encrypt_field("Neuere Notiz"), revision=F("revision") + 1)
        elif model is SavedListFilter:
            SavedListFilter.objects.filter(pk=pk).update(
                name_encrypted=encrypt_field("Neuere Ansicht"), revision=F("revision") + 1
            )
        return real_swap(model, pk, expected=expected, updates=updates)

    monkeypatch.setattr(rotation_module, "_locked_compare_and_swap", concurrent_write_then_swap)
    with _rotation_keys(old, new):
        counts = rotate_all(dry_run=False)

    assert (counts["personal_notes"], counts["saved_list_filters"], counts["contended"]) == (0, 0, 2)
    note.refresh_from_db()
    saved.refresh_from_db()
    with _rotation_keys(old, new):
        assert (safe_decrypt(note.body), note.revision) == ("Neuere Notiz", 2)
        assert (saved_filter_name(saved), saved.revision) == ("Neuere Ansicht", 2)
    assert saved.definition_encrypted == definition_before


def _fixed_revision(number, article, data):
    """A revision with a fixed primary key; the run reads candidates in ``pk`` order."""
    return KnowledgeArticleRevision.objects.create(
        id=UUID(int=number), article=article, facility=article.facility, created_by=None, data_json=data
    )


def _revision_data():
    return dict(KnowledgeArticleRevision.objects.values_list("pk", "data_json"))


REVISION_TABLE = f'"{KnowledgeArticleRevision._meta.db_table}"'


@contextmanager
def _revision_writes(revision_ids):
    """Record each write statement on the revision table with the given revisions it names.

    A statement that rewrites a revision with identical content leaves the
    stored values unchanged; only the statement itself shows the write.
    """
    known = {str(pk): pk for pk in revision_ids}
    writes = []

    def watch(execute, sql, params, many, context):
        if REVISION_TABLE in sql and sql.lstrip().upper().startswith(("UPDATE", "INSERT", "DELETE")):
            named = {str(value) for value in params or ()}
            writes.append(sorted(known[key] for key in named & known.keys()))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(watch):
        yield writes


class TestArticleRevisions:
    """``_rotate_article_revisions`` 31, 34, 57 and 59."""

    @pytest.fixture
    def article_type(self, facility):
        article_type = DocumentType.objects.create(facility=facility, name="Anleitung", entity_type="knowledge")
        assign_knowledge_core_fields(article_type)
        return article_type

    @pytest.fixture
    def protected_field(self, facility, article_type):
        field = FieldTemplate.objects.create(facility=facility, name="Vertraulicher Hinweis", is_encrypted=True)
        DocumentTypeField.objects.create(document_type=article_type, field_template=field)
        return field

    def test_unchanged_revision_before_a_rotated_one_is_skipped_without_stopping(
        self, facility, admin_user, article_type, protected_field, keys
    ):
        """57 rewrites and counts a revision without protected values, 59 stops the
        run at it. The fixed primary keys put the unchanged revision first in the
        ``pk`` order of the run, the rotated one second."""
        old, new, _foreign = keys
        with override_settings(ENCRYPTION_KEYS=old):
            plain = save_article(facility, admin_user, ARTICLE_VALUES, document_type=article_type, publish=True)
            protected = save_article(
                facility,
                admin_user,
                {**ARTICLE_VALUES, protected_field.slug: "Geheim"},
                document_type=article_type,
                publish=True,
            )
            unchanged = _fixed_revision(1, plain, dict(plain.published_revision.data_json))
            rotating = _fixed_revision(2, protected, dict(protected.published_revision.data_json))
        token = protected.published_revision.data_json[protected_field.slug]
        before = _revision_data()
        assert sorted(before) == sorted(
            [unchanged.pk, rotating.pk, plain.published_revision_id, protected.published_revision_id]
        )

        with _rotation_keys(old, new), _revision_writes(before) as writes:
            counts = rotate_all(dry_run=False)

        assert (counts["article_revisions"], counts["contended"]) == (2, 0)
        # One statement per rotated revision; the unchanged ones are never named.
        assert sorted(writes) == sorted([[rotating.pk], [protected.published_revision_id]])
        after = _revision_data()
        assert after[unchanged.pk] == before[unchanged.pk]
        assert after[plain.published_revision_id] == before[plain.published_revision_id]
        with override_settings(ENCRYPTION_KEYS=new):
            for revision_id in (rotating.pk, protected.published_revision_id):
                assert after[revision_id][protected_field.slug] != token
                assert is_encrypted_value(after[revision_id][protected_field.slug])
                assert safe_decrypt(after[revision_id][protected_field.slug]) == "Geheim"

    def test_revision_without_an_object_payload_before_a_rotated_one_is_skipped(
        self, facility, admin_user, article_type, protected_field, keys
    ):
        """31 hands the list payload to the field encryption, which fails on it;
        34 stops the run at it. The legacy revision comes first by its fixed
        primary key, its list names the protected template."""
        old, new, _foreign = keys
        with override_settings(ENCRYPTION_KEYS=old):
            protected = save_article(
                facility,
                admin_user,
                {**ARTICLE_VALUES, protected_field.slug: "Geheim"},
                document_type=article_type,
                publish=True,
            )
        legacy = _fixed_revision(1, protected, [protected_field.slug])
        token = protected.published_revision.data_json[protected_field.slug]

        with _rotation_keys(old, new), _revision_writes(_revision_data()) as writes:
            counts = rotate_all(dry_run=False)

        assert (counts["article_revisions"], counts["contended"]) == (1, 0)
        assert writes == [[protected.published_revision_id]]
        after = _revision_data()
        assert after[legacy.pk] == [protected_field.slug]
        rotated = after[protected.published_revision_id][protected_field.slug]
        assert rotated != token
        assert is_encrypted_value(rotated)
        with override_settings(ENCRYPTION_KEYS=new):
            assert safe_decrypt(rotated) == "Geheim"

    def test_held_revision_before_a_free_one_does_not_stop_the_run(
        self, facility, admin_user, article_type, protected_field, keys
    ):
        """No archived variant: the held article counts as contention, its revisions
        stay unchanged and the free article is still rotated."""
        old, new, _foreign = keys
        Settings.objects.update_or_create(facility=facility, defaults={"legal_hold_article_enabled": True})
        values = {**ARTICLE_VALUES, protected_field.slug: "Geheim"}
        with override_settings(ENCRYPTION_KEYS=old):
            held = save_article(facility, admin_user, values, document_type=article_type, publish=True)
            free = save_article(facility, admin_user, values, document_type=article_type, publish=True)
            # An earlier published version of the held article, first in ``pk`` order.
            KnowledgeArticleRevision.objects.create(
                id=UUID(int=1),
                article=held,
                facility=facility,
                created_by=admin_user,
                data_json=held.published_revision.data_json,
                published_at=held.published_revision.published_at - timedelta(days=1),
            )
        create_hold_for_target(
            facility,
            target_type="KnowledgeArticle",
            target_id=held.pk,
            user=admin_user,
            reason="Verfahren",
            review_on=timezone.localdate(),
        )
        held_data = list(held.revisions.order_by("pk").values_list("data_json", flat=True))
        free_token = free.published_revision.data_json[protected_field.slug]

        with _rotation_keys(old, new):
            counts = rotate_all(dry_run=False)

        assert (counts["article_revisions"], counts["contended"]) == (1, 2)
        assert list(held.revisions.order_by("pk").values_list("data_json", flat=True)) == held_data
        rotated = KnowledgeArticleRevision.objects.get(pk=free.published_revision_id).data_json[protected_field.slug]
        assert rotated != free_token
        assert is_encrypted_value(rotated)
        with override_settings(ENCRYPTION_KEYS=new):
            assert safe_decrypt(rotated) == "Geheim"

    def test_article_deleted_during_the_run_does_not_stop_it(
        self, facility, admin_user, article_type, protected_field, keys, monkeypatch
    ):
        """25 stops at an article that disappeared after its revision was listed."""
        old, new, _foreign = keys
        values = {**ARTICLE_VALUES, protected_field.slug: "Geheim"}
        with override_settings(ENCRYPTION_KEYS=old):
            articles = [
                save_article(facility, admin_user, values, document_type=article_type, publish=True) for _ in range(3)
            ]
        # The run reads the revisions in ``pk`` order; each article has exactly one.
        _first, removed, last = sorted(articles, key=lambda article: article.published_revision_id)
        token = last.published_revision.data_json[protected_field.slug]
        real_reencrypt = rotation_module._reencrypt_data_json
        pending = [removed.pk]

        def delete_the_next_then_reencrypt(data_json):
            if pending:
                KnowledgeArticle.objects.filter(pk=pending.pop()).delete()
            return real_reencrypt(data_json)

        monkeypatch.setattr(rotation_module, "_reencrypt_data_json", delete_the_next_then_reencrypt)
        with _rotation_keys(old, new):
            counts = rotate_all(dry_run=False)

        assert not KnowledgeArticle.objects.filter(pk=removed.pk).exists()
        assert (counts["article_revisions"], counts["contended"]) == (2, 0)
        rotated = _revision_data()[last.published_revision_id][protected_field.slug]
        assert rotated != token
        with override_settings(ENCRYPTION_KEYS=new):
            assert safe_decrypt(rotated) == "Geheim"


def test_healed_plaintext_leaves_the_search_index(facility, doc_type_client_profile, staff_user, keys):
    """``_locked_compare_and_swap`` 33–36, 40, 41: the swap keeps the old search text."""
    old, new, _foreign = keys
    with override_settings(ENCRYPTION_KEYS=old):
        person = Client.objects.create(
            facility=facility,
            pseudonym="Rotation-Suche",
            created_by=staff_user,
            document_type=doc_type_client_profile,
            data_json={"wohnsituation": "Wohngemeinschaft", "diagnose": "egal"},
        )
    # Legacy row: the protected value was stored and indexed in plaintext. The
    # base ``QuerySet.update`` skips the index refresh of the model manager.
    QuerySet.update(
        Client.objects.filter(pk=person.pk),
        data_json={"wohnsituation": "Wohngemeinschaft", "diagnose": "Altdiagnose"},
        search_text="Wohngemeinschaft Altdiagnose",
    )
    person.refresh_from_db()
    assert "Altdiagnose" in person.search_text

    with _rotation_keys(old, new):
        assert rotate_all(dry_run=False)["clients"] == 1

    person.refresh_from_db()
    assert is_encrypted_value(Client.objects.filter(pk=person.pk).values_list("data_json", flat=True)[0]["diagnose"])
    assert "Altdiagnose" not in person.search_text
    assert "Wohngemeinschaft" in person.search_text
    assert person.search_text == compute_record_search_text(person)
